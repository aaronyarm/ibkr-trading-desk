"""After every reconnect: stops that would sell more shares than are held. Fakes only, no Gateway.

The fake sits on ib_async's real wrapper, so order echoes, rejections and other clients' orders go
through the same library code as with IB."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from ib_async import IB, Contract, Order, OrderState

from app import desk as desk_module
from app import share_count
from app.book import Quote
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import Intent, Modify, Plan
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
        self.answer = {"positions": True, "orders": True, "executions": True}
        self.executions = []  # (contract, execution) that IB gives when it is asked for today's
        self.ended = []  # rows of orders that ended today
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
        client.reqExecutions = lambda number, _filter: self._soon(lambda: self._executions(number))
        client.reqCompletedOrders = lambda _own: self._soon(self._completed)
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
            self.row(symbol, qty)
        self.ib.wrapper.positionEnd()

    def _executions(self, number):
        if not self.answer.get("executions", True):
            return
        for contract, execution in self.executions:
            self.ib.wrapper.execDetails(number, contract, execution)
        self.ib.wrapper.execDetailsEnd(number)

    def _completed(self):
        for row in self.ended:
            self.ib.wrapper.completedOrder(row["contract"], row["order"], OrderState(status=row["status"]))
        self.ib.wrapper.completedOrdersEnd()

    def row(self, symbol, qty):
        contract = Contract(symbol=symbol, secType="STK", conId=1 if symbol == "RKLB" else 2, currency="USD")
        self.ib.wrapper.position(ACCOUNT, contract, qty, 18.0)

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
    monkeypatch.setattr(desk_module, "STOP_CHECK_CUT_AFTER", 0.03, raising=False)
    monkeypatch.setattr(desk_module, "STOP_CHECK_LATER", (0.1, 0.2), raising=False)
    monkeypatch.setattr(ib_client, "READ_WAIT_SECONDS", 0.03, raising=False)
    monkeypatch.setattr(ib_client, "AGREE_SECONDS", 0.4)
    monkeypatch.setattr(ib_client, "AGREE_PAUSE_SECONDS", 0.03)
    monkeypatch.setattr(ib_client, "COUNT_LOOK_SECONDS", 0.03)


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
    # Windows ends a sleep under 16 ms at once, so count time and not rounds.
    end = time.perf_counter() + wait
    while time.perf_counter() < end:
        if test():
            return True
        await asyncio.sleep(0.02)
    return bool(test())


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
    monkeypatch.setattr(share_count, "STEADY_SECONDS", 0.1)  # the shares were sold elsewhere, without a word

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
    (40, [order(11, "SELL", 30, oca="pair"), order(12, "SELL", 30, oca="pair")], "linked"),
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


def test_an_order_does_not_wait_for_the_pause_between_looks(monkeypatch):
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


# Found by an independent review of the first version. Each one failed on it.


def test_close_all_never_waits_for_the_check():
    """A silent IB: the check's own question must not hold up a cancel or a sell."""
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 40)])
        desk, broker = await restart(server)
        server.answer = {"positions": False, "orders": False}
        for _ in range(20):
            assert not desk.lock.locked(), "the check holds the order lock while it waits for IB"
            await asyncio.sleep(0.004)

    _run(go())


class SlowList:
    """IB answers share requests one after the other. The first one stalls halfway."""

    def __init__(self, server, stall):
        self.server, self.stall, self.asked, self.busy = server, stall, 0, False
        server.ib.client.reqPositions = self.ask

    def ask(self):
        self.asked += 1
        if not self.busy:
            self.busy = True
            asyncio.get_running_loop().create_task(self.answer())

    async def answer(self):
        done = 0
        while done < self.asked:
            rows = list(self.server.held.items())
            self.server.row(*rows[0])
            await asyncio.sleep(self.stall)
            self.stall = 0
            for row in rows[1:]:
                self.server.row(*row)
            self.server.ib.wrapper.positionEnd()
            done += 1
            await asyncio.sleep(0.005)
        self.busy = False


