"""One trusted share count. Nothing is sold, bought or moved while IBKR's count and the known fills disagree.

Fakes only. IB is the one from test_move_stop, on ib_async's real wrapper. The tests look at what IB ends up with:
shares held, shares on their way out, and shares a stop covers."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from ib_async import Execution

from app import share_count
from app.book import Quote
from app.desk import Desk
from app.errors import DeskError
from app.ib import client as ib_client
from tests.test_move_stop import _filling, _fills, fast, order, press, start  # noqa: F401
from tests.test_stop_check import _run, page, phone, quick, restart, until  # noqa: F401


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


# A fill that comes after IBKR's count was taken over.


@pytest.mark.parametrize("known", [False, True], ids=["after 30 s", "after 5 min"])
def test_a_fill_after_the_new_count_was_accepted_never_sells_too_few_or_too_many(known, monkeypatch):
    monkeypatch.setattr(share_count, "STEADY_SECONDS", 0.1)
    monkeypatch.setattr(share_count, "STEADY_AFTER_FILL_SECONDS", 0.3)
    sold_at = datetime.now(timezone.utc) - timedelta(minutes=2)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 60, stop=16), order(13, "SELL", 40, "LMT")])
        row = server.orders.pop((1, 13))
        server.held["RKLB"] = 60
        if known:
            # A buy of 5 that IBKR's count never shows makes the desk wait longer.
            execute(server, order(30, "BUY", 5, "LMT"), 5, 5, "b1", sold_at)
        server.row("RKLB", 60)
        assert not broker.counts.trusted("RKLB")
        assert await until(lambda: broker.counts.trusted("RKLB"))
        assert "IBKR has reported 60 all along" in phone(desk)
        # Only now the word about the 40 that the accepted count has in it already.
        execute(server, row, 40, 40, "late", sold_at)
        server.ib.wrapper.orderStatus(13, "Filled", 40, 0, 18, row["order"].permId, 0, 18, 1, "")
        assert broker.counts.expected("RKLB") == 60 and not broker.counts.trusted("RKLB")
        monkeypatch.setattr(ib_client, "AGREE_SECONDS", 0.05)
        with pytest.raises(DeskError, match="IBKR reports 60 shares. The desk expected 60 or 20: a late fill of 40"):
            await press(desk, "flatten")
        assert server.covered() == 60 and server.cancelled == []
        assert await until(lambda: broker.counts.trusted("RKLB"))
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == 60

    _run(go())


# "Got it", and the button that takes IBKR's count over.


async def missing(desk_answer=True):
    """RKLB and NVDL are held. After a link blip IBKR's list leaves RKLB out, although it is still held."""
    server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16), order(12, "SELL", 25, stop=16, symbol="NVDL")], NVDL=25)
    broker.book.quotes["NVDL"] = Quote(18, 18.02, 18.01, 18, 19, 17, 1000)
    del server.held["RKLB"]
    await blip(server, broker)
    broker.quote_ts["NVDL"] = broker.quote_ts["RKLB"]
    if desk_answer:
        assert await until(lambda: "RKLB" in desk.count_notices)
    return server, desk, broker


def item(desk):
    return next(row for row in desk.state()["reconcile"]["items"] if row["kind"] == "count")


def test_got_it_never_accepts_a_count_or_touches_a_stop():
    async def go():
        server, desk, broker = await missing()
        shown = item(desk)
        assert (shown["told"], shown["expected"]) == (0, 100) and "does not show RKLB" in shown["text"] and "#11 is still active" in shown["text"]
        for _ in range(2):
            await desk.control({"type": "reconcileAck"})
        assert "RKLB" in page(desk) and broker.counts.expected("RKLB") == 100
        assert broker.book.positions["RKLB"].qty == 100 and server.covered() == 125 and server.log == []

    _run(go())


def test_a_count_is_accepted_only_with_both_numbers_and_a_second_yes():
    async def go():
        server, desk, broker = await missing()
        ask = {"type": "countAccept", "symbol": "RKLB", "told": 0, "expected": 100}
        for wrong, words in [({}, "Check IBKR first"), ({"confirmed": "yes"}, "Check IBKR first"), ({"expected": 50, "confirmed": True}, "numbers changed"),
                             ({"told": None, "confirmed": True}, "numbers changed"), ({"symbol": "NVDL", "confirmed": True}, "nothing to confirm")]:
            with pytest.raises(DeskError, match=words):
                await desk.control({**ask, **wrong})
        assert broker.counts.expected("RKLB") == 100
        await desk.control({**ask, "confirmed": True})
        assert broker.counts.trusted("RKLB") and "RKLB" not in broker.book.positions
        # Even now nothing takes the stop: not the button itself, not a buy and not Close all.
        assert server.log == [] and server.covered() == 125
        with pytest.raises(DeskError, match="stop still works"):
            await press(desk, "buy_10")
        said = await press(desk, "panic", confirmed=True)
        assert "RKLB: IBKR shows no shares, but a stop still works" in said["message"]
        assert 11 not in server.cancelled and server.stops()[11] == (100, 16)

    _run(go())


