"""Desk service. Order messages are applied before any snapshot is built."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from collections import OrderedDict, deque
from contextlib import nullcontext

from dataclasses import replace
from datetime import datetime, timezone

from app.bars import NY, RANGE_DAYS, STEP_SECONDS
from app.book import (
    SETTINGS,
    WORKING,
    apply_risk,
    FakeBroker,
    _positions as _positions_view,
    _primary_stop,
    describe_plan,
    fit_sells,
    last_bars,
    load_settings,
    setting_key,
    make_view,
    plan_modify,
    plan_moves,
    sell_stops,
    uncovered,
)
from app.alerts import CATEGORIES, Alerts
from app.chart_timing import KEEP as TIMINGS_KEEP, ChartTimings
from app.audit import Audit, ny_day
from app.health import STALE_SECONDS as HEALTH_STALE_SECONDS, assess, before_open, entry_check, extended_hours, in_regular_session, minutes_into_session
from app.errors import DeskError, GatewayUnreachable
from app import gateway
from app.hotkeys import Intent, Modify, Plan, build_manual, build_plan, fraction_qty, round_px
from app.ib.session import assert_local
from app import armed
from app import ep_feed
from app.fundamentals import Fundamentals
from app import calendar as market_calendar
from app import macros
from app import stop_check
from app.held import Held
from app.price_alerts import PriceAlerts, describe, describe_action
from app.news import NewsService
from app.store import Store
from app.trail import Trail, make_trail, next_stop, regular_hours, trail_level

log = logging.getLogger("desk")
SYMBOL = re.compile(r"[A-Z][A-Z0-9.]{0,7}")
PUSH_DELAY = 0.1
TRAIL_EVERY = 10
# Alerts: a Gateway drop is reported only if it outlasts a normal reconnect (the nightly restart takes ~1 min).
DROP_GRACE = 150
# While it stays down, one reminder this often (not one per failed reconnect).
DROP_REMIND = 3 * 3600
# Reconnects in a row that time out with the port open: the Gateway is logged out, not restarting.
LOGGED_OUT_TIMEOUTS = 2
UNPROTECTED_GRACE = 30
# Working buys the kill switch cancels: ask IB again this often (seconds), this many times, then tell the trader.
PULL_RETRY = 10
PULL_TRIES = 3
FEED_GRACE = 30
# Stop check after a reconnect: time between looks while the numbers settle, between looks while
# something is still wrong, and how many looks without an answer from IB before the trader is told.
STOP_CHECK_SETTLE = 3.0
STOP_CHECK_AGAIN = 30.0
STOP_CHECK_MISSES = 3
# The shares and orders of a symbol must stay the same this long before a stop is cut. IB's share count can
# trail a fill, and a stop cut too far leaves shares unprotected.
STOP_CHECK_CUT_AFTER = 30.0
# Told by now even when the numbers never settle.
STOP_CHECK_TELL_AFTER = 15.0
# All fine is looked at again this long after the reconnect: a Gateway that just logged in can list orders late.
STOP_CHECK_LATER = (30.0, 180.0)
# The same words go to Telegram again only after this long, unless the stops were fine in between.
STOP_CHECK_REPEAT = 3600.0
ORH_ACTIONS = {"buy_orh_1", "buy_orh_5", "buy_orh_1_50", "buy_orh_5_50"}
# Actions on every symbol at once: an order for one of these is never held back by the symbol on screen.
DESK_WIDE_ACTIONS = {"panic", "cancel_entries"}
EXITS = {"flatten", "panic"}
# Markets feeds the market strip; Main is where the desk lands. Both can be cleared, not deleted.
PROTECTED_LISTS = {"Markets", "Main"}
BENCHMARK = "SPY"
EP_ORH_KEY = "ep_orh_alerts"
LOCK_DAY_KEY = "kill_switch_day"
# Modes that trade through IB. Anything else (demo, down) uses the made-up book.
BROKER_MODES = frozenset({"paper", "live"})
# Desk-wide number settings and their defaults. stale_seconds: an entry needs a quote this
# fresh (4:00-20:00). repeat_seconds: an identical buy this soon is a double press (0 = off).
DESK_NUMBERS = {"stale_seconds": "15", "repeat_seconds": "2", **armed.SETTINGS}
TELEGRAM_OFF_KEY = "telegram_off"
# Long-term holdings the trader marked "core": no stop warnings, and kept out of trade risk and exposure.
CORE_KEY = "core_symbols"
# How long an alert's action waits for the trader's OK.
ACTION_WAIT = 120
# "SELL 42 SOXL STP @ 95.22 GTC" and "Move 34 stop to 53.72" in a sent order's lines.
STOP_SENT = re.compile(r"(?:SELL \d+ \S+ STP @ |Move \d+ stop to )([0-9]+(?:\.[0-9]+)?)")
TRAIL_TO = re.compile(r"to ([0-9]+(?:\.[0-9]+)?)")
# Settings panel field, store key, check.
SETTING_FIELDS = {
    "tradingCapital": ("trading_capital", lambda value: value >= 0, "Trading capital can't be negative"),
    "riskPct": ("risk_pct", lambda value: 0 < value <= 10, "Risk % has to be above 0 and at most 10"),
    "stopPct": ("stop_pct", lambda value: 0 < value <= 50, "Stop % has to be above 0 and at most 50"),
    "maxPositionPct": ("max_position_pct", lambda value: 1 <= value <= 100, "Max position % has to be 1 to 100"),
    "maxShares": ("max_shares", lambda value: value >= 1, "Max shares has to be at least 1"),
    "maxNotional": ("max_notional", lambda value: value > 0, "Max order value has to be above zero"),
    "maxLossR": ("max_loss_r", lambda value: 0 <= value <= 100, "Daily loss limit has to be 0 (off) to 100 R"),
    "maxLosers": ("max_losers", lambda value: 0 <= value <= 100, "Losing trades limit has to be 0 (off) to 100"),
    "staleSeconds": ("stale_seconds", lambda value: 1 <= value <= 300, "Max quote age has to be 1 to 300 seconds"),
    "repeatSeconds": ("repeat_seconds", lambda value: 0 <= value <= 30, "Double-press window has to be 0 (off) to 30 seconds"),
    "armMaxStopPct": ("arm_max_stop_pct", lambda value: 0 <= value <= 50, "Armed max stop % has to be 0 (no limit) to 50"),
    "armCancelAt": ("arm_cancel_at", lambda value: 0 <= value < 24 * 60, "Armed cancel time has to be a time of day"),
    "armCancelOnLow": ("arm_cancel_on_low", lambda value: value in (0, 1), "Cancel on range low is on or off"),
}


class Desk:
    def __init__(self, store: Store | None = None, news: NewsService | None = None):
        self.store = store or Store(":memory:")
        # Tests build a Desk with no store and must never reach the network.
        self.news = news or NewsService(self.store.conn, key=None if store is not None else "")
        self._news_task: asyncio.Task | None = None
        self.audit = Audit(self.store.conn, on_entry=self._stream_audit)
        self.held = Held(self.store.conn)
        self.alerts = Alerts()
        self.alerts.off = _load_off(self.store.get_setting(TELEGRAM_OFF_KEY))
        self.core: set[str] = _load_core(self.store.get_setting(CORE_KEY))
        # Chart marks (fills, stop moves) per (mode, symbol), dropped on every fill or send.
        self._marks: dict[tuple[str, str], list[dict]] = {}
        self._pushed_marks = ""
        self._pushed_bench = ""
        self._premarket_key: tuple[str, str] | None = None
        self._drop_alerted = False
        self._drop_task: asyncio.Task | None = None
        # Symbol -> when it was first seen held with shares no stop covers, and how many of them the
        # trader was told about; feed problem -> when it started.
        self._unprotected_since: dict[str, float] = {}
        self._unprotected_alerted: dict[str, int] = {}
        self._short_alerted: set[str] = set()
        self._feed_bad_since: float | None = None
        self._feed_alerted = False
        self.ep_refreshing = False
        self._locked_day = ""
        # Kill switch latch per mode: {mode: (New York day, reason)}, read once from the store.
        self._locks: dict[str, tuple[str, str]] = {}
        # Buys the kill switch asked to cancel: (mode, order id) -> (times asked, when last).
        self._pulled: dict[tuple[str, str], tuple[int, float]] = {}
        # Reconnect check: what the desk last saw, and what changed while it was away.
        self._last_snapshot: dict | None = None
        self._saved_snapshot = ""
        self.reconcile: dict | None = None
        # Stops that sell more than is held, found after a reconnect: {symbol: text}, until Got it or fixed.
        self.stop_notices: dict[str, str] = {}
        # Stops IB did not move, until the next move works or the trader clears them.
        self.move_notices: dict[str, str] = {}
        # Symbols whose share count is uncertain. Got it does not clear them: only a clear count does.
        self.count_notices: dict[str, str] = {}
        # Shares that may have no stop after a refused exit. Stays until IBKR confirms a stop or the shares are gone.
        self.bare_notices: dict[str, str] = {}
        self._stop_task: asyncio.Task | None = None
        # What went to Telegram about each symbol, and when. Outlives a short drop, so it is not said twice.
        self._stop_said: dict[str, dict[str, float]] = {}
        self.hotkeys: dict[str, str] = _load_hotkeys(self.store.get_setting("hotkeys"))
        # Chart lines per symbol: horizontal lines on every pane, trendlines on the bar size they were drawn on.
        self.drawings: dict[str, list[dict]] = {}
        for item in self.store.drawings():
            self.drawings.setdefault(item["symbol"], []).append(item)
        self.fake = FakeBroker(self.store)
        self.fake.events = self._broker_event
        self.fundamentals = Fundamentals(self.store.conn, self.fake.book.fundamentals)
        self.price_alerts = PriceAlerts(self.store.conn)
        # Opening-range entries asked for before the range exists, and the highest and lowest last
        # price the desk itself saw inside each one's range: {entry id: [high, low]}.
        self.armed = armed.Armed(self.store.conn)
        self._arm_seen: dict[int, list[float]] = {}
        # Opening range highs per symbol for today's ORH alerts: {symbol: {1: high, 5: high}}.
        self._or_alert: dict[str, dict[int, float]] = {}
        self._or_alert_day = ""
        self._alert_symbols: list[str] = []
        # Alert actions waiting for the trader's OK: alert id -> {symbol, action, text, expires}.
        self.pending_actions: dict[int, dict] = {}
        self.ib = None
        self.chart_timing = ChartTimings(saved=self.store.chart_timings(TIMINGS_KEEP))
        # ?perf=1 page checks (busy share, frame times), newest last. Memory only.
        self.page_perf: deque = deque(maxlen=50)
        self.mode = "demo"
        self.message = ""
        # True while Connect waits for Gateway to start and log in.
        self.connecting = False
        # Wall-clock time the live login started waiting on the phone approval. None when not waiting.
        self.approval_since: float | None = None
        self._connect_task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.seen: OrderedDict[str, None] = OrderedDict()
        self._last_buy: tuple[str, float] = ("", 0.0)
        self.sockets: set = set()
        self._push_task: asyncio.Task | None = None
        self._panes_task: asyncio.Task | None = None
        # Trailing stops per desk mode, then per symbol: a trail runs only in the mode it was set in.
        self.trail_sets: dict[str, dict[str, Trail]] = {}
        for account, symbol, mode, length, mult, ma_kind in self.store.trails():
            self.trail_sets.setdefault(account, {})[symbol] = Trail(symbol, mode, length, mult, ma_kind)

    def state(self) -> dict:
        """Full state for a page: everything a book push carries, plus the calendar, marks and benchmark."""
        payload = self._base_payload()
        payload["type"] = "snapshot"
        payload["calendar"] = market_calendar.upcoming(datetime.now(NY).date())
        payload["marks"] = self.marks(payload["symbol"])
        payload["paneMarks"] = self._pane_marks(payload["symbol"])
        payload["benchmark"] = self._benchmark()
        self._add_desk_state(payload, self._active().book)
        return payload

    def _base_payload(self) -> dict:
        """The active book's own snapshot: IB's when connected, else the demo book's."""
        if self.mode in BROKER_MODES and self.ib is not None:
            return self.ib.snapshot(self.message)
        payload = self.fake.snapshot()
        payload["mode"] = self.mode
        payload["ready"] = self.mode == "demo"
        payload["message"] = self.message
        return payload

    def _add_desk_state(self, payload: dict, book) -> None:
        """What the desk adds to every snapshot and book push. One place, so the two never drift apart."""
        payload["pendingActions"] = list(self.pending_actions.values())
        payload["macros"] = self.macro_list()
        payload["telegram"] = {"enabled": self.alerts.enabled, "categories": CATEGORIES, "off": sorted(self.alerts.off)}
        payload["alerts"] = self.price_alerts.view()
        payload["epOrhAlerts"] = self.store.get_setting(EP_ORH_KEY) == "1"
        payload["epFeed"] = {"enabled": bool(ep_feed.feed_url()), "list": ep_feed.LIST_NAME, "refreshing": self.ep_refreshing}
        self.held.annotate(self.mode, payload["positions"], settled=bool(payload.get("ready")))
        payload["portfolio"] = portfolio(payload["positions"], payload["account"], self.core, self.fake.book.fundamentals)
        payload["gateway"] = {"modes": gateway.modes(), "connecting": self.connecting, "approvalSince": self.approval_since}
        payload["settings"]["hotkeys"] = self.hotkeys
        payload["settings"]["staleSeconds"] = self._setting_number("stale_seconds")
        payload["settings"]["repeatSeconds"] = self._setting_number("repeat_seconds")
        payload["settings"]["armMaxStopPct"] = self._setting_number("arm_max_stop_pct")
        payload["settings"]["armCancelAt"] = self._setting_number("arm_cancel_at")
        payload["settings"]["armCancelOnLow"] = self._setting_number("arm_cancel_on_low")
        payload["armed"] = self.armed.view(self.mode)
        payload["drawings"] = self.drawings.get(payload["symbol"], [])
        payload["trails"] = self._trail_view(book)
        payload["guard"] = self.guard()
        payload["health"] = self.health()
        payload["reconcile"] = self._reconcile_view()

    async def submit(self, msg: dict) -> dict:
        symbol = _plan_symbol(msg) or self._active().book.symbol
        self.audit.log("request", self.mode, symbol, str(msg.get("id", "")), _describe_request(msg), request=_clean(msg))
        try:
            with self.exit_first(msg):
                return await self._submit(msg)
        except DeskError as exc:
            self.audit.log("refused", self.mode, symbol, str(msg.get("id", "")), exc.message)
            raise

    def exit_first(self, msg: dict):
        """Flatten and Close all never wait behind a stop key. One that would be refused anyway changes nothing.
        The socket holds this from the moment the message is in, before those ahead of it are done."""
        ib, action = self.ib, msg.get("action")
        if msg.get("type") != "order" or self.mode not in BROKER_MODES or ib is None or not ib.ready:
            return nullcontext()
        held = [symbol for symbol, position in ib.book.positions.items() if position.qty > 0]
        wanted = str(msg.get("symbol") or ib.book.symbol).strip().upper()
        if action == "flatten" and wanted in held:
            return ib.exit_first([wanted])
        if action == "panic" and msg.get("confirmed") is True and held:
            return ib.exit_first(["*"])
        return nullcontext()

    def _order_lock(self, msg: dict):
        """Orders are planned and sent one at a time, so that two are never sized off the same shares or cash.
        Flatten and Close all size nothing here: the broker sells what it counts, one action per symbol. So they
        do not wait for an order of another symbol."""
        if self.mode in BROKER_MODES and msg.get("type") == "order" and msg.get("action") in EXITS:
            return nullcontext()
        return self.lock

    def page_gone(self, msg: dict, text: str) -> None:
        """An order message ended badly, or was dropped, after its page had lost the link. Say it on the phone."""
        try:
            symbol = str(msg.get("symbol") or "").strip().upper() or _plan_symbol(msg) or self._active().book.symbol
            text = f"The page lost its link. {_describe_request(msg)}: {text}"
            if self.mode in BROKER_MODES:
                self.alerts.notify(f"{symbol}: {text}", category="protection")
            self.audit.log("refused", self.mode, symbol, str(msg.get("id", "")), text)
        except Exception:
            log.exception("telling about an order of a closed page failed")

    async def _submit(self, msg: dict) -> dict:
        started = time.perf_counter()
        received_at = time.time() * 1000
        outbound: Plan | tuple | None = None
        said = ""
        ib = None
        entry_plan: dict | None = None
        await self._ensure_opening_range(msg)
        async with self._order_lock(msg):
            if self._remember(str(msg.get("id", ""))):
                raise DeskError("Duplicate order")
            self._require_ready()
            broker = self._active()
            paper = self.mode in BROKER_MODES  # an IB link, paper or live; the rest is the demo book
            ib = self.ib if paper else None
            kind = msg.get("type")
            buy_key = ""
            if kind == "cancel":
                order_id = _required(msg, "orderId")
                if paper:
                    outbound = ("cancel", order_id)
                else:
                    broker.cancel_id(order_id)
            elif kind == "modify":
                order_id = _required(msg, "orderId")
                price = round_px(_number(msg.get("price"), "Type a price"))
                moves = plan_moves(broker.book, order_id, price)
                self._enforce_move(broker.book, order_id, price, msg)
                if paper:
                    outbound = Plan(modifies=moves)
                else:
                    broker.modify_price(order_id, price)
            else:
                if msg.get("action") == "panic" and msg.get("confirmed") is not True:
                    # Close all sells every position at market. Only the page's typed confirm may send it.
                    raise DeskError("Close all needs its confirm: type Close all in the box.")
                # An armed entry brings its plan, built for its own symbol. Only the desk can put a
                # Plan object in a message: one that came over the socket is JSON and never holds one.
                if not isinstance(msg.get("_plan"), Plan):
                    _check_symbol(broker.book, msg)
                plan = msg["_plan"] if isinstance(msg.get("_plan"), Plan) else self._plan(broker.book, msg)
                fit_sells(broker.book, plan)
                self._enforce_guard(plan)
                self._enforce_health(plan)
                self._enforce_live(broker.book, plan, msg)
                buy_key = self._enforce_repeat(plan)
                described = describe_plan(broker.book, plan)
                lines = described["lines"]
                # Worked out before the send: a fill changes the position it is judged against.
                entry_plan = _entry_plan(broker.book, plan, msg, described)
                if paper:
                    outbound = plan
                else:
                    # Demo fills happen inside apply, so the send is logged first.
                    sent_symbol = _plan_symbol(msg) or broker.book.symbol
                    self.audit.log("sent", self.mode, sent_symbol, str(msg.get("id", "")), "; ".join(lines), lines=lines)
                    self._forget_marks(sent_symbol)
                    broker.apply(plan, str(msg.get("id", "")))
            # Send before releasing the lock. A cancel confirm waits on IB, and the phone
            # and the PC must not size a second order off the same long during that wait.
            if outbound is not None:
                try:
                    if isinstance(outbound, tuple):
                        ib.send_cancel(outbound[1])
                    else:
                        said = await ib.send(outbound) or ""
                except DeskError:
                    raise
                except Exception as exc:
                    raise DeskError(f"The order did not reach IB. {exc}") from exc
                elapsed = int((time.perf_counter() - started) * 1_000_000)
                # Paper: logged only once IB took it, with the time from request to the socket write.
                sent = [f"Cancel {outbound[1]}"] if isinstance(outbound, tuple) else describe_plan(ib.book, outbound)["lines"]
                sent_symbol = _plan_symbol(msg) or (outbound.intents[0].symbol if msg.get("action") == "flatten" else ib.book.symbol)
                self.audit.log(
                    "sent", self.mode, sent_symbol, str(msg.get("id", "")), "; ".join(sent),
                    lines=sent, latency_us=elapsed, **_timing(msg, received_at),
                )
                if entry_plan is not None:
                    self._log_plan(outbound, entry_plan)
                self._forget_marks(sent_symbol)
            else:
                elapsed = int((time.perf_counter() - started) * 1_000_000)
            if buy_key:
                self._last_buy = (buy_key, time.monotonic())
        log.info("order %s %dus", msg.get("action") or msg.get("type"), elapsed)
        # The ack goes out now; the book follows on the next push.
        self._on_ib()
        return {"ok": True, "message": f"Sent. {said}" if said else "Sent", "latencyUs": elapsed}

    def _log_plan(self, plan: Plan, data: dict) -> None:
        """Keep an entry's plan for the trade journal. The order is already out, so a failure here is only logged."""
        try:
            buy = next(intent for intent in plan.intents if intent.side == "BUY" and intent.qty >= 1)
            stop = "no stop" if data["stop"] is None else f"stop {data['stop']:g}, risk ${data['risk'] or 0:,.2f}"
            self.audit.log(
                "plan", self.mode, buy.symbol, buy.order_id, f"Plan {data['action']}: {buy.qty} {buy.symbol}, {stop}", **data
            )
        except Exception:
            log.exception("entry plan not logged")

    async def preview(self, msg: dict) -> dict:
        """Plan an order without sending it. No id is used up and nothing changes."""
        reply = {"type": "preview", "key": msg.get("key", ""), "action": msg.get("action", "")}
        order = {**msg, "type": msg.get("kind", "order")}
        try:
            await self._ensure_opening_range(order)
            async with self.lock:
                book = self._active().book
                if order["type"] == "modify":
                    return {**reply, "ok": True, "message": "", **self._preview_move(book, order)}
                _check_symbol(book, order)
                plan = self._plan(book, order)
                fit_sells(book, plan)
                self._enforce_guard(plan)
                return {**reply, "ok": True, "message": "", **describe_plan(book, plan)}
        except DeskError as exc:
            return {**reply, "ok": False, "message": exc.message}

    async def _ensure_opening_range(self, msg: dict) -> None:
        if msg.get("action") in ORH_ACTIONS and self.mode in BROKER_MODES and self.ib is not None:
            await self.ib.ensure_opening_range()

    async def control(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "hello":
            await self._send(self.state())
            return
        if kind == "ping":
            await self._send({"type": "pong"})
            return
        if kind == "symbol":
            self.chart_timing.received()
            await self._set_symbol(str(msg.get("symbol", "")))
            return
        if kind == "chartTiming":
            self._chart_timing(msg)
            return
        if kind == "pagePerf":
            self._page_perf(msg)
            return
        if kind == "pane":
            self.chart_timing.received()
            ext = msg.get("ext")
            if "link" in msg:
                self._set_link(_required(msg, "paneId"), str(msg.get("link") or ""))
            await self._set_pane(
                _required(msg, "paneId"),
                _required(msg, "barSize"),
                _required(msg, "range"),
                None if ext is None else bool(ext),
            )
            return
        if kind == "watch":
            await self._watch(msg)
            return
        if kind == "connect":
            self.start_connect(str(msg.get("mode", "")))
            return
        if kind == "disconnect":
            await self.disconnect_mode()
            return
        if kind == "demo":
            await self.use_demo()
            return
        if kind == "settings":
            await self.update_settings(msg.get("values") or {})
            return
        if kind == "trail":
            await self.set_trail(msg)
            return
        if kind == "drawing":
            self.change_drawing(msg)
            await self.push_book()
            return
        if kind == "alert":
            await self._alert_control(msg)
            return
        if kind == "telegram":
            off = msg.get("off")
            if not isinstance(off, list) or any(item not in CATEGORIES for item in off):
                raise DeskError("Unknown Telegram alert type")
            self.alerts.off = set(off)
            self.store.set_setting(TELEGRAM_OFF_KEY, json.dumps(sorted(self.alerts.off)))
            await self.push_book()
            return
        if kind == "macro":
            await self._macro_control(msg)
            return
        if kind == "arm":
            await self._arm_control(msg)
            return
        if kind == "alertConfirm":
            await self.confirm_alert_action(int(_number(msg.get("alertId"), "Alert id looks wrong")), bool(msg.get("send")))
            return
        if kind == "epRefresh":
            self.start_ep_refresh()
            return
        if kind == "core":
            symbol = _required(msg, "symbol").strip().upper()
            if msg.get("on"):
                self.core.add(symbol)
            else:
                self.core.discard(symbol)
            self.store.set_setting(CORE_KEY, json.dumps(sorted(self.core)))
            await self.push_book()
            return
        if kind == "reconcileAck":
            self.reconcile = None
            self.stop_notices.clear()
            self.move_notices.clear()
            await self.push_book()
            return
        if kind == "countAccept":
            self._accept_count(msg)
            await self.push_book()
            return
        raise DeskError("Unknown message")

    def _accept_count(self, msg: dict) -> None:
        """Take over IBKR's count for a holding or an order that its list leaves out. Only for the numbers the
        trader saw, and only with the second confirmation. It sends nothing and cancels nothing."""
        ib, symbol = self.ib if self.mode in BROKER_MODES else None, str(msg.get("symbol", "")).strip().upper()
        if ib is None or not ib.ready or not ib.can_accept(symbol):
            raise DeskError(f"There is nothing to confirm for {symbol} now. Look at the numbers again.")
        told, expected, orders = ib.counts.told(symbol), ib.counts.expected(symbol), ib.lost_orders(symbol)
        if (_optional_float(msg.get("told")), _optional_float(msg.get("expected")), msg.get("orders") or []) != (told, expected, orders):
            raise DeskError(f"The {symbol} numbers changed: IBKR reports {told:g}, the desk expects {expected:g}. Nothing was changed. Check again.")
        if msg.get("confirmed") is not True:
            raise DeskError(f"{symbol}: IBKR reports {told:g} shares, the desk expects {expected:g}. Check IBKR first, then confirm. Nothing was changed.")
        ib.accept_count(symbol)
        self.audit.log("reconcile", self.mode, symbol, message=f"{symbol}: the trader checked IBKR and confirmed {told:g} shares. The desk expected {expected:g}."
                       + (f" Confirmed as gone: orders {orders}." if orders else ""))

    async def update_settings(self, values: dict) -> None:
        clean: dict[str, str] = {}
        for name, (key, ok, rule) in SETTING_FIELDS.items():
            if name not in values:
                continue
            number = _number(values[name], f"{name} looks wrong")
            if not ok(number):
                raise DeskError(rule)
            clean[key] = str(number)
        if "confirmOrders" in values:
            clean["confirm_orders"] = "1" if values["confirmOrders"] else "0"
        if "capitalFromCash" in values:
            clean["capital_from_cash"] = "1" if values["capitalFromCash"] else "0"
        if "stopExt" in values:
            clean["stop_ext"] = "1" if values["stopExt"] else "0"
        if "orhStop" in values:
            if values["orhStop"] not in {"lod", "mid", "l3", "pct"}:
                raise DeskError("ORH stop is low of day, half range, 3-day low or % of price")
            clean["orh_stop"] = values["orhStop"]
        if "hotkeys" in values:
            keys = _check_hotkeys(values["hotkeys"])
            clean["hotkeys"] = json.dumps(keys, sort_keys=True)
            self.hotkeys = keys
        self.audit.log("settings", self.mode, message=", ".join(f"{k}={v}" for k, v in clean.items()), values=clean)
        mode = self.mode if self.mode in BROKER_MODES else "paper"
        async with self.lock:
            for key, value in clean.items():
                self.store.set_setting(setting_key(key, mode), value)
            load_settings(self.fake.book, self.store)
            if self.ib is not None:
                load_settings(self.ib.book, self.store, self.ib.mode)
            ib = self.ib if self.mode in BROKER_MODES and self.ib is not None and self.ib.ready else None
        if "stop_ext" in clean and ib is not None:
            changed = ib.set_stop_session(clean["stop_ext"] == "1")
            if changed:
                self.audit.log("settings", self.mode, message=f"Trigger hours changed on {changed} working stop(s)")
        await self._send(self.state())

    async def set_trail(self, msg: dict) -> None:
        symbol = str(msg.get("symbol", "")).strip().upper()
        if not SYMBOL.fullmatch(symbol):
            raise DeskError("Symbol looks wrong")
        mode = str(msg.get("mode", ""))
        async with self.lock:
            account = self._trail_account()
            if mode == "off":
                self.trails.pop(symbol, None)
                self.store.delete_trail(account, symbol)
            else:
                trail = make_trail(symbol, mode, msg.get("length", 22), msg.get("mult", 3), str(msg.get("maKind", "ema")))
                self.trails[symbol] = trail
                self.store.save_trail(account, symbol, trail.mode, trail.length, trail.mult, trail.ma_kind)
        await self.trail_once()
        await self._send(self.state())

    def _trail_account(self) -> str:
        if self.mode == "down":
            raise DeskError("Connect first: a trail belongs to the account it is set on")
        return self.mode

    @property
    def trails(self) -> dict[str, Trail]:
        """The trails of the mode the desk is in now. Disconnected: none."""
        return self.trail_sets.setdefault(self.mode, {}) if self.mode != "down" else {}

    @trails.setter
    def trails(self, value: dict[str, Trail]) -> None:
        self.trail_sets[self.mode] = value

    def _vwap_live(self) -> bool:
        """VWAP trails act in regular hours only. The demo book has no clock to respect."""
        return self.mode not in BROKER_MODES or regular_hours()

    def _trail_view(self, book) -> dict:
        view = {}
        rth = self._vwap_live()
        for symbol, trail in self.trails.items():
            quote = book.quotes.get(symbol)
            level = None
            if quote is not None:
                level = trail_level(trail, book.daily.get(symbol, []), quote.last, quote.high, quote.vwap if rth else 0.0)
            view[symbol] = {**trail.as_dict(), "level": level}
        return view

    async def run_trails(self) -> None:
        while True:
            await asyncio.sleep(TRAIL_EVERY)
            try:
                await self.trail_once()
            except Exception:
                log.exception("trail pass failed")

    async def trail_once(self) -> None:
        """Raise each trailed stop to its level. A held long with no stop gets one."""
        moves: list[Plan] = []
        changed = False
        async with self.lock:
            if self.mode == "down" or (self.mode in BROKER_MODES and (self.ib is None or not self.ib.ready)):
                return
            broker = self._active()
            book = broker.book
            rth = self._vwap_live()
            for symbol, trail in self.trails.items():
                position = book.positions.get(symbol)
                quote = book.quotes.get(symbol)
                if position is None or position.qty <= 0 or quote is None or quote.last <= 0:
                    continue
                level = trail_level(trail, book.daily.get(symbol, []), quote.last, quote.high, quote.vwap if rth else 0.0)
                stop = _primary_stop(book, symbol)
                target = next_stop(level, stop.stop_price if stop else None, quote.last)
                if target is None:
                    continue
                if stop is not None:
                    # Every stop on the long rises, not only the largest: an add leaves two.
                    plan = Plan(modifies=[
                        Modify(item.id, stop_price=target)
                        for item in sell_stops(book, symbol)
                        if item.stop_price < target
                    ])
                else:
                    plan = Plan(
                        intents=[
                            Intent(symbol, "SELL", position.qty, "STP", stop_price=target, tif="GTC", label=f"{trail.mode} trail")
                        ]
                    )
                    try:
                        fit_sells(book, plan)
                    except DeskError:
                        continue
                log.info("trail %s %s -> %s", symbol, stop.stop_price if stop else None, target)
                self.audit.log(
                    "trail",
                    self.mode,
                    symbol,
                    stop.id if stop else "",
                    f"{trail.mode} trail {stop.stop_price if stop else 'new'} -> {target}",
                    old=stop.stop_price if stop else None,
                    new=target,
                )
                changed = True
                if self.mode in BROKER_MODES:
                    moves.append(plan)
                else:
                    broker.apply(plan, f"trail-{symbol}-{int(time.time())}")
            ib = self.ib if self.mode in BROKER_MODES else None
            for plan in moves:
                try:
                    await ib.send(plan)
                except DeskError as exc:
                    # One stop that cannot move must not hold up the others.
                    log.warning("trail not sent: %s", exc.message)
                    if plan.intents:
                        symbol = plan.intents[0].symbol
                        self.alerts.notify(f"{symbol}: {exc.message}", key=f"trail {symbol}", cooldown=3600, category="protection")
        if changed:
            await self.push_book()

    async def connect(self, host: str, port: int, client_id: int, mode: str = "paper", account: str = "") -> None:
        assert_local(host, port, mode)
        from app.ib.client import IbBroker

        async with self.lock:
            await self._let_finish()
            old, self.ib = self.ib, None
            if old is not None:
                old.close()
                self.mode = "down"
        broker = IbBroker(self.store, self._on_ib, mode, account)
        broker.book.fundamentals = self.fake.book.fundamentals
        broker.book.alert_symbols = self.price_alerts.symbols()
        broker.events = self._broker_event
        broker.on_drop = lambda: self._remember_book(broker)
        broker.on_resync = lambda: self._check_after_resync(broker)
        broker.load_ledger = self._saved_ledger
        broker.on_moved = lambda symbol: self.move_notices.pop(symbol, None)
        broker.on_unsure = lambda: self.start_stop_check(broker)
        broker.on_panes = self._on_panes
        broker.timings = self.chart_timing
        try:
            await broker.connect(host, port, client_id)
        except DeskError:
            broker.close()
            raise
        except Exception as exc:
            broker.close()
            raise GatewayUnreachable(f"Gateway did not connect. {exc}") from exc
        except asyncio.CancelledError:
            # Disconnect pressed mid-connect: never leave a half-open client id holding the Gateway.
            broker.close()
            raise
        async with self.lock:
            self.ib = broker
            self.mode = mode
            self.message = ""
            self.alerts.tag = "LIVE · " if mode == "live" else ""
        self.audit.log("connect", mode, message=f"Gateway {host}:{port} account {broker.book.account_id}", account=broker.book.account_id)
        if mode == "live":
            self.alerts.notify(f"LIVE connected: account {broker.book.account_id}. Real money orders are on.", category="gateway")
        saved = self.store.get_setting(_snapshot_key(broker.book.account_id))
        self._report_changes(json.loads(saved) if saved else None, _snapshot(broker.book), "since the desk last ran")
        self.start_stop_check(broker)
        await broker.open_streams()
        await self._send(self.state())

    def start_connect(self, mode: str) -> None:
        """Connect in the background: a Gateway login takes up to a minute and the socket must stay free."""
        gateway.target(mode)
        if self.connecting:
            raise DeskError("Already connecting. Gateway is logging in.")
        self.connecting = True
        self._connect_task = asyncio.get_running_loop().create_task(self._connect_reporting(mode))

    async def _connect_reporting(self, mode: str) -> None:
        try:
            await self.connect_mode(mode)
        except DeskError as exc:
            self.message = exc.message
            self.alerts.notify(f"Connect failed: {exc.message}", key="connect-fail", cooldown=600, category="gateway")
            await self._send({"type": "ack", "id": "", "ok": False, "message": exc.message})
        except Exception:
            log.exception("connect failed")
            self.message = "Connect hit an error. Check the desk log."
            await self._send({"type": "ack", "id": "", "ok": False, "message": self.message})
        finally:
            self.connecting = False
            await self._send(self.state())

    async def connect_mode(self, mode: str) -> None:
        """Connect for a trading mode. Starts the server's Gateway first and waits for its login."""
        target = gateway.target(mode)
        if self.mode in BROKER_MODES and self.mode != target.mode:
            # Switching: drop the other link first so no order can go out on the old account.
            await self.disconnect()
        if not target.unit:
            await self.connect(target.host, target.port, target.client_id, target.mode, target.account)
            return
        # One login at a time: IB shares market data between paper and live, so stop the other Gateway.
        previous = gateway.other(target.mode)
        if previous is not None and await gateway.unit_active(previous.unit):
            self.message = f"Logging out of {previous.mode}…"
            await self._send(self.state())
            await gateway.stop_unit(previous.unit)
            self.audit.log("disconnect", previous.mode, message=f"Stopped {previous.unit} to switch to {target.mode}")
        self.store.set_setting(gateway.WANT_KEY, target.mode)
        if not await gateway.unit_active(target.unit):
            self.message = "Starting Gateway and logging in to IB…"
            if target.mode == "live":
                self.message += " Approve the login in IBKR Mobile if it asks."
                self.alerts.notify("Live Gateway is logging in. Approve the IB login on your phone if it asks.", key="live-2fa", cooldown=300, category="gateway")
            await self._send(self.state())
            await gateway.start_unit(target.unit)
            self.audit.log("connect", target.mode, message=f"Started {target.unit}")
        await self._connect_when_up(target)

    async def _connect_when_up(self, target: gateway.Target) -> None:
        """Connect once Gateway answers.

        A live login waits on the IBKR Mobile approval, which can take as long as the trader takes. While
        the unit runs the desk keeps waiting: giving up invited a Disconnect and Connect, and that restart
        cancels the very push the trader was about to approve. Paper has no approval, so it keeps a deadline.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + gateway.LOGIN_WAIT_SECONDS
        reminded = 0
        last_reminder = 0.0
        try:
            while True:
                try:
                    await self.connect(target.host, target.port, target.client_id, target.mode, target.account)
                    return
                except GatewayUnreachable as exc:
                    if not await gateway.unit_active(target.unit):
                        self.message = "Gateway stopped while logging in. Check the IBC log on the server."
                        raise DeskError(self.message) from exc
                    waited = loop.time() - started
                    if target.mode == "live" and waited >= gateway.APPROVAL_HINT_SECONDS:
                        if self.approval_since is None:
                            self.approval_since = time.time()
                        self.message = gateway.APPROVAL_MESSAGE
                        due = reminded == 0 or loop.time() - last_reminder >= gateway.APPROVAL_REMIND_SECONDS
                        if due and reminded < gateway.APPROVAL_REMINDERS:
                            self.alerts.notify(
                                "IB login is waiting for your approval in IBKR Mobile. Approve it there; do not press Disconnect.",
                                category="gateway",
                            )
                            reminded += 1
                            last_reminder = loop.time()
                    elif target.mode != "live" and loop.time() >= deadline:
                        self.message = f"Gateway did not finish logging in. Check the IBC log on the server. {exc.message}"
                        raise
                    else:
                        self.message = "Gateway is logging in to IB…"
                    await self._send(self.state())
                    await asyncio.sleep(gateway.RETRY_SECONDS)
        finally:
            self.approval_since = None

    async def disconnect_mode(self) -> None:
        """Disconnect, and on the server stop Gateway too so it stays logged out until Connect."""
        task = self._connect_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        wanted = self.store.get_setting(gateway.WANT_KEY) or ""
        mode = self.mode if self.mode in BROKER_MODES else (wanted if wanted in gateway.MODES else "paper")
        await self.disconnect()
        try:
            target = gateway.target(mode)
        except DeskError:
            target = gateway.target("paper")
        if target.unit:
            self.store.set_setting(gateway.WANT_KEY, "")
            await gateway.stop_unit(target.unit)
            self.audit.log("disconnect", target.mode, message=f"Stopped {target.unit}")
            async with self.lock:
                self.message = "Disconnected. Gateway is stopped and logged out until you connect."
            await self._send(self.state())

    async def resume_gateway(self) -> None:
        """After a desk or server restart, connect again if the trader left it connected."""
        wanted = self.store.get_setting(gateway.WANT_KEY) or ""
        if wanted not in gateway.MODES:
            return
        try:
            target = gateway.target(wanted)
        except DeskError:
            return
        if not target.unit:
            return
        if self.connecting:
            return
        self.connecting = True
        await self._connect_reporting(target.mode)

    async def disconnect(self) -> None:
        async with self.lock:
            await self._let_finish()
            was = self.mode if self.mode in BROKER_MODES else "paper"
            if self.ib is not None:
                self.ib.close()
            self.ib = None
            self.mode = "down"
            self.message = "Disconnected. Orders are off until you connect again."
            self.alerts.tag = ""
        self.audit.log("disconnect", was, message="Disconnected by the trader")
        await self._send(self.state())

    async def use_demo(self) -> None:
        async with self.lock:
            await self._let_finish()
            if self.ib is not None:
                self.ib.close()
            self.ib = None
            self.mode = "demo"
            self.message = ""
            self.alerts.tag = ""
        await self._send(self.state())

    async def _let_finish(self) -> None:
        """Before the link is closed on purpose: an exit between its cancel and its sell must not be cut off,
        and what the desk knows about the shares is saved."""
        if isinstance(self.mode, str) and self.mode in BROKER_MODES and hasattr(self.ib, "idle"):
            await self.ib.idle()
            self._save_ledger()

    def _save_ledger(self) -> None:
        if self.mode in BROKER_MODES and hasattr(self.ib, "ledger") and self.ib.book.account_id:
            snap = self._full_snapshot()
            self._saved_snapshot = json.dumps(snap, sort_keys=True)
            self.store.set_setting(_snapshot_key(snap["account"]), self._saved_snapshot)

    def _full_snapshot(self) -> dict:
        """What the page shows last, and what the next run needs to know about the shares."""
        snap = self._last_snapshot or _snapshot(self.ib.book)
        return {**snap, "ledger": self.ib.ledger(), "bare": self.bare_notices} if hasattr(self.ib, "ledger") else snap

    def _saved_ledger(self, account: str) -> dict:
        saved = json.loads(self.store.get_setting(_snapshot_key(account)) or "{}")
        self.bare_notices.update(saved.get("bare", {}))
        return saved.get("ledger", {})

    def shutdown(self) -> None:
        if self.ib is not None:
            self._save_ledger()
            self.ib.close()
            self.ib = None
        self.audit.close()
        rows = self.chart_timing.take_unsaved()
        if rows:
            try:
                self.store.add_chart_timings(rows, TIMINGS_KEEP)
            except Exception:
                log.exception("chart timing save failed")

    async def run_ticks(self) -> None:
        # DESK_DEMO_TICK speeds the demo book up to live-like rates for page benchmarks.
        step = float(os.environ.get("DESK_DEMO_TICK", "1") or 1)
        while True:
            await asyncio.sleep(step)
            if self.mode != "demo":
                continue
            try:
                async with self.lock:
                    self.fake.tick()
                    message = self.fake.live()
                    # Ticks carry the positions too, so they get the same dates, core tags and risk summary.
                    self.held.annotate(self.mode, message["positions"])
                    message["portfolio"] = portfolio(message["positions"], message["account"], self.core, self.fake.book.fundamentals)
                await self._send(message)
            except Exception:
                log.exception("demo tick failed")

    async def push_book(self) -> None:
        async with self.lock:
            self._pull_buys()
            message = self._book_message()
        await self._send(message)

    def _book_message(self) -> dict:
        book = self._active().book
        payload = self._base_payload()
        payload["type"] = "book"
        # Marks and the benchmark change rarely; a book push carries them only when they do.
        marks = self.marks(payload["symbol"])
        marks_key = f"{payload['symbol']}|{len(marks)}|{marks[-1]['t'] if marks else 0}"
        pane_marks = self._pane_marks(payload["symbol"])
        marks_key += "|" + ",".join(f"{sym}:{len(rows)}:{rows[-1]['t'] if rows else 0}" for sym, rows in sorted(pane_marks.items()))
        if marks_key != self._pushed_marks:
            self._pushed_marks = marks_key
            payload["marks"] = marks
            payload["paneMarks"] = pane_marks
        bench = self._benchmark()
        bench_key = f"{len(bench)}|{bench[-1][0] if bench else 0}"
        if bench_key != self._pushed_bench:
            self._pushed_bench = bench_key
            payload["benchmark"] = bench
        self._add_desk_state(payload, book)
        payload.pop("panes", None)
        payload["bars"] = last_bars(book)
        if self.mode in BROKER_MODES and self.ib is not None and self.ib.ready:
            self._last_snapshot = _snapshot(book)
        return payload

    def guard(self) -> dict:
        """Kill switch state for the page. Entries lock for the rest of the New York day."""
        book = self._active().book
        apply_risk(book)
        account_r = 0.0
        if book.r_dollars:
            from app.book import _account

            # Core holdings are not trades: their day neither trips the switch nor hides a trading loss.
            account_r = (_account(book)["dayPnl"] - _core_day(book, self.core)) / book.r_dollars
        losers = self.audit.losing_trades(ny_day(), self.mode)
        reason = ""
        if book.max_loss_r and account_r <= -book.max_loss_r:
            reason = f"Day is {account_r:.2f}R, past the {book.max_loss_r:g}R loss limit"
        elif book.max_losers and losers >= book.max_losers:
            reason = f"{losers} losing {'trade' if losers == 1 else 'trades'} today, the limit is {book.max_losers}"
        # Only a settled book can trip the switch: right after a connect, P&L is not real yet. On paper
        # and live that also means IB's own day P&L, sent today: without it the book's figure is P&L
        # since cost, and a swing trade down 3R since entry would latch a whole day's lock at connect.
        settled = self.mode not in BROKER_MODES or (
            self.ib is not None and self.ib.ready and _priced(book)
            and book.day_override is not None and book.day_override_day == ny_day()
        )
        if reason and not settled:
            reason = ""
        day = ny_day()
        held = self._lock_for(self.mode, day)
        if held:
            # Latched: a day that bounces back after the limit does not reopen entries.
            reason = held
        elif reason:
            if self.mode in BROKER_MODES:
                # Remembered in the store, so a restart keeps the lock and does not alert it again.
                self._save_lock(self.mode, day, reason)
                self.alerts.notify(f"Kill switch: new entries locked for today. {reason}", category="killswitch")
            if self._locked_day != f"{self.mode}:{day}":
                self._locked_day = f"{self.mode}:{day}"
                self.audit.log("lock", self.mode, book.symbol, message=f"New entries locked. {reason}")
        return {
            "locked": bool(reason),
            "reason": reason,
            "dayR": round(account_r, 2),
            "losers": losers,
            "maxLossR": book.max_loss_r,
            "maxLosers": book.max_losers,
        }

    def _lock_for(self, mode: str, day: str) -> str:
        """The reason entries are latched off for `mode` on `day`, or "" when they are not.

        Only paper and live latch: demo money is made up, so its switch follows the numbers.
        """
        if mode not in BROKER_MODES:
            return ""
        cached = self._locks.get(mode)
        if cached is None:
            cached = ("", "")
            raw = self.store.get_setting(f"{LOCK_DAY_KEY}.{mode}")
            if raw:
                try:
                    data = json.loads(raw)
                    cached = (str(data.get("day", "")), str(data.get("reason", "")))
                except (ValueError, AttributeError):
                    pass
            elif self.store.get_setting(LOCK_DAY_KEY) == f"{mode}:{day}":
                # Written by an older desk, before the lock kept its reason.
                cached = (day, "The kill switch tripped earlier today")
            self._locks[mode] = cached
        return cached[1] if cached[0] == day else ""

    def _save_lock(self, mode: str, day: str, reason: str) -> None:
        self._locks[mode] = (day, reason)
        self.store.set_setting(f"{LOCK_DAY_KEY}.{mode}", json.dumps({"day": day, "reason": reason}))

    def _pull_buys(self) -> bool:
        """Kill switch: cancel every buy still working once entries are locked. Sell orders stay.

        Runs under the order lock, on every book push and every watch pass, so a buy that was on its
        way out when the switch tripped goes too. True when it asked for at least one cancel.
        """
        if self.mode in BROKER_MODES:
            if self.ib is None or not self.ib.ready:
                return False
        elif self.mode != "demo":
            return False
        broker = self._active()
        book = broker.book
        buys = [
            order for order in book.orders
            if order.side == "BUY" and order.status in WORKING and order.status != "PendingCancel"
            # A buy on a short closes it: that is an exit.
            and not (order.symbol in book.positions and book.positions[order.symbol].qty < 0)
        ]
        if not buys or not self.guard()["locked"]:
            return False
        now = time.monotonic()
        asked = []
        for order in buys:
            key = (self.mode, order.id)
            tries, last = self._pulled.get(key, (0, 0.0))
            if tries > PULL_TRIES or (tries and now - last < PULL_RETRY):
                continue
            self._pulled[key] = (tries + 1, now)
            text = f"BUY {order.qty} {order.symbol}"
            if tries == PULL_TRIES:
                self.audit.log("lock", self.mode, order.symbol, order.id, f"{text} is still working after {PULL_TRIES} cancels")
                self.alerts.notify(
                    f"Kill switch: {text} is STILL WORKING after {PULL_TRIES} cancels. Cancel it by hand.", category="killswitch"
                )
                continue
            try:
                if self.mode in BROKER_MODES:
                    self.ib.send_cancel(order.id)
                else:
                    broker.cancel_id(order.id)
            except Exception as exc:
                log.warning("kill switch could not cancel %s: %s", order.id, exc)
                continue
            self.audit.log("lock", self.mode, order.symbol, order.id, f"Cancelling {text}: entries are locked")
            asked.append((tries, text))
        first = [text for tries, text in asked if tries == 0]
        if first and self.mode in BROKER_MODES:
            self.alerts.notify(f"Kill switch: cancelling working buys: {', '.join(first)}.", category="killswitch")
        return bool(asked)

    def change_drawing(self, msg: dict) -> None:
        op = msg.get("op")
        symbol = self._active().book.symbol
        items = self.drawings.setdefault(symbol, [])
        if op == "clear":
            items.clear()
            self.store.clear_drawings(symbol)
            return
        if op == "delete":
            drawing_id = _required(msg, "id")
            self.drawings[symbol] = [item for item in items if item["id"] != drawing_id]
            self.store.delete_drawing(drawing_id)
            return
        if op == "move":
            drawing_id = _required(msg, "id")
            item = next((entry for entry in items if entry["id"] == drawing_id), None)
            if item is None:
                raise DeskError("That line is gone")
            item["p1"] = round_px(_positive(msg.get("price")))
            self.store.save_drawing(item)
            return
        if op != "add":
            raise DeskError("Unknown line change")
        if len(items) >= 200:
            raise DeskError("That symbol has 200 lines already")
        kind = msg.get("kind")
        if kind == "h":
            item = {"id": _drawing_id(), "symbol": symbol, "kind": "h", "barSize": "", "t1": None,
                    "p1": round_px(_positive(msg.get("price"))), "t2": None, "p2": None}
        elif kind == "trend":
            t1, t2 = int(_number(msg.get("t1"), "Line time looks wrong")), int(_number(msg.get("t2"), "Line time looks wrong"))
            if t1 == t2:
                raise DeskError("Pick two different bars")
            item = {"id": _drawing_id(), "symbol": symbol, "kind": "trend", "barSize": str(msg.get("barSize", "")),
                    "t1": t1, "p1": round_px(_positive(msg.get("p1"))), "t2": t2, "p2": round_px(_positive(msg.get("p2")))}
            if item["t1"] > item["t2"]:
                item["t1"], item["t2"], item["p1"], item["p2"] = item["t2"], item["t1"], item["p2"], item["p1"]
        elif kind == "avwap":
            # Anchored VWAP from the bar at t1; p1 is that bar's close, for the label.
            if sum(1 for entry in items if entry["kind"] == "avwap") >= 5:
                raise DeskError("At most 5 anchored VWAPs per symbol")
            item = {"id": _drawing_id(), "symbol": symbol, "kind": "avwap", "barSize": str(msg.get("barSize", "")),
                    "t1": int(_number(msg.get("t1"), "Anchor time looks wrong")), "p1": round_px(_positive(msg.get("p1"))),
                    "t2": None, "p2": None}
        else:
            raise DeskError("Unknown line")
        items.append(item)
        self.store.save_drawing(item)

    def health(self) -> dict:
        """Watchdog state for the page. Demo is always healthy."""
        if self.mode not in BROKER_MODES or self.ib is None:
            return {"ok": self.mode != "down", "reason": "" if self.mode != "down" else "Gateway is not connected",
                    "rttMs": None, "quoteAge": None, "ackMs": None, "ackMedianMs": None}
        ib = self.ib
        symbol = ib.book.symbol
        age = ib.quote_age(symbol)
        ok, reason = assess(
            connected=ib.ib is not None and ib.ib.isConnected(),
            ready=ib.ready,
            beat_fails=ib.beat_fails,
            quote_age=age,
            symbol=symbol,
            session_open=in_regular_session(),
        )
        last, median = ib.ack_stats()
        return {
            "ok": ok,
            "reason": reason,
            "rttMs": ib.rtt_ms,
            "quoteAge": None if age is None else round(age, 1),
            "ackMs": last,
            "ackMedianMs": median,
        }

    def _link_problem(self) -> str:
        """Why the IB link cannot take an entry (not connected, not synced, not answering), or ""."""
        ib = self.ib
        ok, reason = assess(
            connected=ib.ib is not None and ib.ib.isConnected(),
            ready=ib.ready,
            beat_fails=ib.beat_fails,
            quote_age=None,
            symbol="",
            session_open=False,
        )
        return "" if ok else reason

    def _enforce_health(self, plan: Plan) -> None:
        """A bad feed or a silent IB blocks entries. Exits still go out."""
        if self.mode not in BROKER_MODES:
            return
        if not any(intent.side == "BUY" and intent.qty >= 1 for intent in plan.intents):
            return
        ib = self.ib
        # The link itself: connected, synced, answering. Quote age is judged below, per symbol bought,
        # so a stale chart symbol never blocks an armed entry or alert buy on another one.
        reason = self._link_problem()
        if reason:
            raise DeskError(f"Entries are blocked: {reason}. Exits still work.")
        stale = self._setting_number("stale_seconds")
        if in_regular_session():
            # Never looser in the session than the watchdog's own limit.
            stale = min(stale, HEALTH_STALE_SECONDS)
        for symbol in {intent.symbol for intent in plan.intents if intent.side == "BUY"}:
            # Per symbol: one symbol without a live permission must not block the others.
            reason = entry_check(ib.data_type.get(symbol, 1), ib.quote_age(symbol), stale, extended_hours())
            if reason:
                raise DeskError(f"Entries are blocked: {symbol} {reason}. Exits still work.")

    def _remember_book(self, broker) -> None:
        if broker.ready:
            self._last_snapshot = _snapshot(broker.book)

    def _check_after_resync(self, broker) -> None:
        self._report_changes(self._last_snapshot, _snapshot(broker.book), "while the Gateway was down")
        self.start_stop_check(broker)

    def _report_changes(self, before: dict | None, after: dict, when: str) -> None:
        items = diff_snapshots(before, after)
        self._last_snapshot = after
        if not items:
            return
        self.reconcile = {"time": time.time(), "when": when, "account": after.get("account", ""), "items": items}
        for item in items:
            self.audit.log("reconcile", self.mode, item.get("symbol", ""), item.get("ref", ""), f"{item['text']} ({when})")
        self._on_ib()

    def _reconcile_view(self) -> dict | None:
        """The reconnect report, with stops that are too large on top."""
        if not (self.stop_notices or self.move_notices or self.count_notices or self.bare_notices) or self.mode == "demo":
            return self.reconcile
        base = self.reconcile or {"time": time.time(), "when": "", "account": "", "items": []}
        notices = [{"kind": "bare", "symbol": symbol, "ref": "", "text": text} for symbol, text in self.bare_notices.items()]
        for symbol, text in self.count_notices.items():
            item = {"kind": "count", "symbol": symbol, "ref": "", "text": text}
            if self.ib is not None and self.ib.can_accept(symbol):
                item |= {"told": self.ib.counts.told(symbol), "expected": self.ib.counts.expected(symbol), "orders": self.ib.lost_orders(symbol)}
            notices.append(item)
        notices += [{"kind": "stop-size", "symbol": symbol, "ref": "", "text": text} for symbol, text in [*self.move_notices.items(), *self.stop_notices.items()]]
        return {**base, "items": notices + base["items"]}

    # Stops larger than the position

    def start_stop_check(self, broker) -> None:
        """Runs after every connect, reconnect and restored link. A new one replaces the old."""
        if self._stop_task is not None:
            self._stop_task.cancel()
        self.stop_notices.clear()
        try:
            self._stop_task = asyncio.get_running_loop().create_task(self._run_stop_check(broker))
        except RuntimeError:
            self._stop_task = None

    def _checking(self, broker) -> bool:
        return self.ib is broker and self.mode in BROKER_MODES and broker.ready

    async def _run_stop_check(self, broker) -> None:
        """Look, wait until the numbers hold still, act once, look again until every stop fits. A dropped link
        ends it, and the next reconnect starts it over: nothing it needs is remembered, so a crash at any point
        loses nothing. The order lock is held only to send the cut, never while waiting for IB."""
        told: dict[str, str] = {}
        cut: dict[str, stop_check.Cut] = {}
        steady: dict[str, tuple[float, tuple]] = {}
        since: dict[str, float] = {}
        fine: dict[str, int] = {}
        later = list(STOP_CHECK_LATER)
        start = time.monotonic()
        misses = looks = 0
        while self._checking(broker):
            wait = STOP_CHECK_SETTLE
            try:
                moves = dict(broker.moves)
                now = await broker.read_account()
                if not self._checking(broker):
                    return
                at = time.monotonic()
                if now is None:
                    misses += 1
                    if misses >= STOP_CHECK_MISSES:
                        wait = STOP_CHECK_AGAIN
                        self._tell_stop(told, "", "The desk could not check your stops against your shares: IBKR did not send the full list. "
                                        "Nothing was changed. Check them in IBKR. The desk keeps trying.")
                else:
                    misses, looks = 0, looks + 1
                    views = {symbol: now.of(symbol) for symbol in {order.symbol for order in now.orders}}
                    steady = {
                        symbol: steady[symbol] if symbol in steady and steady[symbol][1] == view else (at, view)
                        for symbol, view in views.items()
                    }
                    age = {symbol: at - stamp for symbol, (stamp, _) in steady.items()}
                    sure = {symbol for symbol in age if age[symbol] >= STOP_CHECK_CUT_AFTER}
                    found = {item.symbol: item for item in stop_check.findings(now, sure)}
                    # Without a certain share count nothing can be said about the stops. The count has its own notice.
                    unsure = broker.unsure()
                    found = {symbol: item for symbol, item in found.items() if symbol not in unsure}
                    self._stops_fixed(told, cut, fine, found, now, unsure)
                    since = {symbol: since.get(symbol, at) for symbol in found}
                    for symbol, item in found.items():
                        if age[symbol] >= STOP_CHECK_SETTLE or at - since[symbol] >= STOP_CHECK_TELL_AFTER:
                            await self._handle_stop(broker, told, cut, item, moves.get(symbol, 0))
                    if found:
                        young = any(symbol not in sure for symbol in found) and at - min(since.values()) < 2 * STOP_CHECK_CUT_AFTER
                        wait = STOP_CHECK_SETTLE if young or cut else STOP_CHECK_AGAIN
                    elif looks >= 2 and all(value >= STOP_CHECK_SETTLE for value in age.values()):
                        while later and later[0] <= at - start:
                            later.pop(0)
                        if not later:
                            return
                        wait = later[0] - (at - start)
            except Exception:
                log.exception("stop check failed")
            await asyncio.sleep(wait)

    async def _handle_stop(self, broker, told: dict[str, str], cut: dict[str, stop_check.Cut], item, moves: int) -> None:
        """Tell the trader, and cut the stop when that is allowed."""
        head = stop_check.headline(item)
        sent = cut.get(item.symbol)
        if sent is not None:
            # One try. Repeating a change IB refused could only add to the mess.
            self._tell_stop(told, item.symbol, f"{head} IBKR did not confirm cutting stop #{sent.id} from {sent.was} to {sent.to}. Check it in IBKR and change it there.")
            return
        if item.cut is None:
            self._tell_stop(told, item.symbol, f"{head} {item.why}")
            return
        change = f"stop #{item.cut.id} from {item.cut.was} to {item.cut.to}"
        async with self.lock:
            if not self._checking(broker) or broker.moves.get(item.symbol, 0) != moves:
                return  # something happened since the look, so look again
            try:
                broker.cut_stop(item.cut.id, item.cut.was, item.cut.to)
            except DeskError as exc:
                # Nothing reached IB, so the next look may try again.
                self._tell_stop(told, item.symbol, f"{head} The desk could not cut {change} yet. {exc.message}. Check it in IBKR.")
                return
            cut[item.symbol] = item.cut
        self._tell_stop(told, item.symbol, f"{head} Cutting {change}. Waiting for IBKR.")

    def _stops_fixed(self, told: dict[str, str], cut: dict[str, stop_check.Cut], fine: dict[str, int], found: dict, now, unsure: dict) -> None:
        for symbol, sent in list(cut.items()):
            # Only what IB itself lists counts as confirmed: the trader may have fixed it by hand.
            if any(o.client == now.client and o.id == sent.id and o.qty == sent.to for o in now.orders):
                del cut[symbol]
                self._tell_stop(told, symbol, f"{symbol}: IBKR confirmed the change. Stop #{sent.id} is now {sent.to} shares, down from {sent.was}.")
                if symbol not in found:
                    self._stop_said.pop(symbol, None)
                    told.pop(symbol, None)
        for symbol in list(fine):
            if symbol in found:
                del fine[symbol]
        for symbol in [symbol for symbol in self._stop_said if symbol not in found and symbol not in unsure]:
            # One look can miss an order that IB lists late, so it takes two.
            fine[symbol] = fine.get(symbol, 0) + 1
            if fine[symbol] < 2:
                continue
            for memory in (fine, cut, told, self.stop_notices, self._stop_said):
                memory.pop(symbol, None)
            self.alerts.notify(f"{symbol}: the stops fit your shares again." if symbol else "Your stops were checked. IBKR answers again.", category="protection")
        self._on_ib()

    def _tell_stop(self, told: dict[str, str], symbol: str, text: str) -> None:
        """On the page, on Telegram and in the Log. The same words are said once."""
        if told.get(symbol) == text:
            return
        told[symbol] = text
        self.stop_notices[symbol] = text
        said, at = self._stop_said.setdefault(symbol, {}), time.monotonic()
        if at - said.get(text, float("-inf")) >= STOP_CHECK_REPEAT:
            said[text] = at
            self.alerts.notify(text, category="protection")
            self.audit.log("reconcile", self.mode, symbol, message=text)
            log.warning("stop check: %s", text)
        self._on_ib()

    async def run_snapshots(self) -> None:
        """Save what the desk sees every few seconds, so a restart can say what changed."""
        while True:
            await asyncio.sleep(5)
            snap = self._last_snapshot
            if self.mode not in BROKER_MODES or snap is None:
                continue
            snap = self._full_snapshot()
            raw = json.dumps(snap, sort_keys=True)
            if raw == self._saved_snapshot:
                continue
            try:
                await asyncio.to_thread(self.store.write_isolated, _snapshot_key(snap.get("account", "")), raw)
                self._saved_snapshot = raw
            except Exception:
                log.exception("snapshot save failed")

    async def run_chart_timings(self) -> None:
        while True:
            await asyncio.sleep(5)
            await self.save_chart_timings()

    async def save_chart_timings(self) -> None:
        """Store new chart load times in a worker thread. A failed save is tried again on the next pass."""
        rows = self.chart_timing.take_unsaved()
        if not rows:
            return
        try:
            await asyncio.to_thread(self.store.add_chart_timings, rows, TIMINGS_KEEP)
        except Exception:
            self.chart_timing.put_back(rows)
            log.exception("chart timing save failed")

    def _enforce_live(self, book, plan: Plan, msg: dict) -> None:
        """Real money: every buy needs the trader's confirm and stays under the live size cap.

        Checked here, on the server, so no hotkey, button or alert can skip it. Sells, stops,
        moves, cancels and flatten never come through here: getting out is never slowed down.
        """
        if self.mode != "live":
            return
        buys = [intent for intent in plan.intents if intent.side == "BUY" and intent.qty >= 1]
        if not buys:
            return
        if msg.get("confirmed") is not True:
            raise DeskError("Live entries need a confirm. Send it from the confirm card.")
        for intent in buys:
            # The order's own symbol: an armed entry or alert buy is not for the symbol on the chart.
            quote = book.quotes.get(intent.symbol)
            ref = intent.limit_price or intent.stop_price or (quote.ask if quote and quote.ask > 0 else 0) or (quote.last if quote else 0)
            if not ref or ref <= 0:
                raise DeskError(f"No price for {intent.symbol}, so the live size cap cannot be checked")
            dollars = intent.qty * float(ref)
            if intent.qty > book.max_shares:
                raise DeskError(f"{intent.qty} shares is over the live cap of {book.max_shares}")
            if dollars > book.max_notional:
                raise DeskError(f"${dollars:,.0f} is over the live cap of ${book.max_notional:,.0f} per order")

    def _enforce_move(self, book, order_id: str, price: float, msg: dict) -> None:
        """A moved buy passes the checks a new one does. Moving a sell, or a buy limit down, is always free.

        A buy stop is checked both ways: moving its trigger down brings the entry closer.
        """
        order = next(item for item in book.orders if item.id == order_id)
        if order.side != "BUY" or (order.order_type == "LMT" and order.limit_price is not None and price <= order.limit_price):
            return
        plan = _moved_buy(book, order, price)
        self._enforce_guard(plan)
        buy = plan.intents[0]
        dollars = buy.qty * float(buy.limit_price or buy.stop_price or price)
        if buy.qty > book.max_shares or dollars > book.max_notional:
            raise DeskError(f"Order is over the size cap ({book.max_shares:,} shares or ${book.max_notional:,.0f})")
        self._enforce_health(plan)
        self._enforce_live(book, plan, msg)

    def _preview_move(self, book, msg: dict) -> dict:
        """What a drag would do: the move, and for a buy its size and its risk to the attached stop."""
        order_id = _required(msg, "orderId")
        price = round_px(_number(msg.get("price"), "Type a price"))
        moves = plan_moves(book, order_id, price)
        # The confirm is what the preview is for, so it is not asked for here.
        self._enforce_move(book, order_id, price, {**msg, "confirmed": True})
        order = next(item for item in book.orders if item.id == order_id)
        summary = describe_plan(book, _moved_buy(book, order, price)) if order.side == "BUY" else {}
        return {**summary, "lines": describe_plan(book, Plan(modifies=moves))["lines"]}

    def _setting_number(self, key: str) -> float:
        """A desk-wide number setting (not per mode), read fresh so a change applies at once."""
        try:
            return float(self.store.get_setting(key) or DESK_NUMBERS[key])
        except ValueError:
            return float(DESK_NUMBERS[key])

    def _enforce_repeat(self, plan: Plan) -> str:
        """Refuse a buy identical to one that went out a moment ago: a double press, not a second entry.

        Returns the buy's key, recorded only once the send succeeds, so a failed send never blocks a retry.
        """
        buys = [(intent.symbol, intent.qty, intent.order_type) for intent in plan.intents if intent.side == "BUY" and intent.qty >= 1]
        if not buys:
            return ""
        key = repr(buys)
        last_key, last_at = self._last_buy
        if key == last_key and time.monotonic() - last_at < self._setting_number("repeat_seconds"):
            raise DeskError("The same buy went out a moment ago, so this one was not sent. To add a second, press again after 2 seconds.")
        return key

    def _enforce_guard(self, plan: Plan) -> None:
        """Exits always pass. Anything that buys waits for tomorrow once a limit is hit."""
        if not any(intent.side == "BUY" and intent.qty >= 1 for intent in plan.intents):
            return
        state = self.guard()
        if state["locked"]:
            raise DeskError(f"Entries are locked for today. {state['reason']}.")

    def marks(self, symbol: str) -> list[dict]:
        """Fills and stop placements for the chart, oldest first, from the audit log."""
        key = (self.mode, symbol)
        cached = self._marks.get(key)
        if cached is not None:
            return cached
        self.audit.flush()
        rows = self.store.conn.execute(
            "select ts, kind, message, data from audit where mode = ? and symbol = ? and kind in ('fill', 'sent', 'trail') "
            "order by id desc limit 400",
            (self.mode, symbol),
        ).fetchall()
        marks: list[dict] = []
        for stamp, kind, message, raw in reversed(rows):
            try:
                data = json.loads(raw or "{}")
            except ValueError:
                data = {}
            if kind == "fill":
                marks.append(
                    {"t": stamp, "kind": "fill", "side": data.get("side"), "qty": data.get("qty"), "price": data.get("price"), "label": data.get("label") or ""}
                )
                continue
            for line in data.get("lines") or [message or ""]:
                found = STOP_SENT.search(line) or (TRAIL_TO.search(line) if kind == "trail" else None)
                if found:
                    marks.append({"t": stamp, "kind": "stop", "price": float(found.group(1)), "label": "trail" if kind == "trail" else ""})
        self._marks[key] = marks
        return marks

    def _pane_marks(self, desk_symbol: str) -> dict[str, list[dict]]:
        """Marks for charts pinned to another symbol, so a pinned chart shows its trades too."""
        return {
            pane.link: self.marks(pane.link)
            for pane in self._active().book.panes
            if pane.link and pane.link != desk_symbol
        }

    def _benchmark(self) -> list[list[float]]:
        """SPY daily closes for the relative-strength line: [time, close]."""
        bars = self._active().book.daily.get(BENCHMARK) or []
        return [[bar.time, bar.close] for bar in bars]

    async def run_context(self) -> None:
        """Background context: EP Desk fundamentals for listed symbols, premarket range for the active one."""
        import httpx

        await asyncio.sleep(5)
        async with httpx.AsyncClient() as client:
            while True:
                try:
                    await self._premarket_pass()
                    await self._fundamentals_pass(client)
                except Exception:
                    log.exception("context pass failed")
                await asyncio.sleep(20)

    async def _premarket_pass(self) -> None:
        if self.mode not in BROKER_MODES or self.ib is None or not self.ib.ready:
            return
        symbol = self.ib.book.symbol
        key = (symbol, ny_day())
        # Load once per symbol and day, and keep refreshing while the premarket is still running.
        if key == self._premarket_key and not before_open():
            return
        self._premarket_key = key
        await self.ib.ensure_premarket(symbol)

    async def _fundamentals_pass(self, client) -> None:
        url = ep_feed.feed_url()
        if not url:
            return
        book = self._active().book
        listed = [item for names in book.lists.values() for item in names if item]
        wanted = list(dict.fromkeys([book.symbol, *listed]))
        day = ny_day()
        changed = False
        for symbol in self.fundamentals.stale(wanted, day)[:10]:
            changed |= await self.fundamentals.fetch(client, url, symbol, day)
        if changed:
            if self.ib is not None:
                self.ib.book.fundamentals = self.fake.book.fundamentals
            await self.push_book()

    def _broker_event(self, kind: str, symbol: str, ref: str, **data) -> None:
        if kind == "fill":
            message = f"{data.get('side')} {data.get('qty')} {symbol} @ {data.get('price')}"
            if self.mode in BROKER_MODES:
                label = str(data.get("label") or "")
                head = "Stop hit" if label == "stop" else "Filled"
                self.alerts.notify(
                    f"{head}: {message}" + (f" ({label})" if label and label != "stop" else ""),
                    category="stops" if label == "stop" else "fills",
                )
        if kind == "reject":
            message = str(data.get("status", ""))
            if self.mode in BROKER_MODES and data.pop("stop", False):
                self.move_notices[symbol] = f"{symbol}: {message}"
                # A trail tries again every few seconds, each time at a new price.
                same = re.sub(r" to (\d+ shares at )?[\d.]+\d", "", message)
                self.alerts.notify(f"{symbol}: {message}", key=f"unmoved {symbol} {same}", cooldown=900, category="protection")
            elif self.mode in BROKER_MODES:
                self.alerts.notify(f"Order rejected · {symbol} · {message}", category="rejects")
        elif kind == "stop":
            # Where a stop really is, read from IB after it gave no answer to a change.
            message = str(data.get("status", ""))
            if set(re.findall(r"#(\d+)", self.move_notices.get(symbol, ""))) <= {ref} and data.get("ok"):
                self.move_notices.pop(symbol, None)
            else:
                self.move_notices[symbol] = f"{symbol}: {message}"
            self.alerts.notify(f"{symbol}: {message}", category="protection")
        elif kind == "count":
            message = f"{symbol}: {data.get('status', '')}" if symbol else str(data.get("status", ""))
            if not data.get("ok"):
                self.count_notices[symbol] = message
            else:
                self.count_notices.pop(symbol, None)
                if "Check the size" in message:
                    self.move_notices[symbol] = message
            self.alerts.notify(message, category="protection")
        elif kind == "bare":
            # No category: this one can not be switched off.
            message = f"{symbol}: {data.get('status', '')}"
            self.bare_notices[symbol] = message
            self.alerts.notify(f"URGENT · {message}")
            self._on_ib()
        elif kind in {"disconnect", "connect"}:
            message = str(data.get("status", ""))
            if self.mode in BROKER_MODES:
                self._gateway_event(kind, message)
        elif kind == "realized":
            message = f"Realized {data.get('value')}"
        else:
            message = str(data.get("status", ""))
        self.audit.log("reconcile" if kind in {"stop", "count", "bare"} else kind, self.mode, symbol, ref, message, **data)
        if kind in {"fill", "trail"}:
            self._forget_marks(symbol)

    def _forget_marks(self, symbol: str) -> None:
        """Drop cached marks; the next book push re-reads them (after the order is out, never before)."""
        for key in [key for key in self._marks if key[1] == symbol]:
            del self._marks[key]

    def _gateway_event(self, kind: str, status: str) -> None:
        if kind == "connect":
            if self._drop_task is not None:
                self._drop_task.cancel()
                self._drop_task = None
            if self._drop_alerted:
                self._drop_alerted = False
                self.alerts.notify(f"Gateway is back. {status}", category="gateway")
            return
        if "Reconnect stopped" in status or "not a paper account" in status or "not the live account" in status:
            self.alerts.notify(f"Gateway reconnect refused: {status}", key="refused", cooldown=600, category="gateway")
            return
        if self._drop_task is None or self._drop_task.done():
            try:
                self._drop_task = asyncio.get_running_loop().create_task(self._alert_if_still_down())
            except RuntimeError:
                pass

    async def _alert_if_still_down(self) -> None:
        """One alert per outage after the grace, then a reminder every DROP_REMIND while still down."""
        await asyncio.sleep(DROP_GRACE)
        while self._still_down():
            first = not self._drop_alerted
            self._drop_alerted = True
            self.alerts.notify(self._drop_text(first), category="gateway")
            await asyncio.sleep(DROP_REMIND)

    def _still_down(self) -> bool:
        ib = self.ib
        return self.mode in BROKER_MODES and ib is not None and ib.want and not ib.ready

    def _drop_text(self, first: bool) -> str:
        lead = f"Gateway has been down for {DROP_GRACE // 60}+ min." if first else "Gateway is still down."
        if getattr(self.ib, "timeouts", 0) >= LOGGED_OUT_TIMEOUTS:
            return (
                f"{lead} It is running but not answering, so it is most likely logged out of IBKR "
                "(another login with the same username, or IB's reset). Orders are off; stops already at IB still work. "
                "To fix: Disconnect, then Connect on the desk, and approve the login in IBKR Mobile."
            )
        return f"{lead} Orders are off; stops already at IB still work. The desk keeps retrying."

    async def run_watch(self) -> None:
        """Every few seconds: positions with no stop, and a feed or IB link gone quiet."""
        while True:
            await asyncio.sleep(5)
            try:
                self.watch_once()
            except Exception:
                log.exception("watch pass failed")
            try:
                await self.end_bare()
            except Exception:
                log.exception("checking the urgent alerts failed")
            try:
                async with self.lock:
                    pulled = self._pull_buys()
                if pulled:
                    self._on_ib()
            except Exception:
                log.exception("kill switch pass failed")

    async def end_bare(self) -> None:
        """Take an urgent alert off once IBKR's own lists show that every share has a stop, also one placed in TWS."""
        ib = self.ib if self.mode in BROKER_MODES else None
        now = await ib.read_account() if ib is not None and self.bare_notices else None
        if now is None or self.ib is not ib:
            return
        for symbol in [symbol for symbol in self.bare_notices if ib.is_safe(symbol, now)]:
            del self.bare_notices[symbol]
            left = "every share has a working stop again" if ib.counts.told(symbol) else "no shares are left"
            self.alerts.notify(f"{symbol}: {left}. The urgent alert is over.")
            self._on_ib()

    def watch_once(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        # Backstop: the desk wants IB, IB is down, and nothing is trying to bring it back.
        ib = self.ib
        if self.mode in BROKER_MODES and ib is not None and ib.want and not ib.ready and not self.connecting:
            try:
                if ib.ensure_reconnect():
                    log.warning("watch: Gateway down with no reconnect running, started one")
            except RuntimeError:
                pass
        if self.mode not in BROKER_MODES or self.ib is None or not self.ib.ready:
            self._unprotected_since.clear()
            self._feed_bad_since = None
            return
        book = self.ib.book
        # The desk is long only: a short is an accident (a DAS stop and a desk sell both filled, say).
        # Say so at once, without the unprotected grace.
        shorts = {symbol: position.qty for symbol, position in book.positions.items() if position.qty < 0}
        for symbol in list(self._short_alerted):
            if symbol not in shorts:
                self._short_alerted.discard(symbol)
        for symbol, qty in shorts.items():
            if symbol not in self._short_alerted:
                self._short_alerted.add(symbol)
                self.alerts.notify(
                    f"{symbol}: SHORT {abs(qty)} shares. The desk is long only, so this is an accident: "
                    "check for an order placed outside the desk (DAS, TWS, IBKR Mobile) and buy it back.",
                    category="protection",
                )
                self.audit.log("short", self.mode, symbol, message=f"Short {abs(qty)} shares found")
        # Shares with no stop. A stop smaller than the position leaves the rest bare.
        bare = {symbol: shares for symbol in book.positions if symbol not in self.core and (shares := uncovered(book, symbol)) > 0}
        for symbol in list(self._unprotected_alerted):
            # Covered or closed while the link was down: forget it, so the next gap is told.
            if symbol not in bare and symbol not in self._unprotected_since:
                del self._unprotected_alerted[symbol]
        for symbol in list(self._unprotected_since):
            if symbol not in bare:
                del self._unprotected_since[symbol]
                if symbol in self._unprotected_alerted:
                    del self._unprotected_alerted[symbol]
                    held = book.positions.get(symbol)
                    self.alerts.notify(f"{symbol} is protected again." if held and held.qty != 0 else f"{symbol} closed.", category="protection")
        for symbol, shares in bare.items():
            if shares <= self._unprotected_alerted.get(symbol, 0):
                # Already told about this many. If more go bare later, the grace starts from here.
                self._unprotected_alerted[symbol] = shares
                self._unprotected_since[symbol] = now
                continue
            since = self._unprotected_since.setdefault(symbol, now)
            if now - since >= UNPROTECTED_GRACE:
                self._unprotected_alerted[symbol] = shares
                qty = book.positions[symbol].qty
                if shares < abs(qty):
                    text = f"{symbol}: {shares} of {qty} shares held have NO protective stop."
                else:
                    held_text = f"short {abs(qty)}" if qty < 0 else str(qty)
                    text = f"{symbol}: {held_text} shares held with NO protective stop."
                self.alerts.notify(text, category="protection")
        health = self.health()
        if health["ok"]:
            if self._feed_alerted:
                self.alerts.notify("Feed recovered. Entries are open again.", category="feed")
            self._feed_bad_since = None
            self._feed_alerted = False
            return
        if self._feed_bad_since is None:
            self._feed_bad_since = now
        if now - self._feed_bad_since >= FEED_GRACE and not self._feed_alerted:
            self._feed_alerted = True
            self.alerts.notify(f"{health['reason']}. New entries are blocked until it recovers.", key="feed", cooldown=900, category="feed")

    def _stream_audit(self, entry: dict) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._send({"type": "audit", "entry": entry}))

    def _active(self):
        if self.mode in BROKER_MODES and self.ib is not None:
            return self.ib
        return self.fake

    def _require_ready(self) -> None:
        if self.mode == "down":
            raise DeskError("Orders are off until the book syncs")
        if self.mode in BROKER_MODES and (self.ib is None or not self.ib.ready):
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
        action = str(msg.get("action", ""))
        buying = msg.get("side") != "SELL" if msg.get("type") == "manual" else _is_buy(action)
        exiting = msg.get("type") == "order" and action in EXITS
        # Flatten closes the stock its page showed, also when the desk has not moved there yet.
        symbol = str(msg.get("symbol") or "").strip().upper() if exiting and action == "flatten" else ""
        view = make_view(book, symbol or None, buying=buying, exiting=exiting)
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
            action,
            _optional_float(msg.get("price")),
            _optional_int(msg.get("shares")),
        )

    async def _set_symbol(self, symbol: str) -> None:
        symbol = symbol.strip().upper()
        if not SYMBOL.fullmatch(symbol):
            raise DeskError("Symbol looks wrong")
        async with self.lock:
            self._active().set_symbol(symbol)
            ib = self.ib if self.mode in BROKER_MODES else None
        if ib is not None:
            # Quotes, depth, tape, every chart and the daily context move to the new symbol.
            # Charts load in the background: a slow history reply must never hold up this socket,
            # which also carries orders. Each chart lands on its own when IB sends it.
            await ib.reload_panes(following_only=True, wait=False)
            await ib.resubscribe()
            ib.load_daily([symbol])
        await self._send(self.state())
        await self._send_raw(await self.news.payload_json(symbol))
        self._load_news(symbol, force=True)

    def _load_news(self, symbol: str, force: bool = False) -> None:
        if not self.news.enabled:
            return
        if self._news_task is not None and not self._news_task.done():
            self._news_task.cancel()
        self._news_task = asyncio.get_running_loop().create_task(self._refresh_news(symbol, force))

    async def _refresh_news(self, symbol: str, force: bool) -> None:
        changed = await self.news.refresh(symbol, force=force)
        if (changed or self.news.error) and symbol == self._active().book.symbol:
            await self._send_raw(await self.news.payload_json(symbol))

    async def run_news(self) -> None:
        """Keep the active symbol's news current. The service paces itself per symbol."""
        while True:
            try:
                await self._refresh_news(self._active().book.symbol, force=False)
            except Exception:
                log.exception("news pass failed")
            await asyncio.sleep(30)

    async def run_ep_feed(self) -> None:
        """Add the EP Desk scanner's passing gappers to the EP gappers list. Off unless DESK_EP_URL is set."""
        url = ep_feed.feed_url()
        if not url:
            return
        import httpx

        async with self.lock:
            for broker in self._brokers():
                broker.add_list(ep_feed.LIST_NAME)
        async with httpx.AsyncClient() as client:
            while True:
                try:
                    await self.take_ep(await ep_feed.fetch(url, client))
                except Exception as exc:
                    log.warning("EP feed pass failed: %s", exc)
                await asyncio.sleep(ep_feed.EVERY_SECONDS)

    async def _alert_control(self, msg: dict) -> None:
        op = msg.get("op")
        if op == "add":
            symbol = str(msg.get("symbol") or self._active().book.symbol).strip().upper()
            if str(msg.get("kind", "")) != "time" and not SYMBOL.fullmatch(symbol):
                raise DeskError("Symbol looks wrong")
            kind = str(msg.get("kind", ""))
            raw = msg.get("value")
            if kind == "time":
                value = _clock_minutes(raw)
                symbol = str(msg.get("symbol") or "").strip().upper()
                if symbol and not SYMBOL.fullmatch(symbol):
                    raise DeskError("Symbol looks wrong")
            else:
                value = None if raw in (None, "") else _number(raw, "Alert value looks wrong")
            if msg.get("action") and self.mode not in BROKER_MODES | {"demo"}:
                # An action runs only in the mode it was set in, so one set while disconnected would never run.
                raise DeskError("Connect to Paper or Live to set an alert that trades")
            alert = self.price_alerts.add(
                symbol,
                kind,
                value,
                str(msg.get("note", ""))[:60],
                repeat=bool(msg.get("repeat")),
                action=str(msg.get("action") or ""),
                confirm=msg.get("confirm", True) is not False,
                account=self.mode,
            )
            self.audit.log("alert", self.mode, symbol, str(alert.id), f"Alert set: {describe(alert)}")
        elif op == "delete":
            self.price_alerts.delete(int(_number(msg.get("alertId"), "Alert id looks wrong")))
        elif op == "clear-fired":
            self.price_alerts.clear_fired()
        elif op == "epOrh":
            on = bool(msg.get("on"))
            self.store.set_setting(EP_ORH_KEY, "1" if on else "")
            if on:
                for symbol in self._active().book.lists.get(ep_feed.LIST_NAME, []):
                    if symbol:
                        self.price_alerts.add(symbol, "orh5", None, "EP")
        else:
            raise DeskError("Unknown alert change")
        await self._sync_alert_quotes()
        await self.push_book()

    async def _sync_alert_quotes(self) -> None:
        """Alert symbols need live quotes even when they are in no list."""
        wanted = list(dict.fromkeys(self.price_alerts.symbols() + self.armed.symbols()))
        if wanted == self._alert_symbols:
            return
        self._alert_symbols = wanted
        for broker in self._brokers():
            broker.book.alert_symbols = list(wanted)
        if self.mode in BROKER_MODES and self.ib is not None:
            await self.ib.resubscribe()

    async def run_price_alerts(self) -> None:
        """Check waiting alerts once a second against live quotes. Paper only: demo prices are made up."""
        await asyncio.sleep(3)
        tick = 0
        while True:
            await asyncio.sleep(1)
            tick += 1
            try:
                if self.mode not in BROKER_MODES or self.ib is None or not self.ib.ready:
                    continue
                if self.pending_actions:
                    expired = [key for key, item in self.pending_actions.items() if item["expires"] < time.time()]
                    for key in expired:
                        self.pending_actions.pop(key, None)
                    if expired:
                        self._on_ib()
                if tick % 15 == 1:
                    await self._sync_alert_quotes()
                    await self._load_alert_ranges()
                self.alert_pass()
            except Exception:
                log.exception("alert pass failed")

    def alert_pass(self) -> list:
        book = self._active().book
        rvol = {}
        for symbol, quote in book.quotes.items():
            stats = book.stats.get(symbol)
            rvol[symbol] = quote.volume / stats.avg_volume if stats and stats.avg_volume else None
        now_ny = datetime.now(NY)
        clock = (ny_day(), now_ny.hour * 60 + now_ny.minute, market_calendar.is_trading_day(now_ny.date()))
        fired = self.price_alerts.check(book.quotes, self._or_alert, rvol, clock=clock)
        for alert in fired:
            last = f" Last {alert.fired_price:g}." if alert.fired_price else ""
            text = f"Alert: {describe(alert)}.{last}" + (f" ({alert.note})" if alert.note else "")
            if alert.action and alert.account and alert.account != self.mode:
                # Set on another account: a paper alert never trades or cancels on live, or the reverse.
                text += f" Its action ({describe_action(alert.action)}) runs only on {alert.account}, so it was not run."
            elif alert.action:
                if alert.confirm:
                    self.pending_actions[alert.id] = {
                        "alertId": alert.id,
                        "symbol": alert.symbol,
                        "action": alert.action,
                        "text": f"{text} Then: {describe_action(alert.action)}.",
                        "expires": time.time() + ACTION_WAIT,
                    }
                    text += f" Waiting for your OK on the desk to {describe_action(alert.action)} (2 min)."
                else:
                    text += f" Running: {describe_action(alert.action)}."
                    self._spawn(self.run_alert_action(alert.id, alert.symbol, alert.action))
            self.alerts.notify(text, category="prices")
            self.audit.log("alert", self.mode, alert.symbol, str(alert.id), text)
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._send({"type": "ack", "id": "", "ok": True, "message": text}))
            except RuntimeError:
                pass
        if fired:
            self._on_ib()
        return fired

    # ── Armed opening-range entries ─────────────────────────────────────────

    async def _arm_control(self, msg: dict) -> None:
        op = msg.get("op")
        if op == "add":
            if self.mode not in BROKER_MODES or self.ib is None or not self.ib.ready:
                raise DeskError("Connect to Paper or Live to arm an entry")
            symbol = str(msg.get("symbol") or self._active().book.symbol).strip().upper()
            if not SYMBOL.fullmatch(symbol):
                raise DeskError("Symbol looks wrong")
            confirmed = msg.get("confirmed") is True
            if self.mode == "live" and not confirmed:
                # Arming is the confirm: the order goes out by itself when the range is set.
                raise DeskError("Live entries need a confirm. Arm it from the confirm card.")
            minutes = _optional_int(msg.get("minutes")) or 0
            size = str(msg.get("size") or "100")
            if minutes not in armed.RANGES:
                raise DeskError("Arm the 1 or the 5 minute range")
            self._armed_flat(symbol)
            day = armed.day_for(datetime.now(NY), minutes)
            if day == datetime.now(NY).date() and self.guard()["locked"]:
                raise DeskError(f"Entries are locked for today. {self.guard()['reason']}.")
            entry = self.armed.add(self.mode, symbol, minutes, size, day, confirmed)
            text = f"Armed: {armed.describe(entry)}"
            self.audit.log("armed", self.mode, symbol, str(entry.id), text)
        elif op == "cancel":
            entry = self.armed.get(int(_number(msg.get("armId"), "Armed entry id looks wrong")))
            await self._disarm(entry, "Cancelled by you")
        elif op == "clear":
            self.armed.clear_done(self.mode)
        else:
            raise DeskError("Unknown armed entry change")
        await self._sync_alert_quotes()
        await self.push_book()

    def _armed_flat(self, symbol: str) -> None:
        """An armed entry is for a new position. An add would also put a stop on the shares already held,
        and nobody is watching when it goes out: adding stays a key press, with its preview."""
        position = self._active().book.positions.get(symbol)
        if position is not None and position.qty > 0:
            raise DeskError(f"You already hold {symbol}. Armed entries open new positions; to add, use Buy ORH once the range is set.")

    async def _disarm(self, entry: armed.Entry, why: str) -> None:
        """Stop an armed entry. One already at IB has its unfilled order cancelled too."""
        if entry.status not in armed.LIVE:
            raise DeskError("That armed entry is already finished")
        if entry.status == "working":
            order = self._armed_order(entry)
            if order is not None:
                await self.submit({"type": "cancel", "id": f"arm{entry.id}-{time.time_ns()}", "orderId": order.id})
        self._arm_seen.pop(entry.id, None)
        self.armed.set(entry, "cancelled", why)
        self.audit.log("armed", self.mode, entry.symbol, str(entry.id), f"{entry.symbol} armed entry: {why}")

    def _armed_order(self, entry: armed.Entry):
        """The entry's buy stop-limit, while it is still working at IB."""
        if entry.trigger is None:
            return None
        for order in self._active().book.orders:
            if (
                order.symbol == entry.symbol and order.side == "BUY" and order.order_type == "STP LMT"
                and order.status in WORKING and order.stop_price is not None and abs(order.stop_price - entry.trigger) < 0.005
            ):
                return order
        return None

    async def run_armed(self) -> None:
        """Once a second: send armed entries whose range is set, and look after the ones already working."""
        await asyncio.sleep(3)
        tick = 0
        while True:
            await asyncio.sleep(1)
            tick += 1
            try:
                if tick % 3600 == 1:
                    self.armed.prune(datetime.now(NY).date())
                await self.armed_once()
            except Exception:
                log.exception("armed pass failed")

    async def armed_once(self, now: datetime | None = None) -> None:
        now = (now or datetime.now(NY)).astimezone(NY)
        today = now.date()
        connected = self.mode in BROKER_MODES and self.ib is not None and self.ib.ready
        changed = False
        for entry in list(self.armed.items.values()):
            if entry.status not in armed.LIVE or entry.status == "sending":
                continue
            if entry.session < today:
                gone = "The desk was not connected in that mode when the range was set" if entry.status == "armed" else "The session is over"
                self._finish_armed(entry, "missed" if entry.status == "armed" else "ended", gone)
                changed = True
                continue
            if entry.session != today or entry.mode != self.mode or not connected:
                # Another day, another mode, or no link: wait. A range that passes meanwhile is a miss.
                if entry.status == "armed" and entry.session == today and now > armed.range_end(today, entry.minutes) + _seconds(armed.LATE_SECONDS):
                    self._finish_armed(entry, "missed", "The desk was not connected in that mode when the range was set")
                    changed = True
                continue
            try:
                if entry.status == "armed":
                    changed = await self._armed_waiting(entry, now) or changed
                elif entry.status == "working":
                    changed = await self._armed_working(entry, now) or changed
            except Exception as exc:
                # One entry's trouble must not hold up the others waiting on the same second.
                log.exception("armed entry %s failed", entry.symbol)
                self._finish_armed(entry, "failed", f"Stopped by an error: {exc}. Check the Orders tab")
                changed = True
        if changed:
            await self._sync_alert_quotes()
            self._on_ib()

    async def _armed_waiting(self, entry: armed.Entry, now: datetime) -> bool:
        end = armed.range_end(entry.session, entry.minutes)
        start = end - _seconds(entry.minutes * 60)
        quote = self._active().book.quotes.get(entry.symbol)
        last = quote.last if quote else 0
        if start <= now < end:
            # The desk's own look at the range, in case the bars are a trade short when they are read.
            if last > 0:
                seen = self._arm_seen.setdefault(entry.id, [last, last])
                seen[0], seen[1] = max(seen[0], last), min(seen[1], last)
            return False
        if now < end + _seconds(armed.SETTLE_SECONDS):
            return False
        if now > end + _seconds(armed.LATE_SECONDS):
            self._finish_armed(entry, "missed", f"Not sent: the {entry.minutes} min range could not be read in time")
            return True
        if time.time() < entry.next_try:
            return False
        entry.tries += 1
        entry.next_try = time.time() + armed.RETRY_SECONDS
        try:
            bars = await self.ib.session_minute_bars(entry.symbol)
        except DeskError as exc:
            log.warning("armed %s: %s", entry.symbol, exc.message)
            bars = []
        levels = armed.range_levels(bars, entry.minutes, entry.session)
        if levels is None:
            if entry.tries >= armed.TRIES:
                self._finish_armed(entry, "failed", f"Not sent: no bars for the {entry.minutes} min opening range (no trades, a halt, or IB did not answer)")
                return True
            self.armed.set(entry, "armed", f"Reading the {entry.minutes} min range (try {entry.tries + 1} of {armed.TRIES})")
            return True
        high, low = levels
        seen = self._arm_seen.pop(entry.id, None)
        if seen:
            high, low = max(high, seen[0]), min(low, seen[1])
        await self._send_armed(entry, high, low)
        return True

    async def _send_armed(self, entry: armed.Entry, high: float, low: float) -> None:
        """Build the usual ORH order for the entry's symbol from the range and send it down the normal path."""
        ref = f"arm{entry.id}-{time.time_ns()}"
        try:
            if self._armed_order(entry) is not None or any(
                o.symbol == entry.symbol and o.side == "BUY" and o.order_type == "STP LMT" and o.status in WORKING
                for o in self._active().book.orders
            ):
                raise DeskError(f"{entry.symbol} already has a buy stop-limit working")
            self._armed_flat(entry.symbol)
            # The range's own high and low stand in for the day's: low of day and half range are
            # regular-hours levels, and at this moment the range is the whole regular session.
            view = replace(make_view(self._active().book, entry.symbol), high=high, low=low, or_high_1=high, or_high_5=high)
            plan = build_plan(view, entry.action, None, None)
            buy = next(intent for intent in plan.intents if intent.side == "BUY")
            stop = next(intent for intent in plan.intents if intent.side == "SELL" and intent.attach)
            width = (buy.stop_price - stop.stop_price) / buy.stop_price * 100
            limit = self._setting_number("arm_max_stop_pct")
            if limit and width > limit:
                raise DeskError(f"The stop would be {width:.1f}% under the trigger, over your {limit:g}% limit")
        except DeskError as exc:
            self._finish_armed(entry, "skipped", f"Not sent: {exc.message}", range_high=high, range_low=low)
            return
        self.armed.set(entry, "sending", "Sending", range_high=high, range_low=low, trigger=buy.stop_price, stop=stop.stop_price)
        order = {"type": "order", "id": ref, "action": f"armed_{entry.action}", "_plan": plan}
        if entry.confirmed:
            order["confirmed"] = True
        try:
            await self.submit(order)
        except DeskError as exc:
            self._finish_armed(entry, "refused", f"Refused: {exc.message}")
            return
        text = f"{buy.qty} sh, trigger {buy.stop_price:g}, limit {buy.limit_price:g}, stop {stop.stop_price:g}"
        self.armed.set(entry, "working", text)
        self._tell_armed(entry, f"Armed entry sent: {armed.describe(entry)}. {text}.")

    async def _armed_working(self, entry: armed.Entry, now: datetime) -> bool:
        order = self._armed_order(entry)
        book = self._active().book
        if order is None:
            if time.time() - entry.updated < armed.BOOK_GRACE_SECONDS:
                return False
            position = book.positions.get(entry.symbol)
            if position is not None and position.qty > 0:
                self._finish_armed(entry, "filled", f"Filled. Stop {entry.stop:g}", quiet=True)
            else:
                self._finish_armed(entry, "ended", "The order is no longer working (cancelled or rejected)", quiet=True)
            return True
        quote = book.quotes.get(entry.symbol)
        last = quote.last if quote else 0
        why = ""
        if self._setting_number("arm_cancel_on_low") and entry.range_low and 0 < last < entry.range_low:
            why = f"Cancelled: {entry.symbol} broke the range low {entry.range_low:g} before the high"
        cancel_at = self._setting_number("arm_cancel_at")
        if not why and cancel_at and now.hour * 60 + now.minute >= cancel_at:
            why = f"Cancelled: still unfilled at {int(cancel_at) // 60}:{int(cancel_at) % 60:02d} New York"
        if not why:
            return False
        try:
            await self.submit({"type": "cancel", "id": f"arm{entry.id}-{time.time_ns()}", "orderId": order.id})
        except DeskError as exc:
            log.warning("armed %s cancel refused: %s", entry.symbol, exc.message)
            return False
        self._finish_armed(entry, "cancelled", why)
        return True

    def _finish_armed(self, entry: armed.Entry, status: str, text: str, quiet: bool = False, **values) -> None:
        self._arm_seen.pop(entry.id, None)
        self.armed.set(entry, status, text, **values)
        if not quiet:
            self._tell_armed(entry, f"{entry.symbol} armed {entry.minutes} min entry. {text}.", ok=status == "cancelled")

    def _tell_armed(self, entry: armed.Entry, text: str, ok: bool = True) -> None:
        self.audit.log("armed", entry.mode, entry.symbol, str(entry.id), text)
        self.alerts.notify(text, category="prices")
        self._spawn(self._send({"type": "ack", "id": "", "ok": ok, "message": text}))

    def _spawn(self, coro) -> None:
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()

    async def confirm_alert_action(self, alert_id: int, send: bool) -> None:
        pending = self.pending_actions.pop(alert_id, None)
        if pending is None:
            raise DeskError("That alert action has expired")
        if send:
            # The trader's OK on the desk is the confirm a live entry needs.
            await self.run_alert_action(alert_id, pending["symbol"], pending["action"], confirmed=True)
        await self.push_book()

    async def run_alert_action(self, alert_id: int, symbol: str, action: str, confirmed: bool = False) -> None:
        """Run an alert's action through the normal order path. Entries and buttons work on the alert's symbol."""
        label = describe_action(action)
        try:
            if action == "close_check":
                text = self.position_check()
            elif action == "cancel_entries":
                book = self._active().book
                count = 0
                for order in [o for o in book.orders if o.side == "BUY" and o.status in WORKING and (not symbol or o.symbol == symbol)]:
                    await self.submit({"type": "cancel", "id": f"alert{alert_id}-{time.time_ns()}", "orderId": order.id})
                    count += 1
                text = f"Cancelled {count} unfilled {'entry' if count == 1 else 'entries'}" + (f" on {symbol}" if symbol else "")
            else:
                if symbol and self._active().book.symbol != symbol:
                    await self._set_symbol(symbol)
                if action.startswith("macro:"):
                    item = next((entry for entry in macros.load(self.store.get_setting(macros.KEY)) if entry["id"] == action[6:]), None)
                    if item is None:
                        raise DeskError("That button is gone")
                    text = await self.run_macro(item, f"alert{alert_id}-{time.time_ns()}")
                else:
                    order = {"type": "order", "id": f"alert{alert_id}-{time.time_ns()}", "action": action}
                    if confirmed:
                        order["confirmed"] = True
                    ack = await self.submit(order)
                    text = f"{symbol}: {label}. {ack.get('message', '')}".strip()
            self.alerts.notify(text, category="prices")
            await self._send({"type": "ack", "id": "", "ok": True, "message": text})
        except DeskError as exc:
            text = f"Alert action refused ({label}): {exc.message}"
            self.alerts.notify(text, category="prices")
            await self._send({"type": "ack", "id": "", "ok": False, "message": text})

    def position_check(self) -> str:
        """A short Telegram check of every open position: day in trade, stop, and warning signs."""
        book = self._active().book
        rows = _positions_view(book)
        self.held.annotate(self.mode, rows)
        if not rows:
            return "Position check: no open positions."
        lines = []
        for row in rows:
            flags = []
            if row["stop"] is None:
                flags.append("NO STOP")
            elif row["uncovered"]:
                flags.append(f"{row['uncovered']} SHARES WITH NO STOP")
            if row.get("belowEma20"):
                flags.append("under 20 EMA")
            elif row.get("belowEma10"):
                flags.append("under 10 EMA")
            if row.get("breakeven"):
                flags.append("at breakeven" if not row.get("lockedR") else f"locks +{row['lockedR']}R")
            day = f"day {row['daysHeld']}" if row.get("daysHeld") else ""
            lines.append(f"{row['symbol']} {day} {row['openR']:+.2f}R, stop {row['stop'] if row['stop'] is not None else '-'}" + (f" ({', '.join(flags)})" if flags else ""))
        return "Position check:\n" + "\n".join(lines)

    async def _load_alert_ranges(self) -> None:
        """Opening range highs for symbols with ORH alerts, once each per day after the range is set."""
        day = ny_day()
        if day != self._or_alert_day:
            self._or_alert_day = day
            self._or_alert = {}
        if not in_regular_session():
            return
        minutes = minutes_into_session()
        for alert in list(self.price_alerts.items.values()):
            if not alert.active or alert.kind not in {"orh1", "orh5"}:
                continue
            need = int(alert.kind[-1])
            have = self._or_alert.get(alert.symbol, {})
            if need in have or minutes < need:
                continue
            ranges = await self.ib.opening_range_for(alert.symbol)
            if ranges:
                self._or_alert[alert.symbol] = ranges

    def macro_list(self) -> list[dict]:
        return [{**item, "lines": [macros.describe(step) for step in item["steps"]]} for item in macros.load(self.store.get_setting(macros.KEY))]

    async def _macro_control(self, msg: dict) -> None:
        op = msg.get("op")
        items = macros.load(self.store.get_setting(macros.KEY))
        if op == "save":
            item = macros.check_macro(msg.get("macro") or {})
            items = [entry for entry in items if entry["id"] != item["id"]]
            if len(items) >= macros.MAX_MACROS:
                raise DeskError(f"At most {macros.MAX_MACROS} buttons")
            items.append(item)
        elif op == "delete":
            items = [entry for entry in items if entry["id"] != str(msg.get("macroId", ""))]
        elif op == "run":
            item = next((entry for entry in items if entry["id"] == str(msg.get("macroId", ""))), None)
            if item is None:
                raise DeskError("That button is gone")
            _check_symbol(self._active().book, msg)
            text = await self.run_macro(item, str(msg.get("id") or ""))
            await self._send({"type": "ack", "id": "", "ok": True, "message": text})
            return
        else:
            raise DeskError("Unknown button change")
        self.store.set_setting(macros.KEY, json.dumps(items))
        await self.push_book()

    async def run_macro(self, item: dict, ref: str) -> str:
        """Run a button's steps in order on the active symbol. The first refused step stops the rest."""
        symbol = self._active().book.symbol
        done: list[str] = []
        stamp = ref or f"m{time.time_ns()}"
        for index, step in enumerate(item["steps"]):
            label = macros.describe(step)
            message_id = f"{stamp}-{index}"
            try:
                book = self._active().book
                if book.symbol != symbol:
                    raise DeskError("The symbol changed while the button ran")
                if step["do"] == "sell":
                    position = book.positions.get(symbol)
                    held = position.qty if position else 0
                    if step["pct"] == 100:
                        qty = held
                    else:
                        qty = fraction_qty(held, step["pct"] / 100)
                    await self.submit({"type": "order", "id": message_id, "action": "sell_pct", "shares": qty})
                elif step["do"] == "stop":
                    action = macros.STOP_AT[step["at"]]
                    stop = _primary_stop(book, symbol)
                    if stop is None:
                        await self.submit({"type": "order", "id": message_id, "action": action})
                    else:
                        plan = build_plan(make_view(book, buying=False), action, None, None)
                        target = next(intent.stop_price for intent in plan.intents if intent.stop_price)
                        await self.submit({"type": "modify", "id": message_id, "orderId": stop.id, "price": target})
                elif step["do"] == "trail":
                    mode, length, kind = macros.TRAIL_MODES[step["mode"]]
                    await self.set_trail({"symbol": symbol, "mode": mode, "length": length or 10, "mult": 0, "maKind": kind})
                elif step["do"] == "cancel_entries":
                    for order in [o for o in book.orders if o.symbol == symbol and o.side == "BUY" and o.status in WORKING]:
                        await self.submit({"type": "cancel", "id": f"{message_id}-{order.id}", "orderId": order.id})
                elif step["do"] == "flatten":
                    await self.submit({"type": "order", "id": message_id, "action": "flatten"})
            except DeskError as exc:
                ran = f" after {', '.join(done)}" if done else ""
                raise DeskError(f"{item['name']}: stopped at '{label}'{ran}. {exc.message}") from exc
            done.append(label)
        return f"{item['name']} on {symbol}: {', '.join(done)}"

    def start_ep_refresh(self) -> None:
        """The Refresh button: rescan in the background, so the socket stays free while EP Desk scrapes."""
        if not ep_feed.feed_url():
            raise DeskError("The EP gapper feed is not set up on this desk.")
        if self.ep_refreshing:
            raise DeskError("Already refreshing the EP gappers.")
        self.ep_refreshing = True
        asyncio.get_running_loop().create_task(self._ep_refresh())

    async def _ep_refresh(self) -> None:
        import httpx

        await self.push_book()
        try:
            async with httpx.AsyncClient() as client:
                symbols = await ep_feed.fetch_fresh(ep_feed.feed_url(), client)
            new = await self.take_ep(symbols)
            if new:
                text = f"EP gappers: {len(new)} new ({', '.join(new)})"
            else:
                text = f"EP gappers: nothing new. {len(symbols)} passing now."
            await self._send({"type": "ack", "id": "", "ok": True, "message": text})
        except Exception as exc:
            log.warning("EP refresh failed: %s", exc)
            await self._send({"type": "ack", "id": "", "ok": False, "message": f"EP Desk refresh failed: {type(exc).__name__}"})
        finally:
            self.ep_refreshing = False
            await self.push_book()

    async def take_ep(self, symbols: list[str]) -> list[str]:
        day = ny_day()
        seen = ep_feed.load_seen(self.store.get_setting(ep_feed.SEEN_KEY), day)
        new = [symbol for symbol in dict.fromkeys(symbols) if symbol not in seen and SYMBOL.fullmatch(symbol)]
        if not new:
            return []
        async with self.lock:
            for broker in self._brokers():
                broker.add_list(ep_feed.LIST_NAME)
                for symbol in new:
                    broker.add_symbol(ep_feed.LIST_NAME, symbol)
            ib = self.ib if self.mode in BROKER_MODES else None
        self.store.set_setting(ep_feed.SEEN_KEY, ep_feed.dump_seen(day, seen | set(new)))
        if self.store.get_setting(EP_ORH_KEY) == "1":
            for symbol in new:
                self.price_alerts.add(symbol, "orh5", None, "EP")
            await self._sync_alert_quotes()
        if ib is not None:
            await ib.resubscribe()
        await self.push_book()
        return new

    def _brokers(self) -> list:
        """Both books hold the lists; keep them alike so a connect or disconnect shows the same lists."""
        return [self.fake] if self.ib is None else [self.fake, self.ib]

    def news_detail(self, msg: dict) -> dict:
        ids = msg.get("ids") or []
        if not isinstance(ids, list):
            raise DeskError("News ids look wrong")
        return self.news.details(self._active().book.symbol, ids)

    def _set_link(self, pane_id: str, link: str) -> None:
        """Pin a chart to a symbol, or let it follow the desk's symbol again (empty)."""
        link = link.strip().upper()
        if link and not SYMBOL.fullmatch(link):
            raise DeskError("Symbol looks wrong")
        for broker in self._brokers():
            pane = next((item for item in broker.book.panes if item.id == pane_id), None)
            if pane is None:
                raise DeskError("Unknown chart pane")
            pane.link = link
        self.store.set_pane_link(pane_id, link)

    def _chart_timing(self, msg: dict) -> None:
        """The page drew a chart's new bars. Kept for IB charts only; demo bars would skew the numbers.

        A malformed report is dropped quietly: it is a measurement, not a command.
        """
        if self.mode not in BROKER_MODES or self.ib is None:
            return
        pane_id, symbol = msg.get("paneId"), str(msg.get("symbol", "")).upper()
        bar_size, range_key = msg.get("barSize"), msg.get("range")
        if not isinstance(pane_id, str) or not SYMBOL.fullmatch(symbol):
            return
        if bar_size not in STEP_SECONDS or range_key not in RANGE_DAYS:
            return
        self.chart_timing.rendered(pane_id, symbol, bar_size, range_key, msg.get("ms"))

    def _page_perf(self, msg: dict) -> None:
        """Keep one ?perf=1 result. Numbers out of range are dropped as null; it is a measurement, not a command."""

        def number(key: str, low: float, high: float) -> float | None:
            value = msg.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return None
            return value if low <= value <= high else None

        record = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": self.mode,
            "seconds": number("seconds", 0, 600),
            "busyPct": number("busyPct", 0, 100),
            "gapP95": number("gapP95", 0, 60_000),
            "gapMax": number("gapMax", 0, 60_000),
            "fps": number("fps", 0, 1000),
            "frameP50": number("frameP50", 0, 60_000),
            "frameP95": number("frameP95", 0, 60_000),
            "frameP99": number("frameP99", 0, 60_000),
            "frameMax": number("frameMax", 0, 60_000),
            "framesOver50": number("framesOver50", 0, 1_000_000),
            "charts": number("charts", 0, 16),
            "layoutCharts": number("layoutCharts", 0, 16),
            "overlays": number("overlays", 0, 64),
            "width": number("width", 0, 20_000),
            "height": number("height", 0, 20_000),
            "dpr": number("dpr", 0, 10),
            "userAgent": str(msg.get("userAgent", ""))[:200],
        }
        if record["busyPct"] is None:
            return
        self.page_perf.append(record)
        # The desk log shows WARNING and up; this is not a fault, but it must be readable there.
        log.warning(
            "page perf (%s, %s charts): busy %s%%, %s fps, frame p95 %s ms, %s over 50 ms",
            "phone" if "iPhone" in record["userAgent"] else "desktop", record["charts"], record["busyPct"],
            record["fps"], record["frameP95"], record["framesOver50"],
        )

    async def _set_pane(self, pane_id: str, bar_size: str, range_key: str, ext: bool | None = None) -> None:
        if bar_size not in STEP_SECONDS or range_key not in RANGE_DAYS:
            raise DeskError("Unknown chart range")
        async with self.lock:
            if self.mode in BROKER_MODES and self.ib is not None:
                broker = self.ib
            else:
                self.fake.set_pane(pane_id, bar_size, range_key, ext)
                broker = None
        if broker is not None:
            broker.start_pane(pane_id, bar_size, range_key, ext)
        await self._send(self.state())

    async def _watch(self, msg: dict) -> None:
        op = msg.get("op")
        name = str(msg.get("name", "")).strip()[:40]
        symbol = str(msg.get("symbol", "")).strip().upper()
        if not name:
            raise DeskError("Name the list")
        if op not in {"add-list", "add", "remove", "clear", "delete-list"}:
            raise DeskError("Unknown list change")
        if op == "add" and not SYMBOL.fullmatch(symbol):
            raise DeskError("Symbol looks wrong")
        if op == "delete-list" and name in PROTECTED_LISTS:
            raise DeskError(f"{name} cannot be deleted. Clear it instead.")
        async with self.lock:
            if op in {"clear", "delete-list"} and name not in self._active().book.lists:
                raise DeskError(f"No list named {name}")
            for broker in self._brokers():
                if op == "add-list":
                    broker.add_list(name)
                elif op == "add":
                    broker.add_symbol(name, symbol)
                elif op == "remove":
                    broker.remove_symbol(name, symbol)
                elif op == "clear":
                    broker.clear_list(name)
                else:
                    broker.delete_list(name)
            ib = self.ib if self.mode in BROKER_MODES else None
        if ib is not None:
            await ib.resubscribe()
        await self.push_book()

    def _on_ib(self) -> None:
        """IB fires many events a second. Coalesce them into one book push per PUSH_DELAY."""
        if self._push_task is not None and not self._push_task.done():
            return
        self._push_task = asyncio.get_running_loop().create_task(self._delayed_push())

    def _on_panes(self) -> None:
        """A chart load landed. Book pushes carry only last bars, so send full state (coalesced)."""
        if self._panes_task is not None and not self._panes_task.done():
            return
        self._panes_task = asyncio.get_running_loop().create_task(self._push_panes())

    async def _push_panes(self) -> None:
        await asyncio.sleep(PUSH_DELAY)
        try:
            await self._send(self.state())
        except Exception:
            log.exception("chart push failed")

    async def _delayed_push(self) -> None:
        await asyncio.sleep(PUSH_DELAY)
        try:
            await self.push_book()
        except Exception:
            log.exception("book push failed")

    async def _send(self, message: dict) -> None:
        await self._send_raw(json.dumps(message))
        if message.get("type") == "snapshot":
            # Snapshots carry every pane's bars: charts that landed are on their way to the page.
            self.chart_timing.pushed()

    async def _send_raw(self, raw: str) -> None:
        dead = []
        # Copy: a socket can join or leave while a send is awaited.
        for socket in list(self.sockets):
            try:
                await socket.send_text(raw)
            except Exception:
                dead.append(socket)
        for socket in dead:
            self.sockets.discard(socket)


