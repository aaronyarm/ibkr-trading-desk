"""Reconnect stays paper-only, replacement sells wait for confirmed cancels, news never leaks the key."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.book import Position, Quote
from app.errors import DeskError
from app.hotkeys import Intent, Plan
from app.ib import client as ib_client
from app.ib.client import IbBroker
from app.news import NewsService
from app.store import Store
from tests.fakes import Lists, holds


def _run(coro):
    return asyncio.run(coro)


class _Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        self.handlers.remove(handler)
        return self

    def fire(self, *args):
        for handler in list(self.handlers):
            handler(*args)


class _ReconnectIB:
    def __init__(self, accounts):
        self.accounts = accounts
        self.connected = False

    async def connectAsync(self, *args, **kwargs):
        self.connected = True

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False

    def managedAccounts(self):
        return list(self.accounts)


def _dropped_broker(accounts):
    broker = IbBroker(Store(), lambda: None)
    broker.ib = _ReconnectIB(accounts)
    broker.want = True
    broker._endpoint = ("127.0.0.1", 7497, 1)
    return broker


@pytest.mark.parametrize("accounts", [["U1234567"], ["DU1", "U1234567"], []])
def test_reconnect_refuses_a_login_that_is_not_paper(monkeypatch, accounts):
    monkeypatch.setattr(ib_client, "reconnect_delay", lambda attempt: 0)
    broker = _dropped_broker(accounts)
    _run(broker._reconnect())
    assert broker.ready is False
    assert broker.want is False
    assert broker.ib.isConnected() is False
    assert "not a paper account" in broker.book.note


def test_reconnect_retries_when_the_gateway_takes_the_socket_but_never_answers(monkeypatch):
    """The nightly Gateway restart: the first attempt hangs mid-sync, the next one works."""
    monkeypatch.setattr(ib_client, "reconnect_delay", lambda attempt: 0)
    monkeypatch.setattr(ib_client, "RESUME_SECONDS", 0.05)
    broker = _dropped_broker(["DU1"])
    calls = []

    async def resume(host, port, client_id):
        calls.append(1)
        await broker.ib.connectAsync()
        if len(calls) == 1:
            await asyncio.sleep(3600)

    broker._resume = resume
    _run(broker._reconnect())
    assert len(calls) == 2
    assert broker.book.note == "Paper"
    assert broker._reconnecting is False


class _CancelIB(Lists):
    """One resting 100-share stop. on_cancel decides what IB does with the cancel."""

    def __init__(self, on_cancel):
        self.orderStatusEvent = _Event()
        self.placed = []
        self.trades = []
        self.next_id = 500
        self.on_cancel = on_cancel
        self.stop = SimpleNamespace(
            order=SimpleNamespace(orderId=7, action="SELL", orderType="STP", totalQuantity=100, lmtPrice=None, auxPrice=17.2,
                                  tif="GTC", parentId=0, orderRef=""),
            contract=SimpleNamespace(symbol="RKLB", secType="STK"),
            orderStatus=SimpleNamespace(status="Submitted", filled=0, remaining=100, avgFillPrice=0, whyHeld=""),
        )

    def isConnected(self):
        return True

    def openTrades(self):
        return [self.stop] + [t for t in self.trades if t.orderStatus.status not in {"Cancelled", "Filled", "Inactive"}]

    def cancelOrder(self, order):
        self.stop.orderStatus.status = "PendingCancel"
        self.on_cancel(self)

    def placeOrder(self, contract, order):
        self.next_id += 1
        order.orderId = self.next_id
        self.placed.append(order)
        trade = SimpleNamespace(order=order, contract=contract, orderStatus=SimpleNamespace(status="PreSubmitted", filled=0))
        self.trades.append(trade)
        return trade


def _later(ib, status, filled=0):
    def finish():
        ib.stop.orderStatus.status = status
        ib.stop.orderStatus.filled = filled
        ib.held = {"RKLB": 100 - filled} if filled < 100 else {}
        ib.orderStatusEvent.fire(ib.stop)

    asyncio.get_running_loop().call_later(0.01, finish)


def _sell_broker(on_cancel):
    broker = IbBroker(Store(), lambda: None)
    broker.ib = _CancelIB(on_cancel)
    broker.ready = True
    broker.book.symbol = "RKLB"
    broker.book.quotes["RKLB"] = Quote(18.41, 18.43, 18.42, 18.3, 19, 17, 1000)
    broker.ib.orderStatusEvent += broker._on_status
    holds(broker, RKLB=100)
    return broker


def _sell_50():
    return Plan(cancel="symbol", intents=[Intent("RKLB", "SELL", 50, "LMT", limit_price=18.41)])


def test_unconfirmed_cancel_refuses_the_replacement_sell(monkeypatch):
    monkeypatch.setattr(ib_client, "CANCEL_WAIT_SECONDS", 0.05)

    async def go():
        broker = _sell_broker(lambda ib: None)  # stays PendingCancel
        with pytest.raises(DeskError, match="not confirmed"):
            await broker.send(_sell_50())
        assert broker.ib.placed == []

    _run(go())


def test_stop_that_fills_while_cancelling_blocks_the_sell():
    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled", filled=100))
        with pytest.raises(DeskError, match="long is now 0 shares, not 100, so nothing was sent"):
            await broker.send(_sell_50())
        assert broker.ib.placed == []

    _run(go())


def test_sell_is_rechecked_against_the_long_after_the_wait():
    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled", filled=70))
        with pytest.raises(DeskError, match="long is now 30.*old stop was put back: 30 RKLB @ 17.2"):
            await broker.send(_sell_50())
        # The sell never went; the old stop came back, cut to the 30 shares still held.
        assert [(o.action, o.totalQuantity, o.orderType, o.auxPrice, o.tif) for o in broker.ib.placed] == [("SELL", 30, "STP", 17.2, "GTC")]

    _run(go())


def _stop_replace():
    return Plan(cancel="symbol", intents=[Intent("RKLB", "SELL", 100, "STP", stop_price=17.5, tif="GTC")])


def test_stop_replacement_waits_for_the_old_stop(monkeypatch):
    monkeypatch.setattr(ib_client, "CANCEL_WAIT_SECONDS", 0.05)

    async def go():
        broker = _sell_broker(lambda ib: None)
        with pytest.raises(DeskError, match="not confirmed"):
            await broker.send(_stop_replace())
        assert broker.ib.placed == []

    _run(go())


def test_confirmed_cancel_sends_the_replacement_stop():
    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled"))
        await broker.send(_stop_replace())
        assert [(order.action, order.totalQuantity, order.orderType) for order in broker.ib.placed] == [("SELL", 100, "STP")]

    _run(go())


def test_replacement_stop_is_rechecked_against_the_long():
    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled", filled=70))
        with pytest.raises(DeskError, match="long is now 30.*put back"):
            await broker.send(_stop_replace())
        assert [(o.action, o.totalQuantity, o.orderType) for o in broker.ib.placed] == [("SELL", 30, "STP")]

    _run(go())


def test_a_missing_order_is_not_reported_as_moved():
    from app.hotkeys import Modify

    broker = IbBroker(Store(), lambda: None)
    with pytest.raises(DeskError, match="gone"):
        broker._modify(Modify("150", stop_price=10))


def test_a_short_stays_on_the_book():
    broker = IbBroker(Store(), lambda: None)
    broker.book.account_id = "DU1"
    short = SimpleNamespace(
        contract=SimpleNamespace(secType="STK", symbol="RKLB"),
        account="DU1",
        position=-40,
        avgCost=18.2,
    )
    broker._take_position(short)
    assert broker.book.positions["RKLB"].qty == -40
    flat = SimpleNamespace(
        contract=SimpleNamespace(secType="STK", symbol="RKLB"),
        account="DU1",
        position=0,
        avgCost=18.2,
    )
    broker._take_position(flat)
    assert "RKLB" not in broker.book.positions


class _Gate:
    def __init__(self, book):
        self.book = book
        self.ready = True
        self.entered = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def send(self, _plan):
        self.entered += 1
        if self.entered == 1:
            self.started.set()
            await self.release.wait()


def test_second_order_waits_until_the_first_send_finishes():
    async def go():
        from app.desk import Desk

        desk = Desk()
        await desk.control({"type": "symbol", "symbol": "SOUN"})
        book = desk.fake.book
        book.quotes["SOUN"] = Quote(10, 10.02, 10.01, 9.8, 10.5, 9.5, 1000)
        book.positions["SOUN"] = Position("SOUN", 100, 9.5)
        gate = _Gate(book)
        desk.ib = gate
        desk.mode = "paper"
        first = asyncio.create_task(desk.submit({"type": "order", "id": "a", "action": "sell_100"}))
        await asyncio.wait_for(gate.started.wait(), 1)
        second = asyncio.create_task(desk.submit({"type": "order", "id": "b", "action": "sell_100"}))
        await asyncio.sleep(0.05)
        assert gate.entered == 1
        gate.release.set()
        results = await asyncio.gather(first, second)
        assert gate.entered == 2
        assert all(item["ok"] for item in results)

    _run(go())


def test_confirmed_cancel_sends_the_sell():
    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled"))
        await broker.send(_sell_50())
        assert [(o.action, o.totalQuantity) for o in broker.ib.placed] == [("SELL", 50)]

    _run(go())


KEY = "sk_live_SECRET123"


@pytest.mark.parametrize("status", [429, 500])
def test_news_errors_never_carry_the_key(status, caplog, tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, request=request)

    async def go():
        import sqlite3

        news = NewsService(sqlite3.connect(tmp_path / "news.db"), key=KEY)
        news._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await news.refresh("NVDA", force=True)
        await news.close()
        return news

    with caplog.at_level("DEBUG"):
        news = _run(go())
    assert news.error.startswith("News did not load.")
    assert str(status) in news.error
    assert KEY not in news.error
    assert KEY not in news.payload("NVDA")["status"]
    assert KEY not in caplog.text
    assert KEY not in str(seen[0].url)
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"


def test_news_redacts_a_key_that_slips_into_any_error():
    import sqlite3

    news = NewsService(sqlite3.connect(":memory:"), key=KEY)
    text = news._redact(f"boom https://x/?apiKey={KEY}&a=1 and {KEY}")
    assert KEY not in text and "apiKey=***" in text


def test_entry_preview_carries_the_entry_and_stop_prices():
    async def go():
        from app.desk import Desk

        desk = Desk()
        await desk._set_symbol("SOUN")
        reply = await desk.preview({"type": "preview", "kind": "order", "action": "buy_100_lod", "key": "entry:x"})
        assert reply["ok"], reply
        quote = desk.fake.book.quotes["SOUN"]
        assert reply["entry"] == pytest.approx(quote.ask)
        assert reply["stop"] == pytest.approx(round(quote.low - 0.01, 2))
        assert reply["shares"] >= 1

    _run(go())


def test_a_restored_stop_never_covers_more_than_the_long_with_sells_still_working(monkeypatch):
    """Another sell still on its way out counts against the long, so stops plus sells never exceed it."""
    monkeypatch.setattr(ib_client, "CANCEL_WAIT_SECONDS", 0.05)

    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled", filled=70))
        pending = SimpleNamespace(
            order=SimpleNamespace(orderId=8, action="SELL", orderType="LMT", totalQuantity=20, lmtPrice=19, auxPrice=0, tif="DAY", parentId=0, orderRef=""),
            contract=SimpleNamespace(symbol="RKLB", secType="STK"),
            orderStatus=SimpleNamespace(status="PendingCancel", filled=0, remaining=20, avgFillPrice=0, whyHeld=""),
        )
        broker.ib.trades.append(pending)
        # The pending sell's cancel is never confirmed, so the send is refused; only the confirmed stop comes back.
        with pytest.raises(DeskError, match="put back: 10 RKLB"):
            await broker.send(_sell_50())
        assert [(o.action, o.totalQuantity) for o in broker.ib.placed] == [("SELL", 10)]

    _run(go())


def test_an_unconfirmed_cancel_puts_nothing_back():
    """A stop whose cancel IB never confirmed may still be live: putting it back could double it."""

    async def go():
        broker = _sell_broker(lambda ib: None)
        with pytest.raises(DeskError, match="not confirmed") as caught:
            await broker.send(_stop_replace())
        assert broker.ib.placed == [] and "put back" not in str(caught.value.message)

    import app.ib.client as client

    old = client.CANCEL_WAIT_SECONDS
    client.CANCEL_WAIT_SECONDS = 0.05
    try:
        _run(go())
    finally:
        client.CANCEL_WAIT_SECONDS = old


def test_an_old_stop_the_price_fell_through_is_not_put_back():
    """Putting back a stop at or over the last would sell at once: say so instead."""

    async def go():
        broker = _sell_broker(lambda ib: _later(ib, "Cancelled", filled=70))
        broker.book.quotes["RKLB"] = Quote(17.0, 17.02, 17.01, 18.3, 19, 17, 1000)  # under the 17.2 stop
        with pytest.raises(DeskError, match="Not put back, the price is through it: 30 RKLB @ 17.2.*unprotected"):
            await broker.send(_sell_50())
        assert broker.ib.placed == []

    _run(go())
