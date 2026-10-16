"""Connection watchdog: is IB answering, and are the active symbol's quotes fresh?

When either fails, new entries are refused. Exits still go out: a sell or a stop
should never be held back by a bad data feed.
"""

from __future__ import annotations

from datetime import datetime

from app import calendar
from app.bars import NY

# A quote this old during the regular session counts as stale.
STALE_SECONDS = 15
# Missed heartbeats (one a second) before IB counts as not answering.
FAILS_TO_TRIP = 3


def in_regular_session(now: datetime | None = None) -> bool:
    """9:30 to the close (16:00, or 13:00 on an early-close day) on an NYSE trading day."""
    now = now or datetime.now(NY)
    if not calendar.is_trading_day(now.date()):
        return False
    close = calendar.close_time(now.date())
    minutes = now.hour * 60 + now.minute
    return 570 <= minutes < close.hour * 60 + close.minute


def assess(
    connected: bool,
    ready: bool,
    beat_fails: int,
    quote_age: float | None,
    symbol: str,
    session_open: bool,
) -> tuple[bool, str]:
    if not connected:
        return False, "Gateway is not connected"
    if not ready:
        return False, "Gateway book is not synced"
    if beat_fails >= FAILS_TO_TRIP:
        return False, f"IB has not answered for {beat_fails} s"
    if session_open and quote_age is not None and quote_age > STALE_SECONDS:
        return False, f"{symbol} quotes are {quote_age:.0f} s old"
    return True, ""


def extended_hours(now: datetime | None = None) -> bool:
    """4:00 to 20:00 New York on an NYSE trading day: any time a US stock can trade."""
    now = now or datetime.now(NY)
    if not calendar.is_trading_day(now.date()):
        return False
    return 240 <= now.hour * 60 + now.minute < 1200


# IB market data types: 1 live, 2 frozen, 3 delayed, 4 delayed and frozen.
DATA_TYPES = {2: "frozen", 3: "delayed", 4: "delayed and frozen"}


def entry_check(data_type: int, quote_age: float | None, stale_seconds: float, trading: bool) -> str:
    """Why an entry must not go out on this quote, or "" when it may.

    Delayed or frozen data is refused at any hour. Age is judged whenever stocks trade,
    pre- and post-market included, since an entry is priced off the ask.
    """
    if data_type in DATA_TYPES:
        return f"quotes are {DATA_TYPES[data_type]}, not live"
    if not trading:
        return ""
    if quote_age is None:
        return "there is no quote for this symbol yet"
    if quote_age > stale_seconds:
        return f"quotes are {quote_age:.0f} s old"
    return ""


def before_open(now: datetime | None = None) -> bool:
    """Weekday premarket, 4:00-9:35 New York (to 9:35 so the last premarket bar is in)."""
    now = now or datetime.now(NY)
    if not calendar.is_trading_day(now.date()):
        return False
    minutes = now.hour * 60 + now.minute
    return 240 <= minutes < 575


def minutes_into_session(now: datetime | None = None) -> float:
    """Minutes since the 9:30 New York open (negative before it)."""
    now = now or datetime.now(NY)
    return now.hour * 60 + now.minute + now.second / 60 - 570
