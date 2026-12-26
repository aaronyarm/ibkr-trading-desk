"""One trusted share count per symbol. Pure, no network.

Two numbers are kept apart: what IBKR's position list says, and what the desk expects from the last count that
matched plus every fill since. The desk may act on a symbol only while the two agree. Each order's filled total
only ever rises, so a fill told twice, late or again after a reconnect counts once.

When they disagree IBKR's count is taken over only after it held still for a while (`review`), or when the
trader says so (`accept`). A fill that turns up after that may be in the accepted count already. Only its time
can tell. When it can not, the fill is not counted and the symbol stays uncertain."""

from __future__ import annotations

from dataclasses import dataclass, field

# A new count that no known fill explains (a trade made elsewhere, a split) is taken over after this long unchanged.
STEADY_SECONDS = 30.0
# A known fill that the count does not show: selling too early could open a short, so this takes longer.
STEADY_AFTER_FILL_SECONDS = 300.0
# IBKR stamps a fill in whole seconds, on its own clock.
CLOCK_SLACK_SECONDS = 5.0
KEEP_ORDERS = 2000


@dataclass
class Tally:
    expected: float = 0.0
    # Shares per listing (conId) as IBKR last said. None: its full list left the holding out, without ever saying 0.
    rows: dict[int, float | None] = field(default_factory=dict)
    told_at: float = 0.0
    fill_at: float = float("-inf")
    # Wall time at which `expected` was taken from IBKR's count alone.
    accepted_at: float | None = None
    # Fills whose time is not known yet: {order: shares, minus for a sell}.
    waiting: dict[str, float] = field(default_factory=dict)
    # Fills that may be in the accepted count already.
    doubt: float = 0.0


