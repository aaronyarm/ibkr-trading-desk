"""EP gappers from the EP Desk scanner on the same server, fed into a watchlist.

Names the scanner passes (epScan == "pass") are added to one list as they appear. A name is added
at most once per New York day, so clearing the list or removing a name keeps it off until the
scanner passes it again on a later day. Set DESK_EP_URL to the scanner's /api/movers to turn it on.
"""

from __future__ import annotations

import json
import logging
import os

import httpx

log = logging.getLogger("desk")

LIST_NAME = "EP gappers"
EVERY_SECONDS = 120
SEEN_KEY = "ep_feed_seen"


def feed_url() -> str:
    return os.environ.get("DESK_EP_URL", "").strip()


def passing(payload: dict) -> list[str]:
    """Symbols the scanner passes, strongest gap first."""
    movers = payload.get("movers") if isinstance(payload, dict) else None
    if not isinstance(movers, list):
        return []
    picked = [item for item in movers if isinstance(item, dict) and item.get("epScan") == "pass" and item.get("symbol")]
    picked.sort(key=lambda item: -(item.get("gapPct") or 0))
    return [str(item["symbol"]).upper() for item in picked]


# A rescan scrapes and enriches the whole universe; give it time.
REFRESH_TIMEOUT = 180


async def fetch(url: str, client: httpx.AsyncClient) -> list[str]:
    response = await client.get(url, timeout=15)
    response.raise_for_status()
    return passing(response.json())


def refresh_url(url: str) -> str:
    """/api/movers -> /api/refresh on the same EP Desk."""
    return url.rsplit("/api/", 1)[0] + "/api/refresh"


async def fetch_fresh(url: str, client: httpx.AsyncClient) -> list[str]:
    """Ask EP Desk to rescan. It returns its latest snapshot as is when that is still fresh."""
    response = await client.post(refresh_url(url), timeout=REFRESH_TIMEOUT)
    response.raise_for_status()
    return passing(response.json())


def load_seen(raw: str | None, day: str) -> set[str]:
    try:
        saved = json.loads(raw or "{}")
    except ValueError:
        return set()
    return set(saved.get("symbols", [])) if saved.get("day") == day else set()


def dump_seen(day: str, symbols: set[str]) -> str:
    return json.dumps({"day": day, "symbols": sorted(symbols)})
