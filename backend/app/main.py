"""Local desk. One socket. Orders are handled before a snapshot is built."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.desk import Desk
from app.errors import DeskError
from app.store import Store

log = logging.getLogger("desk")
DATA = Path(__file__).resolve().parent.parent / "data" / "desk.sqlite"
desk = Desk(Store(str(DATA)))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    import asyncio

    task = asyncio.create_task(desk.run_ticks())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5174",
    ],
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/api/state")
def state():
    return desk.state()


@app.websocket("/ws")
async def socket(ws: WebSocket):
    await ws.accept()
    desk.sockets.add(ws)
    try:
        await ws.send_json(desk.state())
        while True:
            message = await ws.receive_json()
            kind = message.get("type")
            try:
                if kind in {"order", "manual", "modify", "cancel"}:
                    ack = await desk.submit(message)
                    await ws.send_json({"type": "ack", "id": message.get("id"), **ack})
                else:
                    await desk.control(message)
                    await ws.send_json({"type": "ack", "id": message.get("id", ""), "ok": True, "message": ""})
            except DeskError as exc:
                await ws.send_json(
                    {"type": "ack", "id": message.get("id", ""), "ok": False, "message": exc.message}
                )
    except WebSocketDisconnect:
        pass
    finally:
        desk.sockets.discard(ws)


@app.exception_handler(DeskError)
async def desk_error(_request, exc: DeskError):
    return JSONResponse({"ok": False, "message": exc.message}, status_code=400)
