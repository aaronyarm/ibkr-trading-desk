"""Custom buttons: saved steps run in order through the normal order path."""

import asyncio

import pytest

from app import macros
from app.desk import Desk
from app.errors import DeskError


def _run(coro):
    return asyncio.run(coro)


def test_bad_buttons_are_refused():
    with pytest.raises(DeskError):
        macros.check_macro({"name": "x", "steps": [{"do": "sell", "pct": 40}]})
    with pytest.raises(DeskError):
        macros.check_macro({"name": "x", "steps": []})
    with pytest.raises(DeskError):
        macros.check_macro({"name": "x", "steps": [{"do": "stop", "at": "moon"}]})


def test_sell_a_third_and_stop_to_cost():
    async def go():
        desk = Desk()
        await desk.control({"type": "macro", "op": "save", "macro": {"name": "Third + BE", "key": "Shift+1", "steps": [{"do": "sell", "pct": 33}, {"do": "stop", "at": "be"}]}})
        saved = desk.state()["macros"]
        assert saved[0]["id"] == "third-+-be" and saved[0]["lines"] == ["Sell 33%", "Stop to cost"]
        before = desk.fake.book.positions["RKLB"].qty
        text = await desk.run_macro(macros.load(desk.store.get_setting(macros.KEY))[0], "t1")
        assert text.startswith("Third + BE on RKLB: Sell 33%, Stop to cost")
        book = desk.fake.book
        held = book.positions["RKLB"].qty
        assert held == before - int(before * 0.33)
        stops = [o for o in book.orders if o.symbol == "RKLB" and o.order_type == "STP"]
        assert stops and all(o.stop_price == round(book.positions["RKLB"].avg, 2) for o in stops)
        assert sum(o.qty for o in stops) <= held

    _run(go())


def test_a_refused_step_stops_the_rest_and_says_where():
    async def go():
        desk = Desk()
        await desk.control({"type": "symbol", "symbol": "SOUN"})  # flat in the demo book
        item = macros.check_macro({"name": "Exit", "steps": [{"do": "stop", "at": "be"}, {"do": "flatten"}]})
        with pytest.raises(DeskError, match="Exit: stopped at 'Stop to cost'"):
            await desk.run_macro(item, "t2")

    _run(go())


def test_buttons_can_be_deleted():
    async def go():
        desk = Desk()
        await desk.control({"type": "macro", "op": "save", "macro": {"name": "Out", "steps": [{"do": "flatten"}]}})
        await desk.control({"type": "macro", "op": "delete", "macroId": "out"})
        assert desk.state()["macros"] == []

    _run(go())
