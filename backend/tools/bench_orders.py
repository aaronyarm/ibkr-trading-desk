"""Time the desk's order path with a file-backed store, the way the real desk runs.

Run from backend:  .venv\\Scripts\\python -m tools.bench_orders
"""

from __future__ import annotations

import asyncio
import statistics
import tempfile
import time
from pathlib import Path

from app.desk import Desk
from app.news import NewsService
from app.store import Store


async def main() -> None:
    folder = tempfile.mkdtemp()
    store = Store(str(Path(folder) / "bench.sqlite"))
    desk = Desk(store, news=NewsService(store.conn, key=""))
    # Keep the book flat: buy one share and sell it back, over and over.
    timings: dict[str, list[float]] = {"submit": [], "audit.log": []}
    for index in range(300):
        for side in ("BUY", "SELL"):
            started = time.perf_counter()
            await desk.submit({"type": "manual", "id": f"{side}{index}", "side": side, "qty": 1, "orderType": "MKT"})
            timings["submit"].append((time.perf_counter() - started) * 1000)
    for _ in range(300):
        started = time.perf_counter()
        desk.audit.log("request", "demo", "X", "1", "bench")
        timings["audit.log"].append((time.perf_counter() - started) * 1000)
    if hasattr(desk.audit, "flush"):
        desk.audit.flush()
    for name, values in timings.items():
        values.sort()
        p50 = statistics.median(values)
        p99 = values[int(len(values) * 0.99) - 1]
        print(f"{name:10s} p50 {p50:7.3f} ms   p99 {p99:7.3f} ms   max {values[-1]:7.3f} ms")


if __name__ == "__main__":
    asyncio.run(main())
