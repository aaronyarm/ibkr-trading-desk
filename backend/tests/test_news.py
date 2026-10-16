import asyncio
from datetime import datetime, timedelta, timezone

from app.desk import Desk
from app.news import NewsService, parse_article
from app.store import Store


def _row(i: int, when: datetime, insight: str | None = "positive", tickers=("RKLB",)) -> dict:
    row = {
        "id": f"a{i}",
        "published_utc": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "title": f"Headline {i}",
        "publisher": {"name": "Wire"},
        "article_url": f"https://example.com/{i}",
        "tickers": list(tickers),
    }
    if insight:
        row["insights"] = [
            {"ticker": "OTHER", "sentiment": "negative", "sentiment_reasoning": "not ours"},
            {"ticker": "RKLB", "sentiment": insight, "sentiment_reasoning": f"why {i}"},
        ]
    return row


def test_parse_keeps_massive_sentiment_for_the_symbol_only():
    now = datetime(2026, 10, 13, 14, 0, tzinfo=timezone.utc)
    article = parse_article(_row(1, now), "RKLB")
    assert article.sentiment == "positive" and article.reason == "why 1"
    assert article.time == int(now.timestamp()) and article.tickers == "RKLB"
    bare = parse_article(_row(2, now, insight=None, tickers=("A", "B", "C", "D", "RKLB")), "RKLB")
    assert bare.sentiment is None and bare.reason == ""
    assert parse_article({"title": "no time"}, "RKLB") is None
    hostile = _row(3, now)
    hostile["article_url"] = "javascript:alert(1)"
    assert parse_article(hostile, "RKLB").url == ""


class _FakeMassive(NewsService):
    def __init__(self, pages):
        super().__init__(Store().conn, key="test")
        self.pages = pages
        self.calls = []

    async def _get(self, url, params=None):
        self.calls.append(params)
        return self.pages.pop(0) if self.pages else {"results": []}


def test_refresh_stores_every_tagged_article_and_serves_briefs_then_details():
    async def go():
        now = datetime.now(timezone.utc)
        rows = [_row(i, now - timedelta(days=i)) for i in range(5)]
        rows.append(_row(9, now - timedelta(days=2), insight=None, tickers=("A", "B", "C", "D", "RKLB")))
        service = _FakeMassive([{"results": rows}])
        assert await service.refresh("RKLB", force=True)
        payload = service.payload("RKLB")
        assert payload["status"] == "" and len(payload["news"]) == 6
        assert set(payload["news"][0]) == {"id", "time", "title", "publisher", "sentiment"}
        assert payload["news"] == sorted(payload["news"], key=lambda item: item["time"])
        detail = service.details("RKLB", ["a1", "a9"])["articles"]
        assert {item["id"] for item in detail} == {"a1", "a9"}
        assert next(item for item in detail if item["id"] == "a1")["url"] == "https://example.com/1"

    asyncio.run(go())


def test_second_refresh_asks_only_for_newer_articles():
    async def go():
        now = datetime.now(timezone.utc)
        service = _FakeMassive([{"results": [_row(1, now - timedelta(hours=3))]}, {"results": [_row(2, now)]}])
        await service.refresh("RKLB", force=True)
        await service.refresh("RKLB", force=True)
        assert "published_utc.gt" in service.calls[1]
        assert len(service.payload("RKLB")["news"]) == 2

    asyncio.run(go())


def test_failure_is_reported_not_raised():
    class Broken(_FakeMassive):
        async def _get(self, url, params=None):
            raise RuntimeError("Massive refused the key for news")

    async def go():
        service = Broken([])
        assert await service.refresh("RKLB", force=True) is False
        assert "refused" in service.payload("RKLB")["status"]

    asyncio.run(go())


def test_desk_without_a_key_explains_and_never_calls_out():
    desk = Desk()
    assert not desk.news.enabled
    assert "MASSIVE_API_KEY" in desk.news.payload("RKLB")["status"]
    assert desk.state()["sparks"]["RKLB"]