def _check_symbol(book, msg: dict) -> None:
    """An order names the symbol the page showed when it was pressed. If the desk has moved to
    another symbol since (a second device, an alert action), refuse rather than trade the other stock.
    Messages without a symbol (older pages, the desk's own steps) are planned on the desk's symbol."""
    wanted = msg.get("symbol")
    if wanted in (None, "") or msg.get("action") in DESK_WIDE_ACTIONS or msg.get("action") == "flatten":
        return
    wanted = str(wanted).strip().upper()
    if wanted != book.symbol:
        raise DeskError(f"The desk moved to {book.symbol} before this {wanted} order was handled, so nothing was sent. Check the symbol and press again.")


def _moved_buy(book, order, price: float) -> Plan:
    """A working buy as it would stand at its new price, with its attached stops, so it can be
    checked and described like a new one. Never sent: the move itself goes out as a Modify."""
    change = plan_modify(book, order.id, price)
    buy = Intent(order.symbol, "BUY", order.qty, order.order_type, limit_price=change.limit_price, stop_price=change.stop_price)
    stops = [
        Intent(item.symbol, "SELL", item.qty, item.order_type, stop_price=item.stop_price, attach=True)
        for item in book.orders
        if item.parent == order.id and item.side == "SELL" and item.stop_price is not None
    ]
    return Plan(intents=[buy, *stops])


