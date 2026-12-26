"""Situations a trading desk meets in normal use, with made-up shares and prices. Fakes only.

A test marked with `todo` describes what the desk must do and does not do yet. It fails today. The mark is
strict: when a fix makes the test pass, the test run fails until the mark is removed."""

import asyncio

import pytest
from ib_async import Execution, StartupFetch

from app import desk as desk_module
from app.book import Quote
from app.errors import DeskError
from app.ib import client as ib_client
from tests.test_move_stop import Market, fast, order, press, start  # noqa: F401
from tests.test_stop_check import _run, page, phone, quick, restart, until  # noqa: F401


def todo(why):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=why)


ALL = todo("F3: the All key does not wait until IB has cancelled the stop")
RESTART = todo("After a reconnect the desk works with a list that IB did not send in full")


def fill(server, number, *parts):
    """IB fills an order, in one or more parts: the execution, the status word and the new share count."""
    row = server.orders[(1, number)]
    placed, symbol, wrapper = row["order"], row["contract"].symbol, server.ib.wrapper
    for shares in parts:
        row["filled"] += shares
        left = placed.totalQuantity - row["filled"]
        server.held[symbol] = server.held.get(symbol, 0) - shares
        wrapper.execDetails(-1, row["contract"], Execution(
            execId=f"{number}.{row['filled']}", orderId=number, clientId=1, permId=placed.permId, shares=shares,
            cumQty=row["filled"], price=18, side="SLD", acctNumber="DU1"))
        row["status"] = "Submitted" if left else "Filled"
        wrapper.orderStatus(number, row["status"], row["filled"], left, 18, placed.permId, 0, 18, 1, "")
        server.row(symbol, server.held[symbol])
    if row["status"] == "Filled":
        del server.orders[(1, number)]
    if not server.held[symbol]:
        del server.held[symbol]


def new_sells(server):
    """Numbers of the sell orders that are not stops, oldest first."""
    return [number for (_, number), row in server.live().items() if row["order"].action == "SELL" and row["order"].orderType in {"LMT", "MKT"}]


# The All key: sell every share at the bid. The stop has to be gone first, or both can sell.


@pytest.mark.parametrize("answer", [pytest.param("late", marks=ALL), pytest.param("never", marks=ALL)])
def test_all_sends_the_sell_only_after_ib_cancelled_the_stop(answer):
    async def go():
        server, desk, _ = await start(80, [order(11, "SELL", 80, stop=16)])
        server.keep.add(11)
        row, stop_was_live = server.orders[(1, 11)], []
        server.on_change = lambda number: stop_was_live.append((1, 11) in server.orders)
        if answer == "late":
            asyncio.get_running_loop().call_later(0.05, server.finish, row)
        try:
            await press(desk, "sell_100")
        except DeskError:
            assert answer == "never"
        await asyncio.sleep(0.1)
        assert stop_was_live == ([False] if answer == "late" else [])

    _run(go())


@ALL
def test_all_never_leaves_you_short_when_the_stop_fills_first():
    async def go():
        server, desk, _ = await start(80, [order(11, "SELL", 80, stop=16)])
        server.keep.add(11)
        asyncio.get_running_loop().call_later(0.05, fill, server, 11, 80)
        try:
            await press(desk, "sell_100")
        except DeskError:
            pass
        await asyncio.sleep(0.1)
        assert new_sells(server) == [], "no shares are left, so this sell would open a short"

    _run(go())


# A sell of part of the position: the shares that stay need a stop, without another key press.


@pytest.mark.parametrize("action,sold,rest", [("sell_33", 13, 27), ("sell_50_last", 20, 20), ("sell_70", 28, 12)])
@pytest.mark.parametrize("parts", [1, 3])
def test_the_rest_keeps_a_stop_after_a_part_sell(action, sold, rest, parts):
    async def go():
        server, desk, broker = await start(40, [order(11, "SELL", 40, stop=16)])
        await press(desk, action)
        [number] = new_sells(server)
        sizes = [sold] if parts == 1 else [1, 4, sold - 5]
        for shares in sizes:
            fill(server, number, shares)
            assert server.covered() == rest <= server.held["RKLB"], "the stop never covers more than is held"
        await asyncio.sleep(0.03)
        assert broker.book.positions["RKLB"].qty == rest
        desk.watch_once(0), desk.watch_once(1000)
        assert "NO protective stop" not in phone(desk)

    _run(go())


# Sells that fill in parts.


@pytest.mark.parametrize("key,confirmed", [("sell_100", False), ("flatten", False), ("panic", True)])
def test_a_full_exit_that_fills_in_parts_ends_at_zero(key, confirmed):
    async def go():
        server, desk, broker = await start(40, [order(11, "SELL", 40, stop=16)])
        await press(desk, key, confirmed=confirmed)
        await asyncio.sleep(0.03)
        [number] = new_sells(server)
        fill(server, number, 25)
        fill(server, number, 15)
        await asyncio.sleep(0.03)
        assert "RKLB" not in broker.book.positions and server.live() == {} and server.held == {}
        with pytest.raises(DeskError, match="No position"):
            await press(desk, "flatten")

    _run(go())


def test_flatten_after_a_stop_filled_in_part_sells_only_the_rest():
    async def go():
        server, desk, _ = await start(40, [order(11, "SELL", 40, stop=16)])
        fill(server, 11, 6)
        await asyncio.sleep(0.03)
        await press(desk, "flatten")
        [number] = new_sells(server)
        assert server.orders[(1, number)]["order"].totalQuantity == 34 and server.stops().get(11) is None

    _run(go())