def test_an_accepted_zero_is_corrected_when_ibkr_lists_the_shares_again(monkeypatch):
    monkeypatch.setattr(share_count, "STEADY_SECONDS", 0.1)

    async def go():
        server, desk, broker = await missing()
        await desk.control({"type": "countAccept", "symbol": "RKLB", "told": 0, "expected": 100, "confirmed": True})
        server.held["RKLB"] = 100
        server.row("RKLB", 100)
        assert not broker.counts.trusted("RKLB")
        assert await until(lambda: broker.counts.trusted("RKLB"))
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == 100

    _run(go())


# A missing holding.


@pytest.mark.parametrize("key,more", [("buy_10", {}), ("buy_50_lod", {}), ("buy_100_lod", {}), ("panic", {"confirmed": True}), ("flatten", {}), ("sell_50", {})])
@pytest.mark.parametrize("told", [True, False], ids=["told", "right after the reconnect"])
def test_a_missing_holding_blocks_every_order_before_its_stop_is_touched(key, more, told):
    async def go():
        server, desk, broker = await missing(told)
        said = await try_press(desk, key, **more)
        await asyncio.sleep(0.05)
        assert 11 not in server.cancelled and server.stops()[11] == (100, 16), said
        assert not [line for line in server.log if line[0] == "new" and server.orders[(1, line[1])]["contract"].symbol == "RKLB"]
        assert "IBKR's list does not show RKLB (0 shares), the desk expected 100" in said and "#11 is still active" in said

    _run(go())


def test_a_missing_holding_does_not_block_the_others():
    async def go():
        server, desk, broker = await missing()
        said = await press(desk, "panic", confirmed=True)
        assert "NOT SOLD: RKLB" in said["message"]
        await asyncio.sleep(0.03)
        assert [row["contract"].symbol for row in server.live().values() if row["order"].orderType == "MKT"] == ["NVDL"]
        assert server.stops()[11] == (100, 16)

    _run(go())


def test_one_uncertain_symbol_never_holds_up_another():
    async def go():
        monkey, ib_client.AGREE_SECONDS = ib_client.AGREE_SECONDS, 1.0
        try:
            server, desk, broker = await missing()
            slow = asyncio.create_task(try_press(desk, "flatten", symbol="RKLB"))
            await asyncio.sleep(0.05)
            begun = asyncio.get_running_loop().time()
            await press(desk, "flatten", symbol="NVDL")
            assert asyncio.get_running_loop().time() - begun < 0.4 and not slow.done()
            assert "refused" in await slow
        finally:
            ib_client.AGREE_SECONDS = monkey

    _run(go())


# Flatten took the stop away and then can not sell.


def lose_count(server, held):
    """Right after IBKR cancelled the stop its count changes without a word about a fill."""
    real, done = server.finish, []

    def finish(row):
        if not done:
            done.append(1)
            if held:
                server.held["RKLB"] = held
                server.row("RKLB", held)
            else:
                del server.held["RKLB"]
        real(row)

    server.finish = finish


async def second_run(server, desk):
    """The desk program starts again, on the same database."""
    again = Desk()
    again.store = desk.store
    return await restart(server, again)


def no_new_stop(server, refused):
    server.on_change = lambda number: server.refuse.update({number: 201}) if refused else server.silent.add(number)


def urgent(desk):
    return "RKLB" in desk.bare_notices and "NO stop" in page(desk) and "URGENT" in phone(desk) and "NO stop" in phone(desk)


@pytest.mark.parametrize("key", ["flatten", "panic", "sell_70"])
def test_no_stop_can_be_put_back_when_the_smaller_count_is_zero(key):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        desk.alerts.off = {"protection"}
        lose_count(server, 0)
        # What a list without the holding means is only known once it was asked for.
        broker._agree, real = None, broker._agree
        calls = []

        async def agree(symbol, *args, **more):
            calls.append(1)
            if len(calls) == 2:
                server.ib.wrapper.positions["DU1"].clear()
                await asyncio.sleep(0.03)
            return await real(symbol, *args, **more)

        broker._agree = agree
        said = await try_press(desk, key, confirmed=True)
        assert "does not show RKLB" in said and "Sell in TWS or IBKR Mobile" in said
        assert selling(server) == 0 and server.covered() == 0
        assert urgent(desk), "at once, although protection alerts are off"
        await desk.control({"type": "reconcileAck"})
        await desk.end_bare()
        assert urgent(desk), "stays until it is solved"
        # The holding is back in the list, and a stop is placed in TWS.
        server.held["RKLB"] = 100
        assert await until(lambda: broker.counts.trusted("RKLB"))
        await desk.end_bare()
        assert urgent(desk), "the shares are still bare"
        server.orders[(7, 5)] = order(5, "SELL", 100, stop=15, client=7)
        await desk.end_bare()
        assert "RKLB" not in desk.bare_notices and "urgent alert is over" in phone(desk)

    _run(go())


