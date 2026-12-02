"""Days in trade, breakeven, list clearing, the EP gapper feed and Telegram alerts."""

import asyncio
import json
import sqlite3
import time
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.audit import ny_day

from app import ep_feed
from app.alerts import Alerts
from app.book import Book, Order, Position, _positions
from app.desk import Desk
from app.errors import DeskError
from app.held import NY, Held, sessions_held


def _run(coro):
    return asyncio.run(coro)


def _ts(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=NY).timestamp()


# Days in trade


def test_entry_day_is_day_one_and_weekends_do_not_count():
    assert sessions_held(date(2026, 10, 12), date(2026, 10, 12)) == 1  # Monday
    assert sessions_held(date(2026, 10, 12), date(2026, 10, 16)) == 5  # Friday
    assert sessions_held(date(2026, 10, 16), date(2026, 10, 19)) == 2  # Friday to Monday


def _audit_conn(fills):
    conn = sqlite3.connect(":memory:")
    conn.execute("create table audit (id integer primary key, ts real, day text, mode text, kind text, symbol text, ref text, message text, data text)")
    for stamp, side, qty in fills:
        conn.execute(
            "insert into audit (ts, mode, kind, symbol, data) values (?, 'paper', 'fill', 'RKLB', ?)",
            (stamp, json.dumps({"side": side, "qty": qty})),
        )
    return conn


def test_open_date_comes_from_the_fill_that_opened_the_position():
    conn = _audit_conn(
        [
            (_ts("2026-10-01 10:00"), "BUY", 100),
            (_ts("2026-10-02 10:00"), "SELL", 100),  # flat
            (_ts("2026-10-12 10:00"), "BUY", 50),  # this trade
            (_ts("2026-10-13 10:00"), "BUY", 50),  # add
            (_ts("2026-10-14 10:00"), "SELL", 30),  # partial
        ]
    )
    rows = [{"symbol": "RKLB", "qty": 70}]
    Held(conn).annotate("paper", rows, now=_ts("2026-10-16 12:00"))
    assert rows[0]["openedDay"] == "2026-10-12"
    assert rows[0]["daysHeld"] == 5


def test_position_the_log_cannot_explain_starts_now_and_is_kept():
    conn = _audit_conn([(_ts("2026-10-12 10:00"), "BUY", 50)])
    held = Held(conn)
    rows = [{"symbol": "RKLB", "qty": 80}]  # 30 bought outside the desk
    held.annotate("paper", rows, now=_ts("2026-10-15 12:00"))
    assert rows[0]["openedDay"] == "2026-10-15"
    later = [{"symbol": "RKLB", "qty": 80}]
    Held(conn).annotate("paper", later, now=_ts("2026-10-16 12:00"))  # survives a restart
    assert later[0]["openedDay"] == "2026-10-15" and later[0]["daysHeld"] == 2


def test_closing_forgets_the_date_and_an_unsettled_book_changes_nothing():
    conn = _audit_conn([])
    held = Held(conn)
    held.annotate("paper", [{"symbol": "RKLB", "qty": 10}], now=_ts("2026-10-12 12:00"))
    held.annotate("paper", [], now=_ts("2026-10-13 12:00"), settled=False)  # mid reconnect
    rows = [{"symbol": "RKLB", "qty": 10}]
    held.annotate("paper", rows, now=_ts("2026-10-13 12:00"))
    assert rows[0]["openedDay"] == "2026-10-12"
    held.annotate("paper", [], now=_ts("2026-10-14 12:00"))
    rows = [{"symbol": "RKLB", "qty": 10}]
    held.annotate("paper", rows, now=_ts("2026-10-15 12:00"))
    assert rows[0]["openedDay"] == "2026-10-15"


