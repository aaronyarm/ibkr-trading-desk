"""Order plans from the DAS hotkey file. Long only. No network."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from zoneinfo import ZoneInfo

from app import calendar
from app.errors import DeskError

NY = ZoneInfo("America/New_York")
# IB takes market-on-open orders until 9:28 New York (Nasdaq's cutoff; NYSE's is 9:28 too).
MOO_CUTOFF_MINUTES = 9 * 60 + 28
MOO_ACTIONS = {f"moo_{size}_{basis}" for size in ("100", "50") for basis in ("lod", "mid", "l3")}


def round_px(price: float) -> float:
    return round(float(price), 2 if abs(price) >= 1 else 4)


def _clean(value: float) -> Decimal:
    """The float as a decimal with its binary noise dropped (12.34 - 0.01 is 12.329999999999998)."""
    return Decimal(repr(float(value))).quantize(Decimal("1e-8"))


def _tick(price: float) -> Decimal:
    """US stock minimum tick: a cent from $1 up, a hundredth of a cent below."""
    return Decimal("0.01") if abs(price) >= 1 else Decimal("0.0001")


def round_up(price: float) -> float:
    """Onto the tick, never lower: buy limits, so the entry is not priced under the ask."""
    return float(_clean(price).quantize(_tick(price), ROUND_CEILING))


def round_down(price: float) -> float:
    """Onto the tick, never higher: stops and sell limits, so a stop never lands above its level."""
    return float(_clean(price).quantize(_tick(price), ROUND_FLOOR))


@dataclass
class Intent:
    symbol: str
    side: str
    qty: int
    order_type: str
    limit_price: float | None = None
    stop_price: float | None = None
    tif: str = "DAY"
    outside_rth: bool = True
    attach: bool = False
    label: str = ""


@dataclass
class Modify:
    order_id: str
    qty: int | None = None
    stop_price: float | None = None
    limit_price: float | None = None


@dataclass
class Plan:
    cancel: str = "none"
    wait_cancel: bool = False
    intents: list[Intent] = field(default_factory=list)
    modifies: list[Modify] = field(default_factory=list)


@dataclass
class View:
    symbol: str
    qty: int
    avg: float
    bid: float
    ask: float
    last: float
    high: float
    low: float
    account_size: float = 30_000
    positions: list[tuple[str, int]] = field(default_factory=list)
    max_shares: int = 10_000
    max_notional: float = 50_000
    r_dollars: float = 50
    max_position_pct: float = 25
    # Lowest low of the last three sessions, today included. None until daily bars arrive.
    low3: float | None = None
    # Where an ORH entry puts its stop: "lod", "mid" (half the day's range) or "l3".
    orh_stop: str = "lod"
    or_high_1: float | None = None
    or_high_5: float | None = None
    ema10: float | None = None
    ema20: float | None = None
    # New York time for the market-on-open cutoff. None = now.
    now: datetime | None = None
    # Today's premarket (high, low), None until loaded. Market-on-open stops use it before the open.
    premarket: tuple[float, float] | None = None

# Room above the trigger for an opening-range stop-limit: 0.5%, never less than 5 cents.
ORH_SLIP = 0.005


def fraction_qty(qty: int, frac: float) -> int:
    if qty <= 0:
        raise DeskError("No position to close")
    if frac >= 0.999:
        return int(qty)
    return max(1, int(qty * frac))


def size_for_risk(risk: float, ask: float, stop: float, last: float, account: float, cap_pct: float = 25) -> int:
    """Shares for the risk, held under cap_pct of trading capital in value (100 = no cap)."""
    distance = float(_clean(ask) - _clean(stop))
    if distance <= 1e-9:
        raise DeskError("Stop is not below the ask")
    # Cleaned before the floor: 10 / (1.07 - 1.06) must be 1000 shares, not 999.
    want = float(_clean(risk / distance))
    cap = account * cap_pct / 100
    if cap_pct < 100 and cap <= want * last:
        amount = round(cap * 0.97 / last) - 1
        if amount < 1:
            raise DeskError("The position cap is under one share")
        return int(amount)
    shares = int(want)
    if shares < 1:
        raise DeskError("Risk does not cover one share")
    return shares


def _shares(shares: int | None) -> int:
    if shares is None or int(shares) < 1:
        raise DeskError("Type a share size")
    return int(shares)


def _buy_cap(view: View, intent: Intent) -> None:
    ref = intent.limit_price or intent.stop_price or view.ask or view.last
    if intent.qty > view.max_shares or intent.qty * float(ref) > view.max_notional:
        raise DeskError(f"Order is over the size cap ({view.max_shares:,} shares or ${view.max_notional:,.0f})")


def _require_long(qty_held: int, qty: int) -> None:
    if qty_held <= 0:
        raise DeskError("No position to close")
    if qty > qty_held:
        raise DeskError("Sell is larger than the long")


def _resting_stop(last: float, raw: float) -> float:
    stop = round_down(raw)
    if stop <= 0:
        raise DeskError("Stop has to be above zero")
    if stop >= last:
        raise DeskError("Price is already through that stop")
    return stop


def _bid(view: View) -> float:
    if view.bid <= 0:
        raise DeskError("No bid yet")
    return view.bid


def _ask(view: View) -> float:
    if view.ask <= 0:
        raise DeskError("No ask yet")
    return view.ask


def _day_range(view: View) -> tuple[float, float]:
    if view.low <= 0 or view.high <= 0 or view.high < view.low:
        raise DeskError("No day range yet")
    return view.high, view.low


def _bid_sell(view: View) -> float:
    """DAS style: ten cents through the bid, never at or below zero."""
    bid = _bid(view)
    return round_down(max(bid - 0.10, 0.0001))


def _ask_buy(view: View) -> float:
    return round_up(_ask(view) + 0.10)


def _with_stops(view: View, buy: Intent, stop: float, label: str) -> list[Intent]:
    """The entry plus its stops. The attached stop covers only the shares this buy adds.

    A long already held gets its own GTC stop, sent first and not attached: IB cancels an
    attached stop with its parent, so a buy that never fills must not take the old long's
    protection with it.
    """
    intents = []
    if view.qty > 0:
        intents.append(Intent(view.symbol, "SELL", view.qty, "STP", stop_price=stop, tif="GTC", label=label))
    intents.append(buy)
    intents.append(Intent(view.symbol, "SELL", buy.qty, "STP", stop_price=stop, tif="GTC", attach=True, label=label))
    return intents


def _risk_buy(view: View, risk: float, stop_raw: float) -> Plan:
    stop = _resting_stop(view.last, stop_raw)
    if stop >= _ask(view):
        raise DeskError("Stop is not below the ask")
    qty = size_for_risk(risk, view.ask, stop, view.last, view.account_size, view.max_position_pct)
    buy = Intent(
        view.symbol,
        "BUY",
        qty,
        "LMT",
        limit_price=round_up(view.ask),
        label="risk buy",
    )
    _buy_cap(view, buy)
    return Plan(cancel="symbol", intents=_with_stops(view, buy, stop, "protective stop"))


def _moo_stop_level(view: View, basis: str, before_open: bool) -> tuple[float, str]:
    """Stop for a market-on-open buy, and its label.

    "Low of day" and "half range" for the open mean today's premarket: its low, or the middle of
    its range, one cent under. They need the premarket of the day the order fills, so they work
    only on a trading day before the open. The 3-day low works any time.
    """
    if basis == "l3":
        return stop_level(view, basis), "protective stop"
    if not before_open:
        raise DeskError("Low of day for the open uses the pre-market low. Send it from 4:00 New York, or use the 3-day low.")
    if not view.premarket:
        raise DeskError("No pre-market range yet (it starts at 4:00 New York). Use the 3-day low.")
    high, low = view.premarket
    if basis == "mid":
        return (high + low) / 2 - 0.01, "pre-market mid stop"
    return low - 0.01, "pre-market low stop"


def _moo_buy(view: View, risk: float, basis: str) -> Plan:
    """Market-on-open buy (MKT, TIF OPG), sized to the risk off the ask, stop attached.

    The open price is unknown, so the size uses the ask (the last if there is no ask). A gap
    up fills higher and risks more than the plan; a gap under the stop stops out at once.
    """
    now = view.now or datetime.now(NY)
    minutes = now.hour * 60 + now.minute
    trading = calendar.is_trading_day(now.date())
    if trading:
        close = calendar.close_time(now.date())
        if MOO_CUTOFF_MINUTES <= minutes < close.hour * 60 + close.minute:
            raise DeskError("Market-on-open closes at 9:28 New York. Send it after today's close for tomorrow's open.")
    stop_raw, label = _moo_stop_level(view, basis, trading and minutes < MOO_CUTOFF_MINUTES)
    ref = view.ask if view.ask > 0 else view.last
    if ref <= 0:
        raise DeskError("No price yet")
    stop = _resting_stop(ref, stop_raw)
    qty = size_for_risk(risk, ref, stop, ref, view.account_size, view.max_position_pct)
    buy = Intent(view.symbol, "BUY", qty, "MKT", tif="OPG", outside_rth=False, label="buy at open")
    _buy_cap(view, buy)
    return Plan(cancel="symbol", intents=_with_stops(view, buy, stop, label))


STOP_BASES = {"lod", "mid", "l3"}


def stop_level(view: View, basis: str) -> float:
    """The three stop levels: low of day, half the day's range, low of the last 3 days. One cent under."""
    if basis == "l3":
        if not view.low3 or view.low3 <= 0:
            raise DeskError("No 3-day low yet")
        return view.low3 - 0.01
    high, low = _day_range(view)
    if basis == "mid":
        return (high + low) / 2 - 0.01
    return low - 0.01


