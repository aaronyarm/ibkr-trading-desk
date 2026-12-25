import asyncio
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.bars import NY
from app.desk import Desk, diff_snapshots
from app.errors import DeskError
from app.health import STALE_SECONDS, assess, in_regular_session
from tests.test_review_fixes import _paper_broker


def _run(coro):
    return asyncio.run(coro)


def test_assess_rules():
    assert assess(True, True, 0, 2.0, "X", True) == (True, "")
    assert assess(False, True, 0, 2.0, "X", True)[0] is False
    assert "not synced" in assess(True, False, 0, 2.0, "X", True)[1]
    assert "not answered" in assess(True, True, 3, 2.0, "X", True)[1]
    stale = assess(True, True, 0, STALE_SECONDS + 5, "X", True)
    assert stale[0] is False and "X quotes" in stale[1]
    # Outside the session a quiet tape is normal.
    assert assess(True, True, 0, 999, "X", False) == (True, "")


def test_regular_session_window():
    assert in_regular_session(datetime(2026, 10, 13, 9, 30, tzinfo=NY))
    assert not in_regular_session(datetime(2026, 10, 13, 9, 29, tzinfo=NY))
    assert not in_regular_session(datetime(2026, 10, 13, 16, 0, tzinfo=NY))
    assert not in_regular_session(datetime(2026, 10, 17, 11, 0, tzinfo=NY))  # Saturday


def _paper_desk():
    desk = Desk()
    broker = _paper_broker()
    broker.book.positions["RKLB"] = __import__("app.book", fromlist=["Position"]).Position("RKLB", 100, 17.0)
    broker.book.account_id = "DU1"
    desk.ib = broker
    desk.mode = "paper"
    return desk, broker


def test_stale_quotes_block_entries_but_not_exits(monkeypatch):
    async def go():
        desk, broker = _paper_desk()
        monkeypatch.setattr("app.desk.in_regular_session", lambda: True)
        monkeypatch.setattr("app.desk.extended_hours", lambda: True)
        broker.quote_ts["RKLB"] = time.monotonic() - (STALE_SECONDS + 10)
        health = desk.health()
        assert health["ok"] is False and "quotes" in health["reason"]
        with pytest.raises(DeskError, match="Entries are blocked"):
            await desk.submit({"type": "manual", "id": "b", "side": "BUY", "qty": 1, "orderType": "LMT", "price": 18.0})
        await desk.submit({"type": "manual", "id": "s", "side": "SELL", "qty": 10, "orderType": "LMT", "price": 19.0})
        assert any(order.action == "SELL" for order in broker.ib.placed)
        broker.quote_ts["RKLB"] = time.monotonic()
        assert desk.health()["ok"] is True

    _run(go())


def test_silent_ib_blocks_entries():
    async def go():
        desk, broker = _paper_desk()
        broker.beat_fails = 5
        with pytest.raises(DeskError, match="has not answered"):
            await desk.submit({"type": "manual", "id": "b", "side": "BUY", "qty": 1, "orderType": "LMT", "price": 18.0})

    _run(go())


def test_ib_ack_time_is_measured_on_first_status():
    broker = _paper_broker()
    seen = []
    broker.events = lambda kind, symbol, ref, **data: seen.append((kind, data))
    broker._sent_at[7] = time.perf_counter() - 0.042
    trade = SimpleNamespace(
        contract=SimpleNamespace(symbol="RKLB", secType="STK"),
        order=SimpleNamespace(orderId=7, action="BUY", totalQuantity=1, orderType="LMT", lmtPrice=18.0, auxPrice=0,
                              tif="DAY", orderRef="x", parentId=0),
        orderStatus=SimpleNamespace(status="Submitted", filled=0, remaining=1, whyHeld="", avgFillPrice=0),
    )
    broker._on_status(trade)
    kind, data = seen[-1]
    assert kind == "status" and 40 <= data["ack_ms"] < 200
    assert broker.ack_stats()[0] == data["ack_ms"]
    broker._on_status(trade)
    assert len(broker.ack_ms) == 1