@pytest.mark.parametrize("first", ["check", "sell"])
def test_a_slow_share_list_never_makes_close_all_drop_a_position(monkeypatch, first):
    """One gives up waiting, the other asks again and gets the tail of the first answer: a holding seems gone."""
    async def go():
        server = Server({"RKLB": 100, "NVDL": 50}, [])
        desk, broker = await restart(server)
        await until(lambda: server.reads >= 3)
        desk._stop_task.cancel()
        await asyncio.sleep(0.01)
        SlowList(server, 0.05)
        both = {"RKLB": 100, "NVDL": 50}
        if first == "check":
            assert await broker.read_account() is None
            await broker._share_list(0.2)
        else:
            assert not await broker._share_list(0.03)
            now = await broker.read_account()
            assert now is None or {h.symbol: h.qty for h in now.holdings} == both
        assert {s: p.qty for s, p in broker.book.positions.items()} == both
        await asyncio.sleep(0.1)
        now = await broker.read_account()
        assert {h.symbol: h.qty for h in now.holdings} == both

    _run(go())


@pytest.mark.parametrize("name", ["positions", "orders"])
def test_an_answer_lost_with_the_link_does_not_block_the_check_for_good(monkeypatch, name):
    """1100 and 1102 on one socket: the question asked in between is never answered, later ones are."""
    monkeypatch.setattr(ib_client, "READ_GIVE_UP_SECONDS", 0.08, raising=False)

    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        client = server.ib.client
        ask = "reqPositions" if name == "positions" else "reqAllOpenOrders"
        real, asked = getattr(client, ask), []
        desk, broker = await restart(server)
        setattr(client, ask, lambda: asked.append(1) or (real() if len(asked) > 1 else None))
        assert await until(lambda: server.size(11) == 40, 3)
        # The page still hears about a price-only move.
        server.orders[(1, 11)]["order"].auxPrice = 17.5
        await asyncio.sleep(0.35)
        assert not server.ib.wrapper._results.get("openOrders")
        server.tell(server.orders[(1, 11)])
        assert broker.book.orders[0].stop_price == 17.5

    _run(go())


def test_a_moved_stop_shows_its_new_price_while_ib_is_slow_with_the_list():
    async def go():
        from app.hotkeys import Modify
        server = Server({"RKLB": 100}, [order(11, "SELL", 100)])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        await asyncio.sleep(0.05)
        server.answer["orders"] = False
        assert await broker.read_account() is None
        await broker.send(Plan(modifies=[Modify("11", stop_price=17.8)]))
        server.orders[(1, 11)]["order"].auxPrice = 17.8
        server.tell(server.orders[(1, 11)])
        broker._catch_up()  # the heartbeat does this every second
        assert broker.book.orders[0].stop_price == 17.8

    _run(go())


def test_a_sell_does_not_trust_the_first_list_after_a_lost_answer():
    async def go():
        server = Server({"RKLB": 40}, [])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        broker._doubt["positions"] = 2
        server.held.clear()
        await asyncio.sleep(0.03)
        assert not await broker._share_list(1) and broker.counts.told("RKLB") == 40
        assert not await broker._share_list(1) or broker.counts.missing("RKLB")
        assert await broker._share_list(1)
        assert broker.counts.missing("RKLB") and broker.book.positions["RKLB"].qty == 40, "missing is not sold"

    _run(go())


@pytest.mark.parametrize("gone", [False, True])
def test_after_an_error_ib_decides_whether_the_stop_still_lives(monkeypatch, gone):
    monkeypatch.setattr(ib_client, "LIVE_LOOK_SECONDS", 0.01, raising=False)

    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 100)])
        desk, broker = await restart(server)
        await asyncio.sleep(0.05)
        if gone:
            server.orders.clear()
        server.ib.wrapper.error(11, 201, "margin", "")
        assert [item.id for item in broker.book.orders] == ["11"], "kept until IB has answered"
        await asyncio.sleep(0.15)
        assert [item.id for item in broker.book.orders] == ([] if gone else ["11"])
        assert ("no longer has sell order #11" in phone(desk)) == gone

    _run(go())


def test_a_finished_order_is_never_sent_again():
    async def go():
        from app.hotkeys import Modify
        server = Server({"RKLB": 100}, [order(11, "SELL", 100)])
        desk, broker = await restart(server)
        broker._trades[11].orderStatus.status = "Cancelled"
        with pytest.raises(ib_client.DeskError):
            await broker.send(Plan(modifies=[Modify("11", stop_price=17.8)]))
        assert server.sent == []

    _run(go())


def test_the_alert_comes_again_when_the_problem_does():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 60, client=7)])
        desk, broker = await restart(server)
        assert await until(lambda: "outside the desk" in phone(desk))
        row = server.orders.pop((7, 11))
        assert await until(lambda: "fit your shares again" in phone(desk))
        server.orders[(7, 11)] = row
        desk.start_stop_check(broker)
        assert await until(lambda: phone(desk).count("outside the desk") == 2)

    _run(go())


