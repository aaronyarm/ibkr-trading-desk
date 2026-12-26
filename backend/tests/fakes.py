"""Shares for the small hand-made IBs of the older tests. The full fake IB is in test_stop_check and test_move_stop."""

import time
from types import SimpleNamespace

from app.book import Position


class Lists:
    """What every link to IB answers: the share list, the order list and today's executions."""

    held: dict = {}

    async def reqPositionsAsync(self):
        return [SimpleNamespace(contract=SimpleNamespace(symbol=symbol, secType="STK", conId=1), account="DU1", position=qty, avgCost=17.8)
                for symbol, qty in self.held.items()]

    async def reqAllOpenOrdersAsync(self):
        return self.openTrades()

    async def reqExecutionsAsync(self):
        return []


def holds(broker, **held):
    """The desk is connected and holds these shares, and IB's count agrees."""
    broker.book.account_id = "DU1"
    broker.ib.held = dict(held)
    broker.book.positions = {symbol: Position(symbol, qty, 17.8) for symbol, qty in held.items()}
    broker.counts.full_list({(symbol, 1): float(qty) for symbol, qty in held.items()}, time.monotonic())