def test_diff_reports_what_changed_while_away():
    before = {
        "account": "DU1",
        "positions": {"RKLB": 400, "NVDL": 80},
        "orders": {"11": "SELL 400 RKLB STP 16.4", "12": "BUY 5 SOUN LMT 9.5"},
        "history": {},
    }
    after = {
        "account": "DU1",
        "positions": {"RKLB": 400, "SOUN": 5},
        "orders": {"11": "SELL 400 RKLB STP 16.4", "20": "SELL 80 NVDL MKT"},
        "history": {"12": "Filled"},
    }
    texts = [item["text"] for item in diff_snapshots(before, after)]
    assert "NVDL position closed (was 80 shares)" in texts
    assert "New position: SOUN 5 shares" in texts
    assert any("#12" in text and "(filled)" in text for text in texts)
    assert any("#20" in text and "placed outside the desk" in text for text in texts)
    assert diff_snapshots(None, after) == []
    assert diff_snapshots({**before, "account": "DU2"}, after) == []


def test_resync_raises_a_report_until_acknowledged():
    async def go():
        desk, broker = _paper_desk()
        desk._remember_book(broker)
        del broker.book.positions["RKLB"]
        desk._check_after_resync(broker)
        report = desk.state()["reconcile"]
        assert report and "RKLB position closed" in report["items"][0]["text"]
        assert desk.audit.recent(1, kind="reconcile")
        await desk.control({"type": "reconcileAck"})
        assert desk.state()["reconcile"] is None

    _run(go())


def test_hotkeys_save_validate_and_refuse_duplicates():
    async def go():
        desk = Desk()
        await desk.control({"type": "settings", "values": {"hotkeys": {"panic": "Ctrl+Q", "buy_orh_1": "Alt+O", "stop_lod": ""}}})
        assert desk.state()["settings"]["hotkeys"]["buy_orh_1"] == "Alt+O"
        assert desk.store.get_setting("hotkeys")
        with pytest.raises(DeskError, match="on both"):
            await desk.control({"type": "settings", "values": {"hotkeys": {"panic": "Ctrl+Q", "flatten": "Ctrl+Q"}}})
        with pytest.raises(DeskError, match="Unknown hotkey"):
            await desk.control({"type": "settings", "values": {"hotkeys": {"rm -rf": "Ctrl+Q"}}})
        assert Desk(desk.store).hotkeys["buy_orh_1"] == "Alt+O"

    _run(go())


def test_chart_lines_save_move_delete_and_survive_restart():
    async def go():
        desk = Desk()
        await desk.control({"type": "drawing", "op": "add", "kind": "h", "price": 18.5})
        await desk.control({"type": "drawing", "op": "add", "kind": "trend", "barSize": "1 day", "t1": 200, "p1": 17, "t2": 100, "p2": 16})
        lines = desk.state()["drawings"]
        assert [item["kind"] for item in lines] == ["h", "trend"]
        trend = lines[1]
        assert trend["t1"] == 100 and trend["p1"] == 16  # points sorted by time
        await desk.control({"type": "drawing", "op": "move", "id": lines[0]["id"], "price": 18.75})
        assert desk.state()["drawings"][0]["p1"] == 18.75
        again = Desk(desk.store)
        assert [item["p1"] for item in again.drawings["RKLB"]] == [18.75, 16]
        await desk.control({"type": "drawing", "op": "delete", "id": trend["id"]})
        assert len(desk.state()["drawings"]) == 1
        await desk._set_symbol("SOUN")
        assert desk.state()["drawings"] == []
        with pytest.raises(DeskError):
            await desk.control({"type": "drawing", "op": "add", "kind": "h", "price": -1})

    _run(go())


