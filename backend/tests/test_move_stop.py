"""Moving a stop changes the order at IB in place: same number, never a moment without it.

Fakes only. IB is the one from test_stop_check, on ib_async's real wrapper."""

import asyncio

import pytest
from ib_async import Execution

from app.book import Position
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import Modify, Plan
from app.ib import client as ib_client
from tests.test_stop_check import Server, _run, order, page, phone, quick, restart, until  # noqa: F401


class Market(Server):
    """Takes new orders, changes and cancels. Writes down the fewest shares that stops ever covered."""

    def __init__(self, held, orders):
        super().__init__(held, orders)
        self.refuse = {}  # order id: error code
        self.silent = set()
        self.keep = set()  # cancels IB never confirms
        self.on_change = None
        self.log = []
        self.low = self.covered()
        self.high = self.covered()

    def new_link(self):
        super().new_link()
        self.next = 100
        client = self.ib.client
        client.cancelOrder = self._cancel

        def number():
            self.next += 1
            return self.next

        client.getReqId = number

    def live(self):
        return {key: row for key, row in self.orders.items() if row["status"] not in {"Cancelled", "Filled"}}

    def covered(self):
        total = 0
        for (client, _), row in self.live().items():
            item = row["order"]
            parent = self.orders.get((client, item.parentId))
            waiting = parent is not None and parent["filled"] <= 0 and parent["status"] not in {"Cancelled", "Filled"}
            if item.action == "SELL" and item.orderType in {"STP", "STP LMT"} and not waiting:
                total += item.totalQuantity - row["filled"]
        return total

    def note(self):
        self.low, self.high = min(self.low, self.covered()), max(self.high, self.covered())

    def _place(self, order_id, contract, placed):
        self.sent.append((order_id, placed.totalQuantity))
        self.log.append(("change" if (1, order_id) in self.orders else "new", order_id, placed.totalQuantity, placed.auxPrice))
        if self.on_change:
            self.on_change(order_id)
        row = self.orders.get((1, order_id))
        if order_id in self.silent:
            return
        if order_id in self.refuse:
            self._soon(lambda: self.ib.wrapper.error(order_id, self.refuse[order_id], "IB says no", ""))
            return
        if row is None:
            row = order(order_id, placed.action, placed.totalQuantity, placed.orderType, parent=placed.parentId, stop=placed.auxPrice, symbol=contract.symbol)
            row["order"].lmtPrice = placed.lmtPrice
            self.orders[(1, order_id)] = row
        else:
            for name in ("totalQuantity", "auxPrice", "lmtPrice"):
                setattr(row["order"], name, getattr(placed, name))
        self.note()
        self._soon(lambda: self.tell(row))

    def _cancel(self, order_id, *_):
        self.cancelled.append(order_id)
        self.log.append(("cancel", order_id))
        if order_id in self.keep:
            return
        for (client, number), row in list(self.live().items()):
            parent = self.orders.get((1, order_id))
            if client == 1 and (number == order_id or row["order"].parentId == order_id and parent is not None and parent["filled"] <= 0):
                row["status"] = "Cancelled"
                self._soon(lambda row=row: self.finish(row))
        self.note()

    def finish(self, row):
        number = row["order"].orderId
        self.orders.pop((1, number), None)
        self.ib.wrapper.orderStatus(number, "Cancelled", row["filled"], 0, 0, row["order"].permId, 0, 0, 1, "")

    def stops(self):
        return {number: (int(row["order"].totalQuantity), row["order"].auxPrice)
                for (client, number), row in self.live().items() if client == 1 and row["order"].action == "SELL" and row["order"].orderType != "LMT"}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ib_client, "MOVE_WAIT_SECONDS", 0.15, raising=False)
    monkeypatch.setattr(ib_client, "MOVE_SECONDS", 0.6, raising=False)
    monkeypatch.setattr(ib_client, "AGREE_SECONDS", 0.4)
    monkeypatch.setattr(ib_client, "AGREE_AGAIN_SECONDS", 0.4)
    monkeypatch.setattr(ib_client, "TOO_LATE_SECONDS", 0.8)
    monkeypatch.setattr(ib_client, "DRAG_SECONDS", 0.05)
    monkeypatch.setattr(ib_client, "AGREE_PAUSE_SECONDS", 0.03)
    monkeypatch.setattr(ib_client, "CANCEL_WAIT_SECONDS", 0.15)
    monkeypatch.setattr(ib_client, "LIVE_LOOK_SECONDS", 0.02)


async def start(held, orders, **others):
    server = Market({**({"RKLB": held} if held else {}), **others}, orders)
    desk, broker = await restart(server)
    desk._stop_task.cancel()  # the check after a reconnect has its own tests
    await asyncio.sleep(0.03)
    broker.quote_ts["RKLB"] = ib_client.time.monotonic()
    broker.beat_fails = 0
    server.low = server.high = server.covered()
    server.next = 100  # the first order of a test is number 101, whatever the connect asked for
    return server, desk, broker


_ids = iter(range(10**6))


async def press(desk, action, **more):
    return await desk.submit({"type": "order", "id": f"k{next(_ids)}", "action": action, **more})


# The stop keys. The day's low is 17, so "stop at low" goes to 16.99. The last price is 18.01.


@pytest.mark.parametrize("held,stops,want", [
    (100, [order(11, "SELL", 100, stop=16)], {11: (100, 16.99)}),
    (100, [order(11, "SELL", 60, stop=16)], {11: (100, 16.99)}),
    (40, [order(11, "SELL", 100, stop=16)], {11: (40, 16.99)}),
    (150, [order(11, "SELL", 100, stop=16), order(12, "SELL", 50, stop=15)], {11: (100, 16.99), 12: (50, 16.99)}),
    (170, [order(11, "SELL", 100, stop=16), order(12, "SELL", 50, stop=15)], {11: (120, 16.99), 12: (50, 16.99)}),
    (120, [order(11, "SELL", 100, stop=16), order(12, "SELL", 50, stop=15)], {11: (100, 16.99), 12: (20, 16.99)}),
    (100, [order(11, "SELL", 100, stop=16), order(12, "SELL", 50, stop=15)], {11: (100, 16.99)}),
    (100, [order(11, "SELL", 100, parent=5, stop=16)], {11: (100, 16.99)}),
], ids=["same size", "too small", "too large", "two stops", "two, too small", "two, too large", "one too many", "attached to an old buy"])
def test_a_stop_key_moves_the_stop_and_keeps_its_number(held, stops, want):
    async def go():
        server, desk, _ = await start(held, stops)
        before = min(held, server.covered())
        await press(desk, "stop_lod")
        await asyncio.sleep(0.03)
        assert server.stops() == want
        assert server.low >= before, "never less protected than before the key"
        assert not [line for line in server.log if line[0] == "new"]
        assert phone(desk) == ""

    _run(go())


