"""Bar counts, 12-hour grouping, and the demo price path."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

IB_BAR = {
    "1 min": "1 min",
    "3 min": "3 mins",
    "5 min": "5 mins",
    "15 min": "15 mins",
    "30 min": "30 mins",
    "1 hour": "1 hour",
    "4 hour": "4 hours",
    "1 day": "1 day",
    "1 week": "1 week",
    "1 month": "1 month",
}

STEP_SECONDS = {
    "1 min": 60,
    "3 min": 180,
    "5 min": 300,
    "15 min": 900,
    "30 min": 1800,
    "1 hour": 3600,
    "4 hour": 14400,
    "12 hour": 43200,
    "1 day": 86400,
    "1 week": 7 * 86400,
    "1 month": 30 * 86400,
}

RANGE_DAYS = {
    "session": 1,
    "5D": 5,
    "15D": 15,
    "1M": 22,
    "6M": 126,
    "1Y": 252,
    "4Y": 1008,
    "5Y": 1260,
}

BARS_PER_DAY = {
    "1 min": 390,
    "3 min": 130,
    "5 min": 78,
    "15 min": 26,
    "30 min": 13,
    "1 hour": 7,
    "4 hour": 2,
    "12 hour": 1,
    "1 day": 1,
    "1 week": 0.2,
    "1 month": 1 / 21,
}

STARTS = {
    "RKLB": 18.42,
    "TSLL": 14.20,
    "NVDL": 44.10,
    "AMDL": 11.80,
    "SOUN": 10.40,
    "SPY": 572.30,
    "QQQ": 491.50,
    "IWM": 218.40,
}


@dataclass
class Bar:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int

    def as_dict(self) -> dict:
        return {
            "time": self.time,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
        }


def bar_count(bar_size: str, range_key: str) -> int:
    days = RANGE_DAYS[range_key]
    count = int(days * BARS_PER_DAY[bar_size])
    if bar_size == "12 hour":
        count = max(count, 160)
    return max(40, min(500, count))


def to_12h(bars: list[Bar]) -> list[Bar]:
    grouped: list[Bar] = []
    bucket: list[Bar] = []
    for bar in bars:
        bucket.append(bar)
        if len(bucket) == 3:
            grouped.append(_merge(bucket))
            bucket = []
    if bucket:
        grouped.append(_merge(bucket))
    return grouped


def _merge(group: list[Bar]) -> Bar:
    return Bar(
        time=group[-1].time,
        open=group[0].open,
        high=max(bar.high for bar in group),
        low=min(bar.low for bar in group),
        close=group[-1].close,
        volume=sum(bar.volume for bar in group),
    )


def ib_history_params(bar_size: str, range_key: str) -> tuple[str, str, bool]:
    aggregate = bar_size == "12 hour"
    size = "4 hours" if aggregate else IB_BAR[bar_size]
    duration = _ib_duration(size, range_key)
    return size, duration, aggregate


def _ib_duration(ib_size: str, range_key: str) -> str:
    wanted = {
        "session": "1 D",
        "5D": "5 D",
        "15D": "15 D",
        "1M": "1 M",
        "6M": "6 M",
        "1Y": "1 Y",
        "4Y": "4 Y",
        "5Y": "5 Y",
    }[range_key]
    caps = {
        "1 min": "2 D",
        "3 mins": "5 D",
        "5 mins": "1 M",
        "15 mins": "1 M",
        "30 mins": "6 M",
        "1 hour": "1 Y",
        "4 hours": "1 Y",
        "1 day": "5 Y",
        "1 week": "5 Y",
        "1 month": "5 Y",
    }
    order = ["1 D", "2 D", "5 D", "15 D", "1 M", "6 M", "1 Y", "4 Y", "5 Y"]
    cap = caps[ib_size]
    if order.index(wanted) > order.index(cap):
        return cap
    return wanted


def base_price(symbol: str) -> float:
    if symbol in STARTS:
        return STARTS[symbol]
    return 20 + (sum(ord(char) for char in symbol) % 80)


def generate_bars(symbol: str, bar_size: str, range_key: str, now: datetime | None = None) -> list[Bar]:
    count = bar_count(bar_size, range_key)
    step = STEP_SECONDS[bar_size]
    end = now or datetime.now(timezone.utc)
    times = _times(end, count, step)
    rng = random.Random(f"{symbol}|{bar_size}|{range_key}")
    target = base_price(symbol)
    price = target * 0.72
    raw: list[Bar] = []
    for stamp in times:
        shock = rng.gauss(0.0012, 0.012)
        opened = price
        closed = max(0.5, opened * (1 + shock))
        high = max(opened, closed) * (1 + abs(rng.gauss(0, 0.004)))
        low = min(opened, closed) * (1 - abs(rng.gauss(0, 0.004)))
        volume = max(1, int(abs(rng.gauss(800_000, 350_000))))
        raw.append(Bar(stamp, opened, high, low, closed, volume))
        price = closed
    if not raw:
        return raw
    factor = target / raw[-1].close
    bars: list[Bar] = []
    for bar in raw:
        opened = _px(bar.open * factor)
        closed = _px(bar.close * factor)
        high = _px(max(bar.high * factor, opened, closed))
        low = _px(min(bar.low * factor, opened, closed))
        bars.append(Bar(bar.time, opened, high, low, closed, bar.volume))
    last = bars[-1]
    bars[-1] = Bar(last.time, last.open, max(last.high, target), min(last.low, target), _px(target), last.volume)
    return bars


def _px(price: float) -> float:
    return round(price, 2 if price >= 1 else 4)


def _times(end: datetime, count: int, step: int) -> list[int]:
    cursor = end
    found: list[int] = []
    guard = 0
    while len(found) < count and guard < count * 8:
        guard += 1
        if cursor.weekday() < 5:
            found.append(int(cursor.timestamp()))
        cursor -= timedelta(seconds=step)
    found.reverse()
    return found