def _entry_plan(book, plan: Plan, msg: dict, described: dict) -> dict | None:
    """What the trader meant with an entry: how, how many, at what price, with which stop and 1R.

    The desk is the only place that knows these; IB's reports carry the fills alone. None when nothing is bought.
    """
    buy = next((intent for intent in plan.intents if intent.side == "BUY" and intent.qty >= 1), None)
    if buy is None:
        return None
    action = str(msg.get("action") or "ticket")
    position = book.positions.get(buy.symbol)
    return {
        "action": action,
        "setup": buy.label,
        "orderType": buy.order_type,
        "shares": buy.qty,
        "entry": described["entry"],
        "limit": buy.limit_price,
        "stop": described["stop"],
        "stopBasis": book.orh_stop if "orh" in action else None,
        "risk": described["risk"],
        "riskR": described["riskR"],
        "rDollars": book.r_dollars,
        # Over zero: this entry adds to a trade already on.
        "heldBefore": position.qty if position else 0,
    }


def _is_buy(action: str) -> bool:
    return action.startswith(("buy", "moo")) or action in {"pyramid", "freeroll", "test_open"}


def _plan_symbol(msg: dict) -> str:
    """The symbol of a plan the desk built itself (an armed entry), else empty."""
    plan = msg.get("_plan")
    if isinstance(plan, Plan) and plan.intents:
        return plan.intents[0].symbol
    return ""