def test_a_reconnect_that_briefly_shows_no_positions_keeps_the_dates():
    conn = _audit_conn([])
    held = Held(conn)
    held.annotate("live", [{"symbol": "KO", "qty": 74}], now=_ts("2026-10-16 12:00"))
    # The Gateway logs back in and reports ready before IB has streamed the positions.
    held.annotate("live", [], now=_ts("2026-10-17 15:54"))
    rows = [{"symbol": "KO", "qty": 74}]
    held.annotate("live", rows, now=_ts("2026-10-17 15:54") + 5)
    assert rows[0]["openedDay"] == "2026-10-16"
    again = [{"symbol": "KO", "qty": 74}]
    Held(conn).annotate("live", again, now=_ts("2026-10-17 16:00"))  # and after a restart
    assert again[0]["openedDay"] == "2026-10-16"


def test_snapshot_rows_carry_days_held():
    rows = Desk().state()["positions"]
    assert rows and all(row["daysHeld"] >= 1 and row["openedDay"] for row in rows)


# Breakeven


def _book_with_stop(stop):
    book = Book(account_id="DU1", note="")
    book.r_dollars = 100
    book.positions["RKLB"] = Position("RKLB", 100, 20.0)
    book.orders.append(Order("1", "RKLB", "SELL", 100, "STP", None, stop, "Submitted", "GTC"))
    return book


def test_breakeven_and_locked_r():
    below = _positions(_book_with_stop(19.0))[0]
    assert below["breakeven"] is False and below["lockedR"] is None
    even = _positions(_book_with_stop(20.0))[0]
    assert even["breakeven"] is True and even["lockedR"] == 0
    above = _positions(_book_with_stop(21.5))[0]
    assert above["breakeven"] is True and above["lockedR"] == 1.5


# Lists


def test_clear_empties_a_list_but_keeps_it():
    async def go():
        desk = Desk()
        await desk.control({"type": "watch", "op": "clear", "name": "Main"})
        assert desk.state()["lists"]["Main"] == []
        await desk.control({"type": "watch", "op": "add", "name": "Main", "symbol": "NVDA"})
        assert desk.state()["lists"]["Main"] == ["NVDA"]
        assert [symbol for symbol in desk.store.lists()["Main"] if symbol] == ["NVDA"]

    _run(go())


def test_delete_list_and_protected_lists():
    async def go():
        desk = Desk()
        await desk.control({"type": "watch", "op": "add-list", "name": "Temp"})
        await desk.control({"type": "watch", "op": "delete-list", "name": "Temp"})
        assert "Temp" not in desk.state()["lists"]
        with pytest.raises(DeskError, match="cannot be deleted"):
            await desk.control({"type": "watch", "op": "delete-list", "name": "Main"})
        with pytest.raises(DeskError, match="No list"):
            await desk.control({"type": "watch", "op": "clear", "name": "Nope"})

    _run(go())


# EP gapper feed


def test_feed_takes_only_passing_names_strongest_gap_first():
    payload = {
        "movers": [
            {"symbol": "AAA", "epScan": "fail", "gapPct": 30},
            {"symbol": "bbb", "epScan": "pass", "gapPct": 9},
            {"symbol": "CCC", "epScan": "pass", "gapPct": 22},
            {"symbol": "DDD", "epScan": "building", "gapPct": 15},
        ]
    }
    assert ep_feed.passing(payload) == ["CCC", "BBB"]
    assert ep_feed.passing({"error": "x"}) == []


def test_feed_adds_each_name_once_a_day_so_a_cleared_list_stays_clear():
    async def go():
        desk = Desk()
        assert await desk.take_ep(["CCC", "BBB"]) == ["CCC", "BBB"]
        assert desk.state()["lists"][ep_feed.LIST_NAME] == ["CCC", "BBB"]
        await desk.control({"type": "watch", "op": "clear", "name": ep_feed.LIST_NAME})
        assert await desk.take_ep(["CCC", "BBB", "EEE"]) == ["EEE"]
        assert desk.state()["lists"][ep_feed.LIST_NAME] == ["EEE"]
        desk.store.set_setting(ep_feed.SEEN_KEY, ep_feed.dump_seen("2000-01-01", {"CCC"}))
        assert await desk.take_ep(["CCC"]) == ["CCC"]  # a new day lets it back

    _run(go())


# Alerts


