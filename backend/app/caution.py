"""When an exit or stop key should ask first, and when a buy waits.

This file only looks at the book and answers in words. It never gets the broker, so nothing here can
send, change or cancel an order. An exit is only ever asked about, never refused for good: the same
press goes out once the trader says IBKR was checked.
"""

from __future__ import annotations

from app.book import STOP_TYPES, WORKING, sell_stops

# Another exit or stop key on the same symbol this soon after the last one is asked about.
AGAIN_SECONDS = 10
# Sent or being cancelled, and IBKR has not said how it ended.
UNSETTLED = {"Sending", "PendingSubmit", "ApiPending", "PendingCancel"}
# Marks an order the desk runs by itself (a later step of a button, an alert's action). Compared by
# identity, so a message from the page can never carry it.
AUTO = object()


def exit_symbols(plan) -> list[str]:
    """The symbols an exit or stop order is for. Empty for anything that buys."""
    if any(intent.side == "BUY" for intent in plan.intents):
        return []
    return list(dict.fromkeys(intent.symbol for intent in plan.intents if intent.side == "SELL"))


def _name(order) -> str:
    price = order.stop_price if order.order_type in STOP_TYPES else order.limit_price
    return f"{order.side} {order.qty} {order.order_type}{f' @ {price:g}' if price else ''}"


class Exits:
    """Remembers when an exit or stop order last went out, per account mode and symbol."""

    def __init__(self) -> None:
        self._last: dict[tuple[str, str], float] = {}

    def mark(self, mode: str, symbols: list[str], now: float) -> None:
        for symbol in symbols:
            self._last[(mode, symbol)] = now

    def why(self, mode: str, symbol: str, book, now: float) -> str:
        """Why the next exit or stop key on this symbol has to ask first, or ""."""
        for order in book.orders:
            if order.symbol != symbol or order.side != "SELL" or order.status not in WORKING:
                continue
            if order.order_type not in STOP_TYPES or order.status in UNSETTLED:
                return f"{_name(order)} is not finished"
        last = self._last.get((mode, symbol))
        if last is not None and now - last <= AGAIN_SECONDS:
            return "another exit or stop key went out seconds ago"
        return ""


def open_buy(book, symbol: str) -> str:
    """The buy still open on this symbol, in words, or ""."""
    return next(
        (_name(order) for order in book.orders if order.symbol == symbol and order.side == "BUY" and order.status in WORKING), ""
    )


def oversized_stops(book, core: set[str]) -> dict[str, tuple[int, int]]:
    """Symbols whose working sell stops are for more shares than are held: {symbol: (stop shares, held)}."""
    found = {}
    for symbol in dict.fromkeys(order.symbol for order in book.orders):
        position = book.positions.get(symbol)
        held = position.qty if position else 0
        total = sum(order.qty for order in sell_stops(book, symbol))
        if symbol not in core and held >= 0 and total > held:
            found[symbol] = (total, held)
    return found