def test_the_last_row_of_a_moving_position_counts_not_the_sum():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 140)])
        asked = []

        def rows():
            asked.append(1)
            if len(asked) <= 3:
                server.row("RKLB", 100)  # sold down to 40 while the list was on its way
            server._positions()

        server.ib.client.reqPositions = lambda: server._soon(rows)
        await restart(server)
        assert await until(lambda: server.size(11) == 40)

    _run(go())


def test_orders_that_ib_lists_late_are_still_checked():
    """Right after a Gateway login the order list can be empty for a moment."""
    async def go():
        server = Server({"RKLB": 40}, [])

        def appear(reads):
            if reads == 4:
                row = order(11, "SELL", 100)
                server.orders[(1, 11)] = row

        server.before_orders = appear
        await restart(server)
        assert await until(lambda: (1, 11) in server.orders and server.size(11) == 40, 3)

    _run(go())


def test_an_empty_share_list_after_login_does_not_say_cancel_the_stop(monkeypatch):
    monkeypatch.setattr(share_count, "STEADY_SECONDS", 0.1)
    monkeypatch.setattr(desk_module, "STOP_CHECK_CUT_AFTER", 0.3)

    async def go():
        server = Server({}, [order(11, "SELL", 100)])
        desk, _ = await restart(server)
        assert await until(lambda: "you go short" in phone(desk)), "told early, without the advice"
        server.held["RKLB"] = 100
        assert await until(lambda: "fit your shares again" in phone(desk))
        assert "cancel" not in phone(desk) and server.sent == []

    _run(go())


def test_a_late_share_count_does_not_cut_the_stop_too_far(monkeypatch):
    """The count lags the fill by several looks. The cut waits longer than the alert does."""
    monkeypatch.setattr(desk_module, "STOP_CHECK_CUT_AFTER", 0.25, raising=False)

    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        desk, _ = await restart(server)
        await asyncio.sleep(0.15)
        assert server.sent == []
        server.held["RKLB"] = 100
        await asyncio.sleep(0.4)
        assert server.sent == [] and server.size(11) == 100

    _run(go())


def test_a_part_filled_buy_is_trimmed_once_even_if_its_end_is_told_twice():
    async def go():
        server = Server({"RKLB": 90}, [order(10, "BUY", 100, "LMT", filled=90), order(11, "SELL", 100, parent=10)])
        desk, broker = await restart(server)
        await asyncio.sleep(0.05)
        # The link is lost, the buy ends meanwhile, the link comes back.
        broker._on_error(-1, 1100, "lost", None)
        del server.orders[(1, 10)]
        broker._on_error(-1, 1102, "back", None)
        assert await until(lambda: server.size(11) == 90)
        # Cancelling the buy the desk still shows: IB does not know it any more.
        server.ib.wrapper.error(10, 10147, "not found", "")
        await asyncio.sleep(0.1)
        assert server.size(11) == 90, server.sent

    _run(go())


@pytest.mark.parametrize("code", [201, 399])
def test_a_stop_ib_complains_about_stays_on_the_book(code):
    """ib_async calls it Cancelled. It is live, and a trail must not put a second one next to it."""
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        server.on_place = "silent" if code == 201 else "accept"
        desk, broker = await restart(server)
        assert await until(lambda: server.sent)
        server.ib.wrapper.error(11, code, "IB text", "")
        await asyncio.sleep(0)
        assert [item.id for item in broker.book.orders] == ["11"]
        assert broker.ib.openTrades(), "the cancel keys must still reach it"

    _run(go())


def test_a_stop_moved_since_the_look_is_not_put_back(monkeypatch):
    monkeypatch.setattr(desk_module, "STOP_CHECK_CUT_AFTER", 0.1, raising=False)

    async def go():
        from app.hotkeys import Modify
        server = Server({"RKLB": 40}, [order(11, "SELL", 100)])
        prices = []
        place = server._place
        server.ib.client.placeOrder = lambda i, c, o: (prices.append((o.totalQuantity, o.auxPrice)), place(i, c, o))
        desk, broker = await restart(server)
        await asyncio.sleep(0.05)
        async with desk.lock:
            await broker.send(Plan(modifies=[Modify("11", stop_price=17.8)]))
        server.orders[(1, 11)]["order"].auxPrice = 17.8
        assert await until(lambda: server.size(11) == 40)
        assert [price for _, price in prices] == [17.8, 17.8]

    _run(go())


