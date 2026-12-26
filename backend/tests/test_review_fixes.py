import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.book import Book, Position, Quote, plan_modify, fit_sells, make_view
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import View, build_manual, build_plan
from app.ib.client import IbBroker, _num, is_paper_account
from app.store import Store
from tests.fakes import Lists, holds


def _run(coro):
    return asyncio.run(coro)


def _stops(desk, symbol):
    return [o for o in desk.fake.book.orders if o.symbol == symbol and o.order_type == "STP"]


def test_risk_buy_from_flat_keeps_its_protective_stop():
    async def go():
        desk = Desk()
        await desk._set_symbol("SOUN")
        await desk.submit({"type": "order", "id": "r1", "action": "buy_50_lod"})
        held = desk.fake.book.positions["SOUN"].qty
        stops = _stops(desk, "SOUN")
        assert held > 0
        assert len(stops) == 1 and stops[0].qty == held

    _run(go())


def test_risk_buy_while_long_grows_the_stop():
    book = Book(symbol="RKLB")
    book.quotes["RKLB"] = Quote(18.41, 18.43, 18.42, 18.3, 19, 17, 1000)
    book.positions["RKLB"] = Position("RKLB", 400, 17.8)
    plan = build_plan(make_view(book), "buy_50_lod", None, None)
    fit_sells(book, plan)
    held, buy, guard = plan.intents
    # The held long keeps its own stop; the attached one covers only the shares this buy adds.
    assert (held.qty, held.attach) == (400, False)
    assert (guard.qty, guard.attach) == (buy.qty, True)


def test_manual_stop_refused_when_stops_cover_the_long():
    async def go():
        desk = Desk()
        with pytest.raises(DeskError, match="Stops already cover"):
            await desk.submit(
                {"type": "manual", "id": "s", "side": "SELL", "qty": 100, "orderType": "STP", "price": 15}
            )

    _run(go())


def test_stop_cannot_be_dragged_through_the_last():
    async def go():
        desk = Desk()
        last = desk.fake.book.quotes["RKLB"].last
        with pytest.raises(DeskError, match="through that stop"):
            await desk.submit({"type": "modify", "id": "m", "orderId": "s1", "price": last + 1})
        with pytest.raises(DeskError, match="gone"):
            plan_modify(desk.fake.book, "nope", 10)

    _run(go())


def test_prices_at_or_below_zero_are_refused():
    no_range = View("X", 100, 5, 5.0, 5.02, 5.01, 0, 0)
    with pytest.raises(DeskError, match="day range"):
        build_plan(no_range, "stop_lod", None, None)
    with pytest.raises(DeskError, match="day range"):
        build_plan(no_range, "buy_50_lod", None, None)
    no_bid = View("X", 100, 5, 0, 0, 5.01, 6, 4)
    with pytest.raises(DeskError, match="No bid"):
        build_plan(no_bid, "sell_50", None, None)
    with pytest.raises(DeskError, match="No ask"):
        build_plan(no_bid, "buy", None, 10)
    cheap = View("X", 0, 0, 0.6, 0.62, 0.61, 0.7, 0.5)
    with pytest.raises(DeskError, match="above zero"):
        build_plan(cheap, "buy_10", None, None)
    with pytest.raises(DeskError, match="above zero"):
        build_manual(View("X", 10, 5, 5, 5.02, 5.01, 6, 4), "SELL", 10, "STP", -1)


def test_demo_resting_limit_fills_when_the_quote_arrives():
    async def go():
        desk = Desk()
        quote = desk.fake.book.quotes["RKLB"]
        price = round(quote.bid - 0.05, 2)
        await desk.submit(
            {"type": "manual", "id": "b", "side": "BUY", "qty": 10, "orderType": "LMT", "price": price}
        )
        assert any(o.side == "BUY" for o in desk.fake.book.orders)
        quote.ask = price
        desk.fake._work_resting()
        assert not any(o.side == "BUY" for o in desk.fake.book.orders)
        assert desk.fake.book.positions["RKLB"].qty == 410

    _run(go())


def test_demo_buy_fills_at_the_ask_not_the_limit():
    async def go():
        desk = Desk()
        ask = desk.fake.book.quotes["RKLB"].ask
        await desk.submit(
            {"type": "manual", "id": "b", "side": "BUY", "qty": 10, "orderType": "LMT", "price": ask + 1}
        )
        assert desk.fake.book.fills[0].price == ask

    _run(go())