def test_alert_cooldown_drops_repeats():
    alerts = Alerts(token="", chat="")
    assert alerts.notify("a", key="k", cooldown=60)
    assert not alerts.notify("a", key="k", cooldown=60)
    assert alerts.notify("b")
    assert list(alerts.queue) == ["Desk · a", "Desk · b"]


def _paper_desk(positions, orders=()):
    desk = Desk()
    book = Book(account_id="DU1", note="")
    for position in positions:
        book.positions[position.symbol] = position
    book.orders.extend(orders)
    desk.ib = SimpleNamespace(book=book, ready=True, want=True)
    desk.mode = "paper"
    desk.health = lambda: {"ok": True, "reason": ""}
    return desk


def test_unprotected_position_alerts_once_after_the_grace():
    desk = _paper_desk([Position("RKLB", 50, 20.0)])
    desk.watch_once(now=100.0)
    desk.watch_once(now=110.0)
    assert not desk.alerts.queue
    desk.watch_once(now=131.0)
    desk.watch_once(now=200.0)
    assert [text for text in desk.alerts.queue if "NO protective stop" in text] == ["Desk · RKLB: 50 shares held with NO protective stop."]
    desk.ib.book.orders.append(Order("9", "RKLB", "SELL", 50, "STP", None, 19.0, "Submitted", "GTC"))
    desk.watch_once(now=205.0)
    assert desk.alerts.queue[-1] == "Desk · RKLB is protected again."


def test_feed_problem_alerts_after_the_grace_and_on_recovery():
    desk = _paper_desk([])
    desk.health = lambda: {"ok": False, "reason": "Quotes for RKLB are 20 s old"}
    desk.watch_once(now=0.0)
    desk.watch_once(now=31.0)
    assert "New entries are blocked" in desk.alerts.queue[-1]
    desk.health = lambda: {"ok": True, "reason": ""}
    desk.watch_once(now=40.0)
    assert desk.alerts.queue[-1] == "Desk · Feed recovered. Entries are open again."


def test_fills_and_stop_hits_alert_in_paper_only():
    desk = Desk()
    desk._broker_event("fill", "RKLB", "1", side="BUY", qty=10, price=20.0, label="risk buy")
    assert not desk.alerts.queue  # demo
    desk.mode = "paper"
    desk._broker_event("fill", "RKLB", "1", side="BUY", qty=10, price=20.0, label="risk buy")
    desk._broker_event("fill", "RKLB", "2", side="SELL", qty=10, price=19.0, label="stop")
    assert list(desk.alerts.queue) == ["Desk · Filled: BUY 10 RKLB @ 20.0 (risk buy)", "Desk · Stop hit: SELL 10 RKLB @ 19.0"]


def test_short_gateway_drop_is_silent_and_long_one_alerts(monkeypatch):
    import app.desk as desk_module

    monkeypatch.setattr(desk_module, "DROP_GRACE", 0.05)

    async def go():
        quick = _paper_desk([])
        quick._gateway_event("disconnect", "Gateway dropped the connection")
        quick._gateway_event("connect", "Reconnected after 2 tries")
        await asyncio.sleep(0.1)
        assert not quick.alerts.queue

        slow = _paper_desk([])
        slow.ib.ready = False
        slow._gateway_event("disconnect", "Gateway dropped the connection")
        await asyncio.sleep(0.1)
        assert "Gateway has been down" in slow.alerts.queue[-1]
        slow._gateway_event("connect", "Reconnected after 9 tries")
        assert slow.alerts.queue[-1] == "Desk · Gateway is back. Reconnected after 9 tries"

    _run(go())


