"""News from Massive (Polygon) /v2/reference/news, shown as it comes.

Every article Massive tags with the ticker is kept. Nothing is inferred: sentiment and its
reasoning are Massive's own per-ticker insight, and an article without one has none.
Earnings are not shown because this Massive plan has no earnings data.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

log = logging.getLogger("desk")
BASE = "https://api.polygon.io"
BACKFILL_DAYS = 400
PAGES_PER_PULL = 6
REFRESH_SECONDS = 120


@dataclass
class Article:
    id: str
    time: int
    title: str
    publisher: str
    url: str
    sentiment: str | None
    reason: str
    tickers: str

    def brief(self) -> dict:
        """What the chart needs for every article. Details load on demand."""
        return {"id": self.id, "time": self.time, "title": self.title, "publisher": self.publisher, "sentiment": self.sentiment}

    def full(self) -> dict:
        data = asdict(self)
        data["url"] = _web_url(data["url"])
        data["tickers"] = [item for item in self.tickers.split(",") if item]
        return data


def _web_url(url: str) -> str:
    """Only ordinary web links. Anything else is dropped before it can reach the page."""
    text = str(url or "").strip()
    if text.lower().startswith(("https://", "http://")):
        return text
    return ""


def api_key() -> str:
    """MASSIVE_API_KEY from the process, else from the Windows user environment."""
    key = os.environ.get("MASSIVE_API_KEY", "").strip()
    if key or os.name != "nt":
        return key
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
            return str(winreg.QueryValueEx(handle, "MASSIVE_API_KEY")[0]).strip()
    except OSError:
        return ""


def parse_article(row: dict, symbol: str) -> Article | None:
    try:
        stamp = datetime.fromisoformat(str(row["published_utc"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    insight = next((item for item in row.get("insights") or [] if item.get("ticker") == symbol), None) or {}
    sentiment = insight.get("sentiment")
    return Article(
        id=str(row.get("id") or row.get("article_url") or row.get("title")),
        time=int(stamp.timestamp()),
        title=str(row.get("title") or "").strip(),
        publisher=str((row.get("publisher") or {}).get("name") or ""),
        url=_web_url(row.get("article_url") or ""),
        sentiment=sentiment if sentiment in {"positive", "negative", "neutral"} else None,
        reason=str(insight.get("sentiment_reasoning") or ""),
        tickers=",".join(row.get("tickers") or []),
    )


class NewsStore:
    """Its own connection when the desk uses a file, so news work can run off the event loop."""

    def __init__(self, conn: sqlite3.Connection):
        path = next((row[2] for row in conn.execute("pragma database_list") if row[1] == "main"), "")
        if path:
            conn = sqlite3.connect(path, check_same_thread=False, timeout=5)
            conn.execute("pragma journal_mode=wal")
            conn.execute("pragma synchronous=normal")
        self.conn = conn
        self.lock = threading.Lock()
        conn.execute(
            """create table if not exists news (
                symbol text, id text, time integer, title text, publisher text, url text,
                sentiment text, reason text, tickers text, primary key (symbol, id)
            )"""
        )
        conn.execute("create index if not exists news_time on news (symbol, time)")
        conn.execute("create table if not exists news_meta (symbol text primary key, oldest integer, newest integer)")
        conn.commit()

    def save(self, symbol: str, articles: list[Article]) -> None:
        with self.lock:
            self._save(symbol, articles)

    def _save(self, symbol: str, articles: list[Article]) -> None:
        self.conn.executemany(
            "insert or replace into news values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(symbol, a.id, a.time, a.title, a.publisher, a.url, a.sentiment, a.reason, a.tickers) for a in articles],
        )
        self.conn.commit()

    def load(self, symbol: str, since: int) -> list[Article]:
        with self.lock:
            return self._load(symbol, since)

    def _load(self, symbol: str, since: int) -> list[Article]:
        rows = self.conn.execute(
            "select id, time, title, publisher, url, sentiment, reason, tickers from news "
            "where symbol = ? and time >= ? order by time",
            (symbol, since),
        )
        return [Article(*row) for row in rows]

    def by_ids(self, symbol: str, ids: list[str]) -> list[Article]:
        if not ids:
            return []
        with self.lock:
            return self._by_ids(symbol, ids)

    def _by_ids(self, symbol: str, ids: list[str]) -> list[Article]:
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(
            "select id, time, title, publisher, url, sentiment, reason, tickers from news "
            f"where symbol = ? and id in ({marks}) order by time desc",
            (symbol, *ids),
        )
        return [Article(*row) for row in rows]

    def meta(self, symbol: str) -> tuple[int | None, int | None]:
        with self.lock:
            row = self.conn.execute("select oldest, newest from news_meta where symbol = ?", (symbol,)).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def set_meta(self, symbol: str, oldest: int, newest: int) -> None:
        with self.lock:
            self._set_meta(symbol, oldest, newest)

    def _set_meta(self, symbol: str, oldest: int, newest: int) -> None:
        self.conn.execute(
            "insert into news_meta values (?, ?, ?) on conflict(symbol) do update set oldest = excluded.oldest, newest = excluded.newest",
            (symbol, oldest, newest),
        )
        self.conn.commit()


class NewsService:
    """Pulls new articles first, then walks back toward a year of history a few pages at a time."""

    def __init__(self, conn: sqlite3.Connection, key: str | None = None):
        self.store = NewsStore(conn)
        self.key = api_key() if key is None else key
        self.error = ""
        self._client = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._checked: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    async def _get(self, url: str, params: dict | None = None) -> dict:
        import httpx

        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20)
        # The key goes in a header, never the URL, so no error, log line or status message
        # can carry it. next_url keeps Massive's cursor in its query string, so it is sent as is.
        headers = {"Authorization": f"Bearer {self.key}"}
        try:
            response = await self._client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Massive could not be reached ({type(exc).__name__})") from None
        if response.status_code in {401, 403}:
            raise RuntimeError("Massive refused the key for news")
        if response.status_code == 429:
            raise RuntimeError("Massive is rate limiting news requests (HTTP 429)")
        if response.status_code >= 400:
            raise RuntimeError(f"Massive returned HTTP {response.status_code}")
        return response.json()

    async def _pull(self, symbol: str, after: int | None, before: int | None) -> tuple[list[Article], bool]:
        """Newest first. Returns the articles and whether Massive has more beyond the page cap."""
        params: dict = {"ticker": symbol, "limit": 1000, "order": "desc", "sort": "published_utc"}
        if after is not None:
            params["published_utc.gt"] = _iso(after)
        if before is not None:
            params["published_utc.lt"] = _iso(before)
        url: str | None = f"{BASE}/v2/reference/news"
        found: list[Article] = []
        pages = 0
        while url and pages < PAGES_PER_PULL:
            body = await self._get(url, params)
            pages += 1
            for row in body.get("results") or []:
                article = parse_article(row, symbol)
                if article:
                    found.append(article)
            url, params = body.get("next_url"), None
        return found, bool(url)

    async def refresh(self, symbol: str, force: bool = False) -> bool:
        """True when something new was stored."""
        if not self.enabled:
            return False
        lock = self._locks.setdefault(symbol, asyncio.Lock())
        async with lock:
            if not force and time.time() - self._checked.get(symbol, 0) < REFRESH_SECONDS:
                return False
            self._checked[symbol] = time.time()
            floor = int((datetime.now(timezone.utc) - timedelta(days=BACKFILL_DAYS)).timestamp())
            oldest, newest = await asyncio.to_thread(self.store.meta, symbol)
            try:
                if newest is None:
                    fresh, more = await self._pull(symbol, floor, None)
                    oldest = min((a.time for a in fresh), default=floor) if more else floor
                    newest = max((a.time for a in fresh), default=floor)
                else:
                    fresh, _more = await self._pull(symbol, newest, None)
                    newest = max([newest] + [a.time for a in fresh])
                    if oldest is not None and oldest > floor:
                        older, more = await self._pull(symbol, floor, oldest)
                        fresh += older
                        oldest = min((a.time for a in older), default=floor) if more else floor
                await asyncio.to_thread(self.store.save, symbol, fresh)
                await asyncio.to_thread(self.store.set_meta, symbol, oldest if oldest is not None else floor, newest)
                self.error = ""
                return bool(fresh)
            except Exception as exc:
                reason = self._redact(str(exc))
                self.error = f"News did not load. {reason}"
                log.warning("news for %s failed: %s", symbol, reason)
                return False

    def _redact(self, text: str) -> str:
        """Belt and braces: strip the key from any text bound for a log or the page."""
        text = re.sub(r"(?i)(apiKey=)[^&\s'\"]+", r"\1***", text)
        return text.replace(self.key, "***") if self.key else text

    def payload(self, symbol: str) -> dict:
        since = int((datetime.now(timezone.utc) - timedelta(days=BACKFILL_DAYS)).timestamp())
        articles = self.store.load(symbol, since)
        if not self.enabled:
            status = "Set MASSIVE_API_KEY to see news on the charts"
        else:
            status = self.error
        return {"type": "events", "symbol": symbol, "status": status, "news": [a.brief() for a in articles]}

    async def payload_json(self, symbol: str) -> str:
        """The events message, read and encoded in a worker thread. NVDA alone is about 1.5 MB."""
        return await asyncio.to_thread(lambda: json.dumps(self.payload(symbol)))

    def details(self, symbol: str, ids: list[str]) -> dict:
        return {
            "type": "newsDetail",
            "symbol": symbol,
            "articles": [a.full() for a in self.store.by_ids(symbol, [str(i) for i in ids][:60])],
        }

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def _iso(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
