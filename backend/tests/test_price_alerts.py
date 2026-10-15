"""Price alerts: each kind fires once on live quotes; EP gappers can get ORH alerts automatically."""

import asyncio
import sqlite3

import pytest

from app import ep_feed
from app.bars import DailyStats
from app.book import Book, Quote
from app.desk import Desk
from app.errors import DeskError
from app.price_alerts import PriceAlerts


def _quotes(last, prev=100.0, volume=0):
    return {"RKLB": Quote(0, 0, last, prev, 0, 0, volume)}


def test_level_alerts_fire_once():
    alerts = PriceAlerts(sqlite3.connect(":memory:"))
    above = alerts.add("RKLB", "above", 105)
    below = alerts.add("RKLB", "below", 95)
    assert alerts.check(_quotes(104), {}, {}) == []
    assert [a.id for a in alerts.check(_quotes(105), {}, {})] == [above.id]
    assert alerts.check(_quotes(106), {}, {}) == []  # already fired
    assert [a.id for a in alerts.check(_quotes(94), {}, {})] == [below.id]
    assert alerts.symbols() == []


def test_change_rvol_and_opening_range_alerts():
    alerts = PriceAlerts(sqlite3.connect(":memory:"))
    up = alerts.add("RKLB", "chg_up", 5)
    down = alerts.add("RKLB", "chg_down", 5)
    rvol = alerts.add("RKLB", "rvol", 2)
    orh = alerts.add("RKLB", "orh5", None)
    assert alerts.add("RKLB", "orh5", None).id == orh.id  # one ORH alert per symbol and kind
    assert alerts.check(_quotes(104), {}, {"RKLB": 1.5}) == []
    fired = alerts.check(_quotes(105), {"RKLB": {5: 104.5}}, {"RKLB": 2.1})
    assert {a.id for a in fired} == {up.id, rvol.id, orh.id}
    assert [a.id for a in alerts.check(_quotes(95), {}, {})] == [down.id]


def test_alerts_survive_a_restart_and_clear_fired():
    conn = sqlite3.connect(":memory:")
    alerts = PriceAlerts(conn)
    alerts.add("RKLB", "above", 105)
    alerts.check(_quotes(110), {}, {})
    waiting = alerts.add("NVDA", "below", 50)
    again = PriceAlerts(conn)
    assert [a.id for a in again.items.values() if a.active] == [waiting.id]
    again.clear_fired()
    assert list(again.items) == [waiting.id]


def test_bad_alerts_are_refused():
    alerts = PriceAlerts(sqlite3.connect(":memory:"))
    with pytest.raises(DeskError):
        alerts.add("RKLB", "sideways", 1)
    with pytest.raises(DeskError):
        alerts.add("RKLB", "above", None)


def test_desk_fires_to_telegram_and_log_in_paper():
    async def go():
        desk = Desk()
        await desk.control({"type": "alert", "op": "add", "symbol": "RKLB", "kind": "above", "value": 50})
        assert desk.state()["alerts"][0]["text"] == "RKLB at or over 50"
        book = Book(account_id="DU1", note="")
        book.quotes["RKLB"] = Quote(0, 0, 51, 50, 0, 0, 0)
        book.stats["RKLB"] = DailyStats()
        desk.ib = type("IB", (), {"book": book, "ready": True})()
        desk.mode = "paper"
        fired = desk.alert_pass()
        assert len(fired) == 1
        assert desk.alerts.queue[-1].startswith("Desk · Alert: RKLB at or over 50. Last 51")
        assert desk.price_alerts.view()[0]["fired"] is not None

    asyncio.run(go())


def test_ep_names_get_orh_alerts_when_switched_on():
    async def go():
        desk = Desk()
        await desk.control({"type": "alert", "op": "epOrh", "on": True})
        await desk.take_ep(["NEWA"])
        kinds = [(a["symbol"], a["kind"], a["note"]) for a in desk.state()["alerts"]]
        assert ("NEWA", "orh5", "EP") in kinds
        assert desk.state()["epOrhAlerts"] is True

    asyncio.run(go())


def test_telegram_categories_can_be_switched_off_and_survive_a_restart():
    from app.store import Store

    async def go():
        store = Store()
        desk = Desk(store)
        await desk.control({"type": "telegram", "off": ["fills"]})
        desk.mode = "paper"
        desk._broker_event("fill", "RKLB", "1", side="BUY", qty=10, price=20.0, label="risk buy")
        desk._broker_event("fill", "RKLB", "2", side="SELL", qty=10, price=19.0, label="stop")
        assert list(desk.alerts.queue) == ["Desk · Stop hit: SELL 10 RKLB @ 19.0"]
        assert Desk(store).alerts.off == {"fills"}
        assert desk.state()["telegram"]["off"] == ["fills"]
        with pytest.raises(DeskError):
            await desk.control({"type": "telegram", "off": ["nonsense"]})

    asyncio.run(go())