def test_long_drop_alerts_once_then_rare_reminders(monkeypatch):
    import app.desk as desk_module

    monkeypatch.setattr(desk_module, "DROP_GRACE", 0.05)
    monkeypatch.setattr(desk_module, "DROP_REMIND", 0.2)

    async def go():
        desk = _paper_desk([])
        desk.ib.ready = False
        desk._gateway_event("disconnect", "Gateway dropped the connection")
        await asyncio.sleep(0.1)
        # Every failed reconnect reports another disconnect; none may add an alert.
        for _ in range(5):
            desk._gateway_event("disconnect", "Gateway dropped the connection")
            await asyncio.sleep(0.01)
        assert sum("down" in line for line in desk.alerts.queue) == 1
        await asyncio.sleep(0.2)
        assert sum("down" in line for line in desk.alerts.queue) == 2
        desk._gateway_event("connect", "Reconnected after 40 tries")
        assert desk.alerts.queue[-1] == "Desk · Gateway is back. Reconnected after 40 tries"
        await asyncio.sleep(0.3)
        assert desk.alerts.queue[-1] == "Desk · Gateway is back. Reconnected after 40 tries"

    _run(go())


def test_drop_alert_says_logged_out_when_attempts_time_out(monkeypatch):
    import app.desk as desk_module

    monkeypatch.setattr(desk_module, "DROP_GRACE", 0.05)

    async def go():
        desk = _paper_desk([])
        desk.ib.ready = False
        desk.ib.timeouts = 3
        desk._gateway_event("disconnect", "Gateway dropped the connection")
        await asyncio.sleep(0.1)
        line = desk.alerts.queue[-1]
        assert "logged out" in line and "Disconnect" in line and "IBKR Mobile" in line
        assert "keeps retrying" not in line

    _run(go())


def test_reconnect_counts_timeouts_in_a_row(monkeypatch):
    from app.ib import client as client_module

    monkeypatch.setattr(client_module, "reconnect_delay", lambda attempt: 0)
    broker = client_module.IbBroker.__new__(client_module.IbBroker)
    broker.want = True
    broker._attempt = 0
    broker.timeouts = 0
    broker._endpoint = ("127.0.0.1", 4002, 1)
    broker.ib = SimpleNamespace(isConnected=lambda: False)
    calls = []

    async def resume(host, port, client_id):
        calls.append(1)
        if len(calls) == 3:
            broker.want = False
        raise TimeoutError()

    broker._resume = resume
    _run(broker._reconnect())
    assert broker.timeouts == 3

    async def refused(host, port, client_id):
        broker.want = False
        raise ConnectionRefusedError(111, "refused")

    broker.want = True
    broker._resume = refused
    _run(broker._reconnect())
    assert broker.timeouts == 0


def test_refresh_url_targets_the_same_ep_desk():
    assert ep_feed.refresh_url("http://127.0.0.1:8000/api/movers") == "http://127.0.0.1:8000/api/refresh"


def test_ep_refresh_adds_new_names_and_reports(monkeypatch):
    monkeypatch.setenv("DESK_EP_URL", "http://127.0.0.1:8000/api/movers")

    async def fresh(url, client):
        return ["NEWA", "NEWB"]

    monkeypatch.setattr(ep_feed, "fetch_fresh", fresh)

    async def go():
        desk = Desk()
        sent = []

        async def capture(message):
            sent.append(message)

        desk._send = capture
        desk.start_ep_refresh()
        assert desk.state()["epFeed"]["refreshing"] is True
        with pytest.raises(DeskError, match="Already refreshing"):
            desk.start_ep_refresh()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not desk.ep_refreshing:
                break
        assert desk.state()["lists"][ep_feed.LIST_NAME] == ["NEWA", "NEWB"]
        assert any(m.get("type") == "ack" and m["message"] == "EP gappers: 2 new (NEWA, NEWB)" for m in sent)
        assert desk.state()["epFeed"]["refreshing"] is False

    _run(go())


def test_ep_refresh_needs_the_feed(monkeypatch):
    monkeypatch.delenv("DESK_EP_URL", raising=False)

    async def go():
        with pytest.raises(DeskError, match="not set up"):
            Desk().start_ep_refresh()

    _run(go())


def test_unpriced_position_counts_at_cost_not_zero():
    from app.book import _account

    book = Book(account_id="DU1", note="")
    book.positions["SOXL"] = Position("SOXL", 42, 107.0)
    book.quotes["SOXL"] = __import__("app.book", fromlist=["Quote"]).Quote(0, 0, 0, 0, 0, 0, 0)
    assert _account(book)["unrealized"] == 0
    assert _positions(book)[0]["openPnl"] == 0