def test_a_stop_key_without_a_stop_places_one():
    async def go():
        server, desk, _ = await start(100, [])
        await press(desk, "stop_lod")
        assert server.stops() == {101: (100, 16.99)}

    _run(go())


def test_a_stop_limit_keeps_its_gap():
    async def go():
        row = order(11, "SELL", 100, "STP LMT", stop=16)
        row["order"].lmtPrice = 15.8
        server, desk, _ = await start(100, [row])
        await press(desk, "stop_lod")
        assert (server.orders[(1, 11)]["order"].auxPrice, server.orders[(1, 11)]["order"].lmtPrice) == (16.99, 16.79)

    _run(go())


def test_other_orders_go_only_after_the_stop_has_moved():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        await press(desk, "stop_lod")
        assert [line[:2] for line in server.log] == [("change", 11), ("cancel", 12), ("change", 11)]
        assert server.stops() == {11: (100, 16.99)} and server.high <= 100

    _run(go())


def test_a_working_buy_that_filled_in_part_is_counted_again():
    """Its own stop is live for the part that filled, and is cut when the rest is cancelled."""
    async def go():
        server, desk, broker = await start(120, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT", filled=20),
                                                 order(21, "SELL", 50, parent=20, stop=16)])
        await press(desk, "stop_lod")
        await asyncio.sleep(0.03)
        assert sum(size for size, _ in server.stops().values()) == 120
        assert {price for _, price in server.stops().values()} == {16.99}
        assert 20 in server.cancelled and 11 not in server.cancelled and 21 not in server.cancelled

    _run(go())


# IB says no.


@pytest.mark.parametrize("code", [201, 110, 321, 2102, "silent"])
def test_a_refused_move_keeps_the_old_stop_and_says_so(code):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16), order(12, "SELL", 5, "LMT")])
        if code == "silent":
            server.silent.add(11)
        else:
            server.refuse[11] = code
        with pytest.raises(DeskError, match="old stop"):
            await press(desk, "stop_lod")
        await asyncio.sleep(0.05)
        assert server.stops() == {11: (100, 16)} and server.cancelled == [] and server.low == 100
        assert [(o.id, o.qty, o.stop_price) for o in broker.book.orders if o.order_type == "STP"] == [("11", 100, 16)]
        assert "#11" in phone(desk) and "#11" in page(desk)
        # The next try works and clears the notice.
        server.refuse.clear(), server.silent.clear()
        await press(desk, "stop_lod")
        assert server.stops() == {11: (100, 16.99)} and page(desk) == ""

    _run(go())


def test_one_of_two_refused_names_the_one_that_did_not_move():
    async def go():
        server, desk, _ = await start(150, [order(11, "SELL", 100, stop=16), order(12, "SELL", 50, stop=15)])
        server.refuse[12] = 201
        with pytest.raises(DeskError, match="#12.*old stop"):
            await press(desk, "stop_lod")
        assert server.stops() == {11: (100, 16.99), 12: (50, 15)} and server.low == 150

    _run(go())


def test_a_late_yes_is_taken():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        row = server.orders[(1, 11)]
        server.silent.add(11)

        def later():
            row["order"].auxPrice = 16.99
            server.tell(row)

        asyncio.get_running_loop().call_later(0.06, later)
        await press(desk, "stop_lod")
        assert broker.book.orders[0].stop_price == 16.99

    _run(go())


def test_a_stop_that_fills_while_it_is_moved_is_reported():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)

        def fill():
            server.orders.pop((1, 11)), server.held.clear()
            server.ib.wrapper.orderStatus(11, "Filled", 100, 0, 16, 9111, 0, 16, 1, "")

        asyncio.get_running_loop().call_later(0.03, fill)
        with pytest.raises(DeskError, match="Filled"):
            await press(desk, "stop_lod")
        assert not [line for line in server.log if line[0] == "new"]

    _run(go())


def test_a_larger_size_refused_after_the_move_is_told():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16)])
        moves = []

        def second(order_id):
            moves.append(order_id)
            if len(moves) == 2:
                server.refuse[11] = 201

        server.on_change = second
        with pytest.raises(DeskError, match="60 of 100"):
            await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16.99)} and "60 of 100" in phone(desk)

    _run(go())


def test_an_unconfirmed_cancel_leaves_the_moved_stop():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        server.keep.add(12)
        with pytest.raises(DeskError, match="not confirmed"):
            await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16.99)}, "not enlarged while the other sell may still fill"

    _run(go())


# The link goes at each step.


@pytest.mark.parametrize("step", [1, 2])
@pytest.mark.parametrize("arrived", [True, False])
def test_a_drop_or_crash_at_any_change_leaves_every_share_covered(step, arrived):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, stop=15)])
        server.held["RKLB"] = 100
        moves = []

        def drop(order_id):
            moves.append(order_id)
            if len(moves) == step:
                server.up = False
                server.answer = {"positions": False, "orders": False}
                if not arrived:
                    server.silent.add(order_id)

        server.on_change = drop
        with pytest.raises(DeskError):
            await press(desk, "stop_lod")
        assert server.low == 100 and set(server.stops()) == {11, 12} and server.cancelled == []
        # The next start finds a normal book and needs nothing from the last one.
        broker.close()
        server.on_change, server.up, server.answer = None, True, {"positions": True, "orders": True}
        server.silent.clear()
        server.new_link()
        desk, _ = await restart(server)
        desk._stop_task.cancel()
        await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16.99), 12: (40, 16.99)}

    _run(go())


@pytest.mark.parametrize("missing", ["positions", "orders"])
def test_without_the_full_lists_nothing_is_sent(missing):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 5, "LMT")])
        server.answer[missing] = False
        with pytest.raises(DeskError, match="full list"):
            await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16)} and server.sent == [] and server.cancelled == []

    _run(go())


def test_a_silent_ib_does_not_hold_up_an_exit_for_long():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        server.answer = {"positions": False, "orders": False}
        server.silent.add(11)
        begun = ib_client.time.perf_counter()
        with pytest.raises(DeskError):
            await press(desk, "stop_lod")
        assert ib_client.time.perf_counter() - begun < 0.9

    _run(go())


