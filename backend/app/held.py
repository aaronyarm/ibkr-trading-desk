"""When each open position was opened, so the book can show days in trade.

IB reports positions without an open date. The desk keeps one per symbol: from its own fill log
when the log covers the whole position, else the first moment the desk saw it held.
Work happens only when the set of held symbols changes, never per tick or on the order path.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app import calendar

NY = ZoneInfo("America/New_York")
# A position missing for less than this is a reconnect still loading, not a close: its date is kept.
GONE_GRACE = 120.0


def ny_date(stamp: float) -> date:
    return datetime.fromtimestamp(stamp, NY).date()


def sessions_held(opened: date, today: date) -> int:
    """Trading days from the entry day to today, both counted: the entry day is day 1.
    Weekends and NYSE holidays are skipped."""
    if today < opened:
        return 1
    return max(calendar.trading_days(opened, today), 1)


class Held:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.execute("create table if not exists held (mode text, symbol text, opened real, primary key (mode, symbol))")
        conn.commit()
        self._opened: dict[tuple[str, str], float] = {
            (mode, symbol): opened for mode, symbol, opened in conn.execute("select mode, symbol, opened from held")
        }
        self._seen: dict[str, frozenset[str]] = {}
        # When each recorded position was first missing from a settled book.
        self._gone: dict[tuple[str, str], float] = {}

    def annotate(self, mode: str, rows: list[dict], now: float | None = None, settled: bool = True) -> None:
        """Add openedDay and daysHeld to each position row.

        Only a settled book may add or drop records: mid-sync after a reconnect the positions are briefly empty.
        """
        now = time.time() if now is None else now
        sizes = {row["symbol"]: int(row.get("qty", 0)) for row in rows if row.get("qty", 0) > 0}
        held = frozenset(sizes)
        pending = any(key[0] == mode for key in self._gone)
        if settled and (self._seen.get(mode) != held or pending):
            self._sync(mode, sizes, now)
            self._seen[mode] = held
        today = ny_date(now)
        for row in rows:
            opened = self._opened.get((mode, row["symbol"]))
            if opened is None:
                continue
            day = ny_date(opened)
            row["openedDay"] = day.isoformat()
            row["daysHeld"] = sessions_held(day, today)

    def _sync(self, mode: str, held: dict[str, int], now: float) -> None:
        for key in [key for key in self._opened if key[0] == mode and key[1] not in held]:
            gone = self._gone.setdefault(key, now)
            if now - gone >= GONE_GRACE:
                self._forget(key)
        for symbol in held:
            key = (mode, symbol)
            gone = self._gone.pop(key, None)
            if gone is not None and now - gone >= GONE_GRACE:
                self._forget(key)
            if key in self._opened:
                continue
            opened = self._from_fills(mode, symbol, held[symbol]) or now
            self._opened[key] = opened
            self.conn.execute("insert or replace into held values (?, ?, ?)", (mode, symbol, opened))
        self.conn.commit()

    def _forget(self, key: tuple[str, str]) -> None:
        self._opened.pop(key, None)
        self._gone.pop(key, None)
        self.conn.execute("delete from held where mode = ? and symbol = ?", key)

    def _from_fills(self, mode: str, symbol: str, size: int) -> float | None:
        """The fill that last took the position from flat to long, if the log accounts for every share held.

        A fill not yet written (the log lands within a quarter second) or a position built outside the desk
        does not add up, and the caller falls back to now.
        """
        try:
            rows = self.conn.execute(
                "select ts, data from audit where kind = 'fill' and mode = ? and symbol = ? order by ts",
                (mode, symbol),
            ).fetchall()
        except sqlite3.OperationalError:
            return None
        qty = 0
        opened = None
        for stamp, raw in rows:
            try:
                data = json.loads(raw or "{}")
                shares = int(data.get("qty") or 0)
            except (ValueError, TypeError):
                continue
            before = qty
            qty += shares if str(data.get("side", "")).upper() == "BUY" else -shares
            qty = max(qty, 0)
            if before == 0 and qty > 0:
                opened = stamp
            elif qty == 0:
                opened = None
        return opened if qty == size else None
