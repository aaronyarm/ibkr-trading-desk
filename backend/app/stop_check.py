"""After a reconnect: do the stops at IB sell more shares than are held? Pure, no network.

A buy that ends part-filled while the desk is off leaves its attached stop sized for the whole
order. If that stop triggers, the desk goes short. `findings` names every such symbol and says
which stops the desk may cut. It never proposes a larger stop and never a cancel.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# What sells on its own when the price falls, whoever placed it.
STOPS = {"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"}
# The desk places these two only, so it changes these two only.
DESK_STOPS = {"STP", "STP LMT"}
# A resting order. Any other open status is on its way to something else.
RESTING = {"PreSubmitted", "Submitted"}


@dataclass(frozen=True)
class Holding:
    symbol: str
    qty: float
    con_id: int = 0


@dataclass(frozen=True)
class OpenOrder:
    id: int
    client: int
    symbol: str
    side: str
    kind: str
    qty: float
    filled: float
    status: str
    parent: int = 0
    con_id: int = 0
    linked: bool = False
    # A trail moves the price all day. That is no reason to call the order unsettled.
    price: float = field(default=0.0, compare=False)

    @property
    def left(self) -> float:
        return self.qty - self.filled


@dataclass(frozen=True)
class Reading:
    """Every stock position and every open stock order of the account, from one full answer by IB."""

    client: int
    holdings: tuple[Holding, ...]
    orders: tuple[OpenOrder, ...]

    def of(self, symbol: str) -> tuple:
        return (
            tuple(sorted((h for h in self.holdings if h.symbol == symbol), key=lambda h: h.con_id)),
            tuple(sorted((o for o in self.orders if o.symbol == symbol), key=lambda o: (o.client, o.id))),
        )


@dataclass(frozen=True)
class Cut:
    id: int
    was: int
    to: int


@dataclass(frozen=True)
class Finding:
    symbol: str
    held: float
    covered: float
    # Set only when the desk may act. Otherwise `why` says what is in the way.
    cut: Cut | None = None
    why: str = ""


def _count(value: float) -> str:
    return f"{value:g}"


def _names(orders) -> str:
    return ", ".join(f"#{o.id}" if o.id > 0 else "one placed by hand" for o in orders)


def _waiting(order: OpenOrder, orders: tuple[OpenOrder, ...]) -> bool:
    """An attached stop does nothing until its entry has bought something."""
    return bool(order.parent) and any(
        item.id == order.parent and item.client == order.client and item.filled <= 0 for item in orders
    )


def findings(now: Reading, sure: set[str]) -> list[Finding]:
    """Symbols whose stops sell more than is held. `sure` names the symbols whose shares and orders have
    not changed for long enough. The others are told but not touched: after a reconnect IB's lists can
    trail the fills."""
    out = []
    for symbol in sorted({order.symbol for order in now.orders}):
        holdings, orders = now.of(symbol)
        stops = [o for o in orders if o.side == "SELL" and o.kind in STOPS and o.left > 0 and not _waiting(o, orders)]
        if not stops:
            continue
        listings = {h.con_id for h in holdings if h.con_id} | {o.con_id for o in stops if o.con_id}
        if len(listings) > 1:
            # Two listings under one name: shares of the one do not cover a stop on the other.
            for con_id in sorted(listings):
                held = sum(h.qty for h in holdings if h.con_id == con_id)
                covered = sum(o.left for o in stops if o.con_id == con_id)
                if covered > max(0, held):
                    out.append(Finding(symbol, held, covered, why=(
                        "This symbol has more than one listing, and these are the numbers of one listing. "
                        "Nothing was changed. Check them in IBKR.")))
                    break
            continue
        held = sum(h.qty for h in holdings)
        covered = sum(o.left for o in stops)
        if covered > max(0, held):
            out.append(_judge(symbol, held, covered, orders, stops, symbol in sure, now.client))
    return out


def _judge(symbol, held, covered, orders, stops, sure: bool, client: int) -> Finding:
    def leave(why: str) -> Finding:
        return Finding(symbol, held, covered, why=why)

    outside = [o for o in stops if o.client != client or o.id <= 0]
    if held <= 0 and not sure:
        return leave(
            f"If stop {_names(stops)} triggers now, you go short. Right after a reconnect IBKR's share list can be late, "
            "so the desk keeps looking before it says what to do. Check the share count in IBKR."
        )
    if held <= 0:
        where = " It was placed outside the desk, so cancel it there." if outside else ""
        return leave(
            f"No shares are left to protect. If stop {_names(stops)} triggers, you go short. "
            f"Safest: check the share count in IBKR, then cancel the stop.{where}"
        )
    if outside:
        return leave(f"Stop {_names(outside)} was placed outside the desk, so the desk does not change sizes here. Fix it where it was placed.")
    others = [o for o in orders if o not in stops and not (o.side == "SELL" and o.kind in STOPS)]
    if others:
        return leave("Another order on this symbol is still open, so nothing was changed. The desk looks again until it is done.")
    if any(o.status not in RESTING or o.filled > 0 for o in stops):
        return leave("An order is still changing, so nothing was changed. The desk looks again.")
    if any(o.linked for o in stops):
        return leave(f"Stop {_names(stops)} is linked to another order, so nothing was changed. Check it in IBKR.")
    if any(o.kind not in DESK_STOPS or o.qty != int(o.qty) for o in stops):
        return leave(f"Stop {_names(stops)} is not one the desk can change. Check it in IBKR.")
    over = int(covered) - math.floor(held)
    # The lowest stop that can take the whole cut, so the closest protection stays. At one price, the newest.
    order = sorted(stops, key=lambda o: (o.price, -o.id))
    stop = next((o for o in order if int(o.qty) > over), None)
    if stop is None:
        low = order[0]
        return leave(f"There is one stop too many. Safest: cancel the lower one, stop #{low.id} at {low.price:g}, after checking IBKR.")
    if not sure:
        return leave("The desk cuts the stop to fit once the numbers have stayed the same for a while. Nothing was changed yet.")
    return Finding(symbol, held, covered, cut=Cut(stop.id, int(stop.qty), int(stop.qty) - over))


def headline(finding: Finding) -> str:
    if finding.held > 0:
        held = f"you hold {_count(finding.held)}"
    elif finding.held < 0:
        held = f"you are short {_count(-finding.held)}"
    else:
        held = "you hold none"
    return f"{finding.symbol}: stops would sell {_count(finding.covered)} shares, but {held}."

