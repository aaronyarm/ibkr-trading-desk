"""Click-to-drawn chart timing: the broker's parts, the page's total, and the session summary."""

import asyncio
import logging
from types import SimpleNamespace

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


def test_summary_splits_cached_and_fresh_and_keeps_daily_apart():
    timings = ChartTimings()
    for ms in range(1, 101):
        timings.rendered("m", "AAPL", "5 min", "5D", ms * 10)
    timings.started("g", "AAPL", "1 min", "session", True)
    timings.rendered("g", "AAPL", "1 min", "session", 30)
    timings.rendered("d", "AAPL", "1 day", "1Y", 4000)
    summary = timings.summary(recent=5)
    intraday = summary["intraday"]
    assert intraday["fresh"]["count"] == 100
    assert intraday["fresh"]["p50"] == 500 and intraday["fresh"]["p95"] == 950
    assert intraday["cached"] == {"count": 1, "p50": 30, "p95": 30, "max": 30, "targetP95": CACHED_TARGET_MS}
    assert summary["daily"]["fresh"]["count"] == 1, "daily loads do not count against the intraday targets"
    assert len(summary["recent"]) == 5 and summary["recent"][0]["pane"] == "d"


def test_queue_server_and_push_parts(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("app.chart_timing.time.monotonic", lambda: clock[0])
    timings = ChartTimings()
    timings.received()
    clock[0] += 0.02
    timings.started("m", "AAPL", "5 min", "5D", False)
    timings.pushed()  # the empty "Loading" snapshot: nothing landed yet
    clock[0] += 0.9
    timings.landed("m", "AAPL", "5 min", "5D", 10, 850)
    clock[0] += 0.11
    timings.pushed()
    record = timings.rendered("m", "AAPL", "5 min", "5D", 1100)
    assert (record["queueMs"], record["serverMs"], record["pushMs"]) == (20, 900, 110)
    assert (record["qualifyMs"], record["ibMs"]) == (10, 850)
    assert timings.summary()["intraday"]["freshParts"]["restMs"] == 70


def test_cached_push_is_timed_and_the_fresh_load_does_not_overwrite_it(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("app.chart_timing.time.monotonic", lambda: clock[0])
    timings = ChartTimings()
    timings.started("m", "AAPL", "5 min", "5D", True)
    clock[0] += 0.005
    timings.pushed()
    clock[0] += 1.0
    timings.landed("m", "AAPL", "5 min", "5D", 10, 900)
    record = timings.rendered("m", "AAPL", "5 min", "5D", 60)
    assert record["cached"] is True and record["pushMs"] == 5
    assert record["serverMs"] is None and record["ibMs"] is None


def test_a_change_message_long_ago_is_not_the_start(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("app.chart_timing.time.monotonic", lambda: clock[0])
    timings = ChartTimings()
    timings.received()
    clock[0] += 30
    timings.started("m", "AAPL", "5 min", "5D", False)  # a retry, not a click
    assert timings.rendered("m", "AAPL", "5 min", "5D", 100)["queueMs"] is None


def test_desk_marks_snapshots_as_pushed():
    async def go():
        desk = Desk(Store())
        desk.chart_timing.started("m", "AAPL", "5 min", "5D", True)
        await desk._send(desk.state())
        assert desk.chart_timing._loads["m"]["sentAt"] is not None

    _run(go())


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


REPORT = {"type": "chartTiming", "paneId": "m", "symbol": "AAPL", "barSize": "5 min", "range": "5D"}


def _file_desk(path):
    desk = Desk(Store(str(path)))
    desk.mode, desk.ib = "paper", SimpleNamespace(close=lambda: None)
    return desk


def test_timings_survive_a_restart(tmp_path):
    async def go():
        first = _file_desk(tmp_path / "desk.sqlite")
        await first.control({**REPORT, "ms": 250})
        await first.save_chart_timings()
        await first.save_chart_timings()  # nothing new: nothing stored twice
        await first.control({**REPORT, "ms": 900})
        first.shutdown()  # a deploy stores what the last pass has not
        again = _file_desk(tmp_path / "desk.sqlite")
        assert [row["totalMs"] for row in again.chart_timing.records] == [250, 900]
        assert not again.chart_timing.unsaved
        again.store.add_chart_timings([{"at": "z", "totalMs": 1}], keep=2)
        assert [row["totalMs"] for row in again.store.chart_timings(10)] == [900, 1]
        again.shutdown()

    _run(go())


def test_a_failed_save_is_tried_again_in_order(tmp_path, monkeypatch):
    async def go():
        desk = _file_desk(tmp_path / "desk.sqlite")
        real = desk.store.add_chart_timings

        def broken(rows, keep):
            raise OSError("disk full")

        monkeypatch.setattr(desk.store, "add_chart_timings", broken)
        await desk.control({**REPORT, "ms": 1})
        await desk.control({**REPORT, "ms": 2})
        await desk.save_chart_timings()
        await desk.control({**REPORT, "ms": 3})
        monkeypatch.setattr(desk.store, "add_chart_timings", real)
        await desk.save_chart_timings()
        assert [row["totalMs"] for row in desk.store.chart_timings(10)] == [1, 2, 3]
        desk.shutdown()

    _run(go())


def test_since_leaves_older_loads_out():
    row = {"barSize": "5 min", "cached": False, "queueMs": None, "serverMs": None, "qualifyMs": None, "ibMs": None, "pushMs": None}
    timings = ChartTimings(saved=[{**row, "at": f"2026-12-{day}T15:00:00+00:00", "totalMs": day} for day in (24, 28, 29)])
    assert timings.summary()["intraday"]["fresh"]["count"] == 3
    later = timings.summary(since="2026-12-28", recent=0)
    assert later["intraday"]["fresh"]["count"] == 2 and later["from"].startswith("2026-12-28") and later["recent"] == []