def _seconds(value: float):
    from datetime import timedelta

    return timedelta(seconds=value)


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


def _timing(msg: dict, received_at: float) -> dict:
    """Epoch ms for the key press (page clock), the desk receiving it and the order going to IB.

    page_ms mixes two clocks (the PC's and the server's); both run NTP, so it is good to a
    few ms, and it is clamped at 0 so a small clock offset never shows a negative time.
    """
    placed_at = time.time() * 1000
    out = {"received_at": round(received_at, 1), "placed_at": round(placed_at, 1)}
    pressed = msg.get("pressedAt")
    if isinstance(pressed, (int, float)) and pressed > 0:
        out["pressed_at"] = pressed
        out["page_ms"] = round(max(0.0, received_at - pressed), 1)
    return out


def _clean(msg: dict) -> dict:
    return {key: value for key, value in msg.items() if key in {"type", "action", "orderId", "price", "shares", "side", "qty", "orderType", "pressedAt"}}


def _describe_request(msg: dict) -> str:
    kind = msg.get("type")
    if kind == "order" and isinstance(msg.get("_plan"), Plan):
        return f"Armed entry {str(msg.get('action', '')).removeprefix('armed_')}"
    if kind == "order":
        return f"Key {msg.get('action')}"
    if kind == "manual":
        return f"Ticket {msg.get('side')} {msg.get('qty')} {msg.get('orderType')} {msg.get('price') or ''}".strip()
    if kind == "modify":
        return f"Move {msg.get('orderId')} to {msg.get('price')}"
    if kind == "cancel":
        return f"Cancel {msg.get('orderId')}"
    return str(kind)


