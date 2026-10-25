"""Which Gateway each trading mode uses, and starting or stopping it when the desk runs beside it.

The trader picks Paper or Live; host and port come from here, never from the page.
Live stays off until the server names both its Gateway unit and the one live account it may trade
(DESK_LIVE_UNIT and DESK_LIVE_ACCOUNT). Only one mode is logged in at a time: IB shares market data
between paper and live, and a second login starves the first of quotes.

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

LIVE_OFF = "Live trading is not set up on this server."
MODES = ("paper", "live")
# Gateway takes 20-60 s to log in after a start; leave room for a slow IB login server.
LOGIN_WAIT_SECONDS = 150.0
RETRY_SECONDS = 3.0
# A live Gateway that is running but not answering after this long is waiting on the IBKR Mobile approval.
APPROVAL_HINT_SECONDS = 20.0
# Telegram reminders while the approval waits, and how many before the desk stops nagging.
APPROVAL_REMIND_SECONDS = 900.0
APPROVAL_REMINDERS = 3
APPROVAL_MESSAGE = (
    "Waiting for you to approve the IB login in IBKR Mobile. Leave it running: "
    "Stop or Disconnect cancels this login and IB has to send a new push."
)
WANT_KEY = "gateway_want"


@dataclass(frozen=True)
class Target:
    mode: str
    host: str
    port: int
    client_id: int
    unit: str
    # Live only: the one account this login must show. Anything else is refused.
    account: str = ""


def live_account() -> str:
    return os.environ.get("DESK_LIVE_ACCOUNT", "").strip().upper()


def live_ready() -> bool:
    return bool(os.environ.get("DESK_LIVE_UNIT", "").strip()) and bool(live_account())


def target(mode: str) -> Target:
    if mode == "live":
        if not live_ready():
            raise DeskError(LIVE_OFF)
        return Target(
            mode="live",
            host=os.environ.get("DESK_LIVE_HOST", "127.0.0.1"),
            port=int(os.environ.get("DESK_LIVE_PORT", "4001")),
            client_id=int(os.environ.get("DESK_LIVE_CLIENT_ID", "1")),
            unit=os.environ.get("DESK_LIVE_UNIT", "").strip(),
            account=live_account(),
        )
    if mode != "paper":
        raise DeskError("Pick Paper or Live.")
    return Target(
        mode="paper",
        host=os.environ.get("DESK_PAPER_HOST", "127.0.0.1"),
        port=int(os.environ.get("DESK_PAPER_PORT", "4002")),
        client_id=int(os.environ.get("DESK_PAPER_CLIENT_ID", "1")),
        unit=os.environ.get("DESK_PAPER_UNIT", ""),
    )


def other(mode: str) -> Target | None:
    """The mode that has to be logged out before this one logs in, when the server runs it."""
    name = "live" if mode == "paper" else "paper"
    if name == "live" and not live_ready():
        return None
    found = target(name)
    return found if found.unit else None


def modes() -> dict:
    """What the Connect control shows. Live stays visible but disabled until the server sets it up."""
    paper = target("paper")
    ready = live_ready()
    return {
        "paper": {"enabled": True, "managed": bool(paper.unit), "reason": ""},
        "live": {
            "enabled": ready,
            "managed": ready,
            "reason": "" if ready else LIVE_OFF,
            "account": live_account() if ready else "",
        },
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