def test_a_stop_that_fills_in_parts_never_sells_twice():
    async def go():
        server, _, broker = await start(40, [order(11, "SELL", 40, stop=16)])
        fill(server, 11, 6, 34)
        await asyncio.sleep(0.03)
        assert "RKLB" not in broker.book.positions and broker.book.orders == [] and server.log == []

    _run(go())


# The Gateway restarts every night. This is ib_async's own connect: a list that does not come is logged and left
# empty, and the connect still counts as done.


async def gateway_restart(server, desk, broker):
    server.up = False
    broker.want = False  # no reconnect loop: the test makes the one attempt itself
    broker._on_disconnect()
    server.ib.wrapper.reset()
    server.up = True
    link, client, connect = server.ib, server.ib.client, server.ib.connectAsync

    async def socket(*_args):
        link.wrapper.accounts, link.wrapper.clientId = ["DU1"], 1

    client.connectAsync, client.isReady, client.getAccounts = socket, lambda: True, lambda: ["DU1"]
    client.serverVersion = lambda: 176
    lists = StartupFetch.POSITIONS | StartupFetch.ORDERS_OPEN
    link.connectAsync = lambda host, port, clientId, timeout: connect(host, port, clientId, timeout=0.05, fetchFields=lists)
    await broker._resume("127.0.0.1", 4002, 1)
    broker.on_resync()
    desk._stop_task.cancel()
    broker.beat_fails = 0
    for symbol in ("RKLB", "NVDL"):
        broker.quote_ts[symbol] = ib_client.time.monotonic()


async def two_holdings():
    server = Market({"RKLB": 40, "NVDL": 25}, [order(11, "SELL", 40, stop=16), order(12, "SELL", 25, stop=16, symbol="NVDL")])
    desk, broker = await restart(server)
    desk._stop_task.cancel()
    broker.book.quotes["NVDL"] = Quote(18, 18.02, 18.01, 18, 19, 17, 1000)
    desk._remember_book(broker)
    return server, desk, broker


def lose(server, what):
    """What IB leaves out after the restart. The shares and orders themselves are still there."""
    if what == "no answer":
        server.answer["positions"] = False
    elif what == "empty":
        server.held = {}
    else:
        server.held = {"NVDL": 25}


LOST = ["no answer", "empty", "one missing"]


def test_a_restart_with_full_lists_reports_nothing():
    async def go():
        server, desk, broker = await two_holdings()
        await gateway_restart(server, desk, broker)
        assert {symbol: held.qty for symbol, held in broker.book.positions.items()} == {"RKLB": 40, "NVDL": 25}
        assert {item.id for item in broker.book.orders} == {"11", "12"}
        assert page(desk) == "" and server.log == []

    _run(go())


@RESTART
@pytest.mark.parametrize("what", LOST)
def test_a_missing_share_list_is_not_called_a_closed_position(what):
    async def go():
        server, desk, broker = await two_holdings()
        lose(server, what)
        await gateway_restart(server, desk, broker)
        assert "position closed" not in page(desk)

    _run(go())


@RESTART
def test_a_share_list_that_stays_empty_never_brings_the_advice_to_cancel_the_stop(monkeypatch):
    """The desk saw the shares before the restart and no order sold them, so the list is what is wrong."""
    async def go():
        server, desk, broker = await two_holdings()
        lose(server, "empty")
        await gateway_restart(server, desk, broker)
        monkeypatch.setattr(desk_module, "STOP_CHECK_CUT_AFTER", 0.03)
        desk.start_stop_check(broker)
        await asyncio.sleep(0.4)
        assert "then cancel the stop" not in phone(desk)

    _run(go())


@RESTART
@pytest.mark.parametrize("what", LOST)
def test_a_buy_after_a_restart_never_takes_the_stop_of_shares_the_desk_cannot_see(what):
    async def go():
        server, desk, broker = await two_holdings()
        lose(server, what)
        await gateway_restart(server, desk, broker)
        try:
            await press(desk, "buy_50_lod")
        except DeskError:
            pass
        assert 11 not in server.cancelled

    _run(go())


@RESTART
def test_close_all_after_a_restart_never_takes_a_stop_without_selling_the_shares():
    async def go():
        server, desk, broker = await two_holdings()
        lose(server, "one missing")
        await gateway_restart(server, desk, broker)
        try:
            await press(desk, "panic", confirmed=True)
        except DeskError:
            pass
        sold = {server.orders[(1, number)]["contract"].symbol for number in new_sells(server)}
        assert "RKLB" in sold or 11 not in server.cancelled

    _run(go())


@RESTART
def test_flatten_after_a_restart_never_sells_beside_a_stop_the_desk_cannot_see():
    async def go():
        server, desk, broker = await two_holdings()
        server.answer["orders"] = False
        await gateway_restart(server, desk, broker)
        try:
            await press(desk, "flatten")
        except DeskError:
            pass
        await asyncio.sleep(0.03)
        assert not (new_sells(server) and 11 in server.stops()), "both would sell the same shares"

    _run(go())


def test_no_key_adds_a_second_stop_when_the_order_list_is_missing():
    async def go():
        server, desk, broker = await two_holdings()
        server.answer["orders"] = False
        await gateway_restart(server, desk, broker)
        try:
            await press(desk, "stop_lod")
        except DeskError:
            pass
        await asyncio.sleep(0.03)
        assert not [line for line in server.log if line[0] == "new"]

    _run(go())