def _snapshot_key(account: str) -> str:
    return f"snapshot:{account}"


def _order_text(order) -> str:
    price = order.stop_price if order.order_type in {"STP", "STP LMT"} else order.limit_price
    return f"{order.side} {order.qty} {order.symbol} {order.order_type}{f' {price}' if price else ''}"


def _snapshot(book) -> dict:
    return {
        "account": book.account_id,
        "positions": {symbol: position.qty for symbol, position in book.positions.items()},
        "orders": {order.id: _order_text(order) for order in book.orders},
        "history": {item["id"]: item["status"] for item in book.history[:60]},
    }


def diff_snapshots(before: dict | None, after: dict) -> list[dict]:
    """What changed between two looks at the account. Nothing is reported on a first look."""
    if not before or before.get("account") != after.get("account"):
        return []
    items: list[dict] = []
    old_pos, new_pos = before.get("positions", {}), after.get("positions", {})
    for symbol in sorted(set(old_pos) | set(new_pos)):
        was, now = old_pos.get(symbol, 0), new_pos.get(symbol, 0)
        if was == now:
            continue
        if not was:
            text = f"New position: {symbol} {now} shares"
        elif not now:
            text = f"{symbol} position closed (was {was} shares)"
        else:
            text = f"{symbol} position changed from {was} to {now} shares"
        items.append({"kind": "position", "symbol": symbol, "ref": "", "text": text})
    old_orders, new_orders = before.get("orders", {}), after.get("orders", {})
    finished = after.get("history", {})
    for order_id in sorted(set(old_orders) - set(new_orders)):
        status = finished.get(order_id)
        outcome = status.lower() if status else "filled or cancelled"
        symbol = old_orders[order_id].split(" ")[2] if len(old_orders[order_id].split(" ")) > 2 else ""
        items.append({"kind": "order-gone", "symbol": symbol, "ref": order_id, "text": f"Order #{order_id} {old_orders[order_id]} is no longer open ({outcome})"})
    for order_id in sorted(set(new_orders) - set(old_orders)):
        symbol = new_orders[order_id].split(" ")[2] if len(new_orders[order_id].split(" ")) > 2 else ""
        items.append({"kind": "order-new", "symbol": symbol, "ref": order_id, "text": f"Order #{order_id} {new_orders[order_id]} is new (placed outside the desk)"})
    return items