def test_twelve_hour_pane_and_unknown_pane():
    async def go():
        desk = Desk()
        await desk.control({"type": "pane", "paneId": "m", "barSize": "12 hour", "range": "6M"})
        assert next(p for p in desk.fake.book.panes if p.id == "m").bar_size == "12 hour"
        with pytest.raises(DeskError, match="Unknown chart pane"):
            await desk.control({"type": "pane", "paneId": "zz", "barSize": "1 day", "range": "1Y"})

    _run(go())


def test_bad_numbers_become_desk_errors():
    async def go():
        desk = Desk()
        with pytest.raises(DeskError, match="Price looks wrong"):
            await desk.submit(
                {"type": "manual", "id": "x", "side": "BUY", "qty": 1, "orderType": "LMT", "price": "abc"}
            )
        with pytest.raises(DeskError, match="missing orderId"):
            await desk.submit({"type": "cancel", "id": "y"})

    _run(go())


def _ack(ws):
    # Pushes (audit lines, book updates) can arrive between a request and its ack.
    while True:
        message = ws.receive_json()
        if message.get("type") == "ack":
            return message


def test_socket_refuses_foreign_origins_and_survives_bad_messages():
    from app import main

    client = TestClient(main.app)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:5173"}) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        while ws.receive_json()["type"] != "events":
            pass
        ws.send_text("not json")
        assert _ack(ws)["ok"] is False
        ws.send_json({"type": "pane", "paneId": "d"})
        reply = _ack(ws)
        assert reply["ok"] is False and "missing" in reply["message"]


def test_ib_unset_double_and_paper_accounts():
    assert _num(1.7976931348623157e308) is None
    assert _num(12.5) == 12.5
    assert is_paper_account("DU1234567")
    assert not is_paper_account("U1234567")


class _FakeIB(Lists):
    def __init__(self):
        self.placed = []
        self.cancelled = []
        self.next_id = 100
        self.orderStatusEvent = _Event()

    def isConnected(self):
        return True

    def openTrades(self):
        return []

    def placeOrder(self, contract, order):
        if not order.orderId:
            self.next_id += 1
            order.orderId = self.next_id
        self.placed.append(order)
        return SimpleNamespace(
            order=order, contract=contract, orderStatus=SimpleNamespace(status="PreSubmitted")
        )

    def cancelOrder(self, order):
        self.cancelled.append(order.orderId)


class _Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        self.handlers.remove(handler)
        return self


def _paper_broker():
    broker = IbBroker(Store(), lambda: None)
    broker.ib = _FakeIB()
    broker.ready = True
    broker.book.symbol = "RKLB"
    broker.book.quotes["RKLB"] = Quote(18.41, 18.43, 18.42, 18.3, 19, 17, 1000)
    holds(broker)
    return broker


def test_paper_bracket_attaches_the_stop_to_the_buy():
    async def go():
        broker = _paper_broker()
        plan = build_plan(make_view(broker.book), "buy_50_lod", None, None)
        fit_sells(broker.book, plan)
        await broker.send(plan)
        buy, stop = broker.ib.placed
        assert buy.action == "BUY" and buy.transmit is False
        assert stop.parentId == buy.orderId and stop.transmit is True
        assert stop.totalQuantity == buy.totalQuantity
        assert {o.id for o in broker.book.orders} == {str(buy.orderId), str(stop.orderId)}
        mkt = next(o for o in broker.book.orders if o.id == str(stop.orderId))
        assert mkt.limit_price is None

    _run(go())


def test_paper_positions_follow_position_events():
    broker = _paper_broker()
    broker.book.account_id = "DU1"
    contract = SimpleNamespace(secType="STK", symbol="RKLB")
    broker._on_position(SimpleNamespace(account="DU1", contract=contract, position=200, avgCost=18.0))
    assert broker.book.positions["RKLB"].qty == 200
    broker._on_position(SimpleNamespace(account="DU1", contract=contract, position=0, avgCost=0))
    assert "RKLB" not in broker.book.positions


def test_paper_tape_accumulates_across_batches():
    broker = _paper_broker()
    broker._depth_symbol = "RKLB"
    for price in (18.43, 18.41):
        tick = SimpleNamespace(price=price, size=100, time=None)
        ticker = SimpleNamespace(
            last=price, bid=18.41, ask=18.43, close=18.3, high=19, low=17, volume=1000,
            marketPrice=lambda: price, domBids=[], domAsks=[], tickByTicks=[tick],
        )
        broker._on_ticker("RKLB", ticker)
    assert [row["side"] for row in broker.book.tape] == ["sell", "buy"]
