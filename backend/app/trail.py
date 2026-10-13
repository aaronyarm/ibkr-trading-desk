"""Trailing stops. A trail only ever raises a stop. It never lowers one and never sells by itself."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from app.bars import Bar, atr, moving_average
from app.errors import DeskError
from app.hotkeys import round_px

MODES = {"chandelier", "atr", "ma"}
MA_KINDS = {"ema", "sma"}


@dataclass
class Trail:
    symbol: str
    mode: str = "chandelier"
    # Chandelier: lookback for the highest high. MA: the average's period. ATR mode ignores it.
    length: int = 22
    # ATR multiple. For the MA mode it is an extra cushion under the average and may be 0.
    mult: float = 3.0
    ma_kind: str = "ema"

    def as_dict(self) -> dict:
        data = asdict(self)
        data["maKind"] = data.pop("ma_kind")
        return data


def make_trail(symbol: str, mode: str, length, mult, ma_kind: str = "ema") -> Trail:
    if mode not in MODES:
        raise DeskError("Unknown trail")
    try:
        length = int(length)
        mult = float(mult)
    except (TypeError, ValueError):
        raise DeskError("Trail settings look wrong") from None
    if not 2 <= length <= 200:
        raise DeskError("Trail length has to be 2 to 200 days")
    if not 0 <= mult <= 10 or (mode != "ma" and mult == 0):
        raise DeskError("ATR multiple has to be above 0 and at most 10")
    if ma_kind not in MA_KINDS:
        raise DeskError("Average is EMA or SMA")
    return Trail(symbol, mode, length, mult, ma_kind)


def trail_level(trail: Trail, daily: list[Bar], last: float, high: float) -> float | None:
    """Where the stop belongs now. `high` is today's live high so a chandelier lifts intraday."""
    if not daily or last <= 0:
        return None
    width = atr(daily)
    if width is None:
        return None
    if trail.mode == "chandelier":
        highest = max([bar.high for bar in daily[-trail.length:]] + [high])
        raw = highest - trail.mult * width
    elif trail.mode == "atr":
        raw = last - trail.mult * width
    else:
        closes = [bar.close for bar in daily[:-1]] + [last]
        average = moving_average(closes, trail.length, trail.ma_kind)
        if average is None:
            return None
        raw = average - trail.mult * width
    level = round_px(raw - 0.01)
    return level if level > 0 else None


def next_stop(level: float | None, current: float | None, last: float) -> float | None:
    """The stop to move to, or None. Up only, and never at or through the last."""
    if level is None or level >= last:
        return None
    if current is not None and level <= current + 0.001:
        return None
    return level