def _orh_buy(view: View, minutes: int) -> Plan:
    """Buy stop-limit one cent over the opening range high, stop under the low of day, sized to 1R."""
    orh = view.or_high_1 if minutes == 1 else view.or_high_5
    if not orh:
        raise DeskError(f"The {minutes} min opening range is not set yet")
    entry = round_up(orh + 0.01)
    if entry <= view.last:
        raise DeskError("Price is already over the opening range high")
    stop = _resting_stop(view.last, stop_level(view, view.orh_stop if view.orh_stop in STOP_BASES else "lod"))
    qty = size_for_risk(view.r_dollars, entry, stop, entry, view.account_size, view.max_position_pct)
    limit = round_up(max(entry * (1 + ORH_SLIP), entry + 0.05))
    buy = Intent(
        view.symbol,
        "BUY",
        qty,
        "STP LMT",
        limit_price=limit,
        stop_price=entry,
        outside_rth=False,
        label=f"orh {minutes}m",
    )
    _buy_cap(view, buy)
    # No cancel here: a stop already on the long stays, and fit_sells drops the duplicate.
    return Plan(intents=_with_stops(view, buy, stop, "orh stop"))


def build_plan(view: View, action: str, price: float | None, shares: int | None) -> Plan:
    symbol = view.symbol

    if action == "buy":
        intent = Intent(symbol, "BUY", _shares(shares), "LMT", limit_price=_ask_buy(view), label="buy")
        _buy_cap(view, intent)
        return Plan(intents=[intent])

    if action == "pyramid":
        if view.qty <= 0:
            raise DeskError("No position to add to")
        intent = Intent(symbol, "BUY", _shares(shares), "LMT", limit_price=_ask_buy(view), label="pyramid")
        _buy_cap(view, intent)
        return Plan(intents=[intent])

    if action == "sell_50":
        qty = fraction_qty(view.qty, 0.50)
        _require_long(view.qty, qty)
        return Plan(intents=[Intent(symbol, "SELL", qty, "LMT", limit_price=_bid_sell(view), label="sell 50")])

    if action == "sell_100":
        _require_long(view.qty, view.qty)
        return Plan(
            intents=[Intent(symbol, "SELL", view.qty, "LMT", limit_price=_bid_sell(view), label="sell 100")]
        )

    if action == "sell_pct":
        # A custom button's sell: the share count is worked out by the desk from the long.
        qty = int(shares or 0)
        _require_long(view.qty, qty)
        return Plan(intents=[Intent(symbol, "SELL", qty, "LMT", limit_price=_bid_sell(view), label="button sell")])

    if action == "trim_20":
        qty = fraction_qty(view.qty, 0.20)
        _require_long(view.qty, qty)
        return Plan(intents=[Intent(symbol, "SELL", qty, "LMT", limit_price=_bid_sell(view), label="trim 20")])

    if action == "sell_33":
        qty = fraction_qty(view.qty, 0.33)
        _require_long(view.qty, qty)
        return Plan(
            cancel="symbol",
            intents=[
                Intent(symbol, "SELL", qty, "LMT", limit_price=round_down(view.last * 0.99), label="sell 33")
            ],
        )

    if action == "sell_50_last":
        qty = fraction_qty(view.qty, 0.50)
        _require_long(view.qty, qty)
        return Plan(
            cancel="symbol",
            intents=[
                Intent(symbol, "SELL", qty, "LMT", limit_price=round_down(view.last * 0.99), label="sell 50 last")
            ],
        )

    if action == "sell_70":
        qty = fraction_qty(view.qty, 0.70)
        rest = view.qty - qty
        intents = [Intent(symbol, "SELL", qty, "LMT", limit_price=_bid_sell(view), label="sell 70")]
        if rest > 0:
            intents.append(
                Intent(
                    symbol,
                    "SELL",
                    rest,
                    "STP",
                    stop_price=_resting_stop(view.last, view.avg),
                    tif="GTC",
                    label="stop at cost",
                )
            )
        return Plan(cancel="symbol", intents=intents)

    if action == "stop_lod":
        _require_long(view.qty, view.qty)
        _high, low = _day_range(view)
        stop = _resting_stop(view.last, low - 0.01)
        return Plan(
            cancel="symbol",
            intents=[Intent(symbol, "SELL", view.qty, "STP", stop_price=stop, tif="GTC", label="stop at low")],
        )

    if action == "stop_be":
        _require_long(view.qty, view.qty)
        stop = _resting_stop(view.last, view.avg)
        return Plan(
            cancel="symbol",
            intents=[Intent(symbol, "SELL", view.qty, "STP", stop_price=stop, tif="GTC", label="stop at cost")],
        )

    if action == "stop_mid":
        _require_long(view.qty, view.qty)
        high, low = _day_range(view)
        stop = _resting_stop(view.last, (high + low) / 2 - 0.01)
        return Plan(
            cancel="symbol",
            intents=[Intent(symbol, "SELL", view.qty, "STP", stop_price=stop, tif="GTC", label="stop at mid")],
        )

    if action in {"buy_100_lod", "buy_50_lod", "buy_50_mid", "buy_100_mid", "buy_100_l3", "buy_50_l3"}:
        # The "100" keys risk 1R and the "50" keys half of it, R from Settings.
        risk = view.r_dollars if action.startswith("buy_100") else view.r_dollars / 2
        return _risk_buy(view, risk, stop_level(view, action.rsplit("_", 1)[1]))

    if action in MOO_ACTIONS:
        risk = view.r_dollars if action.startswith("moo_100") else view.r_dollars / 2
        return _moo_buy(view, risk, action.rsplit("_", 1)[1])

    if action == "stop_l3":
        _require_long(view.qty, view.qty)
        stop = _resting_stop(view.last, stop_level(view, "l3"))
        return Plan(
            cancel="symbol",
            intents=[Intent(symbol, "SELL", view.qty, "STP", stop_price=stop, tif="GTC", label="stop at 3-day low")],
        )

    if action == "buy_10":
        limit = round_up(_ask(view) + 0.01)
        stop = _resting_stop(view.last, limit - 1)
        qty = max(1, int(min(10, round(5000 / view.ask))))
        buy = Intent(symbol, "BUY", qty, "LMT", limit_price=limit, label="buy 10")
        _buy_cap(view, buy)
        return Plan(cancel="symbol", intents=_with_stops(view, buy, stop, "dollar stop"))

    if action == "freeroll":
        if view.qty <= 0:
            raise DeskError("No position to add to")
        if price is None:
            raise DeskError("Type a price first")
        if price > view.last:
            raise DeskError("That price would sell short. Type a price at or below the last.")
        if _ask(view) <= price:
            raise DeskError("Add price has to be below the ask")
        amount = view.qty * (price - view.avg) / (view.ask - price)
        if amount < 1:
            raise DeskError("Freeroll size is under one share")
        qty = int(amount)
        buy = Intent(
            symbol,
            "BUY",
            qty,
            "LMT",
            limit_price=round_up(view.ask * 1.003),
            label="freeroll",
        )
        _buy_cap(view, buy)
        return Plan(cancel="symbol", intents=_with_stops(view, buy, _resting_stop(view.last, price), "freeroll stop"))

    if action == "test_open":
        if price is None:
            raise DeskError("Type a stop price first")
        distance = _ask(view) - price
        if distance <= 0:
            raise DeskError("Stop has to be below the ask")
        qty = int(20 / distance)
        if qty < 1:
            raise DeskError("Risk does not cover one share")
        buy = Intent(symbol, "BUY", qty, "MKT", tif="OPG", outside_rth=False, label="test open")
        _buy_cap(view, buy)
        return Plan(cancel="symbol", intents=_with_stops(view, buy, _resting_stop(view.last, price), "test stop"))

    if action == "trim_at_click":
        if price is None:
            raise DeskError("Click a price on the chart")
        qty = fraction_qty(view.qty, 0.33)
        _require_long(view.qty, qty)
        return Plan(
            intents=[Intent(symbol, "SELL", qty, "LMT", limit_price=round_px(price), label="trim at click")]
        )

    if action in {"buy_orh_1", "buy_orh_5"}:
        return _orh_buy(view, 1 if action == "buy_orh_1" else 5)

    if action in {"stop_ema10", "stop_ema20"}:
        _require_long(view.qty, view.qty)
        period = 10 if action == "stop_ema10" else 20
        average = view.ema10 if period == 10 else view.ema20
        if not average:
            raise DeskError(f"No daily {period} EMA yet")
        stop = _resting_stop(view.last, average - 0.01)
        return Plan(
            cancel="symbol",
            intents=[
                Intent(symbol, "SELL", view.qty, "STP", stop_price=stop, tif="GTC", label=f"stop at {period} ema")
            ],
        )

    if action == "cancel":
        return Plan(cancel="symbol")

    if action == "flatten":
        _require_long(view.qty, view.qty)
        return Plan(
            cancel="symbol",
            intents=[Intent(symbol, "SELL", view.qty, "MKT", label="flatten")],
        )

    if action == "cancel_entries":
        # Kill switch: every buy and every sell limit goes, on every symbol. Sell stops stay.
        return Plan(cancel="entries")

    if action == "panic":
        intents = [
            Intent(sym, "SELL", qty, "MKT", label="panic")
            for sym, qty in view.positions
            if qty > 0
        ]
        if not intents:
            raise DeskError("No position to close")
        return Plan(cancel="all", wait_cancel=True, intents=intents)

    raise DeskError("Unknown action")


