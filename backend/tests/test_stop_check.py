"""After every reconnect: stops that would sell more shares than are held. Fakes only, no Gateway.

The fake sits on ib_async's real wrapper, so order echoes, rejections and other clients' orders go
through the same library code as with IB."""

import asyncio

import pytest
from ib_async import IB, Contract, Order, OrderState

from app import desk as desk_module
from app.book import Quote
from app.desk import Desk
from app.hotkeys import Intent, Plan
from app.ib import client as ib_client
from app.ib.client import IbBroker
from app.store import Store

ACCOUNT = "DU1"
RKLB = Contract(symbol="RKLB", secType="STK", conId=1, currency="USD")


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


def order(order_id, action, qty, kind="STP", client=1, filled=0, parent=0, status="", stop=17.0, symbol="RKLB", oca=""):
    contract = Contract(symbol=symbol, secType="STK", conId=1 if symbol == "RKLB" else 2, currency="USD")
    row = Order(orderId=order_id, clientId=client, permId=9000 + order_id + 100 * client, action=action, totalQuantity=qty,
                orderType=kind, auxPrice=stop, lmtPrice=18.0, tif="GTC", parentId=parent, account=ACCOUNT, ocaGroup=oca)
    return {"contract": contract, "order": row, "status": status or "PreSubmitted", "filled": filled}


class Server:
    """What IB holds. Speaks to the desk only through ib_async's wrapper, like the real link."""

    def __init__(self, held, orders):
        self.held = dict(held)
        self.orders = {(row["order"].clientId, row["order"].orderId): row for row in orders}
        self.up = True
        self.sent = []  # (order id, size) of every order the desk places or changes
        self.cancelled = []
        self.answer = {"positions": True, "orders": True}
        self.on_place = "accept"
        self.reads = 0
        self.before_orders = None  # called with the count of order reads, before IB answers
        self.new_link()

    def new_link(self):
        self.ib = IB()
        self.ib.wrapper.clientId = 1
        self.ib.wrapper.accounts = [ACCOUNT]
        client = self.ib.client
        client.isConnected = lambda: self.up
        self.ib.isConnected = lambda: self.up
        client.reqPositions = lambda: self._soon(self._positions)
        client.reqAllOpenOrders = lambda: self._soon(lambda: self._orders(None))
        client.reqOpenOrders = lambda: self._soon(lambda: self._orders(1))
        client.placeOrder = self._place
        client.cancelOrder = lambda order_id, *_: self.cancelled.append(order_id)
        client.updateReqId = lambda *_: None
        client.getReqId = lambda: 5000

        async def summary():
            return []

        self.ib.accountSummaryAsync = summary
        self.ib.reqPnL = lambda *_: None
        self.ib.reqPnLSingle = lambda *_: None
        self.ib.disconnect = lambda: None

    def _soon(self, call):
        asyncio.get_running_loop().call_soon(call)

    def _positions(self):
        if not self.answer["positions"]:
            return
        for symbol, qty in self.held.items():
            contract = Contract(symbol=symbol, secType="STK", conId=1 if symbol == "RKLB" else 2, currency="USD")
            self.ib.wrapper.position(ACCOUNT, contract, qty, 18.0)
        self.ib.wrapper.positionEnd()

    def tell(self, row):
        order_id = row["order"].orderId
        state = OrderState(status=row["status"])
        copy = Order(**{name: getattr(row["order"], name) for name in (
            "orderId", "clientId", "permId", "action", "totalQuantity", "orderType", "auxPrice", "lmtPrice", "tif",
            "parentId", "account", "ocaGroup")})
        self.ib.wrapper.openOrder(order_id, row["contract"], copy, state)
        left = row["order"].totalQuantity - row["filled"]
        self.ib.wrapper.orderStatus(order_id, row["status"], row["filled"], left, 0, row["order"].permId, row["order"].parentId, 0,
                                    row["order"].clientId, "")

    def _orders(self, client):
        self.reads += 1
        if self.before_orders:
            self.before_orders(self.reads)
        if not self.answer["orders"]:
            return
        for (owner, _), row in list(self.orders.items()):
            if client is None or owner == client:
                self.tell(row)
        self.ib.wrapper.openOrderEnd()

    def _place(self, order_id, _contract, placed):
        self.sent.append((order_id, placed.totalQuantity))
        row = self.orders.get((1, order_id))
        if row is None:
            return
        want = placed.totalQuantity
        if self.on_place == "accept":
            row["order"].totalQuantity = want
            self._soon(lambda: self.tell(row))
        elif self.on_place == "reject":
            self._soon(lambda: self.ib.wrapper.error(order_id, 201, "Order rejected", ""))
        # "silent": IB says nothing and keeps the old size.

    def size(self, order_id):
        return self.orders[(1, order_id)]["order"].totalQuantity


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(desk_module, "STOP_CHECK_SETTLE", 0.01, raising=False)
    monkeypatch.setattr(desk_module, "STOP_CHECK_AGAIN", 0.02, raising=False)
    monkeypatch.setattr(ib_client, "READ_WAIT_SECONDS", 0.03, raising=False)


