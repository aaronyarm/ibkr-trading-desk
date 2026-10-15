"""Price alerts, checked on the server against live quotes and sent to Telegram.

Each alert fires once and then stays in the list as fired until removed. Kinds:
  above / below   last price crosses a level
  orh1 / orh5     last price trades over the 1 or 5 minute opening range high
  chg_up          change today at or over +value %
  chg_down        change today at or under -value %
  rvol            relative volume at or over value
Checks run on quotes already in memory; nothing here touches the order path.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from app.errors import DeskError

KINDS = {"above", "below", "orh1", "orh5", "chg_up", "chg_down", "rvol"}
NEEDS_VALUE = {"above", "below", "chg_up", "chg_down", "rvol"}
MAX_ACTIVE = 200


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

    @property
    def active(self) -> bool:
        return self.fired is None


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
    return f"{alert.symbol} relative volume {value:g}x or more"


class PriceAlerts:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.execute(
            """create table if not exists price_alerts (
                id integer primary key autoincrement, symbol text, kind text, value real, note text,
                created real, fired real, fired_price real
            )"""
        )
        conn.commit()
        self.items: dict[int, Alert] = {}
        for row in conn.execute("select id, symbol, kind, value, note, created, fired, fired_price from price_alerts order by id"):
            self.items[row[0]] = Alert(*row)

    def symbols(self) -> list[str]:
        """Symbols with an alert still waiting: they need a live quote."""
        return list(dict.fromkeys(alert.symbol for alert in self.items.values() if alert.active))

    def add(self, symbol: str, kind: str, value: float | None, note: str = "") -> Alert:
        if kind not in KINDS:
            raise DeskError("Unknown alert type")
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
            "insert into price_alerts (symbol, kind, value, note, created) values (?, ?, ?, ?, ?)",
            (symbol, kind, value, note, created),
        )
        self.conn.commit()
        alert = Alert(cursor.lastrowid, symbol, kind, value, note, created)
        self.items[alert.id] = alert
        return alert

    def delete(self, alert_id: int) -> None:
        self.items.pop(alert_id, None)
        self.conn.execute("delete from price_alerts where id = ?", (alert_id,))
        self.conn.commit()

    def clear_fired(self) -> None:
        for alert_id in [alert.id for alert in self.items.values() if not alert.active]:
            self.items.pop(alert_id)
        self.conn.execute("delete from price_alerts where fired is not null")
        self.conn.commit()

    def check(self, quotes: dict, or_high: dict[str, dict[int, float]], rvol: dict[str, float | None], now: float | None = None) -> list[Alert]:
        """Fire every waiting alert whose condition holds. `quotes` maps symbol to a Quote."""
        fired: list[Alert] = []
        for alert in self.items.values():
            if not alert.active:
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
            if hit:
                alert.fired = now or time.time()
                alert.fired_price = last
                self.conn.execute(
                    "update price_alerts set fired = ?, fired_price = ? where id = ?", (alert.fired, last, alert.id)
                )
                fired.append(alert)
        if fired:
            self.conn.commit()
        return fired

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
            }
            for alert in sorted(self.items.values(), key=lambda item: (item.fired is not None, -(item.fired or item.created)))
        ]
