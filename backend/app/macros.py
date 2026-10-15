"""Custom buttons: a named list of steps the desk runs in order on the active symbol.

Steps:
  {"do": "sell", "pct": 33}         sell that share of the long, limit at the bid (stops shrink to what is left)
  {"do": "stop", "at": "be"}        move the protective stop to cost / lod / mid / l3 / ema10 / ema20
  {"do": "trail", "mode": "ema10"}  trail the stop on the daily 10 or 20 EMA, or "off"
  {"do": "cancel_entries"}          cancel working buy orders for the symbol
  {"do": "flatten"}                 sell the whole long at market

A stop step moves the stop that is working (a price change) rather than cancelling and placing
a new one, so a sell sent by an earlier step stays working. Every step goes through the desk's
normal order path: the same checks, kill switch, watchdog and audit log as a hotkey.
"""

from __future__ import annotations

import json
import re

from app.errors import DeskError

SELL_PCTS = {20, 25, 33, 50, 66, 75, 100}
STOP_AT = {"be": "stop_be", "lod": "stop_lod", "mid": "stop_mid", "l3": "stop_l3", "ema10": "stop_ema10", "ema20": "stop_ema20"}
TRAIL_MODES = {"ema10": ("ma", 10, "ema"), "ema20": ("ma", 20, "ema"), "off": ("off", 0, "ema")}
KEY = "macros"
MAX_MACROS = 24
MAX_STEPS = 6
NAME = re.compile(r"^[\w ./+&()-]{1,24}$")


def check_step(step: dict) -> dict:
    kind = step.get("do") if isinstance(step, dict) else None
    if kind == "sell":
        pct = int(step.get("pct", 0))
        if pct not in SELL_PCTS:
            raise DeskError(f"Sell share must be one of {sorted(SELL_PCTS)}%")
        return {"do": "sell", "pct": pct}
    if kind == "stop":
        at = str(step.get("at", ""))
        if at not in STOP_AT:
            raise DeskError("Unknown stop level")
        return {"do": "stop", "at": at}
    if kind == "trail":
        mode = str(step.get("mode", ""))
        if mode not in TRAIL_MODES:
            raise DeskError("Unknown trail")
        return {"do": "trail", "mode": mode}
    if kind in {"cancel_entries", "flatten"}:
        return {"do": kind}
    raise DeskError("Unknown button step")


def check_macro(item: dict) -> dict:
    name = str(item.get("name", "")).strip()
    if not NAME.fullmatch(name):
        raise DeskError("Name the button (up to 24 letters, numbers, spaces)")
    steps = item.get("steps")
    if not isinstance(steps, list) or not steps:
        raise DeskError("Give the button at least one step")
    if len(steps) > MAX_STEPS:
        raise DeskError(f"At most {MAX_STEPS} steps")
    key = str(item.get("key", "")).strip()[:20]
    return {"id": str(item.get("id") or "").strip()[:20] or name.lower().replace(" ", "-")[:20], "name": name, "key": key, "steps": [check_step(step) for step in steps]}


def load(raw: str | None) -> list[dict]:
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        try:
            out.append(check_macro(item))
        except (DeskError, TypeError, ValueError):
            continue
    return out


def describe(step: dict) -> str:
    if step["do"] == "sell":
        return "Sell all" if step["pct"] == 100 else f"Sell {step['pct']}%"
    if step["do"] == "stop":
        return {"be": "Stop to cost", "lod": "Stop under low of day", "mid": "Stop under day midpoint", "l3": "Stop under 3-day low",
                "ema10": "Stop under 10 EMA", "ema20": "Stop under 20 EMA"}[step["at"]]
    if step["do"] == "trail":
        return "Trail off" if step["mode"] == "off" else f"Trail on {step['mode'][3:]} EMA"
    return "Cancel entries" if step["do"] == "cancel_entries" else "Flatten"