async def restart(server, desk=None):
    """The desk starts, connects and syncs: the path a server restart takes."""
    desk = desk or Desk()
    broker = IbBroker(Store(), lambda: None)

    async def connect(*_args):
        broker.ib = server.ib
        broker._bind()
        # connectAsync loads both lists before it returns.
        await server.ib.reqPositionsAsync() if server.answer["positions"] else None
        await server.ib.reqOpenOrdersAsync() if server.answer["orders"] else None
        await broker.sync()

    async def nothing():
        pass

    broker.connect = connect
    broker.open_streams = nothing
    broker.book.quotes["RKLB"] = Quote(18, 18.02, 18.01, 18, 19, 17, 1000)
    monkey = ib_client.IbBroker
    ib_client.IbBroker = lambda *_a, **_k: broker
    try:
        await desk.connect("127.0.0.1", 4002, 1)
    finally:
        ib_client.IbBroker = monkey
    return desk, broker


async def until(test, wait=1.5):
    for _ in range(int(wait / 0.01)):
        if test():
            return True
        await asyncio.sleep(0.01)
    return False


def page(desk):
    report = desk.state()["reconcile"]
    return " | ".join(item["text"] for item in report["items"]) if report else ""


def phone(desk):
    return " | ".join([*desk.alerts.sent, *desk.alerts.queue])


def told(desk, *words):
    return all(word in page(desk) and word in phone(desk) for word in words)


# The two cases from the investigation: a buy part-filled and ended while the desk was off.


@pytest.mark.parametrize("held,stops,want", [
    (40, [(11, 100)], {11: 40}),
    (140, [(11, 200)], {11: 140}),
    (120, [(10, 100), (11, 50)], {10: 100, 11: 20}),
])
def test_restart_cuts_a_stop_larger_than_the_position(held, stops, want):
    async def go():
        server = Server({"RKLB": held}, [order(i, "SELL", q, parent=5) for i, q in stops])
        desk, _ = await restart(server)
        assert await until(lambda: {i: server.size(i) for i in want} == want), server.sent
        assert await until(lambda: "IBKR confirmed" in page(desk))
        assert told(desk, "RKLB") and f"you hold {held}." in phone(desk)
        assert server.cancelled == []

    _run(go())


def test_the_lowest_stop_is_cut_first():
    async def go():
        server = Server({"RKLB": 100}, [order(10, "SELL", 60, stop=16.0), order(11, "SELL", 60, stop=17.5)])
        await restart(server)
        assert await until(lambda: server.size(10) == 40)
        assert server.size(11) == 60

    _run(go())


@pytest.mark.parametrize("path", ["gateway drop", "link restored"])
def test_every_other_way_back_runs_the_check(path, monkeypatch):
    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 100)])
        desk, broker = await restart(server)
        await asyncio.sleep(0.1)
        assert server.sent == []
        server.held["RKLB"] = 40
        if path == "link restored":
            await broker._restore(False)
        else:
            async def resume(*_a):
                await broker.sync()

            monkeypatch.setattr(ib_client, "reconnect_delay", lambda _n: 0)
            broker._resume = resume
            broker.ready, broker.want = False, True
            await broker._reconnect()
        assert await until(lambda: server.size(11) == 40)
        broker.want = False

    _run(go())


# Nothing to do, nothing said.


