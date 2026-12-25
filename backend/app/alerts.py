"""Telegram alerts for a desk nobody is watching.

notify() only appends to a queue; a background task does the sending, so an alert can never slow
or block an order. Repeats of the same key inside its cooldown are dropped. Without
DESK_TELEGRAM_TOKEN and DESK_TELEGRAM_CHAT the desk runs silently.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque

log = logging.getLogger("desk")

API = "https://api.telegram.org/bot{token}/sendMessage"
PREFIX = "Desk · "
# What the trader can switch on and off. An alert with no category always goes out.
CATEGORIES = {
    "fills": "Fills",
    "stops": "Stop hits",
    "rejects": "Order rejections",
    "prices": "Price alerts",
    "protection": "Stop missing or too large",
    "gateway": "Gateway drops and connects",
    "feed": "Stale feed / IB not answering",
    "killswitch": "Kill switch",
}


class Alerts:
    def __init__(self, token: str | None = None, chat: str | None = None):
        self.token = os.environ.get("DESK_TELEGRAM_TOKEN", "") if token is None else token
        self.chat = os.environ.get("DESK_TELEGRAM_CHAT", "") if chat is None else chat
        self.queue: deque[str] = deque(maxlen=200)
        self._last: dict[str, float] = {}
        self._wake = asyncio.Event()
        self.sent: list[str] = []
        self.off: set[str] = set()
        # "LIVE · " while the desk trades real money, so no live message reads like a paper one.
        self.tag = ""

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat)

    def notify(self, text: str, key: str = "", cooldown: float = 0.0, category: str = "") -> bool:
        """Queue one alert. Returns False when its category is off or a repeat inside the cooldown is dropped."""
        if category and category in self.off:
            return False
        now = time.monotonic()
        if key and cooldown and now - self._last.get(key, -1e9) < cooldown:
            return False
        if key:
            self._last[key] = now
        self.queue.append(PREFIX + self.tag + text)
        self._wake.set()
        return True

    async def run(self) -> None:
        if not self.enabled:
            # Tests and a desk without Telegram keep what would have gone out.
            while True:
                await self._wake.wait()
                self._wake.clear()
                while self.queue:
                    self.sent.append(self.queue.popleft())
        import httpx

        async with httpx.AsyncClient(timeout=15) as client:
            while True:
                await self._wake.wait()
                self._wake.clear()
                while self.queue:
                    text = self.queue[0]
                    try:
                        response = await client.post(
                            API.format(token=self.token),
                            json={"chat_id": self.chat, "text": text, "disable_web_page_preview": True},
                        )
                        if response.status_code == 429:
                            await asyncio.sleep(float(response.json().get("parameters", {}).get("retry_after", 5)))
                            continue
                        if response.status_code >= 400:
                            # Never log the URL: it carries the token.
                            log.warning("telegram refused an alert: %s", response.status_code)
                    except Exception as exc:
                        log.warning("telegram alert failed: %s", type(exc).__name__)
                        await asyncio.sleep(10)
                        continue
                    self.queue.popleft()
                    self.sent.append(text)
                    del self.sent[:-50]
