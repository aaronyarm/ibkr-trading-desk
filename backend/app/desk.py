"""Desk service. Order messages are applied before any snapshot is built."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict

from app.bars import IB_BAR, RANGE_DAYS
from app.book import FakeBroker, fit_sells, make_view
from app.errors import DeskError
from app.hotkeys import Modify, Plan, build_manual, build_plan, round_px
from app.ib.session import assert_local_paper
from app.store import Store

log = logging.getLogger("desk")
SYMBOL = re.compile(r"[A-Z.]{1,8}")


class Desk:
    def __init__(self, store: Store | None = None):
        self.store = store or Store(":memory:")
        self.fake = FakeBroker(self.store)
        self.ib = None
        self.mode = "demo"
        self.message = ""
        self.lock = asyncio.Lock()
        self.seen: OrderedDict[str, None] = OrderedDict()
        self.sockets: set = set()
        self._host = "127.0.0.1"
        self._port = 4002
        self._client_id = 1

    def state(self) -> dict:
        if self.mode == "paper" and self.ib is not None:
            payload = self.ib.snapshot(self.message)
        elif self.mode == "down":
            payload = self.fake.snapshot()
            payload["mode"] = "down"
            payload["ready"] = False
            payload["message"] = self.message
        else:
            payload = self.fake.snapshot()
            payload["message"] = self.message
        payload["type"] = "snapshot"
        return payload

    async def submit(self, msg: dict) -> dict:
        started = time.perf_counter()
        outbound: Plan | tuple | None = None
        async with self.lock:
            if self._remember(str(msg.get("id", ""))):
                raise DeskError("Duplicate order")
            self._require_ready()
            broker = self._active()
            kind = msg.get("type")
            if kind == "cancel":
                if self.mode == "paper":
                    outbound = ("cancel", str(msg["orderId"]))
                else:
                    broker.cancel_id(str(msg["orderId"]))
            elif kind == "modify":
                if self.mode == "paper":
                    outbound = self._plan(broker.book, msg)
                else:
                    broker.modify_price(str(msg["orderId"]), float(msg["price"]))
            else:
                plan = self._plan(broker.book, msg)
                fit_sells(broker.book, plan)
                if self.mode == "paper":
                    outbound = plan
                else:
                    broker.apply(plan, str(msg.get("id", "")))
        if outbound is not None:
            try:
                if isinstance(outbound, tuple):
                    self.ib.send_cancel(outbound[1])
                else:
                    await self.ib.send(outbound)
            except DeskError:
                raise
            except Exception as exc:
                raise DeskError(f"The order did not reach IB. {exc}") from exc
        elapsed = (time.perf_counter() - started) * 1_000_000
        log.info("order %s %.0fus", msg.get("action") or msg.get("type"), elapsed)
        await self.push_book()
        return {"ok": True, "message": "Sent"}

    async def control(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "hello":
            await self._send(self.state())
            return
        if kind == "ping":
            await self._send({"type": "pong"})
            return
        if kind == "symbol":
            await self._set_symbol(str(msg.get("symbol", "")))
            return
        if kind == "pane":
            await self._set_pane(str(msg["paneId"]), str(msg["barSize"]), str(msg["range"]))
            return
        if kind == "watch":
            await self._watch(msg)
            return
        if kind == "connect":
            await self.connect(str(msg.get("host", "127.0.0.1")), int(msg["port"]), int(msg.get("clientId", 1)))
            return
        if kind == "disconnect":
            await self.disconnect()
            return
        if kind == "demo":
            await self.use_demo()
            return
        raise DeskError("Unknown message")

    async def connect(self, host: str, port: int, client_id: int) -> None:
        assert_local_paper(host, port)
        from app.ib.client import IbBroker

        self._host, self._port, self._client_id = host, port, client_id
        broker = IbBroker(self.store, self._on_ib)
        try:
            await broker.connect(host, port, client_id)
        except DeskError:
            raise
        except Exception as exc:
            raise DeskError(f"Gateway did not connect. {exc}") from exc
        async with self.lock:
            self.ib = broker
            self.mode = "paper"
            self.message = ""
        await broker.open_streams()
        await self.push_book()
        await self._send(self.state())

    async def disconnect(self) -> None:
        async with self.lock:
            if self.ib is not None:
                self.ib.close()
            self.ib = None
            self.mode = "down"
            self.message = "Disconnected. Orders are off until paper connects again."
        await self._send(self.state())

    async def use_demo(self) -> None:
        async with self.lock:
            if self.ib is not None:
                self.ib.close()
            self.ib = None
            self.mode = "demo"
            self.message = ""
        await self._send(self.state())

    async def run_ticks(self) -> None:
        while True:
            await asyncio.sleep(1)
            if self.mode != "demo":
                continue
            async with self.lock:
                self.fake.tick()
                message = self.fake.live()
            await self._send(message)

    async def push_book(self) -> None:
        async with self.lock:
            message = self._book_message()
        await self._send(message)

    def _book_message(self) -> dict:
        if self.mode == "paper" and self.ib is not None:
            payload = self.ib.snapshot(self.message)
        else:
            payload = self.fake.snapshot()
            payload["mode"] = self.mode
            payload["ready"] = self.mode == "demo"
            payload["message"] = self.message
        payload["type"] = "book"
        payload.pop("panes", None)
        return payload

    def _active(self):
        if self.mode == "paper" and self.ib is not None:
            return self.ib
        return self.fake

    def _require_ready(self) -> None:
        if self.mode == "down":
            raise DeskError("Orders are off until the book syncs")
        if self.mode == "paper" and (self.ib is None or not self.ib.ready):
            raise DeskError("Orders are off until the book syncs")

    def _remember(self, message_id: str) -> bool:
        if not message_id:
            raise DeskError("Order is missing an id")
        if message_id in self.seen:
            return True
        self.seen[message_id] = None
        if len(self.seen) > 2000:
            self.seen.popitem(last=False)
        return False

    def _plan(self, book, msg: dict) -> Plan:
        if msg.get("type") == "modify":
            price = round_px(float(msg["price"]))
            return Plan(modifies=[Modify(str(msg["orderId"]), stop_price=price, limit_price=price)])
        if msg.get("type") == "cancel":
            return Plan()
        view = make_view(book)
        if msg.get("type") == "manual":
            return build_manual(
                view,
                str(msg.get("side", "")),
                int(msg.get("qty") or 0),
                str(msg.get("orderType", "")),
                _optional_float(msg.get("price")),
            )
        return build_plan(
            view,
            str(msg.get("action", "")),
            _optional_float(msg.get("price")),
            _optional_int(msg.get("shares")),
        )

    async def _set_symbol(self, symbol: str) -> None:
        symbol = symbol.strip().upper()
        if not SYMBOL.fullmatch(symbol):
            raise DeskError("Symbol looks wrong")
        async with self.lock:
            self._active().set_symbol(symbol)
        if self.mode == "paper" and self.ib is not None:
            await self.ib.resubscribe()
        await self._send(self.state())

    async def _set_pane(self, pane_id: str, bar_size: str, range_key: str) -> None:
        if bar_size not in IB_BAR or range_key not in RANGE_DAYS:
            raise DeskError("Unknown chart range")
        async with self.lock:
            if self.mode == "paper" and self.ib is not None:
                broker = self.ib
            else:
                self.fake.set_pane(pane_id, bar_size, range_key)
                broker = None
        if broker is not None:
            await broker.set_pane(pane_id, bar_size, range_key)
        await self._send(self.state())

    async def _watch(self, msg: dict) -> None:
        op = msg.get("op")
        name = str(msg.get("name", "")).strip()
        symbol = str(msg.get("symbol", "")).strip().upper()
        if not name:
            raise DeskError("Name the list")
        async with self.lock:
            broker = self._active()
            if op == "add-list":
                broker.add_list(name)
            elif op == "add":
                if not SYMBOL.fullmatch(symbol):
                    raise DeskError("Symbol looks wrong")
                broker.add_symbol(name, symbol)
            elif op == "remove":
                broker.remove_symbol(name, symbol)
            else:
                raise DeskError("Unknown list change")
        if self.mode == "paper" and self.ib is not None:
            await self.ib.resubscribe()
        await self.push_book()

    def _on_ib(self) -> None:
        loop = asyncio.get_running_loop()
        loop.create_task(self.push_book())

    async def _send(self, message: dict) -> None:
        raw = json.dumps(message)
        dead = []
        for socket in self.sockets:
            try:
                await socket.send_text(raw)
            except Exception:
                dead.append(socket)
        for socket in dead:
            self.sockets.discard(socket)


def _optional_float(value) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _optional_int(value) -> int | None:
    if value is None or value == "":
        return None
    return int(value)
