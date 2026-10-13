"""Desk service. Order messages are applied before any snapshot is built."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict

from app.bars import RANGE_DAYS, STEP_SECONDS
from app.book import FakeBroker, check_modify, fit_sells, last_bars, make_view
from app.errors import DeskError
from app.hotkeys import Modify, Plan, build_manual, build_plan, round_px
from app.ib.session import assert_local_paper
from app.store import Store

log = logging.getLogger("desk")
SYMBOL = re.compile(r"[A-Z][A-Z0-9.]{0,7}")
PUSH_DELAY = 0.1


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
        self._push_task: asyncio.Task | None = None

    def state(self) -> dict:
        if self.mode == "paper" and self.ib is not None:
            payload = self.ib.snapshot(self.message)
        else:
            payload = self.fake.snapshot()
            payload["mode"] = self.mode
            payload["ready"] = self.mode == "demo"
            payload["message"] = self.message
        payload["type"] = "snapshot"
        return payload

    async def submit(self, msg: dict) -> dict:
        started = time.perf_counter()
        outbound: Plan | tuple | None = None
        ib = None
        async with self.lock:
            if self._remember(str(msg.get("id", ""))):
                raise DeskError("Duplicate order")
            self._require_ready()
            broker = self._active()
            paper = self.mode == "paper"
            ib = self.ib if paper else None
            kind = msg.get("type")
            if kind == "cancel":
                order_id = _required(msg, "orderId")
                if paper:
                    outbound = ("cancel", order_id)
                else:
                    broker.cancel_id(order_id)
            elif kind == "modify":
                order_id = _required(msg, "orderId")
                price = round_px(_number(msg.get("price"), "Type a price"))
                if paper:
                    check_modify(broker.book, order_id, price)
                    outbound = Plan(modifies=[Modify(order_id, stop_price=price, limit_price=price)])
                else:
                    broker.modify_price(order_id, price)
            else:
                plan = self._plan(broker.book, msg)
                fit_sells(broker.book, plan)
                if paper:
                    outbound = plan
                else:
                    broker.apply(plan, str(msg.get("id", "")))
        if outbound is not None:
            try:
                if isinstance(outbound, tuple):
                    ib.send_cancel(outbound[1])
                else:
                    await ib.send(outbound)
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
            await self._set_pane(
                _required(msg, "paneId"), _required(msg, "barSize"), _required(msg, "range")
            )
            return
        if kind == "watch":
            await self._watch(msg)
            return
        if kind == "connect":
            port = int(_number(msg.get("port"), "Type a port"))
            client_id = int(_number(msg.get("clientId", 1), "Client id looks wrong"))
            await self.connect(str(msg.get("host", "127.0.0.1")), port, client_id)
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

        async with self.lock:
            old, self.ib = self.ib, None
            if old is not None:
                old.close()
                self.mode = "down"
        broker = IbBroker(self.store, self._on_ib)
        try:
            await broker.connect(host, port, client_id)
        except DeskError:
            broker.close()
            raise
        except Exception as exc:
            broker.close()
            raise DeskError(f"Gateway did not connect. {exc}") from exc
        async with self.lock:
            self.ib = broker
            self.mode = "paper"
            self.message = ""
        await broker.open_streams()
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

    def shutdown(self) -> None:
        if self.ib is not None:
            self.ib.close()
            self.ib = None

    async def run_ticks(self) -> None:
        while True:
            await asyncio.sleep(1)
            if self.mode != "demo":
                continue
            try:
                async with self.lock:
                    self.fake.tick()
                    message = self.fake.live()
                await self._send(message)
            except Exception:
                log.exception("demo tick failed")

    async def push_book(self) -> None:
        async with self.lock:
            message = self._book_message()
        await self._send(message)

    def _book_message(self) -> dict:
        if self.mode == "paper" and self.ib is not None:
            book = self.ib.book
            payload = self.ib.snapshot(self.message)
        else:
            book = self.fake.book
            payload = self.fake.snapshot()
            payload["mode"] = self.mode
            payload["ready"] = self.mode == "demo"
            payload["message"] = self.message
        payload["type"] = "book"
        payload.pop("panes", None)
        payload["bars"] = last_bars(book)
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
        view = make_view(book)
        if msg.get("type") == "manual":
            return build_manual(
                view,
                str(msg.get("side", "")),
                _optional_int(msg.get("qty")) or 0,
                str(msg.get("orderType", "")),
                _optional_float(msg.get("price")),
            )
        if msg.get("type") != "order":
            raise DeskError("Unknown message")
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
            ib = self.ib if self.mode == "paper" else None
        if ib is not None:
            # Quotes, depth, tape and every chart move to the new symbol.
            await ib.resubscribe()
            await ib.reload_panes()
        await self._send(self.state())

    async def _set_pane(self, pane_id: str, bar_size: str, range_key: str) -> None:
        if bar_size not in STEP_SECONDS or range_key not in RANGE_DAYS:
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
        name = str(msg.get("name", "")).strip()[:40]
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
            ib = self.ib if self.mode == "paper" else None
        if ib is not None:
            await ib.resubscribe()
        await self.push_book()

    def _on_ib(self) -> None:
        """IB fires many events a second. Coalesce them into one book push per PUSH_DELAY."""
        if self._push_task is not None and not self._push_task.done():
            return
        self._push_task = asyncio.get_running_loop().create_task(self._delayed_push())

    async def _delayed_push(self) -> None:
        await asyncio.sleep(PUSH_DELAY)
        try:
            await self.push_book()
        except Exception:
            log.exception("book push failed")

    async def _send(self, message: dict) -> None:
        raw = json.dumps(message)
        dead = []
        # Copy: a socket can join or leave while a send is awaited.
        for socket in list(self.sockets):
            try:
                await socket.send_text(raw)
            except Exception:
                dead.append(socket)
        for socket in dead:
            self.sockets.discard(socket)


def _required(msg: dict, key: str) -> str:
    value = msg.get(key)
    if value is None or value == "":
        raise DeskError(f"Message is missing {key}")
    return str(value)


def _number(value, problem: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DeskError(problem) from None
    if number != number or number in {float("inf"), float("-inf")}:
        raise DeskError(problem)
    return number


def _optional_float(value) -> float | None:
    if value is None or value == "":
        return None
    return _number(value, "Price looks wrong")


def _optional_int(value) -> int | None:
    if value is None or value == "":
        return None
    return int(_number(value, "Share size looks wrong"))
