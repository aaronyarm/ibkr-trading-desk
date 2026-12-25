"""The plan behind each entry, kept for the trade journal, and the fills matched to it."""

import asyncio
from types import SimpleNamespace

import pytest

from app.book import Position, Quote
from app.desk import Desk
from app.errors import DeskError
from app.ib.client import IbBroker
from app.store import Store


def _run(coro):
    return asyncio.run(coro)


class _IB:
    """Enough of ib_async for IbBroker.send: every order gets the next id."""

    def __init__(self, held=0):
        self.next = 40
        self.held = held

    def isConnected(self):
        return True

    def openTrades(self):
        return []

    async def reqPositionsAsync(self):
        contract = SimpleNamespace(symbol="RKLB", secType="STK", conId=1, currency="USD")
        return [SimpleNamespace(account="", contract=contract, position=self.held, avgCost=18.0)]

    async def reqAllOpenOrdersAsync(self):
        return []

    def placeOrder(self, contract, order):
        self.next += 1
        order.orderId = self.next
        status = SimpleNamespace(status="Submitted", filled=0, remaining=order.totalQuantity, avgFillPrice=0, whyHeld="")
        return SimpleNamespace(contract=contract, order=order, orderStatus=status)


def _desk(held=0):
    desk = Desk()
    broker = IbBroker(Store(), lambda: None)
    broker.ib, broker.ready = _IB(held), True
    book = broker.book
    book.symbol = "RKLB"
    book.quotes["RKLB"] = Quote(19.99, 20.0, 20.0, 19.5, 20.5, 19.01, 1000)
    book.trading_capital, book.risk_pct = 30_000, 0.5
    book.cash = 100_000
    if held:
        book.positions["RKLB"] = Position("RKLB", held, 18.0)
    desk.ib, desk.mode = broker, "paper"
    desk._enforce_health = lambda plan: None
    desk._on_ib = lambda: None
    desk.guard = lambda: {"locked": False, "reason": ""}
    return desk


def _fill(desk, ref, exec_id, qty=10, price=20.0, side="BUY"):
    desk._broker_event("fill", "RKLB", ref, side=side, qty=qty, price=price, exec_id=exec_id)


def test_an_entry_keeps_its_plan_and_its_fills():
    async def go():
        desk = _desk()
        await desk.submit({"type": "order", "id": "a", "action": "buy_100_lod"})
        [plan] = desk.audit.plans()
        assert (plan["action"], plan["setup"], plan["symbol"], plan["orderId"]) == ("buy_100_lod", "risk buy", "RKLB", "41")
        assert plan["entry"] == 20.0 and plan["stop"] == 19.0
        assert plan["rDollars"] == 150 and plan["risk"] == plan["shares"] * 1.0 and plan["heldBefore"] == 0
        _fill(desk, "41", "x1")
        _fill(desk, "41", "x1")  # sent again after a reconnect
        _fill(desk, "41", "x2")
        _fill(desk, "42", "x3", side="SELL")  # its stop
        assert [fill["execId"] for fill in desk.audit.plans()[0]["fills"]] == ["x1", "x2"]

    _run(go())


def test_an_add_names_the_entry_order_not_the_stop_sent_before_it():
    async def go():
        desk = _desk(held=50)
        await desk.submit({"type": "order", "id": "a", "action": "buy_50_lod"})
        [plan] = desk.audit.plans()
        assert plan["orderId"] == "42" and plan["heldBefore"] == 50

    _run(go())


def test_only_sent_entries_are_kept():
    async def go():
        desk = _desk(held=50)
        await desk.submit({"type": "order", "id": "s", "action": "stop_lod"})
        with pytest.raises(DeskError):
            await desk.submit({"type": "manual", "id": "b", "side": "BUY", "qty": 10**7, "orderType": "MKT"})
        assert desk.audit.plans() == []
        await desk.submit({"type": "manual", "id": "t", "side": "BUY", "qty": 5, "orderType": "LMT", "price": 20})
        [plan] = desk.audit.plans()
        assert plan["action"] == "ticket" and plan["stop"] is None and plan["risk"] is None

        def broken(*args, **kwargs):
            raise RuntimeError("no")

        # The order is out: a plan that cannot be logged must not read as a failed send.
        real = desk.audit.log
        desk.audit.log = lambda kind, *args, **kw: broken() if kind == "plan" else real(kind, *args, **kw)
        ack = await desk.submit({"type": "manual", "id": "t2", "side": "BUY", "qty": 6, "orderType": "LMT", "price": 20})
        assert ack["ok"]

    _run(go())


def test_a_reused_order_id_goes_to_the_latest_plan_of_its_mode():
    desk = _desk()
    desk.audit.log("plan", "paper", "RKLB", "7", action="first")
    _fill(desk, "7", "a")
    desk.audit.log("plan", "paper", "RKLB", "7", action="second")
    desk.audit.log("plan", "live", "RKLB", "7", action="real")
    _fill(desk, "7", "b")
    plans = {plan["action"]: [fill["execId"] for fill in plan["fills"]] for plan in desk.audit.plans()}
    assert plans == {"first": ["a"], "second": ["b"], "real": []}
    assert [plan["action"] for plan in desk.audit.plans(mode="live")] == ["real"]
    assert desk.audit.plans(since="2999-01-01") == []
