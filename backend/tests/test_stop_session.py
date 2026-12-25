"""Stops trigger in regular hours only, or in extended hours too (GTC+). TIF stays GTC."""

import asyncio
from types import SimpleNamespace

from app.desk import Desk
from app.hotkeys import Intent
from app.ib.client import IbBroker
from app.store import Store


def test_setting_saves_and_shows_in_the_preview():
    async def go():
        desk = Desk()
        assert desk.state()["settings"]["stopExt"] is True
        await desk.control({"type": "settings", "values": {"stopExt": False}})
        assert desk.state()["settings"]["stopExt"] is False
        assert desk.store.get_setting("stop_ext") == "0"
        preview = await desk.preview({"type": "preview", "key": "k", "action": "stop_lod"})
        assert any("regular hours only" in line and "GTC" in line for line in preview["lines"])

    asyncio.run(go())


class _IB:
    def __init__(self):
        self.placed = []

    def placeOrder(self, contract, order):
        self.placed.append(order)
        return SimpleNamespace(order=SimpleNamespace(orderId=len(self.placed)), orderStatus=SimpleNamespace(status="Submitted"), contract=contract)


def test_ib_sell_stops_follow_the_setting_and_working_stops_are_updated():
    broker = IbBroker(Store(":memory:"), lambda: None)
    broker.ib = _IB()
    broker._take_trade = lambda trade: None
    broker.book.stop_ext = False
    broker._place(Intent("RKLB", "SELL", 10, "STP", stop_price=50, tif="GTC"), 0)
    broker._place(Intent("RKLB", "BUY", 10, "LMT", limit_price=55, outside_rth=True), 0)
    stop, buy = broker.ib.placed
    assert stop.outsideRth is False and stop.tif == "GTC"
    assert buy.outsideRth is True  # entries keep their own setting

    working = SimpleNamespace(
        order=SimpleNamespace(orderId=7, action="SELL", orderType="STP", outsideRth=False),
        orderStatus=SimpleNamespace(status="Submitted"),
        contract=SimpleNamespace(symbol="RKLB"),
    )
    broker._trades = {7: working}
    broker.ib.placed.clear()
    assert broker.set_stop_session(True) == 1
    assert working.order.outsideRth is True and broker.ib.placed == [working.order]
    assert broker.set_stop_session(True) == 0
