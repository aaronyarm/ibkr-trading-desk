"""How long a chart takes to show after a symbol or timeframe change, from the click to the drawn bars.

The page times the whole wait and reports it once the new bars are drawn. The broker adds its own parts:
the contract lookup, IB's history answer, and its total from the request to the landed bars. What is left
(total minus server) is the socket, the push delay and the drawing in the browser.

The records stay in memory for the session and are read from /api/chart-timing.
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from datetime import datetime, timezone

log = logging.getLogger("desk")

# The targets this work aims for, at p95. A switch slower than its target is logged as a warning.
CACHED_TARGET_MS = 500
FRESH_TARGET_MS = 1500
# About one busy session of switches.
KEEP = 1000
# A frontend number past this is a stale wait (a tab asleep, a lost load), not a chart load.
MAX_MS = 120_000


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile. None when there is nothing to rank."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


class ChartTimings:
    def __init__(self, keep: int = KEEP):
        self.records: deque = deque(maxlen=keep)
        # The latest load per pane: what it asked for, when, and the server's parts once it landed.
        self._loads: dict[str, dict] = {}

    def started(self, pane_id: str, symbol: str, bar_size: str, range_key: str, cached: bool) -> None:
        self._loads[pane_id] = {
            "symbol": symbol,
            "barSize": bar_size,
            "range": range_key,
            "cached": cached,
            "at": time.monotonic(),
        }

    def landed(self, pane_id: str, symbol: str, bar_size: str, range_key: str, qualify_ms: int | None, ib_ms: int | None) -> None:
        load = self._loads.get(pane_id)
        if load is None or (load["symbol"], load["barSize"], load["range"]) != (symbol, bar_size, range_key):
            return
        load["serverMs"] = round((time.monotonic() - load["at"]) * 1000)
        load["qualifyMs"] = qualify_ms
        load["ibMs"] = ib_ms

    def rendered(self, pane_id: str, symbol: str, bar_size: str, range_key: str, total_ms: float) -> dict | None:
        """The page drew this pane's new bars total_ms after the click. Returns the record kept."""
        if isinstance(total_ms, bool) or not (isinstance(total_ms, (int, float)) and math.isfinite(total_ms) and 0 <= total_ms <= MAX_MS):
            return None
        load = self._loads.get(pane_id)
        matched = load is not None and (load["symbol"], load["barSize"], load["range"]) == (symbol, bar_size, range_key)
        cached = bool(matched and load["cached"])
        record = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "pane": pane_id,
            "symbol": symbol,
            "barSize": bar_size,
            "range": range_key,
            "cached": cached,
            "totalMs": round(total_ms),
            # Cached bars draw before the fresh load lands, so the server's parts belong to a fresh draw only.
            "serverMs": load.get("serverMs") if matched and not cached else None,
            "qualifyMs": load.get("qualifyMs") if matched and not cached else None,
            "ibMs": load.get("ibMs") if matched and not cached else None,
        }
        self.records.append(record)
        target = CACHED_TARGET_MS if cached else FRESH_TARGET_MS
        if record["totalMs"] > target:
            log.warning(
                "slow chart %s %s %s %s: %d ms (%s; server %s, qualify %s, IB %s)",
                pane_id, symbol, bar_size, range_key, record["totalMs"], "cached" if cached else "fresh",
                record["serverMs"], record["qualifyMs"], record["ibMs"],
            )
        return record

    def summary(self, recent: int = 50) -> dict:
        def stats(rows: list[dict], target: int) -> dict:
            totals = [row["totalMs"] for row in rows]
            return {
                "count": len(totals),
                "p50": percentile(totals, 50),
                "p95": percentile(totals, 95),
                "max": max(totals) if totals else None,
                "targetP95": target,
            }

        rows = list(self.records)
        fresh = [row for row in rows if not row["cached"]]
        return {
            "cached": stats([row for row in rows if row["cached"]], CACHED_TARGET_MS),
            "fresh": stats(fresh, FRESH_TARGET_MS),
            # Where a fresh load's time goes, at p50.
            "freshParts": {
                name: percentile([row[name] for row in fresh if row[name] is not None], 50)
                for name in ("qualifyMs", "ibMs", "serverMs")
            },
            "recent": rows[-recent:][::-1],
        }
