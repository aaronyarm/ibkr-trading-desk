"""Price alerts, checked on the server against live quotes and sent to Telegram.

Each alert fires once and then stays in the list as fired until removed. Kinds:
  above / below   last price crosses a level
  orh1 / orh5     last price trades over the 1 or 5 minute opening range high
  chg_up          change today at or over +value %
  chg_down        change today at or under -value %
  rvol            relative volume at or over value
  time            New York time of day (value = minutes after midnight), NYSE trading days only
An alert can repeat (it re-arms once its condition stops holding; a time alert fires once a
day) and can carry an action the desk runs when it fires, after asking the trader first
unless that is switched off. Checks run on quotes already in memory; nothing here touches
the order path.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from app.errors import DeskError

KINDS = {"above", "below", "orh1", "orh5", "chg_up", "chg_down", "rvol", "time"}
NEEDS_VALUE = {"above", "below", "chg_up", "chg_down", "rvol"}
# Actions an alert may run. Entries need a symbol; macro:<id> runs a custom button.
ENTRY_ACTIONS = {"buy_orh_1", "buy_orh_5", "buy_orh_1_50", "buy_orh_5_50", "buy_100_lod", "buy_50_lod", "buy_100_mid", "buy_100_l3"}
OTHER_ACTIONS = {"cancel_entries", "close_check"}
MAX_ACTIVE = 200
# A restart during the alert minute still catches it. Hours later does not.
TIME_GRACE_MINUTES = 2


@dataclass
class Alert:
    id: int
    symbol: str
    kind: str
    value: float | None
    note: str
    created: float
    fired: float | None = None
    fired_price: float | None = None
    repeat: bool = False
    action: str = ""
    confirm: bool = True
    # The desk mode the alert was set in. Its action runs only there; elsewhere it only tells you.
    # Empty for alerts set before alerts kept their mode: their action runs in any mode, as it did.
    account: str = ""

    @property
    def active(self) -> bool:
        return self.fired is None or self.repeat


def describe(alert: Alert) -> str:
    value = alert.value
    if alert.kind == "above":
        return f"{alert.symbol} at or over {value:g}"
    if alert.kind == "below":
        return f"{alert.symbol} at or under {value:g}"
    if alert.kind in {"orh1", "orh5"}:
        return f"{alert.symbol} over its {alert.kind[-1]} min opening range high"
    if alert.kind == "chg_up":
        return f"{alert.symbol} up {value:g}% or more today"
    if alert.kind == "chg_down":
        return f"{alert.symbol} down {value:g}% or more today"
    if alert.kind == "time":
        minutes = int(value or 0)
        where = f"{alert.symbol} " if alert.symbol else ""
        return f"{where}{minutes // 60:02d}:{minutes % 60:02d} New York".strip()
    return f"{alert.symbol} relative volume {value:g}x or more"


def describe_action(action: str) -> str:
    return {
        "buy_orh_1": "buy over the 1 min ORH",
        "buy_orh_5": "buy over the 5 min ORH",
        "buy_orh_1_50": "buy ½R over the 1 min ORH",
        "buy_orh_5_50": "buy ½R over the 5 min ORH",
        "buy_100_lod": "buy 1R, stop under low of day",
        "buy_50_lod": "buy ½R, stop under low of day",
        "buy_100_mid": "buy 1R, stop under day midpoint",
        "buy_100_l3": "buy 1R, stop under 3-day low",
        "cancel_entries": "cancel unfilled entries",
        "close_check": "send a position check",
    }.get(action, f"run button {action[6:]}" if action.startswith("macro:") else "")


class PriceAlerts:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.execute(
            """create table if not exists price_alerts (
                id integer primary key autoincrement, symbol text, kind text, value real, note text,
                created real, fired real, fired_price real
            )"""
        )
        columns = {row[1] for row in conn.execute("pragma table_info(price_alerts)")}
        if "repeat" not in columns:
            conn.execute("alter table price_alerts add column repeat integer default 0")
        if "action" not in columns:
            conn.execute("alter table price_alerts add column action text default ''")
        if "confirm" not in columns:
            conn.execute("alter table price_alerts add column confirm integer default 1")
        if "account" not in columns:
            conn.execute("alter table price_alerts add column account text default ''")
        conn.commit()
        self.items: dict[int, Alert] = {}
        for row in conn.execute(
            "select id, symbol, kind, value, note, created, fired, fired_price, repeat, action, confirm, account from price_alerts order by id"
        ):
            self.items[row[0]] = Alert(*row[:8], repeat=bool(row[8]), action=row[9] or "", confirm=bool(row[10]), account=row[11] or "")
        # Repeating alerts re-arm only after their condition stops holding.
        self._latched: set[int] = set()
        self._time_day: dict[int, str] = {}

    def symbols(self) -> list[str]:
        """Symbols with an alert still waiting: they need a live quote."""
        return list(dict.fromkeys(alert.symbol for alert in self.items.values() if alert.active and alert.symbol and alert.kind != "time"))

    def add(
        self,
        symbol: str,
        kind: str,
        value: float | None,
        note: str = "",
        repeat: bool = False,
        action: str = "",
        confirm: bool = True,
        account: str = "",
    ) -> Alert:
        if kind not in KINDS:
            raise DeskError("Unknown alert type")
        if kind == "time":
            if value is None or not 0 <= value < 24 * 60:
                raise DeskError("Give the alert a New York time")
            value = float(int(value))
        elif not symbol:
            raise DeskError("Give the alert a symbol")
        if action and action not in ENTRY_ACTIONS and action not in OTHER_ACTIONS and not action.startswith("macro:"):
            raise DeskError("Unknown alert action")
        if action in ENTRY_ACTIONS or action.startswith("macro:"):
            if not symbol:
                raise DeskError("An alert that trades needs a symbol")
        if action == "close_check" and kind != "time":
            raise DeskError("A position check runs at a time of day")
        if kind in NEEDS_VALUE and (value is None or value <= 0):
            raise DeskError("Give the alert a value above zero")
        if sum(1 for alert in self.items.values() if alert.active) >= MAX_ACTIVE:
            raise DeskError(f"At most {MAX_ACTIVE} waiting alerts")
        if kind in {"orh1", "orh5"}:
            value = None
            same = next((a for a in self.items.values() if a.active and a.symbol == symbol and a.kind == kind), None)
            if same:
                return same
        created = time.time()
        cursor = self.conn.execute(
            "insert into price_alerts (symbol, kind, value, note, created, repeat, action, confirm, account) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (symbol, kind, value, note, created, int(repeat), action, int(confirm), account),
        )
        self.conn.commit()
        alert = Alert(cursor.lastrowid, symbol, kind, value, note, created, repeat=repeat, action=action, confirm=confirm, account=account)
        self.items[alert.id] = alert
        return alert

    def delete(self, alert_id: int) -> None:
        self.items.pop(alert_id, None)
        self.conn.execute("delete from price_alerts where id = ?", (alert_id,))
        self.conn.commit()

    def clear_fired(self) -> None:
        for alert_id in [alert.id for alert in self.items.values() if alert.fired is not None and not alert.repeat]:
            self.items.pop(alert_id)
        self.conn.execute("delete from price_alerts where fired is not null and coalesce(repeat, 0) = 0")
        self.conn.commit()

    def check(
        self,
        quotes: dict,
        or_high: dict[str, dict[int, float]],
        rvol: dict[str, float | None],
        now: float | None = None,
        clock: tuple[str, int, int] | None = None,
    ) -> list[Alert]:
        """Fire every waiting alert whose condition holds. `quotes` maps symbol to a Quote.

        `clock` is (New York date, minutes after midnight, trading day?) for time alerts.
        """
        fired: list[Alert] = []
        for alert in self.items.values():
            if not alert.active:
                continue
            if alert.kind == "time":
                if clock is None:
                    continue
                day, minutes, trading = clock
                late = minutes - int(alert.value)
                if not trading or late < 0 or late > TIME_GRACE_MINUTES or self._time_day.get(alert.id) == day:
                    continue
                if alert.fired and _same_day(alert.fired, day):
                    self._time_day[alert.id] = day
                    continue
                self._time_day[alert.id] = day
                quote = quotes.get(alert.symbol) if alert.symbol else None
                self._fire(alert, getattr(quote, "last", None), now)
                fired.append(alert)
                continue
            quote = quotes.get(alert.symbol)
            last = getattr(quote, "last", 0) or 0
            if last <= 0:
                continue
            prev = getattr(quote, "prev", 0) or 0
            change = (last / prev - 1) * 100 if prev > 0 else None
            hit = False
            if alert.kind == "above":
                hit = last >= alert.value
            elif alert.kind == "below":
                hit = last <= alert.value
            elif alert.kind in {"orh1", "orh5"}:
                level = or_high.get(alert.symbol, {}).get(int(alert.kind[-1]))
                hit = level is not None and last > level
            elif alert.kind == "chg_up":
                hit = change is not None and change >= alert.value
            elif alert.kind == "chg_down":
                hit = change is not None and change <= -alert.value
            elif alert.kind == "rvol":
                value = rvol.get(alert.symbol)
                hit = value is not None and value >= alert.value
            if not hit:
                self._latched.discard(alert.id)
                continue
            if alert.id in self._latched:
                continue
            if alert.repeat:
                self._latched.add(alert.id)
            self._fire(alert, last, now)
            fired.append(alert)
        if fired:
            self.conn.commit()
        return fired

    def _fire(self, alert: Alert, price: float | None, now: float | None) -> None:
        alert.fired = now or time.time()
        alert.fired_price = price
        self.conn.execute("update price_alerts set fired = ?, fired_price = ? where id = ?", (alert.fired, price, alert.id))

    def view(self) -> list[dict]:
        return [
            {
                "id": alert.id,
                "symbol": alert.symbol,
                "kind": alert.kind,
                "value": alert.value,
                "note": alert.note,
                "text": describe(alert),
                "created": alert.created,
                "fired": alert.fired,
                "firedPrice": alert.fired_price,
                "repeat": alert.repeat,
                "action": alert.action,
                "actionText": describe_action(alert.action),
                "confirm": alert.confirm,
                "account": alert.account,
            }
            for alert in sorted(self.items.values(), key=lambda item: (not item.active, -(item.fired or item.created)))
        ]


def _same_day(stamp: float, day: str) -> bool:
    from app.audit import ny_day

    return ny_day(stamp) == day