def test_another_apps_fill_does_not_replace_our_order():
    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 60), order(11, "SELL", 40, client=7, stop=15.0)])
        desk, broker = await restart(server)
        await until(lambda: server.reads >= 3)
        other = next(t for t in server.ib.trades() if t.order.clientId == 7)
        broker._on_exec(other, SimpleNamespace(execution=SimpleNamespace(shares=5, price=15.0, execId="x")))
        assert broker._trades[11].order.clientId == 1 and [(o.id, o.qty) for o in broker.book.orders] == [("11", 60)]

    _run(go())


def test_two_listings_are_compared_each_on_its_own():
    from app.stop_check import Holding, OpenOrder, Reading, findings
    now = Reading(1, (Holding("RKLB", 100, 1), Holding("RKLB", 100, 2)),
                  (OpenOrder(11, 1, "RKLB", "SELL", "STP", 150, 0, "PreSubmitted", con_id=1),))
    found = findings(now, {"RKLB"})
    assert len(found) == 1 and found[0].cut is None and "listing" in found[0].why


def test_a_lone_attached_stop_in_a_group_of_its_own_is_not_linked():
    """IB can give an attached stop a group. With nothing else in it, there is nothing to upset."""
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 100, parent=5, oca="123")])
        await restart(server)
        assert await until(lambda: server.size(11) == 40)

    _run(go())


def test_the_same_alert_is_not_sent_again_after_every_short_drop():
    async def go():
        server = Server({"RKLB": 40}, [order(11, "SELL", 60, client=7)])
        desk, broker = await restart(server)
        assert await until(lambda: "outside the desk" in phone(desk))
        for _ in range(3):
            desk.start_stop_check(broker)
            assert await until(lambda: "outside the desk" in page(desk))
        assert phone(desk).count("outside the desk") == 1

    _run(go())


def test_another_apps_huge_order_number_does_not_break_ours():
    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 60), order(2147483647, "SELL", 10, client=7)])
        server.ib.client._reqIdSeq = 50
        del server.ib.client.updateReqId, server.ib.client.getReqId
        desk, _ = await restart(server)
        await until(lambda: server.reads >= 3)
        await asyncio.sleep(0.05)
        assert server.ib.client._reqIdSeq < 2_000_000_000

    _run(go())


# Found by the second review.


@pytest.mark.parametrize("size,want", [(60, 60), (100, 60), (200, 160)], ids=["already cut", "not cut yet", "covers older shares too"])
def test_the_end_of_a_buy_never_cuts_its_stop_below_what_it_bought(size, want):
    """After a restart the desk does not know that the stop was cut before."""
    async def go():
        server = Server({"RKLB": size - 100 + 60 if size > 60 else 60},
                        [order(20, "BUY", 100, "LMT", filled=60), order(21, "SELL", size, parent=20)])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        server.ib.wrapper.orderStatus(20, "Cancelled", 60, 40, 0, 9120, 0, 0, 1, "")
        await asyncio.sleep(0.05)
        assert server.size(21) == want

    _run(go())


@pytest.mark.parametrize("held,bought,stops", [
    (100, 100, [order(21, "SELL", 100, parent=20)]),
    (40, 40, [order(21, "SELL", 30, parent=20)]),
    (140, 40, [order(9, "SELL", 100), order(21, "SELL", 40, parent=20)]),
], ids=["filled whole", "stop is smaller", "stop of older shares"])
def test_the_end_of_a_buy_leaves_stops_that_fit_alone(held, bought, stops):
    async def go():
        server = Server({"RKLB": held}, [order(20, "BUY", 100, "LMT", filled=bought), *stops])
        desk, _ = await restart(server)
        desk._stop_task.cancel()
        server.ib.wrapper.orderStatus(20, "Filled" if bought == 100 else "Cancelled", bought, 100 - bought, 0, 9120, 0, 0, 1, "")
        await asyncio.sleep(0.1)
        assert server.sent == [] and server.cancelled == []

    _run(go())


@pytest.mark.parametrize("answer", ["silent", "reject"])
def test_a_stop_that_could_not_be_cut_after_a_buy_is_told(answer, monkeypatch):
    monkeypatch.setattr(ib_client, "LIVE_LOOK_SECONDS", 0.02)

    async def go():
        server = Server({"RKLB": 60}, [order(20, "BUY", 100, "LMT", filled=60), order(21, "SELL", 100, parent=20)])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        await asyncio.sleep(0.03)
        server.on_place = answer
        del server.orders[(1, 20)]
        server.ib.wrapper.orderStatus(20, "Cancelled", 60, 40, 0, 9120, 0, 0, 1, "")
        assert await until(lambda: "#21" in phone(desk) and "100" in phone(desk) and "60" in phone(desk)), phone(desk)

    _run(go())