# Stops placed outside the desk.


def test_an_outside_stop_is_counted_and_left_alone():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(11, "SELL", 40, client=7, stop=15)])
        reply = await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16.99)}
        assert server.orders[(7, 11)]["order"].auxPrice == 15 and server.high == 100
        assert "outside the desk" in reply["message"]

    _run(go())


def test_an_outside_stop_that_covers_everything_is_never_doubled():
    async def go():
        server, desk, _ = await start(100, [order(5, "SELL", 100, client=7, stop=15)])
        with pytest.raises(DeskError, match="outside the desk"):
            await press(desk, "stop_lod")
        assert server.sent == []

    _run(go())


def test_a_buy_adds_its_own_stop_and_leaves_an_outside_one():
    async def go():
        server, desk, _ = await start(100, [order(5, "SELL", 100, client=7, stop=15)])
        await press(desk, "buy_10")
        assert [line[0] for line in server.log] == ["new", "new"]
        assert server.covered() == 100, "the new stop waits for its buy"

    _run(go())


# Buys that move the stop of the shares already held.


def test_an_add_moves_the_old_stop_then_buys():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        await press(desk, "buy_10")
        assert [line[:2] for line in server.log] == [("change", 11), ("new", 101), ("new", 102)]
        buy, stop = server.orders[(1, 101)]["order"], server.orders[(1, 102)]["order"]
        assert stop.parentId == 101 and stop.totalQuantity == buy.totalQuantity
        assert server.stops()[11] == (100, stop.auxPrice) and server.low == 100

    _run(go())


@pytest.mark.parametrize("trouble", ["refused", "silent", "no list", "cancel not confirmed"])
def test_nothing_is_bought_when_the_old_stop_did_not_move(trouble):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16), order(12, "SELL", 5, "LMT")])
        if trouble == "refused":
            server.refuse[11] = 201
        elif trouble == "silent":
            server.silent.add(11)
        elif trouble == "no list":
            server.answer["orders"] = False
        else:
            server.keep.add(12)
        with pytest.raises(DeskError):
            await press(desk, "buy_10")
        assert not [line for line in server.log if line[0] == "new"]
        assert server.low == 100

    _run(go())


# A drag and a trail do not wait, so they tell afterwards.


@pytest.mark.parametrize("code", [201, 2102, "silent"])
def test_a_refused_drag_is_told_and_the_book_shows_the_old_price(code):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        if code == "silent":
            server.silent.add(11)
        else:
            server.refuse[11] = code
        await desk.submit({"type": "modify", "id": "d1", "orderId": "11", "price": 17})
        assert await until(lambda: "#11" in phone(desk) and "#11" in page(desk))
        assert [(o.id, o.stop_price) for o in broker.book.orders] == [("11", 16)]
        assert phone(desk).count("#11") == 1

    _run(go())


def test_a_drag_never_holds_the_order_lock():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        await desk.submit({"type": "modify", "id": "d2", "orderId": "11", "price": 17})
        assert not desk.lock.locked()

    _run(go())


def test_a_stop_on_its_way_out_is_not_moved():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        broker._trades[11].orderStatus.status = "PendingCancel"
        with pytest.raises(DeskError):
            await broker.send(Plan(modifies=[Modify("11", stop_price=17)]))
        assert server.sent == []

    _run(go())


# Demo works the same way.


def test_demo_moves_the_stop_in_place():
    async def go():
        desk = Desk()
        book = desk.fake.book
        book.orders = []
        book.positions["RKLB"] = Position("RKLB", 100, 17.0)
        await press(desk, "stop_lod")
        [first] = book.orders
        first.stop_price -= 1
        first.qty = 60
        await press(desk, "stop_lod")
        [now] = book.orders
        assert now.id == first.id and now.qty == 100

    _run(go())


def test_the_preview_says_move_not_cancel():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        reply = await desk.preview({"kind": "order", "action": "stop_lod", "key": "k"})
        text = " ".join(reply["lines"])
        assert "Move" in text and "11" in text and "Cancel working" not in text

    _run(go())


# Found by rereading the first version.


def _fill_instead_of_cancel(server, number, held):
    """The order fills just before its cancel arrives. IB's share count is late."""
    real = server.ib.client.cancelOrder

    def cancel(order_id, *rest):
        if order_id != number:
            return real(order_id, *rest)
        server.cancelled.append(order_id)
        row = server.orders.pop((1, number))
        server.ib.wrapper.orderStatus(number, "Filled", row["order"].totalQuantity, 0, 18, row["order"].permId, 0, 18, 1, "")
        asyncio.get_running_loop().call_later(0.2, server.held.update, {"RKLB": held})

    server.ib.client.cancelOrder = cancel


def test_a_sell_that_fills_while_it_is_cancelled_never_leads_to_a_larger_stop():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        _fill_instead_of_cancel(server, 12, 60)
        await press(desk, "stop_lod")
        await asyncio.sleep(0.03)
        assert server.stops() == {11: (60, 16.99)} and server.high == 60

    _run(go())


def test_a_buy_that_fills_while_it_is_cancelled_keeps_its_own_stop():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT"),
                                            order(21, "SELL", 50, parent=20, stop=16)])
        _fill_instead_of_cancel(server, 20, 150)
        await press(desk, "stop_lod")
        await asyncio.sleep(0.03)
        assert server.stops() == {11: (100, 16.99), 21: (50, 16.99)}, "all 150 shares are covered"

    _run(go())


def test_a_second_press_after_silence_sends_the_move_again():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        for _ in range(2):
            with pytest.raises(DeskError, match="did not confirm"):
                await press(desk, "stop_lod")
        assert len(server.sent) == 2 and broker.book.orders[0].stop_price == 16

    _run(go())


def test_a_drag_and_a_key_together_each_get_their_own_answer():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        await desk.submit({"type": "modify", "id": "d3", "orderId": "11", "price": 17})
        await asyncio.sleep(0)
        server.silent.clear()
        server.refuse[11] = 201
        with pytest.raises(DeskError, match="did not change"):
            await press(desk, "buy_10")
        assert not [line for line in server.log if line[0] == "new"]

    _run(go())


