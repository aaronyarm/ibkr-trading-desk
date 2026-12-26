"""A fresh position count before sells, and double-pressed buys."""

import asyncio
from types import SimpleNamespace

import pytest

from app.book import Position, Quote
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import Intent, Plan
from app.ib import client as ib_client
from app.ib.client import IbBroker
from app.store import Store
from tests.fakes import Lists, holds


def _run(coro):
    return asyncio.run(coro)


class _IB(Lists):
    def __init__(self, positions=None, slow=False):
        self.placed = []
        self.rows = positions or []
        self.slow = slow

    def isConnected(self):
        return True

    def openTrades(self):
        return []

    def placeOrder(self, contract, order):
        self.placed.append((contract.symbol, order.orderId, order.totalQuantity))

    async def reqPositionsAsync(self):
        if self.slow:
            await asyncio.sleep(10)
        return self.rows


def _broker(ib):
    broker = IbBroker(Store(), lambda: None)
    broker.ib = ib
    broker.ready = True
    broker.book.account_id = "DU1"
    return broker


def _row(symbol, qty, account="DU1"):
    return SimpleNamespace(contract=SimpleNamespace(symbol=symbol, secType="STK"), account=account, position=qty, avgCost=17.0)


def test_sell_is_checked_against_ibs_count_not_the_stale_stream():
    async def go():
        broker = _broker(_IB(positions=[_row("RKLB", 30)]))
        broker.book.positions["RKLB"] = Position("RKLB", 100, 17.0)
        with pytest.raises(DeskError, match="long is now 30"):
            await broker.send(Plan(intents=[Intent("RKLB", "SELL", 50, "LMT", limit_price=18.4)]))
        assert broker.ib.placed == []

    _run(go())


def test_position_refresh_keeps_a_long_ib_no_longer_shows_and_ignores_other_accounts():
    async def go():
        broker = _broker(_IB(positions=[_row("SOUN", 10), _row("XYZ", 5, account="DU9")]))
        holds(broker, RKLB=100, SOUN=10)
        assert await broker._share_list(1)
        assert set(broker.book.positions) == {"RKLB", "SOUN"} and list(broker.unsure()) == ["RKLB"]

    _run(go())


def test_slow_position_refresh_is_fine_while_the_stream_and_the_fills_agree(monkeypatch):
    monkeypatch.setattr(ib_client, "MOVE_WAIT_SECONDS", 0.05)

    async def go():
        broker = _broker(_IB(slow=True))
        holds(broker, RKLB=100)
        sent = []
        broker._place = lambda intent, parent, transmit=True: sent.append(intent.qty) or 1
        await broker.send(Plan(intents=[Intent("RKLB", "SELL", 50, "LMT", limit_price=18.4)]))
        assert sent == [50]

    _run(go())


class _Sent:
    def __init__(self, book):
        self.book = book
        self.ready = True
        self.mode = "paper"
        self.plans = []

    async def send(self, plan):
        self.plans.append(plan)

    def snapshot(self, message):
        return {}


def _desk(monkeypatch):
    desk = Desk()
    _run(desk._set_symbol("SOUN"))
    book = desk.fake.book
    book.quotes["SOUN"] = Quote(10, 10.02, 10.01, 9.8, 10.5, 9.5, 1000)
    book.positions["SOUN"] = Position("SOUN", 100, 9.5)
    sent = _Sent(book)
    desk.ib = sent
    desk.mode = "paper"
    monkeypatch.setattr(desk, "_enforce_health", lambda plan: None)
    monkeypatch.setattr(desk, "_on_ib", lambda: None)
    return desk, sent


def test_double_pressed_buy_goes_out_once(monkeypatch):
    desk, sent = _desk(monkeypatch)
    _run(desk.submit({"type": "order", "id": "a", "action": "buy_10"}))
    with pytest.raises(DeskError, match="went out a moment ago"):
        _run(desk.submit({"type": "order", "id": "b", "action": "buy_10"}))
    assert len(sent.plans) == 1


def test_same_buy_after_the_window_goes_out(monkeypatch):
    desk, sent = _desk(monkeypatch)
    _run(desk.submit({"type": "order", "id": "a", "action": "buy_10"}))
    key, at = desk._last_buy
    desk._last_buy = (key, at - 5)
    _run(desk.submit({"type": "order", "id": "b", "action": "buy_10"}))
    assert len(sent.plans) == 2


def test_sells_are_never_held_back_as_repeats(monkeypatch):
    desk, sent = _desk(monkeypatch)
    _run(desk.submit({"type": "order", "id": "a", "action": "sell_50"}))
    _run(desk.submit({"type": "order", "id": "b", "action": "sell_50"}))
    assert len(sent.plans) == 2


def test_a_failed_buy_does_not_block_the_retry(monkeypatch):
    desk, sent = _desk(monkeypatch)

    async def fail(plan):
        raise DeskError("IB said no")

    sent.send = fail
    with pytest.raises(DeskError, match="IB said no"):
        _run(desk.submit({"type": "order", "id": "a", "action": "buy_10"}))
    sent.send = lambda plan: _record(sent, plan)
    _run(desk.submit({"type": "order", "id": "b", "action": "buy_10"}))
    assert len(sent.plans) == 1


async def _record(sent, plan):
    sent.plans.append(plan)
