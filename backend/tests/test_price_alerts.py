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


def test_repeating_alert_rearms_only_after_the_condition_clears():
    alerts = PriceAlerts(sqlite3.connect(":memory:"))
    alert = alerts.add("RKLB", "above", 105, repeat=True)
    assert len(alerts.check(_quotes(106), {}, {})) == 1
    assert alerts.check(_quotes(107), {}, {}) == []  # still over: no repeat yet
    assert alerts.check(_quotes(104), {}, {}) == []  # clears
    assert len(alerts.check(_quotes(105.5), {}, {})) == 1
    assert alerts.items[alert.id].active


def test_time_alert_fires_once_a_weekday():
    alerts = PriceAlerts(sqlite3.connect(":memory:"))
    alerts.add("", "time", 15 * 60 + 50, repeat=True, action="close_check")
    assert alerts.check({}, {}, {}, clock=("2026-10-16", 15 * 60 + 49, True)) == []
    assert len(alerts.check({}, {}, {}, clock=("2026-10-16", 15 * 60 + 50, True))) == 1
    assert alerts.check({}, {}, {}, clock=("2026-10-16", 15 * 60 + 55, True)) == []
    assert alerts.check({}, {}, {}, clock=("2026-10-17", 16 * 60, False)) == []  # Saturday or a holiday
    assert len(alerts.check({}, {}, {}, clock=("2026-10-19", 15 * 60 + 51, True))) == 1
    # A desk that was down at 15:50 does not buy when it comes back hours later.
    assert alerts.check({}, {}, {}, clock=("2026-10-20", 18 * 60, True)) == []


def test_trading_alert_needs_a_symbol_and_a_known_action():
    alerts = PriceAlerts(sqlite3.connect(":memory:"))
    with pytest.raises(DeskError):
        alerts.add("RKLB", "above", 5, action="sell_the_farm")
    with pytest.raises(DeskError):
        alerts.add("", "time", 600, action="buy_orh_5")
    with pytest.raises(DeskError):
        alerts.add("RKLB", "above", 5, action="close_check")


def test_alert_action_waits_for_ok_then_buys():
    async def go():
        desk = Desk()
        await desk.control({"type": "symbol", "symbol": "SOUN"})
        await desk.control({"type": "alert", "op": "add", "symbol": "SOUN", "kind": "above", "value": 1, "action": "buy_100_lod", "confirm": True})
        fired = desk.alert_pass()
        assert len(fired) == 1
        pending = desk.state()["pendingActions"]
        assert pending and pending[0]["action"] == "buy_100_lod"
        assert "Waiting for your OK" in desk.alerts.queue[-1]
        assert "SOUN" not in desk.fake.book.positions
        await desk.control({"type": "alertConfirm", "alertId": pending[0]["alertId"], "send": True})
        assert desk.fake.book.positions["SOUN"].qty > 0
        assert desk.state()["pendingActions"] == []

    asyncio.run(go())


def test_alert_action_without_confirm_runs_at_once_and_a_drop_does_nothing():
    async def go():
        desk = Desk()
        await desk.control({"type": "alert", "op": "add", "symbol": "SOUN", "kind": "above", "value": 1, "action": "buy_100_lod", "confirm": False})
        await desk.control({"type": "alert", "op": "add", "symbol": "TSLL", "kind": "above", "value": 1, "action": "buy_100_lod", "confirm": True})
        desk.alert_pass()
        await asyncio.sleep(0.2)
        assert desk.fake.book.positions["SOUN"].qty > 0
        tsll = next(item for item in desk.state()["pendingActions"] if item["symbol"] == "TSLL")
        await desk.control({"type": "alertConfirm", "alertId": tsll["alertId"], "send": False})
        assert "TSLL" not in desk.fake.book.positions

    asyncio.run(go())


def test_position_check_lists_positions_and_warnings():
    desk = Desk()
    text = desk.position_check()
    assert text.startswith("Position check:") and "RKLB" in text


def test_an_alert_action_runs_only_in_the_mode_it_was_set_in(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app.book import Quote
    from app.desk import Desk

    desk = Desk()
    alert = desk.price_alerts.add("RKLB", "above", 1.0, action="cancel_entries", confirm=False, account="paper")
    legacy = desk.price_alerts.add("NVDL", "above", 1.0, action="cancel_entries", confirm=False)
    ran = []

    async def fake_run(alert_id, symbol, action, confirmed=False):
        ran.append(alert_id)

    monkeypatch.setattr(desk, "run_alert_action", fake_run)
    desk.mode = "live"
    book = desk.fake.book
    book.quotes["RKLB"] = Quote(10, 10.1, 10, 9, 10, 9, 0)
    book.quotes["NVDL"] = Quote(10, 10.1, 10, 9, 10, 9, 0)

    async def go():
        fired = desk.alert_pass()
        await asyncio.sleep(0)
        return fired

    fired = asyncio.run(go())
    assert {item.id for item in fired} == {alert.id, legacy.id}
    assert ran == [legacy.id]
    assert any("runs only on paper" in text for text in desk.alerts.queue)


def test_an_alert_that_trades_needs_a_connected_mode():
    """Its action runs only in the mode it was set in, so one set while disconnected would never run."""
    desk = Desk()
    desk.mode = "down"
    with pytest.raises(DeskError, match="Connect to Paper or Live"):
        asyncio.run(desk.control({"type": "alert", "op": "add", "symbol": "SOUN", "kind": "above", "value": 1, "action": "buy_100_lod"}))
    # A plain alert, with no action, can still be set.
    asyncio.run(desk.control({"type": "alert", "op": "add", "symbol": "SOUN", "kind": "above", "value": 1}))


def test_an_old_alerts_table_gains_the_new_columns():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "create table price_alerts (id integer primary key autoincrement, symbol text, kind text, value real, "
        "note text, created real, fired real, fired_price real)"
    )
    conn.execute("insert into price_alerts (symbol, kind, value, note, created) values ('X', 'above', 5, '', 1)")
    alerts = PriceAlerts(conn)
    row = conn.execute("select repeat, action, confirm, account from price_alerts").fetchone()
    assert row == (0, "", 1, "")
    assert alerts.symbols() == ["X"]
    PriceAlerts(conn)