@pytest.mark.parametrize("key", ["flatten", "panic", "sell_70"])
def test_a_cancel_that_fails_halfway_never_leaves_shares_bare_without_a_word(key):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 50, stop=16), order(12, "SELL", 50, stop=15)])
        real = server.ib.client.cancelOrder

        def cancel(number, *rest):
            if number == 12:
                raise ConnectionError("Not connected")
            real(number, *rest)

        server.ib.client.cancelOrder = cancel
        said = await try_press(desk, key, confirmed=True)
        await asyncio.sleep(0.05)
        assert selling(server) == 0 and "Not connected" in said and urgent(desk)

    _run(go())


@pytest.mark.parametrize("known", [True, False], ids=["with its execution", "without a word"])
def test_a_buy_key_that_takes_back_an_open_sell_never_leaves_the_shares_bare(known):
    """No stop, only a sell that still works. The key cancels it to put a stop there, and the count changes."""
    async def go():
        server, desk, broker = await start(50, [order(13, "SELL", 50, "LMT")])
        real, contract = server.finish, order(1, "BUY", 9)["contract"]

        def finish(row):
            server.held["RKLB"] = 59
            server.row("RKLB", 59)
            if known:
                server.executions.append((contract, Execution(execId="o", orderId=0, clientId=0, permId=5, shares=9, cumQty=9, price=18, side="BOT", acctNumber="DU1")))
            real(row)

        server.finish = finish
        said = await try_press(desk, "buy_10")
        await asyncio.sleep(0.05)
        assert "buy was not sent" in said and selling(server) == 0
        assert server.covered() == 59 if known else urgent(desk)

    _run(go())


@pytest.mark.parametrize("answer", ["rejected", "silent", "link lost"])
def test_a_restored_stop_that_ibkr_does_not_confirm_is_urgent(answer):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        lose_count(server, 60)
        no_new_stop(server, answer == "rejected")
        said = await try_press(desk, "flatten")
        assert "IBKR reports 60 shares, the desk expected 100" in said and "put back: 60 RKLB @ 16" in said
        assert selling(server) == 0 and [line[2:] for line in server.log if line[0] == "new"] == [(60, 16)]
        if answer == "link lost":
            server.up = False
        assert await until(lambda: "put back (#" in phone(desk), 1), phone(desk)
        server.up = True
        assert urgent(desk)

    _run(go())


def test_a_restored_stop_that_covers_only_the_smaller_count_is_urgent_too():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        lose_count(server, 60)
        await try_press(desk, "flatten")
        await asyncio.sleep(0.05)
        assert server.covered() == 60 and urgent(desk) and "only 60 shares have one again" in phone(desk)

    _run(go())


def test_the_urgent_alert_survives_a_restart_of_the_desk():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        lose_count(server, 60)
        no_new_stop(server, True)
        await try_press(desk, "flatten")
        assert await until(lambda: urgent(desk))
        desk._save_ledger()
        again, _ = await second_run(server, desk)
        assert "RKLB" in again.bare_notices and "NO stop" in page(again)

    _run(go())


# What a refusal says, and how long it takes with the real waits.


@pytest.mark.parametrize("silent", [False, True], ids=["IBKR answers", "IBKR does not answer"])
def test_a_refused_flatten_answers_within_seconds_and_says_everything(silent, monkeypatch):
    for name, value in REAL.items():
        monkeypatch.setattr(ib_client, name, value)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16), order(20, "BUY", 50, "LMT"), order(21, "SELL", 50, parent=20, stop=15.5)])
        quiet_fill(server, 20)
        if silent:
            server.answer = {"positions": False, "orders": False, "executions": False}
        begun = asyncio.get_running_loop().time()
        said = await try_press(desk, "flatten")
        assert asyncio.get_running_loop().time() - begun < 4.5
        for words in ("IBKR reports 100 shares", "the desk expected 150", "Stop #11 is still active: 100 shares at 16", "Stop #21 is still active: 50 shares at 15.5",
                      "Sell in TWS or IBKR Mobile", "nothing was sent"):
            assert words in said, said
        assert server.cancelled == server.sent == []

    _run(go())