class ShareCount:
    def __init__(self) -> None:
        # A full position list came since the link was made.
        self.full = False
        # The first full list ever was taken as the starting point.
        self.based = False
        self.link_at = 0.0
        self.tallies: dict[str, Tally] = {}
        self.totals: dict[str, float] = {}
        # Executions taken in already. The desk hands over the whole list again and again.
        self.seen: set[str] = set()

    # What IBKR says

    def link_lost(self) -> None:
        self.full = False

    def row(self, symbol: str, listing: int, shares: float, now: float) -> None:
        tally = self.tallies.setdefault(symbol, Tally())
        if tally.rows.get(listing, 0.0) != shares:
            tally.told_at = now
        tally.rows[listing] = shares

    def full_list(self, rows: dict[tuple[str, int], float], now: float) -> None:
        for (symbol, listing), shares in rows.items():
            self.row(symbol, listing, shares, now)
        for symbol, tally in self.tallies.items():
            for listing, shares in tally.rows.items():
                if shares and (symbol, listing) not in rows:
                    tally.rows[listing], tally.told_at = None, now
        if not self.based:
            self.based = True
            for symbol, tally in self.tallies.items():
                tally.expected = self.told(symbol)
        if not self.full:
            self.full, self.link_at = True, now
        for symbol in [s for s, t in self.tallies.items() if not t.expected and not any(t.rows.values()) and self.trusted(s) and t.accepted_at is None]:
            del self.tallies[symbol]

    def fill(self, symbol: str, order: str, buy: bool, total: float, now: float, shares: float = 0.0,
             made: float | None = None, name: str = "", placed: float | None = None) -> None:
        """An order has filled `total` shares by now. `name`, `shares` and `made`: IBKR's id, size and wall time
        of one execution, when that is what told it. `placed`: when the desk sent the order."""
        if name:
            if name in self.seen:
                return
            self.seen.add(name)
        sign = 1 if buy else -1
        new = max(0.0, total - self.totals.get(order, 0.0))
        if new:
            self.totals.pop(order, None)
            self.totals[order] = total
            while len(self.totals) > KEEP_ORDERS:
                del self.totals[next(iter(self.totals))]
        if not self.based:
            return
        tally = self.tallies.get(symbol)
        if new:
            tally = self.tallies.setdefault(symbol, Tally())
            tally.fill_at = now
            if tally.accepted_at is None or placed is not None and placed > tally.accepted_at:
                tally.expected += sign * new
                return
            tally.waiting[order] = tally.waiting.get(order, 0.0) + sign * new
        if tally is None or made is None or order not in tally.waiting:
            return
        part = min(shares, abs(tally.waiting[order]))
        tally.waiting[order] -= sign * part
        if not tally.waiting[order]:
            del tally.waiting[order]
        if tally.accepted_at is not None and made <= tally.accepted_at + CLOCK_SLACK_SECONDS:
            tally.doubt += sign * part
        else:
            tally.expected += sign * part

    def new_order(self, order: str) -> None:
        self.totals[order] = 0.0

    # What the desk may believe

    def told(self, symbol: str) -> float:
        tally = self.tallies.get(symbol)
        return sum(shares or 0.0 for shares in tally.rows.values()) if tally else 0.0

    def expected(self, symbol: str) -> float:
        tally = self.tallies.get(symbol)
        return tally.expected if tally else 0.0

    def open_fills(self, symbol: str) -> float:
        """Shares of fills that may or may not be in IBKR's count."""
        tally = self.tallies.get(symbol)
        return sum(tally.waiting.values()) + tally.doubt if tally else 0.0

    def missing(self, symbol: str) -> bool:
        """IBKR's list leaves out a holding the desk still expects."""
        tally = self.tallies.get(symbol)
        return tally is not None and tally.expected != self.told(symbol) and None in tally.rows.values()

    def listings(self, symbol: str) -> int:
        tally = self.tallies.get(symbol)
        return sum(1 for shares in tally.rows.values() if shares) if tally else 0

    def trusted(self, symbol: str) -> bool:
        tally = self.tallies.get(symbol)
        if not self.full or tally is None:
            return self.full
        return self.told(symbol) == tally.expected and not tally.waiting and not tally.doubt

    def low(self, symbol: str) -> float:
        """The fewest shares that can be held, whichever number is right."""
        expected = self.expected(symbol)
        return min(self.told(symbol), expected, expected + self.open_fills(symbol), self.told(symbol) + self.open_fills(symbol))

    def high(self, symbol: str) -> float:
        expected = self.expected(symbol)
        return max(self.told(symbol), expected, expected + self.open_fills(symbol))

    def uncertain(self) -> list[str]:
        return [symbol for symbol in self.tallies if not self.trusted(symbol)]

    # Back to a trusted count

    def review(self, now: float, wall: float) -> list[tuple[str, float, float]]:
        """Call right after a full list. Takes over every count that held still for long enough and returns
        (symbol, expected before, count now). A holding that is only missing from the list never counts as sold."""
        out = []
        for symbol in self.uncertain() if self.full else []:
            tally = self.tallies[symbol]
            if self.missing(symbol):
                continue
            # The count changed after the last known fill, so it is the newer of the two.
            wait = STEADY_SECONDS if tally.told_at > tally.fill_at else STEADY_AFTER_FILL_SECONDS
            if now - max(tally.told_at, tally.fill_at, self.link_at) >= wait:
                out.append((symbol, tally.expected, self.told(symbol)))
                self._take(tally, self.told(symbol), wall)
        return out

    def accept(self, symbol: str, wall: float) -> None:
        """The trader checked IBKR and says its count is right."""
        tally = self.tallies.setdefault(symbol, Tally())
        tally.rows = {listing: shares or 0.0 for listing, shares in tally.rows.items()}
        self._take(tally, self.told(symbol), wall)

    @staticmethod
    def _take(tally: Tally, shares: float, wall: float) -> None:
        tally.expected, tally.accepted_at = shares, wall
        tally.waiting.clear()
        tally.doubt = 0.0

    # Kept over a restart of the desk

    def dump(self) -> dict:
        return {"totals": dict(self.totals), "tallies": {
            symbol: {"expected": t.expected, "rows": {str(k): v for k, v in t.rows.items()}, "accepted_at": t.accepted_at,
                     "waiting": dict(t.waiting), "doubt": t.doubt}
            for symbol, t in self.tallies.items()}} if self.based else {}

    def load(self, data: dict) -> None:
        if not data:
            return
        self.totals = dict(data["totals"])
        self.tallies = {
            # A fill the count did not show before the restart is still one: only a newer count makes it older.
            symbol: Tally(expected=t["expected"], told_at=float("-inf"), fill_at=0.0, rows={int(k): v for k, v in t["rows"].items()}, accepted_at=t["accepted_at"],
                          waiting=dict(t["waiting"]), doubt=t["doubt"])
            for symbol, t in data["tallies"].items()}
        self.based = True