def build_manual(view: View, side: str, qty: int, order_type: str, price: float | None) -> Plan:
    if side not in {"BUY", "SELL"}:
        raise DeskError("Buy or sell")
    if qty < 1:
        raise DeskError("Type a share size")
    if side == "SELL":
        _require_long(view.qty, qty)
    if order_type == "STP" and side == "BUY":
        if price is None:
            raise DeskError("Type a trigger price")
        trigger = round_px(price)
        if trigger <= view.last:
            raise DeskError("A buy stop has to be above the last")
        intent = Intent(
            view.symbol, "BUY", qty, "STP", stop_price=trigger, outside_rth=False, label="manual buy stop"
        )
        _buy_cap(view, intent)
        return Plan(intents=[intent])
    if order_type == "MKT":
        intent = Intent(view.symbol, side, qty, "MKT", label="manual")
    elif order_type == "LMT":
        if price is None:
            raise DeskError("Type a price")
        intent = Intent(view.symbol, side, qty, "LMT", limit_price=round_px(price), label="manual")
    elif order_type == "STP":
        if price is None:
            raise DeskError("Type a stop")
        intent = Intent(
            view.symbol,
            "SELL",
            qty,
            "STP",
            stop_price=_resting_stop(view.last, price),
            tif="GTC",
            label="manual stop",
        )
    else:
        raise DeskError("Unknown order type")
    if side == "BUY":
        _buy_cap(view, intent)
    return Plan(intents=[intent])