@pytest.mark.parametrize("known", [True, False], ids=["with its execution", "without a word"])
def test_shares_sold_elsewhere_meanwhile_leave_no_leftover_stop(known):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, stop=15), order(13, "SELL", 5, "LMT")])
        real = server.finish

        def finish(row):
            server.held["RKLB"] = 60
            if known:
                server.executions.append((row["contract"], Execution(execId="x1", orderId=4, clientId=0, permId=77, shares=40, cumQty=40, price=18,
                                                                     side="SLD", acctNumber="DU1")))
            real(row)

        server.finish = finish
        if known:
            await press(desk, "stop_lod")
            await asyncio.sleep(0.03)
            assert server.stops() == {11: (60, 16.99)}
        else:
            with pytest.raises(DeskError, match="IBKR reports 60 shares, the desk expected 100"):
                await press(desk, "stop_lod")
            assert server.stops() == {11: (60, 16.99), 12: (40, 16.99)}, "the stops stay until the count is trusted"

    _run(go())


# Flatten and Close all go ahead of a stop key.


EXITS = [("flatten", {}), ("panic", {"confirmed": True})]


async def _exit_during(desk, first, action, more, after=0.05):
    """Press `first`, then the exit a moment later. Returns how long the exit took, and what became of the first."""
    key = asyncio.ensure_future(press(desk, first))
    await asyncio.sleep(after)
    assert not key.done()
    begun = ib_client.time.perf_counter()
    await press(desk, action, **more)
    took = ib_client.time.perf_counter() - begun
    [said] = await asyncio.gather(key, return_exceptions=True)
    return took, said


def _sold(server):
    return [line[2] for line in server.log if line[0] == "new" and server.orders[(1, line[1])]["order"].orderType == "MKT"]


@pytest.mark.parametrize("action,more", EXITS, ids=["flatten", "close all"])
@pytest.mark.parametrize("silence", ["the change", "the lists", "a cancel"])
def test_an_exit_never_waits_behind_a_stop_key(action, more, silence, monkeypatch):
    monkeypatch.setattr(ib_client, "MOVE_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(ib_client, "MOVE_SECONDS", 3.5)

    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        if silence == "the change":
            server.silent.add(11)
        elif silence == "the lists":
            server.answer["orders"] = False
        else:
            server.keep.add(12)
            asyncio.get_running_loop().call_later(0.12, lambda: (server.keep.clear(), server._cancel(12)))
        took, said = await _exit_during(desk, "stop_lod", action, more)
        assert took < 0.3, took
        assert isinstance(said, DeskError) and "Flatten or Close all" in said.message
        await asyncio.sleep(0.05)
        assert _sold(server) == [100] and server.stops().keys() <= {101, 102}, server.log
        assert "not moved" not in phone(desk) and "did not" not in phone(desk)

    _run(go())


@pytest.mark.parametrize("action,more", EXITS, ids=["flatten", "close all"])
def test_an_exit_stops_a_buy_that_waits_for_its_stop(action, more):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        took, said = await _exit_during(desk, "buy_10", action, more)
        assert "buy was not sent" in said.message
        await asyncio.sleep(0.05)
        assert _sold(server) == [100]
        assert not [row for row in server.orders.values() if row["order"].action == "BUY"]

    _run(go())


def test_an_exit_passes_every_stop_key_in_the_queue():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        keys = [asyncio.ensure_future(press(desk, action)) for action in ("stop_lod", "buy_10", "stop_lod")]
        await asyncio.sleep(0.04)
        begun = ib_client.time.perf_counter()
        await press(desk, "flatten")
        assert ib_client.time.perf_counter() - begun < 0.12
        said = await asyncio.gather(*keys, return_exceptions=True)
        assert all(isinstance(item, DeskError) for item in said) and _sold(server) == [100]

    _run(go())


def test_an_unconfirmed_close_all_does_not_stop_the_key():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        row = server.orders[(1, 11)]
        server.silent.add(11)

        def yes():
            row["order"].auxPrice = 16.99
            server.tell(row)

        asyncio.get_running_loop().call_later(0.1, yes)
        key = asyncio.ensure_future(press(desk, "stop_lod"))
        await asyncio.sleep(0.03)
        with pytest.raises(DeskError, match="confirm"):
            await press(desk, "panic")
        assert (await key)["ok"]

    _run(go())


def test_the_other_symbols_stop_is_still_followed_after_an_exit():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)], ABC=50)
        broker.book.quotes["ABC"] = broker.book.quotes["RKLB"]
        server.silent.add(11)
        key = asyncio.ensure_future(press(desk, "stop_lod"))
        await asyncio.sleep(0.04)
        broker.book.symbol = "ABC"
        await press(desk, "flatten")
        [said] = await asyncio.gather(key, return_exceptions=True)
        assert isinstance(said, DeskError) and _sold(server) == [50] and server.cancelled == []
        server.ib.wrapper.error(11, 201, "IB says no", "")
        assert await until(lambda: "#11" in phone(desk) and "old stop" in phone(desk))
        assert next(o for o in broker.book.orders if o.id == "11").stop_price == 16

    _run(go())


def test_a_refused_change_is_not_taken_for_a_confirmed_cancel():
    """The stop still works at IBKR until its cancel is confirmed. A market sell next to it could go short."""
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        server.keep.add(11)
        loop = asyncio.get_running_loop()
        sold_early = []

        def refuse():
            server.ib.wrapper.error(11, 201, "IB says no", "")
            loop.call_later(0.04, lambda: sold_early.extend(_sold(server)))
            loop.call_later(0.06, lambda: (server.keep.clear(), server._cancel(11)))

        loop.call_later(0.08, refuse)
        await _exit_during(desk, "stop_lod", "flatten", {}, after=0.04)
        assert sold_early == [] and _sold(server) == [100]

    _run(go())


# After silence the desk reads the real stop instead of guessing.


@pytest.mark.parametrize("moved", [True, False])
@pytest.mark.parametrize("how", ["key", "drag"])
def test_after_silence_the_real_stop_is_looked_up_and_told(moved, how, monkeypatch):
    monkeypatch.setattr(ib_client, "READ_GIVE_UP_SECONDS", 0.2)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        row = server.orders[(1, 11)]
        server.silent.add(11)
        server.on_change = lambda _number: server.answer.update(orders=False)
        if how == "key":
            with pytest.raises(DeskError):
                await press(desk, "stop_lod")
        else:
            await desk.submit({"type": "modify", "id": "s1", "orderId": "11", "price": 16.99})
            assert await until(lambda: "did not confirm" in phone(desk))
        if moved:
            row["order"].auxPrice = 16.99
        server.answer["orders"] = True
        want = 16.99 if moved else 16
        assert await until(lambda: f"#11 is at {want:g} at IBKR" in phone(desk)), phone(desk)
        assert broker.book.orders[0].stop_price == want
        assert ("#11" in page(desk)) is not moved

    _run(go())


