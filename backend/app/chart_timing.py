"""How long a chart takes to show after a symbol or timeframe change, from the click to the drawn bars.

The page times the whole wait and reports it once the new bars are drawn. The desk splits its own part:

- queueMs: the change message arrived, to the chart load started (waiting on the desk lock).
- serverMs: the load started, to the bars landed (contract lookup + IB history, and any retry).
  qualifyMs and ibMs are the two IB parts of it. A cached draw has none: its bars were there at the start.
- pushMs: the bars landed, to the snapshot carrying them went out on the socket (includes PUSH_DELAY).

What is left (totalMs minus those) is the socket both ways and the drawing in the browser.

The newest records stay in memory and are read from /api/chart-timing. The desk also stores them every few
seconds, off the order path, and reads them back at start, so normal use builds up the numbers across days.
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
# In memory and read back at start: a few busy sessions of switches.
KEEP = 5000
# A frontend number past this is a stale wait (a tab asleep, a lost load), not a chart load.
MAX_MS = 120_000
# A change message only counts as the start of a load that begins this soon after it.
RECEIVED_WINDOW = 1.0
DAILY_BARS = frozenset({"1 day", "1 week", "1 month"})


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile. None when there is nothing to rank."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def _ms(start: float | None, end: float | None) -> int | None:
    if start is None or end is None:
        return None
    return round((end - start) * 1000)


class ChartTimings:
    def __init__(self, keep: int = KEEP, saved: list[dict] | None = None):
        self.records: deque = deque(saved or (), maxlen=keep)
        # Kept since the last save, oldest first.
        self.unsaved: deque = deque(maxlen=keep)
        # The latest load per pane: what it asked for and when each step happened.
        self._loads: dict[str, dict] = {}
        self._received: float | None = None
        # Chart loads cancelled because a newer one for the same pane started first.
        self.cancelled = 0

    def received(self) -> None:
        """A symbol or chart change message arrived. The loads it starts are timed from here."""
        self._received = time.monotonic()

    def started(self, pane_id: str, symbol: str, bar_size: str, range_key: str, cached: bool) -> None:
        now = time.monotonic()
        received = self._received if self._received is not None and now - self._received < RECEIVED_WINDOW else None
        self._loads[pane_id] = {
            "symbol": symbol,
            "barSize": bar_size,
            "range": range_key,
            "cached": cached,
            "receivedAt": received,
            "startedAt": now,
            # Cached bars are on the pane from the start.
            "landedAt": now if cached else None,
            "sentAt": None,
            "qualifyMs": None,
            "ibMs": None,
        }

    def landed(self, pane_id: str, symbol: str, bar_size: str, range_key: str, qualify_ms: int | None, ib_ms: int | None) -> None:
        load = self._loads.get(pane_id)
        if load is None or load["cached"] or (load["symbol"], load["barSize"], load["range"]) != (symbol, bar_size, range_key):
            return
        load["landedAt"] = time.monotonic()
        load["qualifyMs"] = qualify_ms
        load["ibMs"] = ib_ms

    def pushed(self) -> None:
        """A full snapshot (all pane bars) went out. Every landed, unsent load is now on its way."""
        now = time.monotonic()
        for load in self._loads.values():
            if load["landedAt"] is not None and load["sentAt"] is None:
                load["sentAt"] = now

    def rendered(self, pane_id: str, symbol: str, bar_size: str, range_key: str, total_ms: float) -> dict | None:
        """The page drew this pane's new bars total_ms after the click. Returns the record kept."""
        if isinstance(total_ms, bool) or not (isinstance(total_ms, (int, float)) and math.isfinite(total_ms) and 0 <= total_ms <= MAX_MS):
            return None
        load = self._loads.get(pane_id)
        if load is None or (load["symbol"], load["barSize"], load["range"]) != (symbol, bar_size, range_key):
            load = None
        cached = bool(load and load["cached"])
        record = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "pane": pane_id,
            "symbol": symbol,
            "barSize": bar_size,
            "range": range_key,
            "cached": cached,
            "totalMs": round(total_ms),
            "queueMs": _ms(load["receivedAt"], load["startedAt"]) if load else None,
            "serverMs": _ms(load["startedAt"], load["landedAt"]) if load and not cached else None,
            "qualifyMs": load["qualifyMs"] if load else None,
            "ibMs": load["ibMs"] if load else None,
            "pushMs": _ms(load["landedAt"], load["sentAt"]) if load else None,
        }
        self.records.append(record)
        self.unsaved.append(record)
        target = CACHED_TARGET_MS if cached else FRESH_TARGET_MS
        if record["totalMs"] > target:
            log.warning(
                "slow chart %s %s %s %s: %d ms (%s; queue %s, server %s [qualify %s, IB %s], push %s)",
                pane_id, symbol, bar_size, range_key, record["totalMs"], "cached" if cached else "fresh",
                record["queueMs"], record["serverMs"], record["qualifyMs"], record["ibMs"], record["pushMs"],
            )
        return record

    def take_unsaved(self) -> list[dict]:
        rows = list(self.unsaved)
        self.unsaved.clear()
        return rows

    def put_back(self, rows: list[dict]) -> None:
        """A save failed: the next one tries these again, before anything newer."""
        self.unsaved.extendleft(reversed(rows))

    def summary(self, recent: int = 50, since: str = "") -> dict:
        """`since` (a UTC date or time, 2026-12-28 or 2026-12-28T14:30) leaves older records out."""
        def stats(rows: list[dict], target: int) -> dict:
            totals = [row["totalMs"] for row in rows]
            return {
                "count": len(totals),
                "p50": percentile(totals, 50),
                "p95": percentile(totals, 95),
                "max": max(totals) if totals else None,
                "targetP95": target,
            }

        def parts(rows: list[dict]) -> dict:
            # Where the time goes, at p50. "rest" is the socket and the drawing in the browser.
            names = ("queueMs", "serverMs", "qualifyMs", "ibMs", "pushMs")
            out = {name: percentile([row[name] for row in rows if row[name] is not None], 50) for name in names}
            rests = [
                row["totalMs"] - sum(row[name] or 0 for name in ("queueMs", "serverMs", "pushMs"))
                for row in rows
                if row["pushMs"] is not None
            ]
            out["restMs"] = percentile(rests, 50)
            return out

        def group(rows: list[dict]) -> dict:
            cached = [row for row in rows if row["cached"]]
            fresh = [row for row in rows if not row["cached"]]
            return {
                "cached": stats(cached, CACHED_TARGET_MS),
                "fresh": stats(fresh, FRESH_TARGET_MS),
                "cachedParts": parts(cached),
                "freshParts": parts(fresh),
            }

        rows = [row for row in self.records if row["at"] >= since]
        return {
            "from": rows[0]["at"] if rows else None,
            "to": rows[-1]["at"] if rows else None,
            # The targets are for intraday charts; daily and longer loads are kept apart so they do not skew them.
            "intraday": group([row for row in rows if row["barSize"] not in DAILY_BARS]),
            "daily": group([row for row in rows if row["barSize"] in DAILY_BARS]),
            "cancelledLoads": self.cancelled,
            "recent": rows[::-1][:recent],
        }