def test_dead_quote_stream_is_reopened(monkeypatch):
    """IB drops a stream it refused and never resends it. The heartbeat reopens it."""
    import app.ib.client as client

    async def go():
        broker = _paper_broker()
        opened = []

        async def fake_open():
            opened.append(1)

        broker.open_streams = fake_open
        monkeypatch.setattr(client, "in_regular_session", lambda: True)
        broker._revived_at = time.monotonic() - client.REVIVE_SECONDS - 1
        broker._maybe_revive()
        await asyncio.sleep(0)
        assert opened == [1] and broker.revives == 1
        # Rate-limited: a second beat right after does nothing.
        broker._maybe_revive()
        await asyncio.sleep(0)
        assert opened == [1]
        # A fresh price stops it.
        broker._revived_at = 0
        broker.quote_ts["RKLB"] = time.monotonic()
        broker._maybe_revive()
        await asyncio.sleep(0)
        assert opened == [1]

    _run(go())


def test_empty_ticker_update_is_not_fresh():
    broker = _paper_broker()
    nan = float("nan")
    empty = SimpleNamespace(last=nan, bid=nan, ask=nan, close=nan, high=nan, low=nan, volume=nan, marketPrice=lambda: nan, marketDataType=1)
    broker._on_ticker("RKLB", empty)
    assert "RKLB" not in broker.quote_ts
    broker._delayed = True
    broker.book.delayed = True
    live = SimpleNamespace(last=18.5, bid=18.49, ask=18.51, close=18.0, high=19.0, low=17.0, volume=10, marketPrice=lambda: 18.5, marketDataType=1)
    broker._on_ticker("RKLB", live)
    assert "RKLB" in broker.quote_ts
    assert broker.book.delayed is False


def test_closed_market_with_no_last_trade_shows_the_close():
    """Weekends and overnight IB sends only the close; the position must not price at its average cost."""
    broker = _paper_broker()
    nan = float("nan")
    closed = SimpleNamespace(last=nan, bid=nan, ask=nan, close=60.57, high=nan, low=nan, volume=nan, marketPrice=lambda: nan, marketDataType=1)
    broker._on_ticker("KO", closed)
    assert broker.book.quotes["KO"].last == 60.57
    assert "KO" not in broker.quote_ts  # a close is not a fresh price; entries stay blocked on it
    live = SimpleNamespace(last=61.0, bid=60.99, ask=61.01, close=60.57, high=61.2, low=60.4, volume=10, marketPrice=lambda: 61.0, marketDataType=1)
    broker._on_ticker("KO", live)
    assert broker.book.quotes["KO"].last == 61.0


def test_slow_chart_load_for_old_symbol_does_not_overwrite_new_one():
    """Switching GOOG then NVDL quickly: GOOG's late history must not land on NVDL's chart."""

    async def go():
        broker = _paper_broker()
        broker.store = SimpleNamespace(save_pane=lambda *a: None, set_pane_ext=lambda *a: None)
        gates = {}
        cancelled = []
        broker.ib.cancelHistoricalData = lambda handle: cancelled.append(handle)

        async def fake_history(symbol, bar_size, range_key, ext=False):
            gates[symbol] = asyncio.Event()
            await gates[symbol].wait()
            price = 350.0 if symbol == "GOOG" else 36.7
            from app.bars import Bar

            return [Bar(0, price, price, price, price, 1)], None

        broker._history = fake_history
        pane = broker.book.panes[0]
        broker.book.symbol = "GOOG"
        old = asyncio.create_task(broker.set_pane(pane.id, pane.bar_size, pane.range_key))
        for _ in range(3):
            await asyncio.sleep(0)
        broker.book.symbol = "NVDL"
        new = asyncio.create_task(broker.set_pane(pane.id, pane.bar_size, pane.range_key))
        for _ in range(3):
            await asyncio.sleep(0)
        gates["NVDL"].set()
        await new
        gates["GOOG"].set()
        await old
        assert pane.bars[0].close == 36.7
        assert pane.symbol == "NVDL"
        from app.book import last_bars
        assert all(row["symbol"] == "NVDL" for row in last_bars(broker.book))

    _run(go())


