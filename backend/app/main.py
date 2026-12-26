"""Local desk. One socket. Orders are handled before a snapshot is built."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.desk import Desk
from app.errors import DeskError
from app.store import Store

log = logging.getLogger("desk")
# DESK_DB points tests (and any second copy) at their own database, never the live one.
DATA = Path(os.environ.get("DESK_DB") or Path(__file__).resolve().parent.parent / "data" / "desk.sqlite")
ORDER_TYPES = {"order", "manual", "modify", "cancel"}


def _tailscale_origins() -> list[str]:
    """Pages opened on this PC's tailnet address. Localhost stays allowed either way."""
    hosts: list[str] = []
    try:
        ip = subprocess.check_output(["tailscale", "ip", "-4"], text=True, timeout=3).strip().split()
        if ip:
            hosts.append(ip[0])
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        raw = subprocess.check_output(["tailscale", "status", "--json"], text=True, timeout=3)
        name = json.loads(raw).get("Self", {}).get("DNSName", "").rstrip(".")
        if name:
            hosts.append(name)
            short = name.split(".")[0]
            if short and short not in hosts:
                hosts.append(short)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return [f"http://{host}:{port}" for host in hosts for port in (5173, 5174, 8787)]


ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:5174",
    "http://localhost:5174",
    "http://127.0.0.1:8787",
    "http://localhost:8787",
    *_tailscale_origins(),
    *filter(None, os.environ.get("DESK_ORIGINS", "").split(",")),
]
desk = Desk(Store(str(DATA)))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    tasks = [
        asyncio.create_task(desk.run_ticks()),
        asyncio.create_task(desk.run_trails()),
        asyncio.create_task(desk.run_news()),
        asyncio.create_task(desk.run_snapshots()),
        asyncio.create_task(desk.run_chart_timings()),
        asyncio.create_task(desk.resume_gateway()),
        asyncio.create_task(desk.run_ep_feed()),
        asyncio.create_task(desk.alerts.run()),
        asyncio.create_task(desk.run_watch()),
        asyncio.create_task(desk.run_context()),
        asyncio.create_task(desk.run_price_alerts()),
        asyncio.create_task(desk.run_armed()),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        desk.shutdown()
        await desk.news.close()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/api/state")
async def state():
    # async so it runs on the loop thread and never reads the book mid-update.
    return desk.state()


@app.get("/api/chart-timing")
async def chart_timing(recent: int = 50, since: str = ""):
    """Click-to-drawn chart times, kept across restarts: p50/p95 for cached and fresh loads, and the latest
    switches. `since` (a UTC date or time) leaves older ones out, to compare before and after a change."""
    return desk.chart_timing.summary(max(0, min(recent, 1000)), since)


@app.get("/api/page-perf")
async def page_perf():
    """?perf=1 page checks this session, newest first."""
    return list(desk.page_perf)[::-1]


@app.get("/api/plans")
async def plans(since: str = "", mode: str = ""):
    """Each entry's plan with its fills, for the trade journal. `since` is a New York day, `mode` paper or live."""
    return desk.audit.plans(since, mode)


@app.get("/api/audit")
async def audit(limit: int = 300, kind: str | None = None, symbol: str | None = None):
    return desk.audit.recent(limit, kind, symbol)


@app.get("/api/audit.csv")
async def audit_csv(day: str | None = None):
    name = f"desk-audit-{day or 'all'}.csv"
    return PlainTextResponse(
        desk.audit.csv(day),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.websocket("/ws")
async def socket(ws: WebSocket):
    # Browsers do not apply CORS to WebSockets. Without this check any open web page
    # could place orders through the desk.
    origin = ws.headers.get("origin")
    if origin is not None and origin not in ORIGINS:
        log.warning("refused socket from %s", origin)
        await ws.close(code=1008)
        return
    await ws.accept()
    desk.sockets.add(ws)
    # Messages are read while earlier ones are still at work. Each keeps its turn, except Flatten and Close all:
    # they start at once, end a stop key or a buy of their symbol that waits, and never wait for another symbol.
    open_ = True
    running: list[tuple[str | None, asyncio.Task]] = []

    async def work(message: dict, hold, exits: bool, before: list[asyncio.Task]) -> None:
        nonlocal open_
        with hold:
            if before and not exits:
                await asyncio.wait(before)
            try:
                order, answer = message.get("type") in tuple(ORDER_TYPES), None
                # A closed page has shown its orders as lost, so none may start now. An exit still goes:
                # the trader wants out, and a dropped link must not keep the shares.
                if open_ or order and message.get("action") in ("flatten", "panic"):
                    answer = await _handle(message)
                if open_:
                    try:
                        await ws.send_json(answer)
                    except Exception:
                        open_ = False
                if not open_ and order and (answer is None or not answer["ok"]):
                    desk.page_gone(message, answer["message"] if answer else "not sent")
            except Exception:
                log.exception("a message of the page failed")
            if before and exits:
                # Keys pressed before the exit must not go out after it. They end as long as it is held.
                await asyncio.wait(before)

    try:
        await ws.send_json(desk.state())
        await ws.send_text(await desk.news.payload_json(desk.state()["symbol"]))
        while True:
            raw = await ws.receive_text()
            try:
                message = json.loads(raw)
            except ValueError:
                message = None
            if not isinstance(message, dict):
                await ws.send_json({"type": "ack", "id": "", "ok": False, "message": "Message is not JSON"})
                continue
            hold = desk.exit_first(message)
            exits = not isinstance(hold, nullcontext)
            symbol = str(message.get("symbol") or "").strip().upper() if exits and message.get("action") == "flatten" else ""
            # Only an exit of a named symbol lets later messages of other symbols pass.
            wanted = str(message.get("symbol") or "").strip().upper() if message.get("type") in tuple(ORDER_TYPES) else ""
            running = [(name, task) for name, task in running if not task.done()]
            before = [task for name, task in running if not name or not wanted or name == wanted]
            # The hold starts now, before the earlier messages get another turn.
            held = _Held(hold)
            running.append((symbol, asyncio.create_task(work(message, held, exits, before))))
    except WebSocketDisconnect:
        pass
    finally:
        open_ = False
        desk.sockets.discard(ws)
        if running:
            await asyncio.wait([task for _, task in running])


class _Held:
    """A context that was entered already and only has to end."""

    def __init__(self, context):
        self.context = context
        context.__enter__()

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.context.__exit__(None, None, None)


async def _handle(message: dict) -> dict:
    message_id = message.get("id", "")
    try:
        if message.get("type") == "preview":
            return await desk.preview(message)
        if message.get("type") == "newsDetail":
            return desk.news_detail(message)
        if message.get("type") in ORDER_TYPES:
            ack = await desk.submit(message)
            return {"type": "ack", "id": message_id, **ack}
        await desk.control(message)
        return {"type": "ack", "id": message_id, "ok": True, "message": ""}
    except DeskError as exc:
        return {"type": "ack", "id": message_id, "ok": False, "message": exc.message}
    except Exception:
        log.exception("message failed: %s", message.get("type"))
        return {"type": "ack", "id": message_id, "ok": False, "message": "The desk hit an error. Check the log."}


@app.exception_handler(DeskError)
async def desk_error(_request, exc: DeskError):
    return JSONResponse({"ok": False, "message": exc.message}, status_code=400)


class _Page(StaticFiles):
    """The page must never be cached, or a phone keeps one that names a bundle a rebuild deleted.

    Bundles carry a content hash in their name, so they can be cached for good.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path.replace("\\", "/").startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


_PAGE = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if _PAGE.is_dir():
    app.mount("/", _Page(directory=_PAGE, html=True), name="desk")