@pytest.mark.parametrize("held,orders", [
    ({"RKLB": 100}, [order(11, "SELL", 100)]),
    ({"RKLB": 100}, [order(11, "SELL", 60)]),
    ({"RKLB": 100}, []),
    ({}, [order(10, "BUY", 100, "LMT"), order(11, "SELL", 100, parent=10)]),
    ({"RKLB": 100}, [order(9, "SELL", 100), order(10, "BUY", 50, "STP LMT"), order(11, "SELL", 50, parent=10)]),
], ids=["equal", "smaller", "no stop", "waiting entry", "waiting add"])
def test_a_normal_book_is_left_alone(held, orders):
    async def go():
        server = Server(held, orders)
        desk, _ = await restart(server)
        await asyncio.sleep(0.15)
        assert server.reads >= 3, "the check did run"
        assert server.sent == [] and page(desk) == "" and phone(desk) == ""

    _run(go())


# Alert only.


@pytest.mark.parametrize("held,orders,word", [
    (40, [order(10, "BUY", 100, "LMT", filled=40), order(11, "SELL", 100, parent=10)], "still open"),
    (40, [order(11, "SELL", 100), order(12, "SELL", 10, "LMT")], "still open"),
    (40, [order(11, "SELL", 100), order(12, "BUY", 10, "LMT", client=0)], "still open"),
    (40, [order(11, "SELL", 100, status="PendingCancel")], "changing"),
    (40, [order(11, "SELL", 100, filled=10)], "changing"),
    (40, [order(11, "SELL", 60, client=7)], "outside the desk"),
    (100, [order(11, "SELL", 100), order(11, "SELL", 50, client=7)], "outside the desk"),
    (40, [order(11, "SELL", 60, oca="pair")], "linked"),
    (40, [order(10, "SELL", 40), order(11, "SELL", 40)], "cancel"),
], ids=["part-filled buy open", "sell open", "outside buy open", "cancel on its way", "stop part filled", "outside stop",
        "outside stop, same number", "linked", "one stop too many"])
def test_these_are_told_but_never_changed(held, orders, word):
    async def go():
        server = Server({"RKLB": held}, orders)
        desk, _ = await restart(server)
        assert await until(lambda: told(desk, "RKLB", word)), page(desk) + phone(desk)
        await asyncio.sleep(0.1)
        assert server.sent == [] and server.cancelled == []
        assert phone(desk).count(word) == 1, "told once, not on every look"

    _run(go())


@pytest.mark.parametrize("held", [0, -20])
def test_a_stop_with_no_shares_left_is_told_with_what_to_do(held):
    async def go():
        server = Server({"RKLB": held} if held else {}, [order(11, "SELL", 100)])
        desk, _ = await restart(server)
        assert await until(lambda: told(desk, "#11", "cancel", "short"))
        await asyncio.sleep(0.1)
        assert server.sent == [] and server.cancelled == []

    _run(go())


def test_a_long_term_holding_is_checked_too():
    async def go():
        desk = Desk()
        desk.core.add("RKLB")
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        await restart(server, desk)
        assert await until(lambda: server.size(11) == 40)

    _run(go())


# Incomplete data.


@pytest.mark.parametrize("missing", ["positions", "orders"])
def test_no_answer_from_ib_changes_nothing_and_is_told_then_retried(missing):
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        server.answer[missing] = False
        desk, _ = await restart(server)
        assert await until(lambda: told(desk, "could not check"), 3)
        assert server.sent == []
        server.answer[missing] = True
        (server._positions if missing == "positions" else lambda: server._orders(None))()  # the late answer
        assert await until(lambda: server.size(11) == 40, 3)

    _run(go())


def test_a_position_that_is_still_moving_is_not_acted_on():
    """The fill report is ahead of the share count: the first look says 40, the next one 100."""
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])

        def settle(reads):
            if reads == 2:
                server.held["RKLB"] = 100

        server.before_orders = settle
        desk, _ = await restart(server)
        await asyncio.sleep(0.2)
        assert server.sent == [] and server.size(11) == 100

    _run(go())


# IB says no, says it late, or the link goes.


def test_a_rejected_cut_is_told_and_not_repeated():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        server.on_place = "reject"
        desk, broker = await restart(server)
        assert await until(lambda: told(desk, "did not confirm"))
        await asyncio.sleep(0.15)
        assert server.sent == [(11, 40)]
        # The old stop is still at IB and still on the desk's book.
        assert [(item.id, item.qty) for item in broker.book.orders] == [("11", 100)]

    _run(go())