# Found by the second review.


def _fills(server, number, qty, client=1):
    """IB fills shares of an order and streams the new share count."""
    row = server.orders[(client, number)]
    row["filled"] += qty
    item = row["order"]
    left = item.totalQuantity - row["filled"]
    row["status"] = "Submitted" if left else "Filled"
    if not left:
        server.orders.pop((client, number))
    server.held["RKLB"] = server.held.get("RKLB", 0) + (qty if item.action == "BUY" else -qty)
    server.ib.wrapper.orderStatus(number, row["status"], row["filled"], left, 18, item.permId, item.parentId, 18, client, "")
    server.row("RKLB", server.held["RKLB"])
    server.note()


def _once(call):
    done = []

    def hook(*_):
        if not done:
            done.append(1)
            asyncio.get_running_loop().call_soon(call)

    return hook


@pytest.mark.parametrize("action", ["stop_lod", "buy_10"])
def test_a_sell_that_fills_while_the_stop_moves_is_counted(action):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        server.on_change = _once(lambda: _fills(server, 12, 40))
        await press(desk, action)
        await asyncio.sleep(0.03)
        assert server.stops()[11][0] == 60 and server.high <= 60

    _run(go())


@pytest.mark.parametrize("already", [0, 20])
def test_a_buy_that_fills_while_the_stop_moves_is_covered_all_the_time(already):
    async def go():
        server, desk, _ = await start(100 + already, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT", filled=already),
                                                      order(21, "SELL", 50, parent=20, stop=16)])
        server.on_change = _once(lambda: _fills(server, 20, 50 - already))
        await press(desk, "stop_lod")
        await asyncio.sleep(0.03)
        assert server.stops() == {11: (100, 16.99), 21: (50, 16.99)} and 21 not in server.cancelled

    _run(go())


@pytest.mark.parametrize("client", [1, 7])
def test_a_sell_that_fills_between_the_two_lists_is_counted(client):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT", client=client)])
        server.before_orders = lambda _n: (client, 12) in server.orders and _fills(server, 12, 40, client)
        await press(desk, "stop_lod")
        await asyncio.sleep(0.03)
        assert server.stops() == {11: (60, 16.99)}

    _run(go())


@pytest.mark.parametrize("action", ["stop_lod", "buy_10"])
@pytest.mark.parametrize("qty", [40, 100])
def test_a_stop_that_fills_while_others_are_cancelled_ends_the_key(action, qty):
    async def go():
        server, desk, _ = await start(140, [order(11, "SELL", 100, stop=16), order(12, "SELL", 5, "LMT")])
        real = server.finish

        def finish(row):
            _fills(server, 11, qty)
            real(row)

        server.finish = finish
        with pytest.raises(DeskError, match=f"filled {qty} shares"):
            await press(desk, action)
        assert not [line for line in server.log if line[0] == "new"] and "#11" in phone(desk)

    _run(go())


def test_the_watchdog_counts_only_what_a_part_filled_stop_has_left():
    from app.book import uncovered

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        _fills(server, 11, 40)
        assert uncovered(broker.book, "RKLB") == 0
        server.held["RKLB"] = 90
        server.row("RKLB", 90)
        assert uncovered(broker.book, "RKLB") == 30

    _run(go())


@pytest.mark.parametrize("how", ["buy_10", "drag"])
def test_a_refusal_after_the_new_price_was_shown_still_counts(how):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        row = server.orders[(1, 11)]
        server.silent.add(11)

        def show_then_refuse():
            row["order"].auxPrice = broker._trades[11].order.auxPrice
            server.tell(row)
            row["order"].auxPrice = 16
            server.ib.wrapper.error(11, 201, "IB says no", "")

        server.on_change = _once(show_then_refuse)
        if how == "drag":
            await desk.submit({"type": "modify", "id": "e1", "orderId": "11", "price": 17})
        else:
            with pytest.raises(DeskError, match="did not change.*not sent"):
                await press(desk, how)
        assert await until(lambda: "did not change" in phone(desk) and "#11 is at 16 at IBKR" in phone(desk)), phone(desk)
        assert not [line for line in server.log if line[0] == "new"] and broker.book.orders[0].stop_price == 16

    _run(go())


@pytest.mark.parametrize("moved", [True, False])
@pytest.mark.parametrize("how", ["key", "drag"])
def test_a_link_lost_before_the_answer_is_told_and_looked_up(moved, how):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        broker.want = False  # no reconnect of its own in this test
        server.silent.add(11)

        def drop():
            server.up = False
            server.ib.disconnectedEvent.emit()

        server.on_change = _once(drop)
        if how == "key":
            with pytest.raises(DeskError, match="link to IBKR dropped"):
                await press(desk, "stop_lod")
        else:
            await desk.submit({"type": "modify", "id": "l1", "orderId": "11", "price": 16.99})
            assert await until(lambda: "link to IBKR dropped" in phone(desk))
        if moved:
            server.orders[(1, 11)]["order"].auxPrice = 16.99
        server.up = True
        await server.ib.reqOpenOrdersAsync()
        await broker.sync()
        assert f"#11 is at {16.99 if moved else 16:g} at IBKR" in phone(desk)
        assert ("#11" in page(desk)) is not moved

    _run(go())


def test_no_new_stop_without_the_order_list():
    """A stop placed elsewhere may be there."""
    async def go():
        server, desk, _ = await start(100, [order(5, "SELL", 100, client=7, stop=15)])
        server.answer["orders"] = False
        with pytest.raises(DeskError, match="full list"):
            await press(desk, "stop_lod")
        assert server.sent == []

    _run(go())


@pytest.mark.parametrize("outside,want", [(100, None), (60, 40), (0, 100)])
def test_a_trail_covers_only_what_no_other_order_sells(outside, want):
    from app.trail import make_trail

    async def go():
        rows = [order(5, "SELL", outside, client=7, stop=15)] if outside else []
        server, desk, broker = await start(100, rows)
        desk.trails["RKLB"] = make_trail("RKLB", "vwap", 22, 0)
        desk._vwap_live = lambda: True
        broker.book.quotes["RKLB"].vwap = 17.5
        await desk.trail_once()
        assert [size for size, _ in server.stops().values()] == ([want] if want else [])
        assert server.covered() == 100

    _run(go())