@pytest.mark.parametrize("code", [161, 135])
def test_too_late_to_cancel_with_the_real_waits(code, monkeypatch):
    """IBKR knows no such order: its executions decide at once. It only can not cancel it: Flatten is refused within
    seconds, the shares are called bare at once, and ten seconds later Flatten works."""
    for name, value in {**REAL, "AGREE_AGAIN_SECONDS": 2.0, "TOO_LATE_SECONDS": 10.0}.items():
        monkeypatch.setattr(ib_client, name, value)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        server.ib.client.cancelOrder = lambda number, *_: (server.orders.pop((1, number), None), server._soon(
            lambda: server.ib.wrapper.error(number, code, "no", "")))
        clock = asyncio.get_running_loop().time
        begun = clock()
        said = await try_press(desk, "flatten")
        if code == 135:
            assert said == "Sent" and clock() - begun < 1.5
            return
        assert "#11 may just have filled" in said and clock() - begun < 4 and urgent(desk) and selling(server) == 0
        assert await until(lambda: not broker.unsure(), 14)
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == 100

    _run(go())


REAL = {name: getattr(ib_client, name) for name in ("AGREE_SECONDS", "AGREE_AGAIN_SECONDS", "AGREE_PAUSE_SECONDS", "MOVE_WAIT_SECONDS", "READ_WAIT_SECONDS",
                                                  "CANCEL_WAIT_SECONDS", "COUNT_LOOK_SECONDS")}


# Trades made in TWS, DAS or on the phone, and splits.


@pytest.mark.parametrize("client", [0, 7])
def test_an_outside_sale_with_its_execution_is_clear_at_once(client):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 60, stop=16)])
        row = order(4, "SELL", 40, "LMT", client=client)
        server.held["RKLB"] = 60
        server.row("RKLB", 60)
        server.executions.append((row["contract"], Execution(execId="o1", orderId=4, clientId=client, permId=77, shares=40, cumQty=40, price=18, side="SLD", acctNumber="DU1")))
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == 60 and server.covered() == 0

    _run(go())


@pytest.mark.parametrize("now", [60, 150, 400], ids=["sold elsewhere", "bought elsewhere", "split 4 for 1"])
def test_a_change_without_a_word_blocks_only_until_the_count_held_still(now, monkeypatch):
    monkeypatch.setattr(share_count, "STEADY_SECONDS", 0.3)

    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 60, stop=16)])
        monkeypatch.setattr(ib_client, "AGREE_SECONDS", 0.05)
        server.held["RKLB"] = now
        server.row("RKLB", now)
        assert f"IBKR reports {now} shares, the desk expected 100" in await try_press(desk, "flatten")
        assert server.covered() == 60 and server.log == []
        assert await until(lambda: broker.counts.trusted("RKLB"))
        assert "Check the size of your stop" in page(desk)
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == now

    _run(go())


def test_the_desk_restarts_with_its_own_count():
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 50, stop=16), order(13, "SELL", 50, "LMT")])
        quiet_fill(server, 13)
        desk._save_ledger()
        again, second = await second_run(server, desk)
        again._stop_task.cancel()
        assert second.counts.expected("RKLB") == 50 and not second.counts.trusted("RKLB")
        second.quote_ts["RKLB"] = ib_client.time.monotonic()
        assert "IBKR reports 100 shares, the desk expected 50" in await try_press(again, "flatten")
        server.held["RKLB"] = 50
        await press(again, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == 50

    _run(go())


@pytest.mark.parametrize("confirmed", [False, True], ids=["IBKR says so", "the trader says so"])
def test_a_stop_missing_from_the_list_after_a_reconnect_is_told_and_blocks_until_it_is_clear(confirmed):
    async def go():
        server, desk, broker = await start(100, [order(11, "SELL", 100, stop=16)])
        row = server.orders.pop((1, 11))
        server.up = False
        broker.want = False
        broker._on_disconnect()
        server.new_link()
        server.up = True
        broker.ib = server.ib
        broker._bind()
        await broker.sync()
        broker.on_resync()
        broker.quote_ts["RKLB"] = ib_client.time.monotonic()
        said = await try_press(desk, "flatten")
        assert "Stop #11 (100 shares at 16) is not in IBKR's list" in said and server.log == []
        assert await until(lambda: "RKLB" in desk.count_notices)
        ask = {"type": "countAccept", "symbol": "RKLB", "told": 100, "expected": 100, "confirmed": True}
        assert item(desk)["orders"] == [11]
        for orders in ([], [12]):
            with pytest.raises(DeskError, match="numbers changed"):
                await desk.control({**ask, "orders": orders})
        if confirmed:
            await desk.control({**ask, "orders": [11]})
            assert broker.counts.trusted("RKLB") and not broker.unsure() and server.log == []
            await press(desk, "flatten")
            await asyncio.sleep(0.03)
            assert selling(server) == 100
            return
        # IBKR's completed orders say that it was cancelled.
        row["status"] = "Cancelled"
        server.ended.append(row)
        assert await until(lambda: not broker.unsure())
        await press(desk, "flatten")
        await asyncio.sleep(0.03)
        assert selling(server) == 100

    _run(go())
