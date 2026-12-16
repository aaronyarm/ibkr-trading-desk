"""Click-to-drawn chart timing: the broker's parts, the page's total, and the session summary."""

import asyncio
import logging

from app.chart_timing import CACHED_TARGET_MS, FRESH_TARGET_MS, ChartTimings, percentile
from app.desk import Desk
from app.store import Store
from tests.test_chart_load import _bar, _broker


def _run(coro):
    return asyncio.run(coro)


def test_fresh_load_keeps_the_server_parts():
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]

        async def history(symbol, bar_size, range_key, ext=False):
            broker._stage_ms[(symbol, bar_size, range_key, ext)] = (12, 340)
            return [_bar(10)], None

        broker._history = history
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        record = broker.timings.rendered(pane.id, "RKLB", pane.bar_size, pane.range_key, 420)
        assert record["cached"] is False
        assert record["qualifyMs"] == 12 and record["ibMs"] == 340
        assert record["serverMs"] is not None and record["totalMs"] == 420

    _run(go())


def test_cached_draw_is_marked_cached_without_server_parts():
    async def go():
        broker = _broker()
        pane = broker.book.panes[0]

        async def history(symbol, bar_size, range_key, ext=False):
            return [_bar(10)], None

        broker._history = history
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        broker.book.symbol = "NVDL"
        await broker.set_pane(pane.id, pane.bar_size, pane.range_key)
        broker.book.symbol = "RKLB"
        broker.start_pane(pane.id, pane.bar_size, pane.range_key)
        record = broker.timings.rendered(pane.id, "RKLB", pane.bar_size, pane.range_key, 40)
        assert record["cached"] is True
        assert record["serverMs"] is None and record["ibMs"] is None
        await asyncio.wait(list(broker._pane_tasks.values()))

    _run(go())


def test_draw_for_another_load_has_no_server_parts():
    timings = ChartTimings()
    timings.started("m", "AAPL", "5 min", "5D", False)
    timings.landed("m", "AAPL", "5 min", "5D", 5, 300)
    record = timings.rendered("m", "TSLA", "5 min", "5D", 900)
    assert record["serverMs"] is None and record["cached"] is False


def test_bad_numbers_are_dropped():
    timings = ChartTimings()
    for bad in (-1, float("nan"), float("inf"), True, "300", None, 10**9):
        assert timings.rendered("m", "AAPL", "5 min", "5D", bad) is None
    assert not timings.records


def test_slow_switch_is_a_warning(caplog):
    timings = ChartTimings()
    with caplog.at_level(logging.WARNING, logger="desk"):
        timings.rendered("m", "AAPL", "5 min", "5D", FRESH_TARGET_MS - 1)
        assert not caplog.records
        timings.rendered("m", "AAPL", "5 min", "5D", FRESH_TARGET_MS + 1)
    assert "slow chart" in caplog.records[0].getMessage()


def test_summary_splits_cached_and_fresh():
    timings = ChartTimings()
    for ms in range(1, 101):
        timings.rendered("m", "AAPL", "5 min", "5D", ms * 10)
    timings.started("d", "AAPL", "1 day", "1Y", True)
    timings.rendered("d", "AAPL", "1 day", "1Y", 30)
    summary = timings.summary(recent=5)
    assert summary["fresh"]["count"] == 100
    assert summary["fresh"]["p50"] == 500 and summary["fresh"]["p95"] == 950
    assert summary["cached"] == {"count": 1, "p50": 30, "p95": 30, "max": 30, "targetP95": CACHED_TARGET_MS}
    assert len(summary["recent"]) == 5 and summary["recent"][0]["pane"] == "d"


def test_percentile_of_nothing_is_none():
    assert percentile([], 95) is None
    assert percentile([7], 95) == 7


def test_desk_keeps_reports_for_ib_charts_only():
    async def go():
        desk = Desk(Store())
        message = {"type": "chartTiming", "paneId": "m", "symbol": "aapl", "barSize": "5 min", "range": "5D", "ms": 250}
        await desk.control(message)
        assert not desk.chart_timing.records, "demo charts are not measured"
        desk.mode, desk.ib = "paper", object()
        await desk.control(message)
        await desk.control({**message, "barSize": "7 min"})
        await desk.control({**message, "symbol": "not a symbol"})
        assert [row["symbol"] for row in desk.chart_timing.records] == ["AAPL"]

    _run(go())