def test_kill_switch_waits_for_prices_and_alerts_once_per_day_across_restarts():
    from app.book import Quote
    from app.store import Store

    store = Store()

    def paper_desk(last):
        desk = Desk(store)
        book = Book(account_id="DU1", note="")
        book.r_dollars = 100
        book.max_loss_r = 3
        book.positions["SOXL"] = Position("SOXL", 100, 107.0)
        book.quotes["SOXL"] = Quote(0, 0, last, 107, 0, 0, 0)
        book.day_override, book.day_override_day = (last - 107.0) * 100, ny_day()
        desk.ib = SimpleNamespace(book=book, ready=True)
        desk.mode = "paper"
        desk._active = lambda: SimpleNamespace(book=book)
        return desk

    unpriced = paper_desk(0)
    assert unpriced.guard()["locked"] is False and not unpriced.alerts.queue
    first = paper_desk(100)  # -700 = -7R
    assert first.guard()["locked"] is True
    assert sum("Kill switch" in text for text in first.alerts.queue) == 1
    restarted = paper_desk(100)
    assert restarted.guard()["locked"] is True
    assert not restarted.alerts.queue


def test_gateway_drop_and_reconnect_events_are_logged_without_error():
    """A drop or reconnect event must never raise: it runs inside the reconnect path."""
    desk = _paper_desk([])
    desk._broker_event("disconnect", "", "", status="Gateway dropped the connection")
    desk._broker_event("connect", "", "", status="Reconnected after 3 tries")
    desk.mode = "down"
    desk._broker_event("connect", "", "", status="Reconnected after 1 tries")


def test_kill_switch_stays_locked_when_the_day_recovers():
    """Once tripped, entries stay locked for the rest of the New York day, even if P&L bounces back."""
    from app.book import Quote
    from app.store import Store

    store = Store()
    book = Book(account_id="DU1", note="")
    book.r_dollars = 100
    book.max_loss_r = 3
    book.positions["SOXL"] = Position("SOXL", 100, 107.0)
    book.quotes["SOXL"] = Quote(0, 0, 100, 107, 0, 0, 0)
    book.day_override, book.day_override_day = -700.0, ny_day()  # IB's day P&L: -7R
    desk = Desk(store)
    desk.ib = SimpleNamespace(book=book, ready=True)
    desk.mode = "paper"
    desk._active = lambda: SimpleNamespace(book=book)
    tripped = desk.guard()
    assert tripped["locked"] is True
    book.day_override = 100.0  # back to +1R
    recovered = desk.guard()
    assert recovered["locked"] is True and "loss limit" in recovered["reason"]
    # A restart reads the lock back from the store.
    again = Desk(store)
    again.ib, again.mode, again._active = desk.ib, "paper", desk._active
    assert again.guard()["locked"] is True
    # The lock belongs to its mode: live is not locked by a paper trip.
    again.mode = "live"
    assert again.guard()["locked"] is False


def test_kill_switch_lock_ends_with_the_new_york_day(monkeypatch):
    from app import desk as desk_module
    from app.book import Quote
    from app.store import Store

    store = Store()
    book = Book(account_id="DU1", note="")
    book.r_dollars = 100
    book.max_loss_r = 3
    book.positions["SOXL"] = Position("SOXL", 100, 107.0)
    book.quotes["SOXL"] = Quote(0, 0, 100, 107, 0, 0, 0)
    desk = Desk(store)
    desk.ib = SimpleNamespace(book=book, ready=True)
    desk.mode = "paper"
    desk._active = lambda: SimpleNamespace(book=book)
    monkeypatch.setattr(desk_module, "ny_day", lambda: "2026-12-01")
    book.day_override, book.day_override_day = -700.0, "2026-12-01"
    assert desk.guard()["locked"] is True
    monkeypatch.setattr(desk_module, "ny_day", lambda: "2026-12-02")
    book.day_override, book.day_override_day = 100.0, "2026-12-02"
    assert desk.guard()["locked"] is False


