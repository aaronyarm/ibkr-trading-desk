"""Connection watchdog: is IB answering, and are the active symbol's quotes fresh?

When either fails, new entries are refused. Exits still go out: a sell or a stop
should never be held back by a bad data feed.
"""

from __future__ import annotations

from datetime import datetime

from app.bars import NY

# A quote this old during the regular session counts as stale.
STALE_SECONDS = 15
# Missed heartbeats (one a second) before IB counts as not answering.
FAILS_TO_TRIP = 3


def in_regular_session(now: datetime | None = None) -> bool:
    now = now or datetime.now(NY)
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 570 <= minutes < 960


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


def before_open(now: datetime | None = None) -> bool:
    """Weekday premarket, 4:00-9:35 New York (to 9:35 so the last premarket bar is in)."""
    now = now or datetime.now(NY)
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 240 <= minutes < 575


def minutes_into_session(now: datetime | None = None) -> float:
    """Minutes since the 9:30 New York open (negative before it)."""
    now = now or datetime.now(NY)
    return now.hour * 60 + now.minute + now.second / 60 - 570
