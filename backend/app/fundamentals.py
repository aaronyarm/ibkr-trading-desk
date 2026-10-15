"""Float, short interest and sector per symbol, from EP Desk's stock detail.

Fetched in the background, one symbol at a time, at most once a New York day per symbol, and kept
in SQLite so a restart does not refetch. Nothing here runs on the order path.
"""

from __future__ import annotations

import json
import logging
import sqlite3

import httpx

log = logging.getLogger("desk")


def detail_url(feed_url: str, symbol: str) -> str:
    """/api/movers -> /api/stock/{symbol} on the same EP Desk."""
    return feed_url.rsplit("/api/", 1)[0] + f"/api/stock/{symbol}"


def pick(payload: dict) -> dict:
    detail = payload.get("detail") or {}
    mover = payload.get("mover") or {}

    def first(*keys):
        for source in (detail, mover):
            for key in keys:
                value = source.get(key)
                if value not in (None, ""):
                    return value
        return None

    short = first("shortPercentOfFloat")
    if short is None:
        shares, floated = first("sharesShort", "shortFloat"), first("floatShares")
        short = round(shares / floated * 100, 2) if shares and floated else None
    return {
        "floatShares": first("floatShares"),
        "shortPct": short,
        "sector": first("sector", "sectorGroup"),
        "industry": first("industry"),
    }


class Fundamentals:
    def __init__(self, conn: sqlite3.Connection, shared: dict[str, dict]):
        self.conn = conn
        self.shared = shared
        conn.execute("create table if not exists fundamentals (symbol text primary key, day text, data text)")
        conn.commit()
        self._day: dict[str, str] = {}
        for symbol, day, raw in conn.execute("select symbol, day, data from fundamentals"):
            try:
                shared[symbol] = json.loads(raw)
                self._day[symbol] = day
            except ValueError:
                continue

    def stale(self, symbols: list[str], day: str) -> list[str]:
        return [symbol for symbol in symbols if self._day.get(symbol) != day]

    async def fetch(self, client: httpx.AsyncClient, feed_url: str, symbol: str, day: str) -> bool:
        try:
            response = await client.get(detail_url(feed_url, symbol), timeout=60)
            response.raise_for_status()
            item = pick(response.json())
        except Exception as exc:
            log.warning("fundamentals for %s failed: %s", symbol, type(exc).__name__)
            # Do not retry a broken symbol all day.
            self._day[symbol] = day
            return False
        self.shared[symbol] = item
        self._day[symbol] = day
        self.conn.execute("insert or replace into fundamentals values (?, ?, ?)", (symbol, day, json.dumps(item)))
        self.conn.commit()
        return True
