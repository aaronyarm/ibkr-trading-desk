import asyncio

import pytest

from app.bars import Bar, to_12h
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import View, size_for_risk, build_plan
from app.ib.session import assert_local_paper


def _run(coro):
    return asyncio.run(coro)


def test_risk_cap_when_the_stop_is_tight():
    shares = size_for_risk(50, 100, 99.99, 100, 30_000)
    assert shares == 72


def test_twelve_hour_groups_of_three():
    bars = [
        Bar(1, 1, 2, 0.5, 1.5, 10),
        Bar(2, 1.5, 3, 1, 2, 10),
        Bar(3, 2, 4, 1.5, 3, 10),
        Bar(4, 3, 3.5, 2.5, 3.2, 5),
    ]
    grouped = to_12h(bars)
    assert len(grouped) == 2
    assert grouped[0].open == 1
    assert grouped[0].high == 4
    assert grouped[0].low == 0.5
    assert grouped[0].close == 3
    assert grouped[0].volume == 30


def test_live_port_is_refused():
    with pytest.raises(DeskError, match="paper"):
        assert_local_paper("127.0.0.1", 7496)
    with pytest.raises(DeskError, match="paper"):
        assert_local_paper("127.0.0.1", 4001)
    assert_local_paper("127.0.0.1", 4002)


def test_freeroll_refuses_a_short():
    view = View("RKLB", 400, 17.8, 18.41, 18.43, 18.42, 19, 16)
    with pytest.raises(DeskError, match="sell short"):
        build_plan(view, "freeroll", 19, None)


def test_sell_larger_than_the_long_does_not_change_the_book():
    async def go():
        desk = Desk()
        held = desk.fake.book.positions["RKLB"].qty
        with pytest.raises(DeskError, match="Sell is larger"):
            await desk.submit(
                {"type": "manual", "id": "a", "side": "SELL", "qty": held + 10, "orderType": "MKT"}
            )
        assert desk.fake.book.positions["RKLB"].qty == held
        with pytest.raises(DeskError, match="Duplicate"):
            await desk.submit(
                {"type": "manual", "id": "a", "side": "SELL", "qty": 1, "orderType": "MKT"}
            )
        assert desk.fake.book.positions["RKLB"].qty == held

    _run(go())


def test_not_ready_does_not_keep_or_replay_the_order():
    async def go():
        desk = Desk()
        desk.mode = "down"
        held = desk.fake.book.positions["RKLB"].qty
        with pytest.raises(DeskError, match="Orders are off"):
            await desk.submit({"type": "order", "id": "a", "action": "flatten"})
        assert desk.fake.book.positions["RKLB"].qty == held
        desk.mode = "demo"
        with pytest.raises(DeskError, match="Duplicate"):
            await desk.submit({"type": "order", "id": "a", "action": "flatten"})
        assert desk.fake.book.positions["RKLB"].qty == held

    _run(go())


def test_flatten_and_drag_stop():
    async def go():
        desk = Desk()
        await desk.submit(
            {"type": "modify", "id": "m1", "orderId": "s1", "price": 17.1}
        )
        stop = next(order for order in desk.fake.book.orders if order.id == "s1")
        assert stop.stop_price == 17.1
        await desk.submit({"type": "order", "id": "f1", "action": "flatten"})
        assert "RKLB" not in desk.fake.book.positions
        assert all(order.symbol != "RKLB" for order in desk.fake.book.orders)

    _run(go())


def test_partial_sell_shrinks_the_stop_when_it_rests():
    async def go():
        desk = Desk()
        quote = desk.fake.book.quotes["RKLB"]
        # A limit above the bid rests, so the stop has to give up shares.
        await desk.submit(
            {
                "type": "manual",
                "id": "l1",
                "side": "SELL",
                "qty": 100,
                "orderType": "LMT",
                "price": quote.ask + 1,
            }
        )
        stop = next(order for order in desk.fake.book.orders if order.id == "s1")
        assert stop.qty == 300

    _run(go())


def test_panic_closes_every_long():
    async def go():
        desk = Desk()
        await desk.submit({"type": "order", "id": "p1", "action": "panic", "confirmed": True})
        assert desk.fake.book.positions == {}

    _run(go())