def test_kill_switch_leaves_core_holdings_out_of_the_day():
    """A bad day in long-term holdings must not lock trading, and a good one must not hide trading losses."""
    from app.book import Quote
    from app.store import Store

    book = Book(account_id="DU1", note="")
    book.r_dollars = 100
    book.max_loss_r = 3
    book.positions["VOO"] = Position("VOO", 100, 400.0)
    book.positions["SOXL"] = Position("SOXL", 100, 107.0)
    book.quotes["VOO"] = Quote(0, 0, 395, 400, 0, 0, 0)
    book.quotes["SOXL"] = Quote(0, 0, 106, 107, 0, 0, 0)
    book.day_override, book.day_override_day = -600.0, ny_day()
    book.day_pnl = {"VOO": -500.0, "SOXL": -100.0}
    desk = Desk(Store())
    desk.ib = SimpleNamespace(book=book, ready=True)
    desk.mode = "paper"
    desk._active = lambda: SimpleNamespace(book=book)
    assert desk.guard()["locked"] is True  # -6R with VOO counted
    desk2 = Desk(Store())
    desk2.ib, desk2.mode, desk2._active = desk.ib, "paper", desk._active
    desk2.core = {"VOO"}
    guard = desk2.guard()
    assert guard["locked"] is False and -3 < guard["dayR"] < 0
    # A good day in core holdings does not hide a trading loss.
    book.day_override = 200.0
    book.day_pnl = {"VOO": 600.0, "SOXL": -400.0}
    assert desk2.guard()["locked"] is True


def test_a_short_is_alerted_at_once_and_once():
    desk = _paper_desk([Position("RKLB", -20, 20.0)])
    desk.watch_once(now=100.0)
    shorts = [text for text in desk.alerts.queue if "SHORT 20" in text]
    assert len(shorts) == 1 and "long only" in shorts[0]
    desk.watch_once(now=105.0)
    assert sum("SHORT" in text for text in desk.alerts.queue) == 1
    desk.ib.book.positions.pop("RKLB")
    desk.watch_once(now=110.0)
    desk.ib.book.positions["RKLB"] = Position("RKLB", -5, 20.0)
    desk.watch_once(now=115.0)
    assert sum("SHORT" in text for text in desk.alerts.queue) == 2


def test_settings_refusals_name_the_real_range():
    import asyncio

    from app.errors import DeskError

    desk = Desk()
    with pytest.raises(DeskError, match="Risk % has to be above 0 and at most 10"):
        asyncio.run(desk.update_settings({"riskPct": 25}))
    with pytest.raises(DeskError, match="Max quote age has to be 1 to 300 seconds"):
        asyncio.run(desk.update_settings({"staleSeconds": 0}))


def test_kill_switch_trips_only_on_ibs_own_day_figure_for_today(monkeypatch):
    """Without IB's day P&L the book's figure is P&L since cost; yesterday's figure is not today's."""
    from app import desk as desk_module
    from app.book import Quote
    from app.store import Store

    book = Book(account_id="DU1", note="")
    book.r_dollars = 100
    book.max_loss_r = 3
    book.positions["SOXL"] = Position("SOXL", 100, 107.0)
    book.quotes["SOXL"] = Quote(0, 0, 100, 107, 0, 0, 0)  # -7R since cost: a swing trade, not today's loss
    desk = Desk(Store())
    desk.ib = SimpleNamespace(book=book, ready=True)
    desk.mode = "paper"
    desk._active = lambda: SimpleNamespace(book=book)
    monkeypatch.setattr(desk_module, "ny_day", lambda: "2026-12-02")
    assert desk.guard()["locked"] is False
    book.day_override, book.day_override_day = -700.0, "2026-12-01"  # yesterday's figure, not reset yet
    assert desk.guard()["locked"] is False
    book.day_override_day = "2026-12-02"
    assert desk.guard()["locked"] is True