def test_an_opening_range_buy_leaves_an_outside_stop_alone():
    async def go():
        server, desk, broker = await start(100, [order(5, "SELL", 100, client=7, stop=15)])

        async def nothing(*_):
            pass

        broker.ensure_opening_range = nothing
        broker.book.or_high = {1: 18.5, 5: 18.5}
        await press(desk, "buy_orh_1")
        assert [line[0] for line in server.log] == ["new", "new"] and server.covered() == 100

    _run(go())


def test_a_filled_order_blocks_sizes_until_its_fill_shows():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 60, stop=16), order(12, "SELL", 40, "LMT")])
        server.keep.add(12)
        real = server.ib.client.cancelOrder

        def cancel(number, *rest):
            real(number, *rest)
            server._soon(lambda: server.ib.wrapper.error(number, 10148, "can not be cancelled, state: Filled", ""))

        server.ib.client.cancelOrder = cancel
        with pytest.raises(DeskError, match="#12 may just have filled"):
            await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16.99)}
        assert broker.can_accept("RKLB"), "never blocked for good"
        _fills(server, 12, 40)
        assert not broker.unsure()
        await press(desk, "stop_lod")
        assert server.stops() == {11: (60, 16.99)}

    _run(go())


def test_a_stop_that_is_gone_is_never_called_still_there():
    async def go():
        server, desk, _ = await start(150, [order(11, "SELL", 100, stop=16), order(12, "SELL", 50, stop=15)])
        server.silent.add(11)
        server.on_change = _once(lambda: _fills(server, 11, 100))
        with pytest.raises(DeskError, match="#11 was not moved: it is Filled") as told:
            await press(desk, "stop_lod")
        assert "still there" not in told.value.message

    _run(go())


# Found by the third review.


class _Tab:
    """A browser tab on the desk's real socket handler."""

    headers = {}

    def __init__(self):
        self.inbox, self.acks = asyncio.Queue(), {}

    async def accept(self):
        pass

    async def send_json(self, data):
        if data.get("type") == "ack":
            self.acks[data["id"]] = data

    async def send_text(self, _text):
        pass

    async def receive_text(self):
        item = await self.inbox.get()
        if isinstance(item, Exception):
            raise item
        return item

    def press(self, number, action, **more):
        import json
        self.inbox.put_nowait(json.dumps({"type": "order", "id": number, "action": action, "symbol": "RKLB", **more}))


async def _tab(desk, monkeypatch):
    from app import main

    async def payload(*_):
        return "{}"

    monkeypatch.setattr(main, "desk", desk)
    monkeypatch.setattr(desk.news, "payload_json", payload)
    tab = _Tab()
    task = asyncio.create_task(main.socket(tab))
    await asyncio.sleep(0.03)
    return tab, task


@pytest.mark.parametrize("first", ["stop_lod", "buy_10"])
@pytest.mark.parametrize("action,more", EXITS, ids=["flatten", "close all"])
def test_an_exit_from_the_same_tab_does_not_wait_either(first, action, more, monkeypatch):
    monkeypatch.setattr(ib_client, "MOVE_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(ib_client, "MOVE_SECONDS", 3.5)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        server.answer["orders"] = False
        tab, task = await _tab(desk, monkeypatch)
        broker.quote_ts["RKLB"] = ib_client.time.monotonic()
        tab.press("a", first)
        await asyncio.sleep(0.05)
        tab.press("b", first)
        tab.press("c", action, **more)
        assert await until(lambda: "c" in tab.acks, 0.4), tab.acks
        assert tab.acks["c"]["ok"] and not tab.acks["a"]["ok"] and not tab.acks["b"]["ok"]
        assert _sold(server) == [100] and not [r for r in server.orders.values() if r["order"].action == "BUY"]
        assert not broker._exits and not desk.lock.locked()
        task.cancel()

    _run(go())


def test_messages_of_a_tab_keep_their_order_and_a_closed_tab_starts_only_exits(monkeypatch):
    from fastapi import WebSocketDisconnect

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        seen = []

        async def submit(msg):
            seen.append(msg["id"])
            await asyncio.sleep(0.03)
            return {"ok": True, "message": "Sent"}

        monkeypatch.setattr(desk, "submit", submit)
        tab, task = await _tab(desk, monkeypatch)
        for number in ("a", "b", "c"):
            tab.press(number, "stop_lod")
        assert await until(lambda: len(tab.acks) == 3) and seen == ["a", "b", "c"]
        tab.press("d", "stop_lod")
        tab.press("f", "stop_lod")
        tab.press("e", "flatten")
        await asyncio.sleep(0)
        tab.inbox.put_nowait(WebSocketDisconnect(1006))
        await asyncio.wait_for(task, 1)
        assert "d" in seen and "e" in seen and "f" not in seen and not broker._exits

    _run(go())


@pytest.mark.parametrize("second,more", EXITS, ids=["flatten", "close all"])
@pytest.mark.parametrize("told", ["status", "status and execution"])
def test_a_second_exit_never_sells_twice_when_the_share_count_is_late(second, more, told):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        await press(desk, "flatten")
        number = next(i for (_, i), row in server.orders.items() if row["order"].orderType == "MKT")
        row = server.orders.pop((1, number))
        if told != "status":
            from ib_async import Execution
            server.ib.wrapper.execDetails(-1, row["contract"], Execution(
                execId="e1", orderId=number, clientId=1, permId=row["order"].permId, shares=100, cumQty=100, price=18, side="SLD", acctNumber="DU1"))
        server.ib.wrapper.orderStatus(number, "Filled", 100, 0, 18, row["order"].permId, 0, 18, 1, "")
        with pytest.raises(DeskError):  # the list still says 100
            await press(desk, second, **more)
        assert len([line for line in server.log if line[0] == "new"]) == 1

    _run(go())


def test_flatten_right_after_the_count_arrived_still_sells_the_rest():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 40, stop=16)])
        _fills(server, 11, 40)
        await press(desk, "flatten")
        assert _sold(server) == [60]

    _run(go())


def test_flatten_sells_shares_a_buy_brought_at_the_last_moment():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16), order(20, "BUY", 10, "LMT"), order(21, "SELL", 10, parent=20, stop=16)])
        real, done = server.ib.client.cancelOrder, []

        def cancel(number, *rest):
            if not done:
                done.append(1)
                _fills(server, 20, 10)
            real(number, *rest)

        server.ib.client.cancelOrder = cancel
        await press(desk, "flatten")
        assert _sold(server) == [110]

    _run(go())


