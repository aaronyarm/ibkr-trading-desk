"""?perf=1 page checks: kept per session, bad values dropped, served newest first."""

import asyncio

from fastapi.testclient import TestClient

from app.desk import Desk
from app.store import Store


def _run(coro):
    return asyncio.run(coro)


GOOD = {
    "type": "pagePerf", "seconds": 30.0, "busyPct": 25.7, "gapP95": 9.7, "gapMax": 17,
    "fps": 59.8, "frameP50": 16.7, "frameP95": 16.8, "frameP99": 16.8, "frameMax": 66.7, "framesOver50": 2,
    "charts": 1, "layoutCharts": 2, "overlays": 4, "width": 390, "height": 844, "dpr": 3,
    "userAgent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)",
}


def test_a_result_is_kept_with_the_mode():
    async def go():
        desk = Desk(Store())
        await desk.control(GOOD)
        [record] = desk.page_perf
        assert record["busyPct"] == 25.7 and record["frameP95"] == 16.8 and record["charts"] == 1
        assert record["mode"] == desk.mode and record["at"]

    _run(go())


def test_bad_values_become_null_and_no_busy_share_is_dropped():
    async def go():
        desk = Desk(Store())
        await desk.control({**GOOD, "fps": float("nan"), "frameP95": -1, "charts": True, "userAgent": "x" * 999})
        record = desk.page_perf[-1]
        assert record["fps"] is None and record["frameP95"] is None and record["charts"] is None
        assert len(record["userAgent"]) == 200
        await desk.control({**GOOD, "busyPct": 140})
        await desk.control({**GOOD, "busyPct": "25"})
        assert len(desk.page_perf) == 1

    _run(go())


def test_endpoint_lists_newest_first(monkeypatch):
    import app.main as main

    desk = Desk(Store())
    monkeypatch.setattr(main, "desk", desk)
    _run(desk.control({**GOOD, "busyPct": 10}))
    _run(desk.control({**GOOD, "busyPct": 20}))
    rows = TestClient(main.app).get("/api/page-perf").json()
    assert [row["busyPct"] for row in rows] == [20, 10]
