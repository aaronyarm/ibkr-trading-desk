"""Which Gateway each trading mode uses, and starting or stopping it when the desk runs beside it.

The trader picks Paper or Live; host and port come from here, never from the page.
Live is refused until paper QA is done.

On the server, IB Gateway runs as a systemd unit that logs itself in (IBC). Connect starts the unit
and waits for the login; Disconnect stops it, which logs out of IB. The IB password lives only in
the unit's IBC config on the server. The desk never reads it.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

from app.errors import DeskError

log = logging.getLogger("desk")

LIVE_OFF = "Live trading is off until paper QA is done."
# Gateway takes 20-60 s to log in after a start; leave room for a slow IB login server.
LOGIN_WAIT_SECONDS = 150.0
RETRY_SECONDS = 3.0
WANT_KEY = "gateway_want"


@dataclass(frozen=True)
class Target:
    mode: str
    host: str
    port: int
    client_id: int
    unit: str


def target(mode: str) -> Target:
    if mode == "live":
        raise DeskError(LIVE_OFF)
    if mode != "paper":
        raise DeskError("Pick Paper or Live.")
    return Target(
        mode="paper",
        host=os.environ.get("DESK_PAPER_HOST", "127.0.0.1"),
        port=int(os.environ.get("DESK_PAPER_PORT", "4002")),
        client_id=int(os.environ.get("DESK_PAPER_CLIENT_ID", "1")),
        unit=os.environ.get("DESK_PAPER_UNIT", ""),
    )


def modes() -> dict:
    """What the Connect control shows. Live stays visible but disabled."""
    paper = target("paper")
    return {
        "paper": {"enabled": True, "managed": bool(paper.unit), "reason": ""},
        "live": {"enabled": False, "managed": False, "reason": LIVE_OFF},
    }


async def _systemctl(*args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "systemctl",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    return proc.returncode or 0, out.decode(errors="replace").strip()


async def unit_active(unit: str) -> bool:
    if not unit:
        return False
    _code, out = await _systemctl("is-active", unit)
    return out == "active"


async def start_unit(unit: str) -> None:
    code, out = await _systemctl("start", unit)
    if code:
        log.error("systemctl start %s failed: %s", unit, out)
        raise DeskError(f"Gateway did not start. {out[-200:]}")


async def stop_unit(unit: str) -> None:
    code, out = await _systemctl("stop", unit)
    if code:
        log.error("systemctl stop %s failed: %s", unit, out)
        raise DeskError(f"Gateway did not stop. {out[-200:]}")