@pytest.mark.parametrize("how", ["manual", "trail"])
def test_a_new_stop_is_not_held_up_by_a_buy_that_keeps_filling(how, monkeypatch):
    from app.trail import make_trail

    async def go():
        server, desk, broker = await start(100, [order(20, "BUY", 500, "LMT")])

        async def print_fills():
            while (1, 20) in server.orders:
                _fills(server, 20, 10)
                await asyncio.sleep(0.04)

        fills = asyncio.create_task(print_fills())
        await asyncio.sleep(0.05)
        if how == "manual":
            await desk.submit({"type": "manual", "id": "m1", "side": "SELL", "qty": 100, "orderType": "STP", "price": 17, "symbol": "RKLB"})
        else:
            desk.trails["RKLB"] = make_trail("RKLB", "vwap", 22, 0)
            desk._vwap_live = lambda: True
            broker.book.quotes["RKLB"].vwap = 17.5
            await desk.trail_once()
        fills.cancel()
        assert server.covered() >= 100

    _run(go())


def test_a_trail_that_could_not_place_its_stop_is_told():
    from app.trail import make_trail

    async def go():
        server, desk, broker = await start(100, [])
        server.answer["orders"] = False
        desk.trails["RKLB"] = make_trail("RKLB", "vwap", 22, 0)
        desk._vwap_live = lambda: True
        broker.book.quotes["RKLB"].vwap = 17.5
        await desk.trail_once()
        await desk.trail_once()
        assert phone(desk).count("no RKLB stop was placed") == 1

    _run(go())


def test_a_trail_ib_keeps_refusing_is_told_once():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.refuse[11] = 201
        for step in range(4):
            await broker.send(Plan(modifies=[Modify("11", stop_price=16.5 + step / 10)]))
            await asyncio.sleep(0.12)
        assert phone(desk).count("did not change") == 1

    _run(go())


def test_a_refused_drag_is_told_even_if_the_size_changed_meanwhile():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        await desk.submit({"type": "modify", "id": "z1", "orderId": "11", "price": 17})
        broker._send_change(broker._trades[11], totalQuantity=60)
        server.ib.wrapper.error(11, 201, "IB says no", "")
        assert await until(lambda: "did not change stop #11 to 17" in phone(desk)), phone(desk)
        assert not broker._awaited

    _run(go())


def test_a_refused_size_is_told_as_a_size():
    async def go():
        server, desk, _ = await start(40, [order(11, "SELL", 100, stop=16.99)])
        server.refuse[11] = 201
        with pytest.raises(DeskError, match="to 40 shares at 16.99.*100 shares at 16.99, is still there"):
            await press(desk, "stop_lod")
        await asyncio.sleep(0.1)
        assert "It did" not in phone(desk) or "did not" in phone(desk)

    _run(go())


# Found by the fourth review.


def _filling(server, number, qty, late=0.0):
    """The buy fills just before IB's cancel arrives."""
    real, done = server.ib.client.cancelOrder, []

    def cancel(order_id, *rest):
        if order_id == number and not done:
            done.append(1)
            row = server.orders[(1, number)]
            _fills(server, number, qty)
            if row["filled"] >= row["order"].totalQuantity:
                return
        real(order_id, *rest)

    server.ib.client.cancelOrder = cancel


@pytest.mark.parametrize("key", ["buy_10", "buy_100_lod"])
@pytest.mark.parametrize("qty", [20, 50])
def test_chasing_a_buy_that_fills_never_takes_its_stop(key, qty):
    async def go():
        server, desk, _ = await start(0, [order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=16)])
        _filling(server, 20, qty)
        with pytest.raises(DeskError, match="buy was not sent"):
            await press(desk, key)
        await asyncio.sleep(0.1)
        assert server.held["RKLB"] == qty and server.covered() >= qty
        assert not [line for line in server.log if line[0] == "new"]
        assert "not sent" in phone(desk)

    _run(go())


def test_a_buy_key_right_after_a_fill_the_count_does_not_show_changes_nothing():
    async def go():
        server, desk, _ = await start(0, [order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=16)])
        row = server.orders.pop((1, 20))
        server.ib.wrapper.orderStatus(20, "Filled", 50, 0, 18, row["order"].permId, 0, 18, 1, "")
        with pytest.raises(DeskError, match="the desk expected 50.*buy was not sent"):
            await press(desk, "buy_10")
        assert server.covered() == 50 and server.cancelled == []

    _run(go())


def test_chasing_a_buy_that_did_not_fill_still_works():
    async def go():
        server, desk, _ = await start(0, [order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=16)])
        await press(desk, "buy_10")
        assert {number for _, number in server.live()} == {101, 102}

    _run(go())


def test_a_buy_never_takes_a_stop_that_still_works_although_no_shares_show():
    async def go():
        server, desk, _ = await start(0, [order(30, "SELL", 5, stop=15)])
        with pytest.raises(DeskError, match="stop still works.*buy was not sent.*cancel that stop first"):
            await press(desk, "buy_10")
        assert server.covered() == 5 and server.cancelled == server.sent == []

    _run(go())


@pytest.mark.parametrize("action,more", EXITS, ids=["flatten", "close all"])
def test_an_exit_waiting_in_a_closed_page_is_still_sent(action, more, monkeypatch):
    from fastapi import WebSocketDisconnect

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.silent.add(11)
        tab, task = await _tab(desk, monkeypatch)
        tab.press("a", "stop_lod")
        await asyncio.sleep(0.02)
        tab.press("b", action, **more)
        tab.press("c", "stop_lod")
        tab.inbox.put_nowait(WebSocketDisconnect(1006))
        await asyncio.wait_for(task, 2)
        assert _sold(server) == [100] and not broker._exits
        assert "page lost its link" in phone(desk) and "not sent" in phone(desk)

    _run(go())


def test_a_refused_exit_of_a_closed_page_is_told_on_the_phone(monkeypatch):
    from fastapi import WebSocketDisconnect

    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        server.keep.add(11)
        tab, task = await _tab(desk, monkeypatch)
        tab.press("b", "flatten")
        tab.inbox.put_nowait(WebSocketDisconnect(1006))
        await asyncio.wait_for(task, 2)
        assert _sold(server) == [] and "has not confirmed the old orders" in phone(desk)

    _run(go())


