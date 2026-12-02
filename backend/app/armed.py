"""Armed opening-range entries: an ORH buy placed before the range exists.

`Buy ORH` needs the opening range, so it can only be pressed after 9:31 or 9:35, one symbol at a
time. An armed entry is the same order, asked for ahead of time. When the first 1 or 5 minutes of
the regular session are over, the desk reads the range from that session's 1-minute bars and sends
the usual buy stop-limit one cent over the range high through the normal order path, with every
check an order pressed by hand gets. On live, arming is the confirm: the order goes out without a
second click, so the arm request itself must carry the confirm.

The stop follows the saved ORH stop choice, read from the range rather than from IB's day-low tick:
"low of day" is the range low, "half range" the middle of the range. The level is fixed when the
order goes out; the share count is set then, so a stop that moved lower would raise the risk.

After the order is working the desk cancels it when the range low breaks before the high (the
setup failed), or when it is still unfilled at the cancel time. Both are settings.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app import calendar
from app.bars import NY, Bar
from app.errors import DeskError

RANGES = (1, 5)
SIZES = ("100", "50")
# What an armed entry sends: the existing ORH actions.
ACTIONS = {(1, "100"): "buy_orh_1", (1, "50"): "buy_orh_1_50", (5, "100"): "buy_orh_5", (5, "50"): "buy_orh_5_50"}
MAX_PER_DAY = 10
# Wait this long after the range ends before reading it, so the last bar's trades are in.
SETTLE_SECONDS = 2
# IB treats an identical history request within 15 s as a pacing violation.
RETRY_SECONDS = 16
TRIES = 3
# Past this, the breakout may already have happened: the entry is not sent.
LATE_SECONDS = 120
# A sent order can take a moment to show in the book; do not call it gone before this.
BOOK_GRACE_SECONDS = 10
KEEP_DAYS = 30
WAITING = {"armed"}
LIVE = {"armed", "sending", "working"}
# Desk-wide settings and their defaults. arm_max_stop_pct: skip when the stop is further than
# this % under the trigger (0 = no limit). arm_cancel_at: New York minutes after midnight at which
# an unfilled armed entry is cancelled (0 = never). arm_cancel_on_low: 1 = cancel when the range
# low breaks before the high.
SETTINGS = {"arm_max_stop_pct": "5", "arm_cancel_at": str(10 * 60 + 30), "arm_cancel_on_low": "1"}


@dataclass
class Entry:
    id: int
    mode: str
    symbol: str
    minutes: int
    size: str
    day: str
    status: str
    text: str
    confirmed: bool
    created: float
    updated: float
    range_high: float | None = None
    range_low: float | None = None
    trigger: float | None = None
    stop: float | None = None
    tries: int = 0
    next_try: float = 0.0

    @property
    def action(self) -> str:
        return ACTIONS[(self.minutes, self.size)]

    @property
    def session(self) -> date:
        return date.fromisoformat(self.day)


def range_end(day: date, minutes: int) -> datetime:
    return datetime.combine(day, calendar.OPEN, NY) + timedelta(minutes=minutes)


def day_for(now: datetime, minutes: int) -> date:
    """The session an entry armed now is for: today's until its range is over, else the next one.

    Between the end of today's range and the close the range already exists, so arming is refused:
    the ordinary ORH buy does the job, and silently arming for tomorrow would surprise.
    """
    now = now.astimezone(NY)
    today = now.date()
    if not calendar.is_trading_day(today):
        return calendar.next_trading_day(today)
    if now < range_end(today, minutes):
        return today
    close = datetime.combine(today, calendar.close_time(today), NY)
    if now < close:
        raise DeskError(f"Today's {minutes} min opening range is already set. Use Buy ORH now, or arm after the close for the next session.")
    return calendar.next_trading_day(today)


def range_levels(bars: list[Bar], minutes: int, day: date) -> tuple[float, float] | None:
    """High and low of the first `minutes` of `day`'s regular session, from 1-min bars stamped at bar start.

    The caller knows by the clock that the range is over, so no bar after it is needed. None when no
    bar of that day falls in the range (no trades, a halt, or bars from another day).
    """
    start = datetime.combine(day, calendar.OPEN, NY).timestamp()
    end = start + minutes * 60
    inside = [bar for bar in bars if start <= bar.time < end and bar.high > 0 and bar.low > 0]
    if not inside:
        return None
    return max(bar.high for bar in inside), min(bar.low for bar in inside)


def describe(entry: Entry) -> str:
    size = "1R" if entry.size == "100" else "½R"
    when = f"{entry.session:%a %b} {entry.session.day}"
    return f"buy {size} of {entry.symbol} over the {entry.minutes} min opening range high on {when}"


class Armed:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.execute(
            """create table if not exists armed_entries (
                id integer primary key autoincrement, mode text, symbol text, minutes integer, size text,
                day text, status text, text text, confirmed integer, created real, updated real,
                range_high real, range_low real, trigger real, stop real
            )"""
        )
        conn.commit()
        self.items: dict[int, Entry] = {}
        for row in conn.execute(
            "select id, mode, symbol, minutes, size, day, status, text, confirmed, created, updated, range_high, range_low, trigger, stop "
            "from armed_entries order by id"
        ):
            entry = Entry(*row[:8], bool(row[8]), *row[9:])
            if entry.status == "sending":
                # The desk stopped between deciding to send and hearing back. Never send twice.
                entry.status = "check"
                entry.text = "The desk restarted while this was being sent. Check the Orders tab."
                self._save(entry)
            self.items[entry.id] = entry
        conn.commit()

    def add(self, mode: str, symbol: str, minutes: int, size: str, day: date, confirmed: bool) -> Entry:
        if minutes not in RANGES:
            raise DeskError("Arm the 1 or the 5 minute range")
        if size not in SIZES:
            raise DeskError("Arm 1R or ½R")
        key = day.isoformat()
        same_day = [e for e in self.items.values() if e.mode == mode and e.day == key and e.status in LIVE]
        if any(e.symbol == symbol and e.minutes == minutes for e in same_day):
            raise DeskError(f"{symbol} already has a {minutes} min entry armed for that day")
        if len(same_day) >= MAX_PER_DAY:
            raise DeskError(f"At most {MAX_PER_DAY} armed entries a day")
        now = time.time()
        cursor = self.conn.execute(
            "insert into armed_entries (mode, symbol, minutes, size, day, status, text, confirmed, created, updated) values (?,?,?,?,?,?,?,?,?,?)",
            (mode, symbol, minutes, size, key, "armed", "", int(confirmed), now, now),
        )
        self.conn.commit()
        entry = Entry(cursor.lastrowid, mode, symbol, minutes, size, key, "armed", "", confirmed, now, now)
        entry.text = f"Waiting for the {minutes} min range"
        self._save(entry)
        self.conn.commit()
        self.items[entry.id] = entry
        return entry

    def get(self, entry_id: int) -> Entry:
        entry = self.items.get(entry_id)
        if entry is None:
            raise DeskError("That armed entry is gone")
        return entry

    def set(self, entry: Entry, status: str, text: str, **values) -> None:
        entry.status = status
        entry.text = text
        entry.updated = time.time()
        for name, value in values.items():
            setattr(entry, name, value)
        self._save(entry)
        self.conn.commit()

    def _save(self, entry: Entry) -> None:
        self.conn.execute(
            "update armed_entries set status=?, text=?, updated=?, range_high=?, range_low=?, trigger=?, stop=? where id=?",
            (entry.status, entry.text, entry.updated, entry.range_high, entry.range_low, entry.trigger, entry.stop, entry.id),
        )

    def clear_done(self, mode: str) -> None:
        gone = [e.id for e in self.items.values() if e.mode == mode and e.status not in LIVE]
        for entry_id in gone:
            self.items.pop(entry_id, None)
            self.conn.execute("delete from armed_entries where id=?", (entry_id,))
        self.conn.commit()

    def prune(self, today: date) -> None:
        cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
        gone = [e.id for e in self.items.values() if e.day < cutoff and e.status not in LIVE]
        for entry_id in gone:
            self.items.pop(entry_id, None)
            self.conn.execute("delete from armed_entries where id=?", (entry_id,))
        if gone:
            self.conn.commit()

    def live(self, mode: str) -> list[Entry]:
        return [e for e in self.items.values() if e.mode == mode and e.status in LIVE]

    def symbols(self) -> list[str]:
        """Symbols with an entry still waiting or working: they need a live quote."""
        return list(dict.fromkeys(e.symbol for e in self.items.values() if e.status in LIVE))

    def view(self, mode: str) -> list[dict]:
        rows = [e for e in self.items.values() if e.mode == mode]
        rows.sort(key=lambda e: (e.status not in LIVE, e.day, e.id))
        return [
            {
                "id": e.id, "symbol": e.symbol, "minutes": e.minutes, "size": e.size, "day": e.day, "status": e.status,
                "text": e.text, "what": describe(e), "live": e.status in LIVE, "trigger": e.trigger, "stop": e.stop,
                "rangeHigh": e.range_high, "rangeLow": e.range_low,
            }
            for e in rows[:40]
        ]
