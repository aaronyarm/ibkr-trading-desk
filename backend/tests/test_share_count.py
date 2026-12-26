"""One trusted share count. Nothing is sold, bought or moved while IBKR's count and the known fills disagree.

Fakes only. IB is the one from test_move_stop, on ib_async's real wrapper. The tests look at what IB ends up with:
shares held, shares on their way out, and shares a stop covers."""

import asyncio

import pytest
from ib_async import Execution

from app.errors import DeskError
from app.ib import client as ib_client
from tests.test_move_stop import _filling, _fills, fast, order, press, start  # noqa: F401
from tests.test_stop_check import _run, page, phone, quick, until  # noqa: F401


def selling(server):
    """Shares that market and limit sells still have to sell."""
    return sum(row["order"].totalQuantity - row["filled"] for row in server.live().values()
               if row["order"].action == "SELL" and row["order"].orderType in {"MKT", "LMT"})


def safe(server, held):
    """No sell can open a short, and every share is on its way out or has a stop."""
    assert selling(server) <= held, f"sells {selling(server)} with {held} held"
    assert selling(server) + server.covered() == held, f"{selling(server)} selling, {server.covered()} covered, {held} held"


def quiet_fill(server, number, status=True, execution=False):
    """An order fills in full. IB's share count does not show it yet."""
    row = server.orders.pop((1, number))
    placed = row["order"]
    if execution:
        execute(server, row, placed.totalQuantity, placed.totalQuantity, f"q{number}")
    if status:
        server.ib.wrapper.orderStatus(number, "Filled", placed.totalQuantity, 0, 18, placed.permId, 0, 18, 1, "")
    return row


def execute(server, row, shares, total, name, at=None):
    placed = row["order"]
    more = {"time": at} if at is not None else {}
    server.ib.wrapper.execDetails(-1, row["contract"], Execution(
        execId=name, orderId=placed.orderId, clientId=placed.clientId, permId=placed.permId, shares=shares, cumQty=total, price=18,
        side="SLD" if placed.action == "SELL" else "BOT", acctNumber="DU1", **more))


async def blip(server, broker, gap=0.0):
    """The Gateway loses IB for a moment and gets it back."""
    server.ib.wrapper.error(-1, 1100, "lost", "")
    await asyncio.sleep(gap)
    server.ib.wrapper.error(-1, 1102, "restored", "")
    assert await until(lambda: broker.ready)
    broker.quote_ts["RKLB"] = ib_client.time.monotonic()


async def try_press(desk, action, **more):
    """The answer the trader gets, or the refusal."""
    try:
        return (await press(desk, action, **more))["message"]
    except DeskError as exc:
        return "refused: " + exc.message


def after_cancel(server, number, *fills):
    """IB fills these before it handles the cancel of `number`."""
    real, done = server.ib.client.cancelOrder, []

    def cancel(order_id, *rest):
        if order_id != number or done:
            return real(order_id, *rest)
        done.append(1)

        def work():
            for item in fills:
                _fills(server, *item)
            if (1, order_id) in server.orders:
                real(order_id, *rest)

        asyncio.get_running_loop().call_later(0.03, work)

    server.ib.client.cancelOrder = cancel


# The four serious problems of the fourth review.


def test_a_late_buy_never_makes_an_older_sale_forgotten(monkeypatch):
    monkeypatch.setattr(ib_client, "SOLD_SECONDS", 0.3, raising=False)

    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT"),
                                            order(20, "BUY", 10, "LMT"), order(21, "SELL", 10, parent=20, stop=16)])
        quiet_fill(server, 13)
        await asyncio.sleep(0.28)
        quiet_fill(server, 20)
        await try_press(desk, "flatten")
        safe(server, 60)

    _run(go())


def test_a_second_flatten_never_leaves_bought_shares_bare(monkeypatch):
    monkeypatch.setattr(ib_client, "SOLD_SECONDS", 0.4, raising=False)

    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=16)])
        quiet_fill(server, 20)
        await try_press(desk, "flatten")
        await asyncio.sleep(0.03)
        held = 150
        for (_, number), row in list(server.live().items()):
            if row["order"].orderType == "MKT":
                held -= row["order"].totalQuantity
                quiet_fill(server, number)
        server.held["RKLB"] = held
        server.row("RKLB", held)
        await asyncio.sleep(0.33)
        await try_press(desk, "flatten")
        await asyncio.sleep(0.03)
        safe(server, held)

    _run(go())


@pytest.mark.parametrize("parts", [50, 30], ids=["all of it", "a part"])
def test_a_fill_told_again_after_a_blip_counts_once(parts):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT")])
        row = server.orders[(1, 13)]
        held = server.held["RKLB"] = 100 - parts
        row["filled"] = parts
        if parts == 50:
            del server.orders[(1, 13)]
        execute(server, row, parts, parts, "e1")
        server.row("RKLB", held)
        await blip(server, broker)
        server.ib.wrapper.orderStatus(13, "Filled" if parts == 50 else "Submitted", parts, 50 - parts, 18, row["order"].permId, 0, 18, 1, "")
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == held

    _run(go())


def test_a_long_blip_never_makes_a_sale_forgotten(monkeypatch):
    monkeypatch.setattr(ib_client, "SOLD_SECONDS", 0.1, raising=False)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT")])
        quiet_fill(server, 13)
        await blip(server, broker, 0.2)
        await try_press(desk, "flatten")
        safe(server, 50)

    _run(go())


# The two medium ones.


@pytest.mark.parametrize("key", ["sell_33", "sell_50_last", "sell_70"])
def test_a_part_sell_never_leaves_a_buy_that_just_filled_bare(key):
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=16)])
        after_cancel(server, 20, (20, 50))
        await try_press(desk, key)
        await asyncio.sleep(0.05)
        safe(server, 150)

    _run(go())


def test_a_second_flatten_sells_the_rest_when_the_first_keeps_filling():
    async def go():
        server, desk, _ = await start(100, [order(11, "SELL", 100, stop=16)])
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        _fills(server, 101, 40)
        after_cancel(server, 101, (101, 30))
        await try_press(desk, "flatten")
        await asyncio.sleep(0.05)
        safe(server, 30)

    _run(go())
