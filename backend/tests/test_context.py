"""Chart and watchlist context: breakout age, premarket range, levels, marks, fundamentals, quote extras."""

import asyncio
from datetime import date, datetime, timezone

from app import fundamentals
from app.bars import NY, Bar, breakout_age, premarket_range
from app.book import Book, Quote, _quote_dict, levels
from app.desk import Desk


def test_breakout_age_counts_sessions_since_a_new_20_day_closing_high():
    closes = [10.0] * 20 + [11.0] + [10.5] * 3
    assert breakout_age(closes) == 3
    assert breakout_age(closes + [12.0]) == 0
    assert breakout_age([10.0] * 25) is None


def _bar(day: date, hour: int, minute: int, high: float, low: float) -> Bar:
    stamp = datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY).timestamp()
    return Bar(int(stamp), low, high, low, high, 100)


def test_premarket_range_ignores_the_session_and_other_days():
    today = date(2026, 10, 16)
    bars = [
        _bar(date(2026, 10, 15), 8, 0, 99, 1),
        _bar(today, 2, 0, 50.0, 1.0),
        _bar(today, 4, 0, 10.5, 10.0),
        _bar(today, 9, 25, 11.2, 10.4),
        _bar(today, 9, 30, 15.0, 9.0),
    ]
    assert premarket_range(bars, today) == (11.2, 10.0, 11.2)
    assert premarket_range(bars, date(2026, 10, 17)) is None


def test_levels_use_the_last_finished_session():
    book = Book()
    utc = lambda y, m, d: int(datetime(y, m, d, tzinfo=timezone.utc).timestamp())
    book.daily["RKLB"] = [Bar(utc(2020, 1, 2), 9, 12, 8, 11, 100), Bar(utc(2099, 1, 1), 11, 13, 10, 12, 100)]
    book.quotes["RKLB"] = Quote(0, 0, 12, 11, 13, 10, 100, open=11.5)
    book.premarket["RKLB"] = (11.8, 11.1, 11.4)
    got = levels(book, "RKLB")
    assert (got["prevHigh"], got["prevLow"], got["prevClose"]) == (12, 8, 11)
    assert got["open"] == 11.5 and got["pmHigh"] == 11.8 and got["pmLow"] == 11.1 and got["pmClose"] == 11.4


def test_quote_carries_gap_halt_and_fundamentals():
    book = Book()
    book.fundamentals["RKLB"] = {"floatShares": 5e8, "shortPct": 7.5, "sector": "Industrials"}
    row = _quote_dict(book, "RKLB", Quote(0, 0, 11, 10, 11, 10, 5, open=10.5, halted=True))
    assert row["gapPct"] == 5.0 and row["halted"] is True
    assert row["floatShares"] == 5e8 and row["shortPct"] == 7.5 and row["sector"] == "Industrials"


def test_fundamentals_pick_prefers_detail_and_derives_short_percent():
    item = fundamentals.pick({"detail": {"floatShares": 100.0, "sector": "Tech"}, "mover": {"sharesShort": 10.0}})
    assert item == {"floatShares": 100.0, "shortPct": 10.0, "sector": "Tech", "industry": None}
    assert fundamentals.detail_url("http://h:8000/api/movers", "RKLB") == "http://h:8000/api/stock/RKLB"


def test_marks_hold_fills_and_stop_placements():
    async def go():
        desk = Desk()
        await desk.submit({"type": "manual", "id": "b1", "side": "BUY", "qty": 10, "orderType": "MKT"})
        marks = desk.marks("RKLB")
        fills = [mark for mark in marks if mark["kind"] == "fill"]
        assert fills and fills[-1]["side"] == "BUY" and fills[-1]["qty"] == 10

    asyncio.run(go())