def test_pnl_arrives_on_the_ib_event():
    broker = _paper_broker()
    broker.book.account_id = "DU1"
    broker._on_pnl(SimpleNamespace(account="DU2", dailyPnL=999.0, unrealizedPnL=0.0, realizedPnL=0.0))
    assert broker.book.day_override != 999.0
    broker._on_pnl(SimpleNamespace(account="DU1", dailyPnL=12.5, unrealizedPnL=1.0, realizedPnL=11.5))
    assert broker.book.day_override == 12.5 and broker.book.realized == 11.5


def test_missing_prev_close_and_range_come_from_daily_bars():
    """IB sends prev close, high and low once. If missed, the header must not show the whole price as the move."""
    from datetime import timezone as tz

    from app.bars import Bar, ny_today
    from app.book import Quote, public_state

    broker = _paper_broker()
    today = ny_today()
    stamp = lambda days: int(datetime(today.year, today.month, today.day, tzinfo=tz.utc).timestamp()) - days * 86400
    broker.book.daily["SPY"] = [Bar(stamp(1), 770, 780, 765, 778.10, 1), Bar(stamp(0), 778, 778.75, 775.95, 777.9, 1)]
    broker.book.quotes["SPY"] = Quote(777.8, 777.9, 777.91, 0, 0, 0, 100)
    state = public_state(broker.book, "paper", True, "")
    spy = next(q for q in state["quotes"] if q["symbol"] == "SPY")
    assert spy["change"] == 0 and spy["changePct"] == 0
    nan = float("nan")
    broker._on_ticker("SPY", SimpleNamespace(last=777.91, bid=777.8, ask=777.9, close=nan, high=nan, low=nan, volume=nan, marketPrice=lambda: 777.91, marketDataType=1))
    quote = broker.book.quotes["SPY"]
    assert quote.prev == 778.10 and quote.high == 778.75 and quote.low == 775.95
    state = public_state(broker.book, "paper", True, "")
    spy = next(q for q in state["quotes"] if q["symbol"] == "SPY")
    assert spy["changePct"] == round((777.91 / 778.10 - 1) * 100, 2)


def test_a_long_ep_list_never_crowds_out_main_and_markets():
    from app.ib import client

    broker = _paper_broker()
    broker.book.positions = {}
    broker.book.lists = {
        "EP gappers": [f"EP{i}" for i in range(200)],
        "Main": ["TSLL", "NVDL"],
        "Markets": ["SPY", "QQQ"],
        "Ideas": ["PLTR"],
    }
    wanted = broker._wanted()
    assert len(wanted) == client.MAX_QUOTES
    assert wanted[:6] == ["RKLB", "SPY", "QQQ", "TSLL", "NVDL", "PLTR"]
    # The newest EP gappers (appended last) get the remaining streams.
    assert wanted[6] == "EP199"


def test_a_stale_chart_symbol_does_not_block_a_buy_on_another_symbol(monkeypatch):
    """An armed entry fires on its own symbol: the quote that counts is that symbol's, not the chart's."""
    from app.hotkeys import Intent, Plan

    desk, broker = _paper_desk()
    monkeypatch.setattr("app.desk.in_regular_session", lambda: True)
    monkeypatch.setattr("app.desk.extended_hours", lambda now=None: True)
    broker.quote_ts["RKLB"] = time.monotonic() - (STALE_SECONDS + 10)
    broker.quote_ts["NVDL"] = time.monotonic()
    desk._enforce_health(Plan(intents=[Intent("NVDL", "BUY", 10, "STP LMT", limit_price=45.2, stop_price=45.0)]))
    with pytest.raises(DeskError, match="RKLB quotes are"):
        desk._enforce_health(Plan(intents=[Intent("RKLB", "BUY", 10, "LMT", limit_price=18.0)]))
    # In the session the per-symbol limit is never looser than the watchdog's 15 s.
    desk.store.set_setting("stale_seconds", "120")
    broker.quote_ts["NVDL"] = time.monotonic() - (STALE_SECONDS + 5)
    with pytest.raises(DeskError, match="NVDL quotes are"):
        desk._enforce_health(Plan(intents=[Intent("NVDL", "BUY", 10, "STP LMT", limit_price=45.2, stop_price=45.0)]))