HOTKEY_ID = re.compile(r"[a-z0-9_:]{1,40}")
HOTKEY_COMBO = re.compile(r"(Ctrl\+)?(Alt\+)?(Shift\+)?[A-Za-z0-9=\-+/?.,;'\[\]`]{1,12}")


def _check_hotkeys(value) -> dict[str, str]:
    """Binding id to key combo. An empty combo leaves a binding unassigned."""
    if not isinstance(value, dict) or len(value) > 120:
        raise DeskError("Hotkeys look wrong")
    keys: dict[str, str] = {}
    used: dict[str, str] = {}
    for binding, combo in value.items():
        binding, combo = str(binding), str(combo or "")
        if not HOTKEY_ID.fullmatch(binding):
            raise DeskError(f"Unknown hotkey {binding}")
        if combo and not HOTKEY_COMBO.fullmatch(combo):
            raise DeskError(f"{combo} is not a key the desk can use")
        if combo and combo in used:
            raise DeskError(f"{combo} is on both {used[combo]} and {binding}")
        if combo:
            used[combo] = binding
        keys[binding] = combo
    return keys


def _load_hotkeys(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    try:
        return _check_hotkeys(json.loads(raw))
    except (ValueError, DeskError):
        return {}


def _positive(value) -> float:
    number = _number(value, "Price looks wrong")
    if number <= 0:
        raise DeskError("Price has to be above zero")
    return number


def _drawing_id() -> str:
    import uuid

    return uuid.uuid4().hex[:12]


def _core_day(book, core: set[str]) -> float:
    """Today's P&L on core holdings, in dollars: IB's own figure, else an estimate from yesterday's close."""
    from app.book import _day_estimate, to_dollars

    total = 0.0
    for symbol, position in book.positions.items():
        if symbol not in core or not position.qty:
            continue
        day = book.day_pnl.get(symbol)
        if day is None:
            quote = book.quotes.get(symbol)
            day = _day_estimate(book, position, quote.last if quote else 0)
        if day is not None:
            total += to_dollars(book, position.currency, day)
    return total


def _priced(book) -> bool:
    """Every open position has a live price."""
    return all(
        (book.quotes.get(symbol) is not None and book.quotes[symbol].last > 0)
        for symbol, position in book.positions.items()
        if position.qty
    )


def _load_off(raw: str | None) -> set[str]:
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return set()
    return {item for item in items if item in CATEGORIES} if isinstance(items, list) else set()


def _clock_minutes(raw) -> float:
    """"15:50" (New York) or a number of minutes after midnight."""
    if isinstance(raw, str) and ":" in raw:
        hours, _, minutes = raw.partition(":")
        try:
            value = int(hours) * 60 + int(minutes)
        except ValueError:
            raise DeskError("Time looks wrong. Use HH:MM, New York time") from None
    else:
        value = int(_number(raw, "Time looks wrong. Use HH:MM, New York time"))
    if not 0 <= value < 24 * 60:
        raise DeskError("Time looks wrong. Use HH:MM, New York time")
    return float(value)


def _load_core(raw: str | None) -> set[str]:
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return set()
    return {str(item).upper() for item in items if isinstance(item, str) and item.strip()}


def portfolio(rows: list[dict], account: dict, core: set[str], fundamentals: dict) -> dict:
    """Combined risk across the trades, with core holdings set apart. Tags each row with core.

    Risk is what the working stops would lose from here, in dollars. It is an estimate, not a cap:
    a gap through a stop loses more.
    """
    net = account.get("netLiq") or 0
    r_dollars = account.get("rDollars") or 0
    risk = 0.0
    exposure = 0.0
    core_exposure = 0.0
    unprotected: list[str] = []
    sectors: dict[str, float] = {}
    trades = 0
    for row in rows:
        row["core"] = row["symbol"] in core
        share = row.get("pctAccount") or 0.0
        if row["core"]:
            core_exposure += share
            continue
        trades += 1
        exposure += share
        # A part-covered trade is in both: its stops' risk counts, and it is named as unprotected.
        if row.get("stop") is None or row.get("uncovered"):
            unprotected.append(row["symbol"])
        risk += row.get("riskDollars") or 0.0
        sector = (fundamentals.get(row["symbol"]) or {}).get("sector") or "Other"
        sectors[sector] = sectors.get(sector, 0.0) + share
    return {
        "trades": trades,
        "core": len(rows) - trades,
        "riskDollars": round(risk, 2),
        "riskR": round(risk / r_dollars, 2) if r_dollars else None,
        "riskPct": round(risk / net * 100, 2) if net else None,
        "exposurePct": round(exposure, 1),
        "coreExposurePct": round(core_exposure, 1),
        "unprotected": unprotected,
        "sectors": [{"name": name, "pct": round(pct, 1)} for name, pct in sorted(sectors.items(), key=lambda item: -item[1])],
    }