def test_pinned_charts_get_their_own_trade_marks():
    async def go():
        desk = Desk()
        await desk.submit({"type": "manual", "id": "b1", "side": "BUY", "qty": 10, "orderType": "MKT"})
        await desk.control({"type": "pane", "paneId": "g3", "link": "RKLB", "barSize": "1 day", "range": "1Y"})
        await desk.control({"type": "symbol", "symbol": "NVDL"})
        state = desk.state()
        assert state["symbol"] == "NVDL"
        pinned = state["paneMarks"]["RKLB"]
        assert any(mark["kind"] == "fill" and mark["qty"] == 10 for mark in pinned)
        # The desk's own symbol rides in "marks", not twice.
        await desk.control({"type": "symbol", "symbol": "RKLB"})
        assert "RKLB" not in desk.state()["paneMarks"]

    asyncio.run(go())


def test_stop_line_parsing():
    from app.desk import STOP_SENT

    assert STOP_SENT.search("SELL 42 SOXL STP @ 95.22 GTC").group(1) == "95.22"
    assert STOP_SENT.search("Move 34 stop to 53.72").group(1) == "53.72"
    assert STOP_SENT.search("BUY 20 RKLB LMT @ 55.7 DAY") is None


def test_held_symbols_get_quotes_even_when_in_no_list():
    from app.book import Position
    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(":memory:"), lambda: None)
    broker.book.positions["SOXL"] = Position("SOXL", 42, 107.01)
    wanted = broker._wanted()
    assert wanted[0] == broker.book.symbol and "SOXL" in wanted


def test_pinned_panes_keep_their_symbol_when_the_desk_switches():
    async def go():
        desk = Desk()
        await desk.control({"type": "symbol", "symbol": "NVDL"})
        panes = {p["id"]: p for p in desk.state()["panes"]}
        assert panes["d"]["symbol"] == "NVDL" and panes["g3"]["symbol"] == "SPY" and panes["g3"]["link"] == "SPY"
        await desk.control({"type": "pane", "paneId": "d", "barSize": "1 day", "range": "1Y", "link": "qqq"})
        await desk.control({"type": "symbol", "symbol": "AMDL"})
        panes = {p["id"]: p for p in desk.state()["panes"]}
        assert panes["d"]["symbol"] == "QQQ" and panes["m"]["symbol"] == "AMDL"
        await desk.control({"type": "pane", "paneId": "d", "barSize": "1 day", "range": "1Y", "link": ""})
        assert {p["id"]: p for p in desk.state()["panes"]}["d"]["symbol"] == "AMDL"
        assert desk.store.pane_links()["d"] == ""

    asyncio.run(go())


def test_anchored_vwap_drawings():
    import pytest
    from app.errors import DeskError

    async def go():
        desk = Desk()
        for index in range(5):
            await desk.control({"type": "drawing", "op": "add", "kind": "avwap", "t1": 1700000000 + index, "p1": 10})
        assert sum(1 for item in desk.state()["drawings"] if item["kind"] == "avwap") == 5
        with pytest.raises(DeskError, match="At most 5"):
            await desk.control({"type": "drawing", "op": "add", "kind": "avwap", "t1": 1700000100, "p1": 10})

    asyncio.run(go())


def test_demo_ticks_never_put_one_symbol_price_on_another_symbol_chart():
    desk = Desk()
    fake = desk.fake
    pinned = next(pane for pane in fake.book.panes if pane.link == "SPY")
    followers = [pane for pane in fake.book.panes if not pane.link]
    spy_close = pinned.bars[-2].close
    desk_last = fake.book.quotes[fake.book.symbol].last
    assert abs(spy_close - desk_last) > 100  # far apart, so a mix-up would show
    for _ in range(50):
        fake.tick()
    assert pinned.symbol == "SPY" and abs(pinned.bars[-1].close - spy_close) < 50
    for pane in followers:
        # The desk symbol's history is still its own, not the pinned pane's bars.
        assert fake.history(fake.book.symbol, pane.bar_size, pane.range_key) is pane.bars
        assert abs(pane.bars[-2].close - desk_last) < 50