def test_a_refused_cut_fixed_by_hand_is_not_called_confirmed():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        server.on_place = "reject"
        desk, _ = await restart(server)
        assert await until(lambda: told(desk, "did not confirm"))
        server.orders.clear()
        assert await until(lambda: "fit your shares again" in phone(desk))
        assert "IBKR confirmed" not in phone(desk) and page(desk) == ""

    _run(go())


def test_an_order_waits_only_for_one_look_not_for_the_whole_check(monkeypatch):
    """Close all must not queue behind the pause between two looks."""
    monkeypatch.setattr(desk_module, "STOP_CHECK_SETTLE", 5)

    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        desk, _ = await restart(server)
        await asyncio.sleep(0.05)
        await asyncio.wait_for(desk.lock.acquire(), 0.2)
        desk.lock.release()

    _run(go())


def test_a_late_confirmation_is_told():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        server.on_place = "silent"
        desk, _ = await restart(server)
        assert await until(lambda: told(desk, "did not confirm"))
        server.orders[(1, 11)]["order"].totalQuantity = 40
        assert await until(lambda: told(desk, "IBKR confirmed"))
        assert server.sent == [(11, 40)]

    _run(go())


@pytest.mark.parametrize("read", [2, 3, 4, 5])
def test_a_drop_at_any_look_sends_nothing_more_and_the_next_start_finishes(read):
    """A drop or a crash at each step. The check keeps nothing in memory that the next start needs."""
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        desks = []

        def drop(reads):
            if reads == read:
                server.up = False
                server.answer["orders"] = False
                desks and setattr(desks[0].ib, "ready", False)

        server.before_orders = drop
        task = asyncio.ensure_future(restart(server))
        desk, broker = await task
        desks.append(desk)
        await asyncio.sleep(0.15)
        sent = list(server.sent)
        assert len(sent) <= 1
        broker.close()
        server.before_orders = None
        server.up, server.answer["orders"] = True, True
        server.new_link()
        await restart(server)
        assert await until(lambda: server.size(11) == 40)
        await asyncio.sleep(0.1)
        assert len(server.sent) == 1, "cut once in all"

    _run(go())


def test_a_disconnect_stops_the_check():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 60, client=7)])
        desk, _ = await restart(server)
        assert await until(lambda: told(desk, "outside the desk"))
        await desk.disconnect()
        await asyncio.sleep(0.05)
        reads = server.reads
        await asyncio.sleep(0.15)
        assert server.reads == reads

    _run(go())


# The page.


def test_got_it_clears_the_notice_and_a_change_report_does_not_hide_it():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 60, client=7)])
        desk, broker = await restart(server)
        assert await until(lambda: "outside the desk" in page(desk))
        desk._last_snapshot = {"account": ACCOUNT, "positions": {"NVDL": 5}, "orders": {}, "history": {}}
        desk._report_changes(desk._last_snapshot, {"account": ACCOUNT, "positions": {}, "orders": {}, "history": {}}, "since")
        assert "outside the desk" in page(desk) and "NVDL" in page(desk)
        assert desk.state()["reconcile"]["items"][0]["kind"] == "stop-size"
        await desk.control({"type": "reconcileAck"})
        await asyncio.sleep(0.1)
        assert page(desk) == ""
        server.orders.clear()  # fixed by hand
        assert await until(lambda: desk._stop_task.done())

    _run(go())


# Orders from other apps, now seen by the check, must stay out of reach of every other key.


def test_outside_orders_never_reach_the_book_or_the_cancel_keys():
    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 60), order(11, "SELL", 40, client=7, stop=15.0), order(12, "BUY", 5, "LMT", client=7)])
        desk, broker = await restart(server)
        assert await until(lambda: server.reads >= 3)
        await asyncio.sleep(0.05)
        assert [(item.id, item.qty) for item in broker.book.orders] == [("11", 60)]
        assert broker._trades[11].order.clientId == 1
        await broker.send(Plan(cancel="symbol"))
        await broker.send(Plan(cancel="entries"))
        assert server.cancelled == [11]

    _run(go())