def test_a_refused_change_is_not_a_confirmed_cancel():
    """Drag the stop, then Flatten. IB refuses the drag first and still works the stop until it takes the cancel."""
    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 100)])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        await asyncio.sleep(0.03)
        server.on_place = "silent"
        await broker.send(Plan(modifies=[Modify("11", stop_price=17.5)]))
        out = asyncio.ensure_future(broker.send(Plan(cancel="symbol", intents=[Intent("RKLB", "SELL", 100, "MKT")])))
        await asyncio.sleep(0.02)
        assert server.cancelled == [11]
        server.ib.wrapper.error(11, 201, "Order rejected", "")
        await asyncio.sleep(0.05)
        assert len(server.sent) == 1, "nothing is sold while the old stop may still fill"
        server.ib.wrapper.orderStatus(11, "Cancelled", 0, 100, 0, 9111, 0, 0, 1, "")
        await out
        assert len(server.sent) == 2

    _run(go())


def test_an_order_placed_by_hand_under_the_desks_client_id_is_not_the_desks():
    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 60), order(-5, "SELL", 40)])
        _, broker = await restart(server)
        await broker.read_account()
        assert [int(trade.order.orderId) for trade in broker._open_trades()] == [11]

    _run(go())


@pytest.mark.parametrize("gone", [False, True])
def test_a_holding_missing_from_the_list_stays_until_ib_shows_it_again(gone):
    async def go():
        server = Server({"RKLB": 100}, [])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        await asyncio.sleep(0.03)
        asked = []

        def short():
            asked.append(1)
            if len(asked) > 1 and not gone:
                server.row("RKLB", 100)
            server.ib.wrapper.positionEnd()

        server.ib.client.reqPositions = lambda: server._soon(short)
        await broker._share_list(1)
        assert broker.counts.missing("RKLB") and not broker.counts.trusted("RKLB")
        await broker._share_list(1)
        assert broker.counts.trusted("RKLB") is not gone and "RKLB" in broker.book.positions

    _run(go())


# Found by the third review.


@pytest.mark.parametrize("code", [135, 136, 999])
@pytest.mark.parametrize("gone", [True, False])
def test_an_odd_answer_to_a_cancel_is_checked_and_does_not_block_exits_for_long(code, gone, monkeypatch):
    monkeypatch.setattr(ib_client, "TOO_LATE_SECONDS", 0.5)
    monkeypatch.setattr(ib_client, "AGREE_AGAIN_SECONDS", 0.2)

    async def go():
        server = Server({"RKLB": 100}, [order(11, "SELL", 100)])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        await asyncio.sleep(0.03)
        if gone:
            server.ib.client.cancelOrder = lambda number, *_: (server.orders.pop((1, number), None), server._soon(
                lambda: server.ib.wrapper.error(number, code, "no such order", "")))
        else:
            server.ib.client.cancelOrder = lambda number, *_: server._soon(lambda: server.ib.wrapper.error(number, 999, "?", ""))
        plan = Plan(cancel="symbol", intents=[Intent("RKLB", "SELL", 100, "MKT")])
        if gone:
            if code != 999:
                # It may have filled just before, so the first press is refused.
                with pytest.raises(DeskError, match="#11 may just have filled"):
                    await broker.send(plan)
                assert server.sent == [] and await until(lambda: not broker.unsure(), 2)
            await broker.send(plan)
            assert len(server.sent) == 1
        else:
            with pytest.raises(DeskError, match="not confirmed"):
                await broker.send(plan)
            assert server.sent == []

    _run(go())


def test_a_list_nobody_collected_does_not_spoil_the_next(monkeypatch):
    monkeypatch.setattr(ib_client, "READ_GIVE_UP_SECONDS", 0.1)

    async def go():
        server = Server({"RKLB": 100}, [])
        desk, broker = await restart(server)
        desk._stop_task.cancel()
        await asyncio.sleep(0.03)
        server.ib.client.reqPositions = lambda: asyncio.get_running_loop().call_later(0.25, server._positions)
        assert await broker.read_account() is None
        await asyncio.sleep(0.4)  # the answer lands, and nobody waits for it
        broker._catch_up()
        server.ib.client.reqPositions = lambda: server._soon(server._positions)
        assert await broker.read_account() is not None

    _run(go())