@pytest.mark.parametrize("code", [161, 10148])
def test_an_exit_waits_for_the_fill_behind_too_late_to_cancel(code):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT")])
        real = server.ib.client.cancelOrder

        def cancel(number, *rest):
            if number != 13:
                return real(number, *rest)
            server._soon(lambda: server.ib.wrapper.error(13, code, "too late to cancel", ""))
            asyncio.get_running_loop().call_later(0.06, lambda: _fills(server, 13, 50))

        server.ib.client.cancelOrder = cancel
        try:
            await press(desk, "flatten")
        except DeskError:
            pass
        await asyncio.sleep(0.1)
        assert server.held["RKLB"] == 50 and sum(_sold(server)) <= 50
        assert sum(_sold(server)) + server.covered() == 50

    _run(go())


@pytest.mark.parametrize("state", ["Filled", "", "Cancelled"])
def test_too_late_to_cancel_without_a_fill_restores_a_stop_that_can_not_oversell(state):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16), order(13, "SELL", 50, "LMT")])
        real = server.ib.client.cancelOrder

        def cancel(number, *rest):
            if number != 13:
                return real(number, *rest)
            server._soon(lambda: server.ib.wrapper.error(13, 10148, f"can not be cancelled, state: {state}", ""))

        server.ib.client.cancelOrder = cancel
        if state == "Cancelled":
            await press(desk, "flatten")
            assert _sold(server) == [100]
            return
        with pytest.raises(DeskError, match="#13 may just have filled.*put back: 50 RKLB @ 16"):
            await press(desk, "flatten")
        await asyncio.sleep(0.05)
        assert _sold(server) == [] and server.covered() == 50 and "RKLB" in desk.bare_notices, "50 may be sold, 50 may be bare"
        assert await until(lambda: not broker.unsure(), 2) is (state == ""), "only IBKR's own word Filled waits for the fill or the trader"

    _run(go())


def test_a_link_blip_does_not_forget_a_fill():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT")])
        row = server.orders.pop((1, 13))
        server.ib.wrapper.orderStatus(13, "Filled", 50, 0, 18, row["order"].permId, 0, 18, 1, "")
        server.ib.wrapper.error(-1, 1100, "lost", "")
        server.ib.wrapper.error(-1, 1102, "restored", "")
        assert await until(lambda: broker.ready)
        with pytest.raises(DeskError, match="IBKR reports 100 shares, the desk expected 50"):
            await press(desk, "flatten")
        assert server.covered() == 50
        server.held["RKLB"] = 50
        broker.quote_ts["RKLB"] = ib_client.time.monotonic()
        await press(desk, "flatten")
        assert _sold(server) == [50]

    _run(go())


@pytest.mark.parametrize("arrives", [True, False])
def test_an_exit_waits_for_the_count_of_a_buy_that_just_filled(arrives):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=16)])
        row = server.orders.pop((1, 20))
        server.ib.wrapper.orderStatus(20, "Filled", 50, 0, 18, row["order"].permId, 0, 18, 1, "")
        if arrives:
            asyncio.get_running_loop().call_later(0.12, lambda: server.held.update(RKLB=150))
        if arrives:
            assert (await press(desk, "flatten"))["message"] == "Sent" and _sold(server) == [150]
        else:
            with pytest.raises(DeskError, match="IBKR reports 100 shares, the desk expected 150.*#11 is still active.*Sell in TWS or IBKR Mobile"):
                await press(desk, "flatten")
            assert _sold(server) == [] and server.covered() == 150 and server.cancelled == []

    _run(go())


@pytest.mark.parametrize("trouble", ["no free cash", "no quote"])
@pytest.mark.parametrize("action,more", EXITS, ids=["flatten", "close all"])
def test_an_exit_needs_no_cash_and_no_quote(action, more, trouble):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        if trouble == "no quote":
            broker.book.quotes["RKLB"] = type(broker.book.quotes["RKLB"])(0, 0, 0, 0, 0, 0, 0)
        else:
            broker.book.capital_from_cash, broker.book.cash = True, 0
        await press(desk, action, **more)
        assert _sold(server) == [100]

    _run(go())


def test_a_stop_key_needs_no_cash_and_a_buy_still_does():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        broker.book.capital_from_cash, broker.book.cash = True, 0
        await press(desk, "stop_lod")
        assert server.stops() == {11: (100, 16.99)}
        for key in ("buy_100_lod", "buy_10"):
            with pytest.raises(DeskError, match="no free cash"):
                await press(desk, key)

    _run(go())


def test_the_fill_ledger_counts_stock_only_and_keeps_hand_orders_apart():
    from types import SimpleNamespace as N

    async def go():
        _, _, broker = await start(100, [])

        def fill(number, perm, sec="STK"):
            broker._count_order(N(contract=N(symbol="RKLB", secType=sec), order=N(clientId=0, orderId=number, permId=perm, action="SELL"), orderStatus=N(filled=20)))

        fill(44, 1, "OPT")
        assert broker.counts.expected("RKLB") == 100
        fill(0, 501)
        fill(0, 502)
        fill(0, 502)
        assert broker.counts.expected("RKLB") == 60

    _run(go())


def test_a_holding_missing_from_ibs_list_settles_its_sale():
    async def go():
        server, _, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        row = server.orders.pop((1, 11))
        server.ib.wrapper.orderStatus(11, "Filled", 100, 0, 16, row["order"].permId, 0, 16, 1, "")
        server.held.clear()
        server.ib.wrapper.positions["DU1"].clear()
        assert await broker._share_list(1)
        assert broker.counts.trusted("RKLB") and "RKLB" not in broker.book.positions

    _run(go())


def test_an_exit_never_sells_less_than_ibs_count_on_a_guess():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT")])
        row = server.orders.pop((1, 13))
        server.ib.wrapper.orderStatus(13, "Filled", 50, 0, 18, row["order"].permId, 0, 18, 1, "")
        with pytest.raises(DeskError, match="IBKR reports 100 shares, the desk expected 50"):
            await press(desk, "flatten")
        assert _sold(server) == [] and server.covered() == 50 and server.cancelled == []

    _run(go())


def test_every_key_that_buys_needs_free_cash():
    from app import desk as desk_module
    from app.hotkeys import MOO_ACTIONS, ORH_BUYS, RISK_BUYS

    for key in {"buy", "buy_10", "pyramid", "freeroll", "test_open"} | set(RISK_BUYS) | set(ORH_BUYS) | set(MOO_ACTIONS):
        assert desk_module._is_buy(key), key
