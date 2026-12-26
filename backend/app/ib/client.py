"""IB Gateway adapter. placeOrder runs on the asyncio loop and is never replayed."""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
from types import SimpleNamespace

from app.chart_timing import ChartTimings
from app.bars import NY, Bar, daily_stats, ib_history_params, ny_today, opening_range, premarket_range, to_12h
from app.book import STOP_TYPES, WORKING, Book, Fill, Order, Pane, Position, Quote, load_settings, public_state, retire
from app.ep_feed import LIST_NAME as EP_LIST
from app.errors import DeskError
from app.health import in_regular_session
from app.hotkeys import Intent, Plan, round_px
from app.ib.session import assert_local, reconnect_delay
from app.share_count import ShareCount
from app.stop_check import RESTING, Holding, OpenOrder, Reading
from app.store import Store

log = logging.getLogger("desk")
# Longest one reconnect attempt (connect, sync, streams) may take before it is dropped and retried.
RESUME_SECONDS = 60
DONE = {"Filled", "Cancelled", "ApiCancelled", "Inactive"}
# Quote streams the desk keeps open. IB's base allowance is 100 market data lines; depth and the
# tape take one each, so this leaves headroom.
MAX_QUOTES = 80
# Watchlists fill the quote streams in this order after the active symbol, positions and alerts.
# The EP gappers list grows every day, so it goes last (newest first) and can never crowd out the rest.
FIRST_LISTS = ("Markets", "Main")
# IB codes that are status notes, not failures.
INFO_CODES = {2104, 2106, 2107, 2108, 2158, 2119}
DELAYED_CODES = {354, 10089, 10167}
# IB refused a stream for lack of data permission. IB never retries these by itself.
NO_DATA_CODES = {354, 10089, 10167, 10168, 10186}
# A dead quote stream is reopened after this long without a price, during the regular session.
REVIVE_SECONDS = 30
# Order errors that are routine, not rejections: a confirmed cancel, and IB's order warnings.
QUIET_ORDER_CODES = {202, 399, 2109}
# Plain words for the order rejections seen most; IB's own text follows in brackets.
REJECT_TEXT = {
    103: "Duplicate order id",
    104: "Cannot change a filled order",
    110: "Price is not on a valid price tick",
    161: "Order could not be cancelled (already done)",
    200: "IB does not know this symbol",
    201: "IB rejected the order",
    10147: "Order to cancel was not found",
    10148: "Order could not be cancelled (already done)",
}
# After switching to delayed data, wait this long for the other refusals to land, then reopen them.
DELAYED_RETRY_SECONDS = 3.0
# How long a replacement sell waits for IB to confirm the old orders are cancelled.
# Usually far less; past this the sell is refused, never sent on hope.
CANCEL_WAIT_SECONDS = 2.0
# How long an order waits for IBKR's share count to match the known fills, and how long the second time, when
# the old stop is cancelled already. After that nothing is sent. A drag or a trail comes again by itself.
AGREE_SECONDS = 3.0
AGREE_AGAIN_SECONDS = 2.0
DRAG_SECONDS = 0.5
AGREE_PAUSE_SECONDS = 0.2
# "Too late to cancel" can come before the word about the fill. For so long IB's executions must not show one
# before the order counts as ended without it.
TOO_LATE_SECONDS = 10.0
# How often a count that stays uncertain is asked for in the background.
COUNT_LOOK_SECONDS = 3.0
EXIT_ADVICE = "Sell in TWS or IBKR Mobile."
STOP_ADVICE = "Change the stop in TWS or IBKR Mobile, or try again in a moment."
BUY_ADVICE = "The buy was not sent."
# For `exit_first`: an exit of every symbol.
ALL = "*"
# How long the stop check waits for each full list from IB. No answer means it changes nothing.
READ_WAIT_SECONDS = 2.0
# A list IB still has not sent after this long is given up, so the next one can be asked.
READ_GIVE_UP_SECONDS = 10.0
# IB complained about a resting order: how often the desk asks whether IB still has it.
LIVE_LOOK_SECONDS = 1.0
# The second look at an order that was missing from the list and should be cancelled. An exit may be waiting.
GONE_LOOK_SECONDS = 0.2
# How long IB has to confirm a change to a stop, and how long a stop key may take in all. Flatten and
# Close all do not wait for it: they end it.
MOVE_WAIT_SECONDS = 1.0
MOVE_SECONDS = 3.5
# With these the order really is over. After any other error the desk asks IB before it believes that.
GONE_CODES = {104, 135, 136, 161, 202, 10147, 10148}
# Of those, the ones that can mean the order filled.
# Of these, the ones by which IB says that it knows no such order. Its executions then decide without a wait.
NOT_FOUND_CODES = {135, 10147}
TOO_LATE_CODES = {104, 135, 136, 161, 10147, 10148}
# IB kept the order but not the change that was asked for.
CHANGE_REFUSED_CODES = {105, 110, 321, 329, 434, 2102}
# Other apps may use numbers up to the largest IB allows. Counting on from there would break ours.
MAX_ORDER_ID = 2_000_000_000
# A chart request IB has not answered in this long is cancelled and asked again (ib_async waits 60 s
# by default, then returns no bars, which left the chart on "Loading" for good).
HISTORY_TIMEOUT = 15.0
# IB refuses a history cancel (366) in the first moments of a request, then sends the chart and keeps its
# stream open. So a refused cancel is sent again after each of these waits, until IB confirms it (162).
CANCEL_RETRY_SECONDS = (0.2, 0.3, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
HISTORY_TRIES = 2
# Chart loads slower than this are logged as warnings.
SLOW_HISTORY_SECONDS = 3.0
# A chart that still failed (timeout) is asked again this often.
PANE_RETRY_SECONDS = 30
# Recent chart bars per (symbol, bar size, range, ext), shown at once when the chart comes back to them.
BAR_CACHE_SECONDS = 600
BAR_CACHE_MAX = 40


def _num(value, fallback=None):
    if value is None:
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    # IB marks an unset double with the largest float.
    if math.isnan(number) or math.isinf(number) or abs(number) >= 1e300:
        return fallback
    return number


def _unix(value) -> int:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp())
    if isinstance(value, date):
        return int(datetime(value.year, value.month, value.day, tzinfo=timezone.utc).timestamp())
    return int(value)


def is_paper_account(account: str) -> bool:
    """IBKR paper accounts start with D (DU for individual, DF for advisor)."""
    return account.upper().startswith("D")


class IbBroker:
    def __init__(self, store: Store, on_change, mode: str = "paper", live_account: str = ""):
        if mode not in {"paper", "live"}:
            raise DeskError("Pick Paper or Live.")
        if mode == "live" and not live_account:
            raise DeskError("Live needs the one account it may trade.")
        self.store = store
        self.on_change = on_change
        self.mode = mode
        self.live_account = live_account.strip().upper()
        self.label = "Live" if mode == "live" else "Paper"
        self.book = Book(account_id="", note=self.label)
        load_settings(self.book, store, mode)
        self.book.lists = {
            name: [symbol for symbol in symbols if symbol] for name, symbols in store.lists().items()
        }
        ext = store.pane_ext()
        links = store.pane_links()
        self.book.panes = [
            Pane(pane_id, bar_size, range_key, ext=ext.get(pane_id, False), link=links.get(pane_id, ""))
            for pane_id, bar_size, range_key in store.panes()
        ]
        self.ready = False
        self.ib = None
        self.want = False
        self._trades: dict[int, object] = {}
        # Full lists asked of IB and not answered yet: {name: future}, and since when.
        self._asked: dict[str, asyncio.Future] = {}
        self._asked_at: dict[str, float] = {}
        # Lists that were given up, with how many answers must still pass before one is trusted.
        self._doubt: dict[str, int] = {}
        # Own orders resting at IB: {order id: last status IB gave}.
        self._live: dict[int, str] = {}
        # Changes sent and not echoed by IB yet: {order id: (old values, new values, time sent, `_held_back` then, its length)}.
        self._changed: dict[int, tuple[dict, dict, float, list, int]] = {}
        # Why IB refused a change: {(order id, number of the change): its words}.
        self._refused: dict[tuple[int, int], str] = {}
        # Counts the changes of each order, so an answer is never taken for that of an earlier change.
        self._change_no: dict[int, int] = {}
        # Stops whose move is being waited for: whoever waits tells the trader, once.
        self._awaited: Counter = Counter()
        self._answered = asyncio.Event()
        # One thing at a time per symbol.
        self._turns: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Flatten and Close all on their way, per symbol, and the orders that end when one comes.
        self._exits: Counter = Counter()
        self._waiters: list[tuple[str, asyncio.Event]] = []
        self._looking_up: set[asyncio.Task] = set()
        # Stops whose change was open when the link went: {order id: (symbol, price)}. Told after the reconnect.
        self._lost: dict[int, tuple[str, float]] = {}
        # What is held, and whether that is certain.
        self.counts = ShareCount()
        self._count_task: asyncio.Task | None = None
        # Symbols whose uncertain count the trader was told about.
        self._count_told: set[str] = set()
        # The newest position row per holding, and when it came.
        self._rows: dict[tuple, tuple[float, object]] = {}
        self._list_at: dict[str, float] = {}
        # Orders that worked before the link was lost and that IB has not listed since.
        self._unlisted: dict[int, Order] = {}
        self._orders_day = ""
        # Orders IB called too late to cancel: {order id: [symbol, how often the executions did not show a fill]}.
        self._maybe_filled: dict[int, tuple] = {}
        self._placed_wall: dict[int, float] = {}
        # Stops the desk put back after a refused exit.
        self._restored: set[int] = set()
        # Set by the desk: gives the ledger saved for an account.
        self.load_ledger = None
        # Orders the desk asked IB to cancel.
        self._leaving: set[int] = set()
        # Orders IB complained about, while the desk asks whether they still exist.
        self._looking: dict[int, asyncio.Task] = {}
        # Counts everything the desk or IB does per symbol, so a check can see that its look is out of date.
        self.moves: dict[str, int] = {}
        self._order_seen: dict[int, tuple] = {}
        self._histories: dict[str, object] = {}
        # Bumped on every chart load, so a slow load for an older symbol is dropped when it lands.
        self._pane_gen: dict[str, int] = {}
        # Chart loads run as tasks, so a symbol switch never waits on IB's history farm.
        self._pane_tasks: dict[str, asyncio.Task] = {}
        # IB request id of the history request each chart load is waiting on, so a superseded load
        # can be cancelled at IB instead of finishing and using up the pacing allowance.
        self._history_reqs: dict[asyncio.Task, int] = {}
        # History requests cancelled at IB but not confirmed yet, with how often the cancel was repeated.
        self._cancelling: dict[int, int] = {}
        self._bar_cache: dict[tuple, tuple[float, list[Bar]]] = {}
        # Panes whose last load timed out; the heartbeat asks for them again.
        self._pane_failed: set[str] = set()
        # Not 0: time.monotonic() counts from boot, so a machine up under PANE_RETRY_SECONDS would never retry.
        self._pane_retry_at = float("-inf")
        self.history_ms: deque = deque(maxlen=50)
        # Click-to-drawn chart times. The desk swaps in its own, so they outlive a reconnect.
        self.timings = ChartTimings()
        # (symbol, bar size, range, ext) -> (contract lookup ms, IB history ms) of the last load.
        self._stage_ms: dict[tuple, tuple[int, int]] = {}
        self._contracts: dict[str, object] = {}
        # conId of each held symbol, from IB's position report, so quotes and orders use the right listing.
        self._position_conids: dict[str, int] = {}
        self._tickers: dict[str, tuple[object, object]] = {}
        self._depth_symbol = ""
        self._pnl = None
        # Per-position P&L streams: symbol -> (conId, stream).
        self._pnl_single: dict[str, tuple[int, object]] = {}
        self._attempt = 0
        # Reconnect attempts in a row that timed out: the port is open but the Gateway never answers,
        # which is what a logged-out Gateway (stuck on a login dialog) looks like.
        self.timeouts = 0
        self._delayed = False
        self._endpoint: tuple[str, int, int] = ("127.0.0.1", 4002, 1)
        self._reconnecting = False
        self._reconnect_task: asyncio.Task | None = None
        self._daily_day: dict[str, object] = {}
        self._daily_task: asyncio.Task | None = None
        self._daily_queue: list[str] = []
        self._or_key: tuple[str, object] | None = None
        self.events = None
        # Set by the desk: called right before a drop clears anything, and after every resync.
        self.on_drop = None
        self.on_resync = None
        # Set by the desk: called when a stop did move, so an older "did not move" goes away.
        self.on_moved = None
        # Set by the desk: called when a stop may be larger than the shares, to run the stop check again.
        self.on_unsure = None
        # Set by the desk: called when a chart load lands, so the page gets the new bars.
        self.on_panes = None
        self._last_status: dict[int, str] = {}
        self._retired: set[int] = set()
        # Watchdog and IB acknowledgement timing.
        self.quote_ts: dict[str, float] = {}
        # IB market data type per symbol, from its stream: 1 live, 2 frozen, 3 delayed, 4 both.
        self.data_type: dict[str, int] = {}
        self.beat_fails = 0
        self.rtt_ms: float | None = None
        self._beat_task: asyncio.Task | None = None
        self._sent_at: dict[int, float] = {}
        # When each order last went to IB (place or modify), kept until it is done, for fill timing.
        self._placed_at: dict[int, float] = {}
        self.ack_ms: deque[float] = deque(maxlen=50)
        self._revived_at = 0.0
        self._reviving = False
        self.revives = 0

    async def connect(self, host: str, port: int, client_id: int) -> None:
        assert_local(host, port, self.mode)
        from ib_async import IB

        self._endpoint = (host, port, client_id)
        self.ib = IB()
        await asyncio.wait_for(
            self.ib.connectAsync(host, port, clientId=client_id, timeout=8, readonly=False),
            timeout=10,
        )
        try:
            self._check_accounts()
        except DeskError:
            self.ib.disconnect()
            raise
        self.want = True
        self._bind()
        await self.sync()
        self._attempt = 0
        self._revived_at = time.monotonic()
        self._beat_task = asyncio.get_running_loop().create_task(self._heartbeat())

    async def _heartbeat(self) -> None:
        """Ask IB the time once a second. Misses trip the watchdog; every beat refreshes the page."""
        while self.want:
            if self.ib is not None and self.ib.isConnected():
                started = time.perf_counter()
                try:
                    await asyncio.wait_for(self.ib.reqCurrentTimeAsync(), 2)
                    self.rtt_ms = round((time.perf_counter() - started) * 1000, 1)
                    self.beat_fails = 0
                    self._catch_up()
                    self._maybe_revive()
                    self._retry_failed_panes()
                except Exception:
                    self.beat_fails += 1
            else:
                self.beat_fails += 1
            self.on_change()
            await asyncio.sleep(1)

    def _maybe_revive(self) -> None:
        """Reopen quote and chart streams when the active symbol has had no price for a while.

        IB drops a stream it refused (no data permission yet, or a farm hiccup) and never
        sends it again, so without this the desk shows zeros until a manual reconnect.
        """
        if self._reviving or not self.ready or not in_regular_session():
            return
        now = time.monotonic()
        if now - self._revived_at < REVIVE_SECONDS:
            return
        age = self.quote_age(self.book.symbol)
        if age is not None and age < REVIVE_SECONDS:
            return
        self._revived_at = now
        self._reviving = True
        asyncio.get_running_loop().create_task(self._revive())

    async def _revive(self) -> None:
        try:
            for symbol in list(self._tickers):
                self._drop_ticker(symbol)
            self.revives += 1
            log.warning("no quotes for %s, reopening streams", self.book.symbol)
            await self.open_streams()
        except Exception as exc:
            log.warning("reopening streams failed: %s", exc)
        finally:
            self._reviving = False
        self.on_change()

    def quote_age(self, symbol: str) -> float | None:
        stamp = self.quote_ts.get(symbol)
        return None if stamp is None else time.monotonic() - stamp

    def ack_stats(self) -> tuple[float | None, float | None]:
        if not self.ack_ms:
            return None, None
        return self.ack_ms[-1], round(statistics.median(self.ack_ms), 1)

    def close(self) -> None:
        self.want = False
        self.ready = False
        if self._beat_task is not None:
            self._beat_task.cancel()
        if self.ib is not None and self.ib.isConnected():
            self.ib.disconnect()

    def _bind(self) -> None:
        client = getattr(self.ib, "client", None)
        plain = getattr(client, "updateReqId", None)
        if plain is not None:
            client.updateReqId = lambda floor: plain(floor) if floor < MAX_ORDER_ID else None
        self.ib.errorEvent += self._on_error
        self.ib.disconnectedEvent += self._on_disconnect
        self.ib.orderStatusEvent += self._on_status
        self.ib.execDetailsEvent += self._on_exec
        self.ib.newOrderEvent += self._on_open
        # A price-only modify keeps its status, so IB sends no orderStatus for it. Its open-order echo is the only word back.
        self.ib.openOrderEvent += self._on_echo
        self.ib.positionEvent += self._on_position
        self.ib.pnlEvent += self._on_pnl
        self.ib.pnlSingleEvent += self._on_pnl_single
        self.ib.commissionReportEvent += self._on_commission
        self.ib.accountValueEvent += self._on_account_value
        self.ib.accountSummaryEvent += self._on_account_value

    def _check_accounts(self) -> None:
        """Every connection, first or reconnect, must show exactly the accounts this mode allows.

        Paper: paper accounts only. Live: the one account named on the server and nothing else, so a
        live link can never land on a paper login or on somebody else's account.
        """
        accounts = [str(account).strip().upper() for account in self.ib.managedAccounts()]
        if self.mode == "live":
            if accounts != [self.live_account]:
                self.ready = False
                raise DeskError("That Gateway login is not the live account set up for this desk.")
            return
        live = [account for account in accounts if not is_paper_account(account)]
        if not accounts or live:
            self.ready = False
            raise DeskError("That Gateway login is not a paper account. The desk only trades paper.")

    async def sync(self) -> None:
        # Checked here too, so a reconnect or a restored link can never come back on a live login.
        self._check_accounts()
        accounts = self.ib.managedAccounts()
        self.book.account_id = accounts[0] if accounts else ""
        known = self._load_ledger()
        self.counts.link_lost()
        # Shares that IB leaves out now are not taken for sold: `_take_shares` decides once a full list is in.
        for position in self.ib.positions():
            self._take_position(position)
        self._load_fills()
        known = {**known, **{order.id: order for order in self.book.orders}}
        self.book.orders = []
        for trade in self._open_trades():
            self._take_trade(trade)
            self._count_order(trade)
        self._keep_unlisted(known)
        try:
            for item in await self.ib.accountSummaryAsync():
                self._take_summary(item.tag, item.value)
        except Exception as exc:
            log.warning("account summary failed: %s", exc)
        try:
            for item in self.ib.accountValues():
                self._take_rate(item)
        except Exception as exc:
            log.warning("exchange rates failed: %s", exc)
        if self.book.account_id and self._pnl is None:
            try:
                self._pnl = self.ib.reqPnL(self.book.account_id)
            except Exception as exc:
                log.warning("PnL stream failed: %s", exc)
        # The library calls a connect done even when a list never came. So ask for the shares here.
        await self._look(time.monotonic() + READ_WAIT_SECONDS)
        for symbol in [symbol for symbol in self._pnl_single if symbol not in self.book.positions]:
            self._drop_pnl_single(symbol)
        self.ready = True
        self._watch_count()
        try:
            self._tell_lost()
        except Exception:
            log.exception("telling where the stops are failed")

    def ledger(self) -> dict:
        """What the desk must still know after a restart of its own: the share counts and the working orders."""
        return {
            "counts": self.counts.dump(),
            "positions": {symbol: [held.qty, held.avg, held.currency] for symbol, held in self.book.positions.items()},
            "orders": [asdict(order) for order in self.book.orders],
            "day": self._orders_day,
        }

    def _load_ledger(self) -> dict[str, Order]:
        """The ledger of the last run, once. Returns the orders that worked then."""
        if self.load_ledger is None:
            return {}
        load, self.load_ledger = self.load_ledger, None
        try:
            saved = load(self.book.account_id) or {}
            orders = {row["id"]: Order(**row) for row in saved.get("orders", [])}
            self.counts.load(saved.get("counts") or {})
        except Exception:
            log.exception("the saved share counts could not be read, starting from IBKR's")
            self.counts = ShareCount()
            return {}
        self._orders_day = saved.get("day", "")
        for symbol, (qty, avg, currency) in saved.get("positions", {}).items():
            if self.counts.expected(symbol):
                self.book.positions[symbol] = Position(symbol, qty, avg, currency)
        return orders

    def _keep_unlisted(self, known: dict[str, Order]) -> None:
        """Orders that worked before the link was lost and that IB does not list now. Without a word that they
        ended they may still work, so they stay on the book and the symbol is uncertain."""
        self._unlisted.clear()
        for number, order in known.items():
            if any(item.id == number for item in self.book.orders) or self._has_ended(order):
                continue
            self._unlisted[int(number)] = order
            self.book.orders.append(order)

    def _has_ended(self, order: Order, trades: list | None = None) -> bool:
        if order.tif in {"DAY", "OPG"} and self._orders_day != ny_today().isoformat():
            return True
        if self.counts.totals.get(f"{self._endpoint[2]}:{order.id}", 0) >= order.qty:
            return True
        if trades is None:
            trades = self.ib.trades() if hasattr(self.ib, "trades") else []
        return any(order.perm and getattr(t.order, "permId", 0) == order.perm and t.orderStatus.status in DONE for t in trades)

    def _forget_unlisted(self, numbers: list[int]) -> None:
        for number in numbers:
            self._unlisted.pop(number, None)
            self.book.orders = [order for order in self.book.orders if order.id != str(number)]

    async def open_streams(self) -> None:
        if not self._delayed:
            # Ask for live data explicitly; the desk only drops to delayed when IB refuses live.
            self.ib.reqMarketDataType(1)
        await self.resubscribe()
        await self.reload_panes(wait=False)
        self.load_daily(self._wanted())

    def load_daily(self, symbols: list[str]) -> None:
        """Queue daily bars for ADR, RVOL, MAs and trails. One request at a time, once a day each."""
        for symbol in symbols:
            if symbol not in self._daily_queue:
                self._daily_queue.append(symbol)
        if self._daily_task is None or self._daily_task.done():
            self._daily_task = asyncio.get_running_loop().create_task(self._drain_daily())

    async def _drain_daily(self) -> None:
        while self._daily_queue and self.ib is not None and self.ib.isConnected():
            symbol = self._daily_queue.pop(0)
            today = ny_today()
            if self._daily_day.get(symbol) == today:
                continue
            try:
                contract = await self._contract(symbol)
                rows = await self.ib.reqHistoricalDataAsync(
                    contract,
                    endDateTime="",
                    durationStr="1 Y",
                    barSizeSetting="1 day",
                    whatToShow="TRADES",
                    useRTH=True,
                    formatDate=2,
                    keepUpToDate=False,
                )
                bars = [_ib_bar(bar) for bar in rows]
                self.book.daily[symbol] = bars
                self.book.stats[symbol] = daily_stats(bars)
                self._daily_day[symbol] = today
                self._backfill(symbol)
                self.on_change()
            except Exception as exc:
                log.warning("daily bars for %s failed: %s", symbol, exc)
            # Stay well inside IB's historical-data pacing.
            await asyncio.sleep(0.5)

    async def ensure_opening_range(self) -> None:
        """1 and 5 min opening range high of today's session for the active symbol."""
        symbol = self.book.symbol
        today = ny_today()
        if self._or_key == (symbol, today) and 5 in self.book.or_high:
            return
        self.book.or_high = {}
        try:
            contract = await self._contract(symbol)
            rows = await self.ib.reqHistoricalDataAsync(
                contract,
                endDateTime="",
                durationStr="1 D",
                barSizeSetting="1 min",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=2,
                keepUpToDate=False,
            )
        except Exception as exc:
            raise DeskError(f"Opening range did not load. {exc}") from exc
        bars = [_ib_bar(bar) for bar in rows]
        for minutes in (1, 5):
            high = opening_range(bars, minutes, today)
            if high is not None:
                self.book.or_high[minutes] = high
        self._or_key = (symbol, today)

    async def opening_range_for(self, symbol: str) -> dict[int, float]:
        """1 and 5 min opening range highs of today's session for any symbol (for ORH alerts)."""
        try:
            contract = await self._contract(symbol)
            rows = await self.ib.reqHistoricalDataAsync(
                contract,
                endDateTime="",
                durationStr="1 D",
                barSizeSetting="1 min",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=2,
                keepUpToDate=False,
            )
        except Exception as exc:
            log.warning("opening range for %s failed: %s", symbol, exc)
            return {}
        bars = [_ib_bar(bar) for bar in rows]
        today = ny_today()
        found = {}
        for minutes in (1, 5):
            high = opening_range(bars, minutes, today)
            if high is not None:
                found[minutes] = high
        return found

    async def session_minute_bars(self, symbol: str) -> list[Bar]:
        """Today's regular-session 1-minute bars for any symbol (for armed opening-range entries).

        Raises DeskError when IB does not answer, so the caller can tell "no answer" from "no trades".
        """
        try:
            contract = await self._contract(symbol)
            rows = await self.ib.reqHistoricalDataAsync(
                contract,
                endDateTime="",
                durationStr="1 D",
                barSizeSetting="1 min",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=2,
                keepUpToDate=False,
                timeout=HISTORY_TIMEOUT,
            )
        except Exception as exc:
            raise DeskError(f"Opening range did not load. {exc}") from exc
        return [_ib_bar(bar) for bar in rows]

    async def ensure_premarket(self, symbol: str) -> None:
        """Today's premarket high, low and close (4:00-9:30 New York) for one symbol."""
        today = ny_today()
        try:
            contract = await self._contract(symbol)
            rows = await self.ib.reqHistoricalDataAsync(
                contract,
                endDateTime="",
                durationStr="1 D",
                barSizeSetting="5 mins",
                whatToShow="TRADES",
                useRTH=False,
                formatDate=2,
                keepUpToDate=False,
            )
        except Exception as exc:
            log.warning("premarket bars for %s failed: %s", symbol, exc)
            return
        span = premarket_range([_ib_bar(bar) for bar in rows], today)
        if span is None:
            self.book.premarket.pop(symbol, None)
        else:
            self.book.premarket[symbol] = span
        self.on_change()

    async def reload_panes(self, following_only: bool = False, wait: bool = True) -> None:
        """Reload charts, all at once. On a symbol change only the panes that follow the desk's symbol need it.

        With wait=False the loads run in the background: the caller (a symbol switch) returns at once
        and each chart lands when IB sends it.
        """
        tasks = []
        for pane in list(self.book.panes):
            if following_only and pane.link:
                continue
            tasks.append(self._start_pane(pane.id, pane.bar_size, pane.range_key))
        if wait and tasks:
            await asyncio.wait(tasks)

    async def _contract(self, symbol: str):
        """Qualified stock contract. ib_async keys tickers by conId, so this is required."""
        contract = self._contracts.get(symbol)
        if contract is not None:
            return contract
        from ib_async import Contract, Stock

        con_id = self._position_conids.get(symbol)
        contract = Contract(conId=con_id, exchange="SMART") if con_id else Stock(symbol, "SMART", "USD")
        await self.ib.qualifyContractsAsync(contract)
        if not contract.conId:
            raise DeskError(f"IB does not know {symbol}")
        self._contracts[symbol] = contract
        return contract

    def _wanted(self) -> list[str]:
        """Active symbol first, then open positions, so the quote cap never drops them."""
        ordered: dict[str, None] = {self.book.symbol: None}
        # A held symbol needs a live price for P&L, risk and stops even when it is in no list.
        for symbol, position in self.book.positions.items():
            if position.qty:
                ordered.setdefault(symbol, None)
        for symbol in self.book.alert_symbols:
            ordered.setdefault(symbol, None)
        for symbol in self._list_order():
            ordered.setdefault(symbol, None)
        return list(ordered)[:MAX_QUOTES]

    def _list_order(self) -> list[str]:
        lists = self.book.lists
        names = [name for name in FIRST_LISTS if name in lists]
        names += [name for name in lists if name not in FIRST_LISTS and name != EP_LIST]
        symbols = [symbol for name in names for symbol in lists[name]]
        symbols += list(reversed(lists.get(EP_LIST, [])))
        return [symbol for symbol in symbols if symbol]

    async def resubscribe(self) -> None:
        if self.ib is None or not self.ib.isConnected():
            return
        wanted = self._wanted()
        for symbol in list(self._tickers):
            if symbol not in wanted:
                self._drop_ticker(symbol)
        for symbol in wanted:
            self.ensure_quote(symbol)
            if symbol in self._tickers:
                continue
            try:
                contract = await self._contract(symbol)
            except Exception as exc:
                log.warning("no contract for %s: %s", symbol, exc)
                continue
            # 233 = RT Volume: carries IB's running VWAP for the VWAP trail.
            ticker = self.ib.reqMktData(contract, "233", False, False)

            def handler(ticker, symbol=symbol):
                self._on_ticker(symbol, ticker)

            ticker.updateEvent += handler
            self._tickers[symbol] = (ticker, handler)
        await self._depth_and_tape(self.book.symbol)

    async def _reopen_unpriced(self) -> None:
        """Reopen every quote stream that never got a price, now that delayed data is allowed."""
        await asyncio.sleep(DELAYED_RETRY_SECONDS)
        if self.ib is None or not self.ib.isConnected():
            return
        for symbol in [symbol for symbol in self._tickers if symbol not in self.quote_ts]:
            self._drop_ticker(symbol)
        await self.resubscribe()
        self.on_change()

    def _drop_ticker(self, symbol: str) -> None:
        ticker, handler = self._tickers.pop(symbol)
        ticker.updateEvent -= handler
        if symbol == self._depth_symbol:
            self._stop_depth_and_tape()
        try:
            self.ib.cancelMktData(ticker.contract)
        except Exception:
            pass

    def _forget_streams(self) -> None:
        """Gateway dropped the streams. Unbind so a resubscribe does not double the handlers."""
        for ticker, handler in self._tickers.values():
            ticker.updateEvent -= handler
        self._tickers.clear()
        self._depth_symbol = ""

    def _stop_depth_and_tape(self) -> None:
        contract = self._contracts.get(self._depth_symbol)
        self._depth_symbol = ""
        if contract is None:
            return
        try:
            self.ib.cancelMktDepth(contract, isSmartDepth=True)
        except Exception:
            pass
        try:
            self.ib.cancelTickByTickData(contract, "AllLast")
        except Exception:
            pass

    async def _depth_and_tape(self, symbol: str) -> None:
        """One depth and one tape stream, for the active symbol only. IB caps both."""
        if symbol == self._depth_symbol:
            return
        self._stop_depth_and_tape()
        self.book.depth_bids = []
        self.book.depth_asks = []
        self.book.tape = []
        try:
            contract = await self._contract(symbol)
        except Exception as exc:
            self.book.depth_error = self.book.tape_error = str(exc)
            return
        self._depth_symbol = symbol
        try:
            self.ib.reqMktDepth(contract, numRows=5, isSmartDepth=True)
            self.book.depth_error = ""
        except Exception as exc:
            self.book.depth_error = str(exc)
        try:
            self.ib.reqTickByTickData(contract, "AllLast", 0, False)
            self.book.tape_error = ""
        except Exception as exc:
            self.book.tape_error = str(exc)

    async def set_pane(self, pane_id: str, bar_size: str, range_key: str, ext: bool | None = None) -> None:
        """Load one chart and wait for it. A newer load for the same pane ends this wait early."""
        await asyncio.wait([self._start_pane(pane_id, bar_size, range_key, ext)])

    def start_pane(self, pane_id: str, bar_size: str, range_key: str, ext: bool | None = None) -> None:
        """Load one chart in the background."""
        self._start_pane(pane_id, bar_size, range_key, ext)

    def _start_pane(self, pane_id: str, bar_size: str, range_key: str, ext: bool | None = None) -> asyncio.Task:
        pane = next((item for item in self.book.panes if item.id == pane_id), None)
        if pane is None:
            raise DeskError("Unknown chart pane")
        shown = (pane.bar_size, pane.range_key, pane.ext)
        previous = self._histories.pop(pane_id, None)
        if previous is not None and self.ib is not None:
            # Keep the live bars we had, so coming back to this chart is instant.
            if pane.bars and pane.symbol:
                self._cache_bars((pane.symbol, *shown), pane.bars)
            try:
                self.ib.cancelHistoricalData(previous)
            except Exception:
                pass
        if ext is not None:
            pane.ext = ext
            self.store.set_pane_ext(pane_id, ext)
        pane.bar_size = bar_size
        pane.range_key = range_key
        self.store.save_pane(pane_id, bar_size, range_key)
        if shown != (bar_size, range_key, pane.ext):
            # Old bars under a new timeframe would draw wrong; show "Loading" until the new ones land.
            pane.bars = []
        gen = self._pane_gen.get(pane_id, 0) + 1
        self._pane_gen[pane_id] = gen
        self._pane_failed.discard(pane_id)
        symbol = pane.target(self.book.symbol)
        key = (symbol, bar_size, range_key, pane.ext)
        cached = self._bar_cache.get(key)
        fresh_copy = cached is not None and time.monotonic() - cached[0] < BAR_CACHE_SECONDS
        self.timings.started(pane_id, symbol, bar_size, range_key, fresh_copy)
        if fresh_copy:
            # Show the recent copy now; the fresh load replaces it in a moment.
            pane.bars = list(cached[1])
            pane.symbol = symbol
            pane.error = ""
            self._panes_changed()
        # A load still in flight for this pane is for a chart nobody will see. Cancel it, at IB too,
        # so a fast run through symbols does not queue requests behind IB's pacing.
        older = self._pane_tasks.get(pane_id)
        if older is not None and not older.done():
            self._cancel_load(older)
        task = asyncio.get_running_loop().create_task(self._load_pane(pane, gen, symbol, bar_size, range_key))
        self._pane_tasks[pane_id] = task
        return task

    async def _load_pane(self, pane: Pane, gen: int, symbol: str, bar_size: str, range_key: str) -> None:
        def current() -> bool:
            return self._pane_gen.get(pane.id) == gen and symbol == pane.target(self.book.symbol)

        error = ""
        timed_out = False
        bars, handle = [], None
        for attempt in range(HISTORY_TRIES):
            try:
                bars, handle = await self._history(symbol, bar_size, range_key, pane.ext)
                error = ""
                break
            except TimeoutError as exc:
                error = str(exc)
                timed_out = True
                log.warning("chart %s %s %s: %s (try %d)", symbol, bar_size, range_key, exc, attempt + 1)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
                timed_out = False
                break
            if not current():
                return
        if not current():
            # A newer load for this pane started while this one was in flight. Drop this one.
            if handle is not None:
                try:
                    self.ib.cancelHistoricalData(handle)
                except Exception:
                    pass
            return
        if error:
            if not pane.bars or pane.symbol != symbol:
                pane.bars = []
                pane.symbol = symbol
            pane.error = f"Chart did not load: {error}"
            if timed_out:
                # Only a slow IB is worth asking again; an unknown symbol stays an error.
                self._pane_failed.add(pane.id)
            self._panes_changed()
            return
        pane.bars = bars
        pane.symbol = symbol
        pane.error = ""
        qualify_ms, ib_ms = self._stage_ms.pop((symbol, bar_size, range_key, pane.ext), (None, None))
        self.timings.landed(pane.id, symbol, bar_size, range_key, qualify_ms, ib_ms)
        self._cache_bars((symbol, bar_size, range_key, pane.ext), bars)
        self._histories[pane.id] = handle
        if handle is not None:
            pane_id = pane.id
            handle.updateEvent += lambda bars, has_new, pane_id=pane_id, handle=handle: self._on_hist(pane_id, bars, handle)
        self._panes_changed()

    def _cancel_load(self, task: asyncio.Task) -> None:
        req_id = self._history_reqs.pop(task, None)
        if req_id is not None and self.ib is not None:
            self._cancelling[req_id] = 0
            self._cancel_at_ib(req_id)
            try:
                # A keepUpToDate request is already registered as a stream; drop it so no updates arrive.
                self.ib.wrapper.endSubscription(SimpleNamespace(reqId=req_id))
            except Exception:
                pass
        task.cancel()
        self.timings.cancelled += 1

    def _cancel_at_ib(self, req_id: int) -> None:
        if req_id not in self._cancelling:
            return
        try:
            self.ib.client.cancelHistoricalData(req_id)
        except Exception:
            # No link: the request died with it.
            self._cancelling.pop(req_id, None)

    def _cancel_answered(self, req_id: int, code: int) -> None:
        tries = self._cancelling[req_id]
        if code == 162 or tries >= len(CANCEL_RETRY_SECONDS):
            del self._cancelling[req_id]
            return
        self._cancelling[req_id] = tries + 1
        asyncio.get_running_loop().call_later(CANCEL_RETRY_SECONDS[tries], self._cancel_at_ib, req_id)

    def _next_req_id(self) -> int | None:
        """The id ib_async will give the next request. reqHistoricalDataAsync takes it from
        client.getReqId() before its first await, so read right before the call it is that request's.
        Pinned to ib_async 2.1.0; tests/test_cancel_loads.py checks it against the real library."""
        seq = getattr(getattr(self.ib, "client", None), "_reqIdSeq", None)
        return seq if isinstance(seq, int) and not isinstance(seq, bool) else None

    def _panes_changed(self) -> None:
        """Whole charts changed (not one bar): the page needs full state, not a book push."""
        if self.on_panes is not None:
            self.on_panes()
        self.on_change()

    def _cache_bars(self, key: tuple, bars: list[Bar]) -> None:
        self._bar_cache.pop(key, None)
        self._bar_cache[key] = (time.monotonic(), list(bars))
        while len(self._bar_cache) > BAR_CACHE_MAX:
            self._bar_cache.pop(next(iter(self._bar_cache)))

    def _retry_failed_panes(self) -> None:
        """Ask again for charts whose last load timed out (IB's history farm was slow or down)."""
        if not self._pane_failed or not self.ready:
            return
        now = time.monotonic()
        if now - self._pane_retry_at < PANE_RETRY_SECONDS:
            return
        self._pane_retry_at = now
        for pane in list(self.book.panes):
            task = self._pane_tasks.get(pane.id)
            if pane.id in self._pane_failed and (task is None or task.done()):
                self._start_pane(pane.id, pane.bar_size, pane.range_key)

    async def _history(self, symbol: str, bar_size: str, range_key: str, ext: bool = False):
        size, duration, aggregate = ib_history_params(bar_size, range_key)
        looked_up = time.perf_counter()
        contract = await self._contract(symbol)
        started = time.perf_counter()
        task = asyncio.current_task()
        req_id = self._next_req_id()
        if task is not None and req_id is not None:
            self._history_reqs[task] = req_id
        try:
            handle = await self.ib.reqHistoricalDataAsync(
                contract,
                endDateTime="",
                durationStr=duration,
                barSizeSetting=size,
                whatToShow="TRADES",
                # Extended hours only mean something on intraday bars.
                useRTH=not (ext and bar_size not in {"1 day", "1 week", "1 month"}),
                formatDate=2,
                keepUpToDate=not aggregate,
                timeout=HISTORY_TIMEOUT,
            )
        finally:
            if task is not None:
                self._history_reqs.pop(task, None)
        elapsed = time.perf_counter() - started
        self.history_ms.append(round(elapsed * 1000))
        self._stage_ms[(symbol, bar_size, range_key, ext)] = (round((started - looked_up) * 1000), round(elapsed * 1000))
        # The desk log shows WARNING and up, so only slow loads appear there.
        log.log(
            logging.WARNING if elapsed >= SLOW_HISTORY_SECONDS else logging.INFO,
            "history %s %s %s %s: %d bars in %.2f s", symbol, size, duration, "ext" if ext else "rth", len(handle), elapsed,
        )
        if not len(handle) and elapsed >= HISTORY_TIMEOUT - 0.5:
            # ib_async cancels the request at IB and hands back an empty list on its timeout.
            raise TimeoutError(f"IB did not send it in {HISTORY_TIMEOUT:.0f} s")
        bars = [_ib_bar(bar) for bar in handle]
        if aggregate:
            bars = to_12h(bars)[-160:]
            try:
                self.ib.cancelHistoricalData(handle)
            except Exception:
                pass
            handle = None
        return bars, handle

    async def send(self, plan: Plan) -> str:
        """Returns what the trader should know besides "Sent", or "".

        Every order goes through here, and one symbol does one thing at a time (`_turns`). Anything that sells,
        buys or changes a stop first needs a share count that matches the known fills (`_agree`)."""
        if self.ib is None or not self.ib.isConnected():
            self.ready = False
            raise DeskError("Orders are off until the book syncs")
        if any(intent.whole for intent in plan.intents):
            return await self._exit(plan)
        if plan.cancel == "entries":
            # The kill switch waits for nothing. It never touches a stop.
            for trade in self._open_trades():
                if trade.orderStatus.status in DONE or trade.orderStatus.status == "PendingCancel":
                    continue
                if not is_protective(trade.order.action, trade.order.orderType):
                    self._cancel(trade)
            return ""
        symbol = self._symbol_of(plan)
        held = self.book.positions.get(symbol)
        pressed = held.qty if held else 0  # what the plan was sized on
        buying = any(intent.side == "BUY" for intent in plan.intents)

        async def turn() -> str:
            async with self._turns[symbol]:
                return await self._act(plan, symbol, pressed, buying) or ""

        if self._exiting(symbol):
            raise DeskError(self._exit_text(symbol, buying))
        if not buying and any(i.order_type != "STP" for i in plan.intents):
            # A part sell takes the stop away for a moment, so nothing may end it halfway.
            return await turn()
        return await self._unless_exit(turn(), symbol, buying)

    def _symbol_of(self, plan: Plan) -> str:
        if plan.intents:
            return plan.intents[0].symbol
        for change in plan.modifies:
            trade = self._trades.get(int(change.order_id)) if str(change.order_id).isdigit() else None
            if trade is not None:
                return trade.contract.symbol
        return self.book.symbol

    async def _act(self, plan: Plan, symbol: str, pressed: int, buying: bool) -> str | None:
        moving = next((intent for intent in plan.intents if intent.move), None) if plan.cancel == "symbol" else None
        if not plan.intents and plan.cancel == "symbol":
            self._cancel_working(symbol, [])
        elif not plan.intents:
            stops = [self._trades.get(int(change.order_id)) for change in plan.modifies if str(change.order_id).isdigit()]
            if any(t is not None and is_protective(t.order.action, t.order.orderType) for t in stops):
                await self._agree(symbol, STOP_ADVICE, seconds=DRAG_SECONDS, fresh=False)
            self._modify_all(plan)
        elif moving is not None:
            said = await self._move_long_stop(moving, buying, pressed)
            self._place_all([intent for intent in plan.intents if intent is not moving])
            return said
        elif buying and plan.cancel == "symbol":
            await self._clear_and_buy(plan, symbol)
        elif buying or all(intent.order_type == "STP" for intent in plan.intents) and plan.cancel == "none":
            stops = [i for i in plan.intents if i.side == "SELL" and i.order_type == "STP" and not i.attach and i.qty >= 1]
            if stops:
                await self._leave_room(symbol, stops, buying)
            else:
                await self._agree(symbol, BUY_ADVICE, fresh=False)
            self._modify_all(plan)
            self._place_all(plan.intents)
        else:
            await self._part_sell(plan, symbol, pressed)
        return None

    def _modify_all(self, plan: Plan) -> None:
        moved = {}
        for change in plan.modifies:
            trade = self._trades.get(int(change.order_id)) if str(change.order_id).isdigit() else None
            old = _stop_text(trade) if trade is not None else ""
            self._modify(change)
            if change.stop_price is not None and trade is not None and is_protective(trade.order.action, trade.order.orderType):
                number = int(change.order_id)
                moved[number] = (trade, old, f"{change.stop_price:g}", self._change_no.get(number, 0))
        if moved:
            # A drag or a trail has nothing to send after it, so it does not hold up other orders.
            self._awaited.update(list(moved))
            asyncio.get_running_loop().create_task(self._watch_moves(moved)).add_done_callback(_log_task_error)

    # The one share count

    async def _agree(self, symbol: str, advice: str, orders: bool = False, seconds: float | None = None, fresh: bool = True) -> Reading | None:
        """Wait until IBKR's count matches the known fills, asking it again meanwhile. Raises when it does not in
        time, and then nothing may be sent. `orders`: also needs IBKR's full order list, and returns the reading.
        `fresh=False`: what is known now will do when it matches. The answer holds until the next await."""
        if not fresh and not self._doubt_about(symbol):
            return None
        end = time.monotonic() + (AGREE_SECONDS if seconds is None else seconds)

        def wait() -> float:
            return max(0.05, min(MOVE_WAIT_SECONDS, end - time.monotonic()))

        while True:
            now = await self.read_account(end) if orders else None
            if not orders:
                # No answer in time is fine as long as the stream and the fills agree: every change is in both.
                await self._share_list(wait())
            why = self._doubt_about(symbol)
            if not why and (now is not None or not orders):
                return now
            if self.ib is None or not self.ib.isConnected() or time.monotonic() >= end:
                break
            if why:
                if await self._ask_fills(wait()):
                    self._ruled_out(symbol)
                if not orders and not self._doubt_about(symbol):
                    return None
            await asyncio.sleep(max(0.0, min(AGREE_PAUSE_SECONDS, end - time.monotonic())))
        self._watch_count()
        raise DeskError(f"{symbol}: nothing was sent. {why or 'IBKR did not send its full list of orders.'} {self._stop_words(symbol)} {advice}")

    def _doubt_about(self, symbol: str) -> str:
        """Why the desk can not be sure what is held, or "" when it is."""
        told, expected = f"{self.counts.told(symbol):g}", f"{self.counts.expected(symbol):g}"
        if not self.counts.full:
            return f"IBKR has not sent its full share list since the link came back. Its last count was {told} shares, the desk expected {expected}."
        if self.counts.listings(symbol) > 1:
            return f"You hold more than one listing of {symbol}, and the desk can not tell them apart."
        if self.counts.missing(symbol):
            return f"IBKR's list does not show {symbol} (0 shares), the desk expected {expected}."
        if not self.counts.trusted(symbol):
            late = self.counts.open_fills(symbol)
            if late:
                other = f"{self.counts.expected(symbol) + late:g}"
                return f"IBKR reports {told} shares. The desk expected {expected} or {other}: a late fill of {abs(late):g} may be in IBKR's count already."
            return f"IBKR reports {told} shares, the desk expected {expected}."
        lost = [f"#{number}" for number, order in self._unlisted.items() if order.symbol == symbol]
        if lost:
            return f"IBKR reports {told} shares, the desk expected {expected}, but IBKR's list does not show order {', '.join(lost)}."
        maybe = [f"#{number}" for number, row in self._maybe_filled.items() if row[0] == symbol]
        if maybe:
            return f"IBKR reports {told} shares, the desk expected {expected}, but order {', '.join(maybe)} may just have filled."
        return ""

    def _stop_words(self, symbol: str) -> str:
        """Is the stop still active? In words for a refusal."""
        lost = [order for order in self._unlisted.values() if order.symbol == symbol and is_protective(order.side, order.order_type)]
        if lost:
            return " ".join(f"Stop #{o.id} ({o.qty} shares at {o.stop_price:g}) is not in IBKR's list, so check there whether it is still active." for o in lost)
        stops = self._long_stops(symbol)
        words = []
        for trade in stops:
            number, text = int(trade.order.orderId), f"{int(float(trade.order.totalQuantity)) - int(_filled(trade))} shares at {float(trade.order.auxPrice or 0):g}"
            if trade.orderStatus.status in RESTING:
                words.append(f"Stop #{number} is still active: {text}.")
            else:
                words.append(f"Stop #{number} ({text}) is {trade.orderStatus.status}: check it in IBKR.")
        return " ".join(words) or "The desk has NO active stop for it."

    def _whole(self, symbol: str) -> int:
        return math.floor(self.counts.told(symbol))

    def unsure(self) -> dict[str, str]:
        """Every symbol the desk can not trade now, and why."""
        if not self.counts.full:
            return {"": "IBKR has not sent its full share list. Orders wait until it does. Your stops were not touched."}
        symbols = [*self.counts.uncertain(), *(order.symbol for order in self._unlisted.values()), *(row[0] for row in self._maybe_filled.values())]
        return {symbol: self._doubt_about(symbol) for symbol in dict.fromkeys(symbols)}

    def can_accept(self, symbol: str) -> bool:
        """These do not come right by themselves when the shares or the order are really gone."""
        return self.counts.full and (self.counts.missing(symbol) or bool(self.lost_orders(symbol)))

    def lost_orders(self, symbol: str) -> list[int]:
        """Orders that IBKR's list leaves out, or that it calls filled without showing the fill."""
        return sorted([number for number, order in self._unlisted.items() if order.symbol == symbol]
                      + [number for number, row in self._maybe_filled.items() if row[0] == symbol and row[2]])

    def accept_count(self, symbol: str) -> None:
        """The trader looked at IBKR and confirmed its list, twice. Nothing is sent and no stop is touched."""
        self.counts.accept(symbol, time.time())
        self._forget_unlisted([number for number, order in self._unlisted.items() if order.symbol == symbol])
        self._maybe_filled = {number: row for number, row in self._maybe_filled.items() if row[0] != symbol}
        self._drop_sold()
        self._touch(symbol)
        self._watch_count()
        self.on_change()

    def _watch_count(self) -> None:
        """While any count is uncertain, one task keeps asking IBKR and tells the trader."""
        if not self.ready or self._count_task is not None and not self._count_task.done() or not (self.unsure() or self._count_told):
            return
        try:
            self._count_task = asyncio.get_running_loop().create_task(self._settle_counts())
        except RuntimeError:
            return
        self._count_task.add_done_callback(_log_task_error)

    async def _settle_counts(self) -> None:
        link, seen = self.ib, set()
        while True:
            await asyncio.sleep(COUNT_LOOK_SECONDS)
            if self.ib is not link or not self.ready or not link.isConnected():
                return  # the next sync starts it again
            if self.unsure():
                full = await self._share_list(READ_WAIT_SECONDS)
                if await self._ask_fills(READ_WAIT_SECONDS):
                    for symbol in {row[0] for row in self._maybe_filled.values()}:
                        self._ruled_out(symbol)
                if self._unlisted:
                    await self._open_orders()
                    await self._ask_ended()
                if self.ib is not link or not self.ready:
                    return
                for symbol, was, now in self.counts.review(time.monotonic(), time.time()) if full else []:
                    self._count_told.discard(symbol)
                    self._touch(symbol)
                    self._emit("count", symbol, "", ok=True, status=(
                        f"The desk expected {was:g} shares, but IBKR has reported {now:g} all along, so the desk now uses {now:g}. "
                        "A trade made outside the desk or a split does this. Check the size of your stop."))
                self._drop_sold()
            left = self.unsure()
            for symbol, why in left.items():
                if symbol in seen and symbol not in self._count_told:
                    self._count_told.add(symbol)
                    self._emit("count", symbol, "", ok=False, status=f"{why} {self._stop_words(symbol) if symbol else ''} Orders for it wait until the numbers match.")
            if any(symbol not in left for symbol in seen) and self.on_unsure is not None:
                self.on_unsure()  # the stop check left these symbols alone
            seen = set(left)
            for symbol in [symbol for symbol in self._count_told if symbol not in left]:
                self._count_told.discard(symbol)
                self._emit("count", symbol, "", ok=True, status=(
                    f"The share count is clear again: {self.counts.told(symbol):g} shares." if symbol else "IBKR sent its full share list. Orders work again."))
            self.on_change()
            if not left:
                return

    async def _look(self, end: float) -> None:
        """Orders, then shares. The first time ever also today's fills, so that none is counted on top later."""
        def wait() -> float:
            return max(0.05, end - time.monotonic())

        try:
            await self._open_orders(wait())
            if not self.counts.based:
                await self._ask_fills(wait())
            await self._share_list(wait())
        except Exception as exc:
            log.warning("reading the account failed: %s", exc)

    async def _share_list(self, wait: float) -> bool:
        """Ask IB for its full position list and take it in. False when it did not come."""
        link = self.ib
        rows = await self._list("positions", link.reqPositionsAsync, wait)
        if rows is None or self.ib is not link:
            return False
        self._take_shares(rows, self._list_at.get("positions", 0.0))
        return True

    def _take_shares(self, rows: list, asked: float) -> None:
        def key(row) -> tuple:
            return row.account, int(getattr(row.contract, "conId", 0) or 0), row.contract.symbol

        # A position that moves meanwhile has a newer row than the one in the list.
        last = {**{key(row): row for row in rows}, **{name: row for name, (at, row) in self._rows.items() if at >= asked}}
        listed = {}
        for (account, listing, symbol), row in last.items():
            if row.contract.secType == "STK" and (not self.book.account_id or account == self.book.account_id):
                listed[(symbol, listing)] = float(row.position)
                self._take_position(row)
        self.counts.full_list(listed, time.monotonic())
        self._drop_sold()

    def _drop_sold(self) -> None:
        """Take holdings off the book that are really gone. One that is only missing from IB's list stays."""
        for symbol in [s for s in self.book.positions if not self.counts.told(s) and not self.counts.missing(s)] if self.counts.full else []:
            del self.book.positions[symbol]
            self._drop_pnl_single(symbol)
            self._touch(symbol)

    async def _ask_fills(self, wait: float) -> bool:
        """Today's executions, from every app when IB tells them to this one."""
        try:
            await asyncio.wait_for(self.ib.reqExecutionsAsync(), wait)
        except Exception as exc:
            log.warning("IB did not send its executions: %r", exc)
            return False
        finally:
            self._count_fills()
        return True

    async def _ask_ended(self) -> None:
        """Did the orders that IB leaves out end today? Its list of completed orders says so."""
        trades = await self._list("completedOrders", lambda: self.ib.reqCompletedOrdersAsync(False), READ_WAIT_SECONDS)
        self._forget_unlisted([number for number, order in self._unlisted.items() if self._has_ended(order, trades or [])])

    def _count_order(self, trade, fill=None) -> None:
        """Tell the count what an order has filled so far. IB says each fill twice, as a status and an execution."""
        if getattr(trade.contract, "secType", "STK") not in ("", "STK", None):
            return
        order, number = trade.order, int(trade.order.orderId)
        key = self._order_key(getattr(order, "clientId", None), number, getattr(order, "permId", 0))
        more, total = {}, _filled(trade)
        if fill is not None:
            total, more = _execution(fill.execution)
        if number in self._maybe_filled and self._own(trade) and total > self.counts.totals.get(key, 0):
            del self._maybe_filled[number]
        placed = self._placed_wall.get(number) if self._own(trade) else None
        self.counts.fill(trade.contract.symbol, key, order.action == "BUY", total, time.monotonic(), placed=placed, **more)
        self._watch_count()

    def _order_key(self, client, number: int, perm) -> str:
        # Orders placed by hand share the number 0. Their permanent number tells them apart.
        return f"{self._endpoint[2] if client is None else int(client)}:{number}" if number > 0 else f"p{int(perm or 0)}"

    def _count_fills(self) -> None:
        """Take in every execution IB sent, also those of other apps, which come without an order."""
        for row in self.ib.fills() if hasattr(self.ib, "fills") else []:
            execution, symbol = row.execution, row.contract.symbol
            if row.contract.secType != "STK" or self.book.account_id and execution.acctNumber not in ("", self.book.account_id):
                continue
            total, more = _execution(execution)
            key = self._order_key(execution.clientId, int(execution.orderId), execution.permId)
            placed = self._placed_wall.get(int(execution.orderId)) if execution.clientId == self._endpoint[2] else None
            self.counts.fill(symbol, key, execution.side == "BOT", total, time.monotonic(), placed=placed, **more)

    def _ruled_out(self, symbol: str) -> None:
        """IB sent its executions once more. An order that it called too late to cancel, and whose fill does not
        show long after that, had ended without one. Unless IB said that it did fill: then only the fill itself,
        or the trader, clears it."""
        for number, (name, since, filled) in list(self._maybe_filled.items()):
            if name == symbol and not filled and time.monotonic() - since >= TOO_LATE_SECONDS:
                del self._maybe_filled[number]

    # Flatten and Close all

    def _place_all(self, wanted: list[Intent]) -> None:
        parent = 0
        intents = [intent for intent in wanted if intent.qty >= 1]
        for index, intent in enumerate(intents):
            nxt = intents[index + 1] if index + 1 < len(intents) else None
            hold = nxt is not None and nxt.attach
            placed = self._place(intent, parent if intent.attach else 0, transmit=not hold)
            intent.order_id = str(placed)
            if not intent.attach:
                parent = placed

    @contextmanager
    def exit_first(self, symbols: list[str]):
        """Held by Flatten and Close all from the key press on. A stop key or a buy of the same symbol that waits
        for IB ends here, and no other order of it starts. ALL stands for every symbol."""
        self._exits.update(symbols)
        for symbol, event in self._waiters:
            if self._exiting(symbol):
                event.set()
        try:
            yield
        finally:
            self._exits.subtract(symbols)
            self._exits = +self._exits

    def _exiting(self, symbol: str) -> bool:
        return bool(self._exits[symbol] or self._exits[ALL])

    async def _unless_exit(self, work, symbol: str, buying: bool) -> str:
        """Do the work, or drop it at the wait it is in once an exit comes. Between two waits it always
        finishes, so an order is either sent and known, or never sent."""
        event = asyncio.Event()
        self._waiters.append(waiter := (symbol, event))
        task = asyncio.ensure_future(work)
        waiting = asyncio.ensure_future(event.wait())
        try:
            await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
        finally:
            self._waiters.remove(waiter)
            waiting.cancel()
            task.cancel()
        if task.cancelled():
            if self.on_unsure is not None:
                self.on_unsure()
            raise DeskError(self._exit_text(symbol, buying))
        return task.result()

    def _exit_text(self, symbol: str, buying: bool) -> str:
        return (f"Flatten or Close all went first, so the {symbol} stop key was dropped halfway."
                f"{' The buy was not sent.' if buying else ''} If you still hold {symbol}, check its stop or press the key again.")

    async def idle(self) -> None:
        """Wait until no symbol is in the middle of something, before the link is closed on purpose."""
        while any(lock.locked() for lock in self._turns.values()):
            await asyncio.sleep(0.02)

    async def _exit(self, plan: Plan) -> str:
        """Sell everything held. Each symbol goes its own way at the same time, so one with an uncertain count
        never holds up the others."""
        whole = next(intent for intent in plan.intents if intent.whole)
        symbols = [whole.symbol]
        if plan.cancel == "all":
            symbols = list(dict.fromkeys([
                *(symbol for symbol, held in self.book.positions.items() if held.qty > 0),
                *(trade.contract.symbol for trade in self._open_trades() if trade.orderStatus.status not in DONE),
                *(symbol for symbol in self.counts.uncertain() if self.counts.high(symbol) > 0),
                *(order.symbol for order in self._unlisted.values()),
                *(symbol for symbol, lock in self._turns.items() if lock.locked()),
            ]))

        async def one(symbol: str) -> int:
            with self.exit_first([symbol]):
                async with self._turns[symbol]:
                    return await self._sell_all(symbol, whole.label)

        answers = await asyncio.gather(*(one(symbol) for symbol in symbols), return_exceptions=True)
        failed = {symbol: answer for symbol, answer in zip(symbols, answers) if isinstance(answer, BaseException)}
        for symbol, error in failed.items():
            if not isinstance(error, DeskError):
                log.error("closing %s failed", symbol, exc_info=error)
                failed[symbol] = DeskError(f"{symbol}: the exit did not reach IBKR. {error}")
        texts = [error.message for error in failed.values()]
        # What really went out, for the log.
        plan.intents[:] = [replace(whole, symbol=symbol, qty=sent) for symbol, sent in zip(symbols, answers) if isinstance(sent, int) and sent]
        if plan.cancel != "all":
            if texts:
                raise DeskError(texts[0])
            if not answers[0]:
                raise DeskError(f"{whole.symbol}: every share was sold already, so nothing was sent.")
            return ""
        if not any(answer for answer in answers if isinstance(answer, int)):
            raise DeskError(" ".join(texts) or "No shares are left to sell. The open orders were cancelled.")
        for symbol, error in failed.items():
            self._emit("reject", symbol, "", status=f"NOT SOLD by Close all. {error.message}")
        return f"NOT SOLD: {' '.join(texts)}" if texts else ""

    async def _sell_all(self, symbol: str, label: str) -> int:
        """Count, cancel, count again, sell. The first count decides before any stop is touched. When the second
        one fails, the stop is put back. Returns the shares sent."""
        await self._agree(symbol, EXIT_ADVICE)
        if self._whole(symbol) < 1 and any(t.orderStatus.status in RESTING for t in self._long_stops(symbol)):
            # IBKR's list can leave a holding out for a moment. A stop that still works may guard shares.
            raise DeskError(f"{symbol}: IBKR shows no shares, but a stop still works, so nothing was sent and the stop was left alone. "
                            f"{self._stop_words(symbol)} Check IBKR. If you hold none, cancel that stop.")
        trades = []
        try:
            self._cancel_working(symbol, trades)
            if trades:
                await self._confirm_cancelled(trades)
                await self._agree(symbol, EXIT_ADVICE, seconds=AGREE_AGAIN_SECONDS)
            qty = self._whole(symbol)
            if qty >= 1:
                self._place(Intent(symbol, "SELL", qty, "MKT", label=label), 0)
            return max(0, qty)
        except Exception as exc:
            raise DeskError(getattr(exc, "message", f"{symbol}: the sell did not reach IBKR. {exc}") + self._put_back(symbol, trades)) from exc

    async def _part_sell(self, plan: Plan, symbol: str, pressed: int) -> None:
        """A sell of part of the long, or a new stop in place of the old orders. Its sizes were worked out from
        `pressed` shares, so it only goes when that is still what is held."""
        def same() -> None:
            held, selling = self._whole(symbol), sum(i.qty for i in plan.intents if i.side == "SELL" and i.order_type != "STP")
            if held != pressed if plan.cancel == "symbol" else held < selling:
                raise DeskError(f"{symbol}: the long is now {held} shares, not {pressed}, so nothing was sent. Press the key again.")

        await self._agree(symbol, EXIT_ADVICE)
        same()
        if plan.cancel == "symbol":
            trades = []
            try:
                self._cancel_working(symbol, trades)
                if trades:
                    await self._confirm_cancelled(trades)
                    await self._agree(symbol, EXIT_ADVICE, seconds=AGREE_AGAIN_SECONDS)
                    same()
            except Exception as exc:
                raise DeskError(getattr(exc, "message", f"{symbol}: the cancel did not reach IBKR, so nothing was sent. {exc}") + self._put_back(symbol, trades)) from exc
        self._modify_all(plan)
        self._place_all(plan.intents)

    async def _clear_and_buy(self, plan: Plan, symbol: str) -> None:
        """A buy with no shares held first clears the symbol's old orders. When an old buy filled after all, its
        stop is all that guards those shares: it stays, and the new buy is not sent."""
        await self._agree(symbol, BUY_ADVICE, fresh=False)
        if self._whole(symbol) > 0:
            raise DeskError(f"An earlier {symbol} buy just filled, so the new buy was not sent. "
                            "Check your shares and their stop, then press the key again.")
        if self._long_stops(symbol):
            # IBKR's list can leave a holding out for a moment. A stop that still works may guard shares.
            raise DeskError(f"A {symbol} stop still works although no shares are held, so the buy was not sent. "
                            "Check IBKR. If you hold none, cancel that stop first.")
        others = self._other_orders(symbol, [])
        await self._clear_others(symbol, [], flat=True)
        if self._whole(symbol) > 0:
            text = (f"An order for {symbol} filled while it was being cancelled, so the new buy was not sent. "
                    "Check your shares and their stop, then press the key again.")
            self._emit("reject", symbol, int(others[0].order.orderId) if others else "", status=text, stop=True)
            raise DeskError(text)
        self._place_all(plan.intents)

    async def _leave_room(self, symbol: str, stops: list[Intent], buying: bool) -> None:
        """A new stop may only cover shares that no other working sell covers, wherever that one was placed."""
        advice = BUY_ADVICE if buying else f"So no {symbol} stop was placed. {STOP_ADVICE}"
        now = await self._agree(symbol, advice, orders=True)
        for intent in stops:
            room, outside = self._shares_to_cover(symbol, now)
            working = [t for t in self._open_trades() if t.contract.symbol == symbol]
            asleep = {int(t.order.orderId) for t in working if _filled(t) <= 0}
            room -= sum(int(float(t.order.totalQuantity)) - int(_filled(t)) for t in working
                        if t.order.action == "SELL" and int(t.order.parentId or 0) not in asleep)
            if room < 1 and not buying:
                raise DeskError(f"Other orders already sell all {symbol} shares{f' ({outside}, placed outside the desk)' if outside else ''}, "
                                "so no stop was placed.")
            intent.qty = max(0, min(intent.qty, room))

    async def _move_long_stop(self, moving: Intent, buying: bool, pressed: int) -> str:
        """Give every share held a stop at the new price by changing the stops that are there.

        Order of work, so that no share is without a stop at any point, whatever IB answers or when the link
        goes: count, move the stops, wait for IB's yes, only then cancel the symbol's other orders, count
        again, and only then change a size. Raises when anything did not work, before a buy goes out."""
        symbol = moving.symbol
        not_bought = " The buy was not sent." if buying else ""
        advice = BUY_ADVICE if buying else STOP_ADVICE

        def end() -> float:
            return time.monotonic() + MOVE_SECONDS

        now = await self._agree(symbol, advice, orders=True)
        stops = self._long_stops(symbol)
        if any(_filled(t) and t.orderStatus.status not in RESTING for t in stops):
            raise DeskError(f"The {symbol} stop is filling at IBKR, so nothing was sent. Check your shares.{not_bought}")
        if any(t.orderStatus.status not in RESTING or int(t.order.orderId) in self._looking for t in stops):
            raise DeskError(f"The {symbol} stop is still changing at IBKR, so nothing was sent. Try again in a moment.")
        if any(_filled(t) for t in stops):
            raise DeskError(f"The {symbol} stop is filling at IBKR, so nothing was sent. Check your shares.{not_bought}")
        want, outside = self._shares_to_cover(symbol, now)
        if want < 1:
            if outside and buying and not stops:
                await self._clear_others(symbol, [])
                self._not_changed(symbol, pressed)
                return f"The {symbol} stop placed outside the desk stays where it is."
            if outside:
                raise DeskError(f"Orders placed outside the desk ({outside}) already sell all {symbol} shares, so the desk "
                                f"did not touch the stop. Move it where it was placed.{not_bought}")
            raise DeskError(f"IBKR shows no {symbol} shares to protect, so nothing was changed.{not_bought}")
        # The price first, every size as it is: what is cancelled next may still fill.
        await self._change_stops(symbol, {id(t): {"to": moving.stop_price} for t in stops}, stops, end(), not_bought)
        try:
            now = await self._clear_others(symbol, stops)
        except DeskError as exc:
            if not stops:
                self._bare(symbol, f"No stop was placed. {exc.message}")
                raise DeskError(exc.message + not_bought) from exc
            text = f"The {symbol} stop moved to {moving.stop_price:g}, but its size was not checked. {exc.message}{not_bought}"
            self._emit("reject", symbol, int(stops[0].order.orderId), status=text, stop=True)
            raise DeskError(text) from exc
        self._still_there(symbol, stops, not_bought)
        want, outside = self._shares_to_cover(symbol, now)
        keep = self._long_stops(symbol)
        have = sum(int(float(t.order.totalQuantity)) for t in keep)
        if want < 1 and keep:
            text = (f"IBKR shows no {symbol} shares left for the desk's stop. If it triggers, you go short. "
                    f"Check the share count in IBKR, then cancel the stop.{not_bought}")
            self._emit("reject", symbol, int(keep[0].order.orderId), status=text, stop=True)
            raise DeskError(text)
        if want < 1:
            raise DeskError(f"IBKR shows no {symbol} shares left to protect, so no stop was placed.{not_bought}")
        if not keep:
            self._place_all([replace(moving, qty=want)])
            if buying:
                self._not_changed(symbol, pressed)
        else:
            sizes = _share_out(want, keep)
            surplus = [t for t in keep if sizes[id(t)] < 1]
            keep = [t for t in keep if sizes[id(t)] > 0]
            changes = {id(t): {"to": moving.stop_price, "size": sizes[id(t)]} for t in keep}
            short = f" It covers {min(have, want)} of {want} shares." if have < want else ""
            await self._change_stops(symbol, changes, keep, end(), short + not_bought)
            self._still_there(symbol, stops, not_bought)
            for trade in surplus:
                # The others cover every share by now.
                self._cancel(trade)
            if buying:
                await self._agree(symbol, advice, fresh=False)
                self._not_changed(symbol, pressed)
        return f"The {symbol} order placed outside the desk ({outside}) stays as it is." if outside else ""

    def _not_changed(self, symbol: str, pressed: int) -> None:
        """A buy was sized on the shares held when the key was pressed. More of them now means another buy filled."""
        if self._whole(symbol) > pressed:
            raise DeskError(f"You hold {self._whole(symbol)} {symbol} shares now, not {pressed}: another order just filled. "
                            "Your stop is at the new price, but the buy was not sent. Press the key again if you still want it.")

    def _still_there(self, symbol: str, stops: list, not_bought: str) -> None:
        """A stop that began to fill or ended meanwhile has changed what is held. Nothing is built on it."""
        for trade in stops:
            status = trade.orderStatus.status
            if _filled(trade) or status in DONE | {"PendingCancel"}:
                number = int(trade.order.orderId)
                what = f"filled {_filled(trade):g} shares" if _filled(trade) else f"became {status}"
                text = f"Stop #{number} {what} while it was being moved, so the desk stopped there. Check your {symbol} shares and stops in IBKR.{not_bought}"
                self._emit("reject", symbol, number, status=text, stop=True)
                raise DeskError(text)

    def _long_stops(self, symbol: str) -> list:
        """The desk's own sell stops that guard shares held now, oldest first."""
        trades = [t for t in self._open_trades() if t.contract.symbol == symbol]
        asleep = {int(t.order.orderId) for t in trades if _filled(t) <= 0}
        return sorted(
            (t for t in trades if is_protective(t.order.action, t.order.orderType) and int(t.order.parentId or 0) not in asleep),
            key=lambda t: int(t.order.orderId),
        )

    def _other_orders(self, symbol: str, keep: list) -> list:
        return [t for t in self._open_trades() if t.contract.symbol == symbol and not any(t is item for item in keep)]

    def _shares_to_cover(self, symbol: str, now: Reading) -> tuple[int, str]:
        """How many shares the desk's stops should cover, and which orders placed elsewhere sell the rest."""
        holdings, orders = now.of(symbol)
        if len({h.con_id for h in holdings if h.con_id}) > 1:
            raise DeskError(f"You hold more than one listing of {symbol}, so nothing was changed. Move the stop in IBKR.")
        elsewhere = [
            o for o in orders if o.side == "SELL" and o.left > 0 and (o.client != now.client or o.id <= 0)
            and not any(p.id == o.parent and p.client == o.client and p.filled <= 0 for p in orders if o.parent)
        ]
        names = ", ".join(f"{o.left:g} shares" + (f" at {o.price:g}" if o.price else "") for o in elsewhere)
        return math.floor(sum(h.qty for h in holdings) - sum(o.left for o in elsewhere)), names

    async def _clear_others(self, symbol: str, keep: list, flat: bool = False) -> Reading | None:
        """Cancel the symbol's other orders, wait until IB says they are gone, and count again: they may have
        filled instead. `flat`: no shares are held, so a stop that guards nothing goes as well."""
        # A buy that filled since the key was pressed has a live stop of its own by now. It stays too.
        others = self._other_orders(symbol, keep if flat else [*keep, *self._long_stops(symbol)])
        numbers = {int(trade.order.orderId): trade for trade in others}
        # IB cancels the stop of a buy together with the buy. Should the buy fill first, its stop must stay.
        children = [trade for trade in others if int(trade.order.parentId or 0) in numbers]
        first = [trade for trade in others if not any(trade is child for child in children)]
        for trade in first:
            if trade.orderStatus.status not in DONE | {"PendingCancel"}:
                self._cancel(trade)
        done = await self._wait_cancelled(first, CANCEL_WAIT_SECONDS)
        advice = BUY_ADVICE if flat else STOP_ADVICE
        if done:
            now = await self._agree(symbol, advice, orders=True)
            children = [child for child in children if _filled(numbers[int(child.order.parentId)]) <= 0]
            done = await self._wait_cancelled(children, CANCEL_WAIT_SECONDS)
        if not done:
            raise DeskError(f"IBKR has not confirmed that the old {symbol} orders are cancelled, so "
                            f"{'the new buy was not sent' if flat else 'nothing else was sent'}. {self._stop_words(symbol)}")
        # Waiting for the children can let another fill in.
        return now if not children else await self._agree(symbol, advice, orders=True)

    async def _change_stops(self, symbol: str, changes: dict, stops: list, end: float, then: str = "") -> None:
        """Send the changes and wait for IB. Any that did not work is told and raised; the old stop stays."""
        sent = {}
        for trade in stops:
            change = changes[id(trade)]
            values = _stop_values(trade.order, change["to"])
            values["totalQuantity"] = change.get("size", int(float(trade.order.totalQuantity)))
            values = {name: value for name, value in values.items() if float(getattr(trade.order, name)) != float(value)}
            if not values:
                continue
            old = _stop_text(trade)
            aim = f"{change['to']:g}"
            if "totalQuantity" in values:
                aim = f"{values['totalQuantity']:g} shares at {aim}"
            order_id = int(trade.order.orderId)
            self._awaited[order_id] += 1
            try:
                self._send_change(trade, **values)
            except Exception as exc:
                self._change_no[order_id] = self._change_no.get(order_id, 0) + 1
                self._refused[(order_id, self._change_no[order_id])] = str(getattr(exc, "message", "") or exc)
            sent[order_id] = (trade, old, aim, self._change_no[order_id])
        failed = await self._unmoved(sent, end)
        if failed:
            text = " ".join(failed) + then
            self._emit("reject", symbol, next(iter(sent)), status=text, stop=True)
        if failed:
            raise DeskError(text)
        self._moved(symbol)

    async def _unmoved(self, sent: dict[int, tuple], end: float) -> list[str]:
        """Wait for IB's answer to each change. One sentence for every change that did not happen."""
        def open_ids() -> list[int]:
            return [number for number, (trade, _, _, count) in sent.items()
                    if number in self._changed and self._change_no.get(number) == count and trade.orderStatus.status not in DONE]

        followed, listed, asked_after = False, None, False
        try:
            until = min(end, time.monotonic() + MOVE_WAIT_SECONDS)
            while open_ids() and self.ib is not None and self.ib.isConnected() and time.monotonic() < until:
                self._answered.clear()
                try:
                    await asyncio.wait_for(self._answered.wait(), max(0.001, min(0.05, until - time.monotonic())))
                except asyncio.TimeoutError:
                    pass
                for number in open_ids():
                    # IB's word may be stuck behind an order list that does not end.
                    rows, change = self._held_back(), self._changed[number]
                    if any(row is sent[number][0] for row in rows[change[4] if rows is change[3] else 0:]):
                        self._on_echo(sent[number][0])
            if open_ids() and self.ib is not None and self.ib.isConnected():
                # No word. Read what IB has.
                asked_after = "openOrders" not in self._asked
                listed = await self._open_orders(max(0.05, min(MOVE_WAIT_SECONDS, end - time.monotonic())))
            failed = []
            for number, (trade, old, to, count) in sent.items():
                status = trade.orderStatus.status
                # A size the desk changed meanwhile takes a new number. A refusal then answers both.
                why = self._refused.get((number, count)) or self._refused.get((number, self._change_no.get(number, 0)))
                if why and status not in DONE:
                    if _shows(trade, to):
                        self._look_up(trade, to, told=False)  # IB had shown the new values before it refused
                    failed.append(f"IBKR did not change stop #{number} to {to} ({why}). The old stop, {old}, is still there.")
                elif number in self._lost:
                    failed.append(f"The link to IBKR dropped before it confirmed moving stop #{number} to {to}. "
                                  "After the reconnect the desk tells you where the stop is.")
                elif self._change_no.get(number) != count and not why:
                    continue  # moved again since, and that one is waited for elsewhere
                elif status in DONE:
                    failed.append(f"Stop #{number} was not moved: it is {status} at IBKR. Check your shares.")
                elif number in self._changed:
                    before, wanted = self._changed.pop(number)[:2]
                    if all(getattr(trade.order, name) == value for name, value in wanted.items()):
                        # Only the desk says so. Back to what IB last confirmed, so the next try sends it again.
                        for name, value in before.items():
                            setattr(trade.order, name, value)
                    self._take_trade(trade)
                    seen = asked_after and any(item is trade for item in listed or [])
                    self._look_up(trade, to, told=seen)
                    failed.append(
                        f"IBKR did not confirm moving stop #{number} to {to} and still lists the old stop, {old}." if seen else
                        f"IBKR did not confirm moving stop #{number} to {to}. Count on the old stop, {old}. The desk keeps asking IBKR and tells you."
                    )
            return failed
        except asyncio.CancelledError:
            if self._exiting(next(iter(sent.values()))[0].contract.symbol):
                # Dropped for an exit. The changes are at IB all the same, so someone still follows them.
                followed = True
                asyncio.get_running_loop().create_task(self._watch_moves(sent)).add_done_callback(_log_task_error)
            raise
        finally:
            if followed:
                sent = {}
            for number in sent:
                self._awaited[number] -= 1
                if self._awaited[number] <= 0:
                    del self._awaited[number]
                    for key in [key for key in self._refused if key[0] == number]:
                        del self._refused[key]

    def _look_up(self, trade, to: str, told: bool) -> None:
        self._looking_up.add(task := asyncio.get_running_loop().create_task(self._real_stop(trade, to, told)))
        task.add_done_callback(self._looking_up.discard)
        task.add_done_callback(_log_task_error)

    async def _real_stop(self, trade, to: str, told: bool) -> None:
        """IB gave no answer to a change. Ask for its order list until it says where the stop really is, and
        tell the trader. `told`: the list already showed the old stop, so only a late move is news."""
        link, number, looks = self.ib, int(trade.order.orderId), 0
        count = self._change_no.get(number, 0)
        while self.ib is link and link.isConnected() and (not told or looks < 3):
            await asyncio.sleep(LIVE_LOOK_SECONDS)
            fresh = "openOrders" not in self._asked
            trades = await self._open_orders() if self.ready else None
            if self._change_no.get(number, 0) != count or trade.orderStatus.status in DONE:
                return  # changed, cancelled or filled since: that has its own message
            if trades is None or not fresh:
                continue
            looks += 1
            moved = _shows(trade, to)
            if not any(item is trade for item in trades):
                return await self._ask_if_live(trade)
            if moved or not told:
                self._emit("stop", trade.contract.symbol, number, status=(
                    f"Stop #{number} is at {float(trade.order.auxPrice):g} at IBKR, for {trade.order.totalQuantity:g} shares. "
                    f"{'The change did go through.' if moved else f'It did not change to {to}.'}"), ok=moved)
                self.on_change()
                return
        if not told and self.want:
            self._lost.setdefault(number, (trade.contract.symbol, float(to.split()[-1])))

    def _tell_lost(self) -> None:
        """After a reconnect: where the stops are whose change was open when the link went."""
        lost, self._lost = self._lost, {}
        mine = {int(trade.order.orderId): trade for trade in self._open_trades()} if lost else {}
        for number, (symbol, to) in lost.items():
            trade = mine.get(number)
            if trade is None:
                text, moved = f"Stop #{number} is not in IBKR's list after the reconnect. Check your {symbol} shares and stops.", False
            else:
                moved = float(trade.order.auxPrice) == to
                text = (f"Stop #{number} is at {float(trade.order.auxPrice):g} at IBKR, for {trade.order.totalQuantity:g} shares. "
                        f"{'It did move.' if moved else f'It did not move to {to:g}.'}")
            self._emit("stop", symbol, number, status=text, ok=moved)

    async def _watch_moves(self, sent: dict[int, tuple]) -> None:
        """After a drag or a trail: say it when IB did not take the move."""
        failed = await self._unmoved(sent, time.monotonic() + MOVE_SECONDS)
        symbol = next(iter(sent.values()))[0].contract.symbol
        if failed:
            self._emit("reject", symbol, next(iter(sent)), status=" ".join(failed), stop=True)
        else:
            self._moved(symbol)
        self.on_change()

    def _moved(self, symbol: str) -> None:
        if self.on_moved is not None:
            self.on_moved(symbol)

    def send_cancel(self, order_id: str) -> None:
        if self.ib is None or not self.ib.isConnected():
            self.ready = False
            raise DeskError("Orders are off until the book syncs")
        if not str(order_id).isdigit():
            raise DeskError("That order is gone")
        trade = self._trades.get(int(order_id))
        if trade is None:
            raise DeskError("That order is gone")
        self._cancel(trade)

    def set_symbol(self, symbol: str) -> None:
        self.ensure_quote(symbol)
        self.book.symbol = symbol

    def ensure_quote(self, symbol: str) -> None:
        if symbol not in self.book.quotes:
            self.book.quotes[symbol] = Quote(0, 0, 0, 0, 0, 0, 0)

    def add_symbol(self, list_name: str, symbol: str) -> None:
        self.store.add_symbol(list_name, symbol)
        symbols = self.book.lists.setdefault(list_name, [])
        if symbol not in symbols:
            symbols.append(symbol)
        self.ensure_quote(symbol)

    def remove_symbol(self, list_name: str, symbol: str) -> None:
        self.store.remove_symbol(list_name, symbol)
        self.book.lists[list_name] = [item for item in self.book.lists.get(list_name, []) if item != symbol]

    def add_list(self, list_name: str) -> None:
        self.store.add_list(list_name)
        self.book.lists.setdefault(list_name, [])

    def clear_list(self, list_name: str) -> None:
        self.store.clear_list(list_name)
        self.book.lists[list_name] = []

    def delete_list(self, list_name: str) -> None:
        self.store.delete_list(list_name)
        self.book.lists.pop(list_name, None)

    def snapshot(self, message: str) -> dict:
        return public_state(self.book, self.mode, self.ready, message)

    def _place(self, intent: Intent, parent_id: int, transmit: bool = True) -> int:
        from ib_async import LimitOrder, MarketOrder, Stock, StopLimitOrder, StopOrder

        contract = self._contracts.get(intent.symbol) or Stock(intent.symbol, "SMART", "USD")
        if intent.order_type == "MKT":
            order = MarketOrder(intent.side, intent.qty)
        elif intent.order_type == "LMT":
            order = LimitOrder(intent.side, intent.qty, intent.limit_price)
        elif intent.order_type == "STP":
            order = StopOrder(intent.side, intent.qty, intent.stop_price)
        elif intent.order_type == "STP LMT":
            order = StopLimitOrder(intent.side, intent.qty, intent.limit_price, intent.stop_price)
        else:
            raise DeskError("Unknown order type")
        order.tif = intent.tif
        # A protective sell stop follows the trader's choice; everything else keeps its own setting.
        if intent.side == "SELL" and intent.order_type in STOP_TYPES:
            order.outsideRth = self.book.stop_ext
        else:
            order.outsideRth = intent.outside_rth
        order.orderRef = intent.label[:32]
        order.transmit = transmit
        if intent.attach and parent_id:
            order.parentId = parent_id
        trade = self.ib.placeOrder(contract, order)
        self._sent_at[int(trade.order.orderId)] = self._placed_at[int(trade.order.orderId)] = time.perf_counter()
        self._trades[trade.order.orderId] = trade
        self._placed_wall[int(trade.order.orderId)] = time.time()
        self.counts.new_order(self._order_key(getattr(trade.order, "clientId", None), int(trade.order.orderId), 0))
        self._touch(intent.symbol)
        self._take_trade(trade)
        return int(trade.order.orderId)

    def _own(self, trade) -> bool:
        """Placed by this desk. The stop check also asks IB for other apps' orders, and ib_async then
        lists them next to ours, some under the same order id. No key may ever act on one.
        Orders placed by hand have a number of 0 or less."""
        client = getattr(trade.order, "clientId", None)
        return (client is None or int(client) == self._endpoint[2]) and int(trade.order.orderId) > 0

    def _open_trades(self) -> list:
        return [trade for trade in self.ib.openTrades() if self._own(trade)]

    async def read_account(self, end: float | None = None) -> Reading | None:
        """Every stock position and open stock order at IB, other apps' included. None unless IB
        answered both in full. Holds no lock: an order never waits behind it. `end`: when to stop waiting."""
        def wait() -> float:
            return READ_WAIT_SECONDS if end is None else max(0.05, min(MOVE_WAIT_SECONDS, end - time.monotonic()))

        link = self.ib
        if link is None or not self.ready or not link.isConnected():
            return None
        # Orders first: an order that fills between the two is then in both, never in neither.
        trades = await self._open_orders(wait())
        full = await self._share_list(wait()) if trades is not None else False
        if not full or self.ib is not link or not self.ready or not link.isConnected():
            return None
        account = self.book.account_id
        holdings = tuple(
            Holding(symbol, shares, listing)
            for symbol, tally in self.counts.tallies.items() for listing, shares in tally.rows.items() if shares
        )
        # IB can put a lone attached stop in a group of its own. Only a shared group links orders.
        groups = Counter(trade.order.ocaGroup for trade in trades if trade.order.ocaGroup and trade.orderStatus.status not in DONE)
        orders = []
        for trade in trades:
            order, status = trade.order, trade.orderStatus
            if trade.contract.secType != "STK" or (order.account and order.account != account) or status.status in DONE:
                continue
            orders.append(OpenOrder(
                id=int(order.orderId), client=int(order.clientId), symbol=trade.contract.symbol, side=order.action,
                kind=order.orderType, qty=float(order.totalQuantity), filled=_filled(trade), status=status.status,
                parent=int(order.parentId or 0), con_id=int(trade.contract.conId or 0), linked=groups[order.ocaGroup] > 1,
                price=_num(order.auxPrice, 0.0) or 0.0,
            ))
        return Reading(self._endpoint[2], holdings, tuple(orders))

    async def _open_orders(self, wait: float | None = None) -> list | None:
        """IB's full list of open orders, or None. Also catches up on what the library held back."""
        link, asked = self.ib, time.perf_counter()
        if "openOrders" in self._asked and not self._asked["openOrders"].done():
            # Joining a request that went out earlier. What changed since then may not be in it.
            asked -= time.monotonic() - self._asked_at.get("openOrders", 0)
        raw = await self._list("openOrders", link.reqAllOpenOrdersAsync, READ_WAIT_SECONDS if wait is None else wait)
        if raw is None or self.ib is not link:
            return None
        # An order that changed on the way is in the list more than once, as the same object.
        trades = list({id(trade): trade for trade in raw}.values())
        for trade in trades:
            if self._own(trade):
                self._on_echo(trade, asked)
        self._orders_day = ny_today().isoformat()
        for trade in trades:
            self._count_order(trade)
        return trades

    async def _list(self, name: str, request, wait: float) -> list | None:
        """One full list from IB, or None. The only way the desk asks for one.

        ib_async keeps a single answer per list. A second request while the first is unanswered takes the
        tail of the first answer for the whole list, and holdings go missing. So there is only ever one
        request, and everyone who needs the list waits for that one, each for as long as it can."""
        future = self._asked.get(name)
        if future is None or future.done():
            self._asked.pop(name, None)
            if self._waiting_for(name):
                # Asked elsewhere (the connect does) and still open.
                self._give_up_late(name)
                return None
            self._asked_at[name] = time.monotonic()
            future = self._asked[name] = asyncio.ensure_future(request())
        await asyncio.wait({future}, timeout=wait)
        if not future.done():
            self._give_up_late(name)
            return None
        if self._asked.get(name) is future:
            del self._asked[name]
            self._list_at[name] = self._asked_at.pop(name, time.monotonic())
        if future.cancelled() or future.exception() is not None:
            return None
        if self._doubt.get(name):
            self._doubt[name] -= 1
            if self._doubt[name]:
                return None
        return future.result()

    def _held_back(self) -> list:
        """Order messages the library keeps for the order list that is on its way."""
        results = getattr(getattr(self.ib, "wrapper", None), "_results", None)
        return (results.get("openOrders") or []) if isinstance(results, dict) else []

    def _catch_up(self) -> None:
        """While the order list is on its way the library keeps every order message to itself. When IB is slow
        with it, take them from there once a second, so the page does not show the old price of a moved stop."""
        if "openOrders" in self._asked:
            for trade in list({id(trade): trade for trade in self._held_back()}.values()):
                self._on_status(trade)
        for name in list(self._asked):
            self._give_up_late(name)

    def _waiting_for(self, name: str) -> bool:
        futures = getattr(getattr(self.ib, "wrapper", None), "_futures", None)
        return isinstance(futures, dict) and name in futures

    def _give_up_late(self, name: str) -> None:
        """A lost link can swallow an answer. Then the list is given up: an answer that still comes finds
        nobody waiting, and the first full answer after that is thrown away in case it holds the old tail."""
        if time.monotonic() - self._asked_at.setdefault(name, time.monotonic()) < READ_GIVE_UP_SECONDS:
            return
        future = self._asked.get(name)
        if future is not None and future.done():
            # It did come, after whoever asked had stopped waiting.
            del self._asked[name]
            self._asked_at.pop(name, None)
            return
        wrapper = getattr(self.ib, "wrapper", None)
        for slot in (getattr(wrapper, "_futures", None), getattr(wrapper, "_results", None)):
            if isinstance(slot, dict):
                slot.pop(name, None)
        future = self._asked.pop(name, None)
        if future is not None:
            future.cancel()
        self._asked_at.pop(name, None)
        self._doubt[name] = 2
        log.warning("IB never sent the full list of %s", name)

    def cut_stop(self, order_id: int, was: int, to: int) -> None:
        """Make one of the desk's own resting sell stops smaller, in place. Anything else is refused."""
        if self.ib is None or not self.ready or not self.ib.isConnected():
            raise DeskError("Orders are off until the book syncs")
        trade = self._trades.get(order_id)
        if (
            trade is None
            or not self._own(trade)
            or not is_protective(trade.order.action, trade.order.orderType)
            or trade.orderStatus.status not in RESTING
            or int(trade.order.totalQuantity) != was
            # A change still on its way: the values here may not be the ones IB ends up with.
            or order_id in self._changed
            or order_id in self._looking
            or not 1 <= to < was
            or self._turns[trade.contract.symbol].locked()
            or self._doubt_about(trade.contract.symbol)
        ):
            raise DeskError(f"Stop #{order_id} changed in the meantime")
        try:
            self._send_change(trade, totalQuantity=to)
        except DeskError:
            raise
        except Exception as exc:
            raise DeskError(f"The change to stop #{order_id} did not reach IB. {exc}") from exc

    def _cancel_working(self, symbol: str, trades: list) -> None:
        """Cancel every working order of a symbol. Adds the ones on their way out to `trades`, also those that
        were PendingCancel already, so that the caller knows them even when a cancel in between fails."""
        for trade in self._open_trades():
            status = trade.orderStatus.status
            if trade.contract.symbol != symbol or status in DONE:
                continue
            trades.append(trade)
            if status != "PendingCancel":
                self._cancel(trade)

    async def _confirm_cancelled(self, trades: list) -> None:
        """Refuse the replacement unless IB confirmed every cancel."""
        if not await self._wait_cancelled(trades, CANCEL_WAIT_SECONDS):
            raise DeskError(
                "IB has not confirmed the old orders are cancelled, so nothing new was sent. "
                "The old stop may already be gone: check the position is protected."
            )

    def _put_back(self, symbol: str, trades: list) -> str:
        """The new order was refused after the old ones were cancelled: put the old stops back.

        Only stops IB confirmed Cancelled come back, at their old price and time in force. Together with every
        sell still working they never cover more than the smaller of IBKR's count and the desk's, so a restored
        stop can never sell into a short. Shares that may be left bare are told at once, on the page and the
        phone. Returns a sentence for the refusal. Never raises: the refusal itself must reach the trader."""
        old = [t for t in trades if is_protective(t.order.action, t.order.orderType)]
        if not old or self.counts.high(symbol) < 1:
            return ""
        placed, skipped, numbers = [], [], []
        try:
            live = [t for t in self._open_trades() if t.contract.symbol == symbol and t.order.action == "SELL" and t.orderStatus.status not in DONE]
            # A sell that may just have filled has perhaps taken its shares already.
            maybe = [t for t in (self._trades[n] for n, row in self._maybe_filled.items() if row[0] == symbol) if t.order.action == "SELL"]
            room = math.floor(self.counts.low(symbol)) - sum(int(float(t.order.totalQuantity)) - int(_filled(t)) for t in maybe) - sum(max(0, int(float(t.order.totalQuantity)) - int(_filled(t))) for t in live)
            quote = self.book.quotes.get(symbol)
            last = quote.last if quote else 0
            for trade in [t for t in old if t.orderStatus.status == "Cancelled"]:
                qty = min(int(float(trade.order.totalQuantity)) - int(_filled(trade)), room)
                if qty < 1:
                    continue
                price = float(trade.order.auxPrice)
                if last > 0 and price >= last:
                    # The price fell through the old stop during the wait: put back, it would sell at once.
                    skipped.append(f"{qty} {symbol} @ {price:g} (at or over the last {last:g})")
                    continue
                tif = str(getattr(trade.order, "tif", "") or "GTC")
                numbers.append(self._place(Intent(symbol, "SELL", qty, "STP", stop_price=price, tif=tif, label="restored stop"), 0))
                room -= qty
                placed.append(f"{qty} {symbol} @ {price:g}")
        except Exception:
            log.exception("restoring the old stops failed")
            self._bare(symbol, "Putting the old stop back failed.")
            return " Putting the old stop back failed: check the position is protected."
        text = ""
        if placed:
            log.warning("restored stops after a refused replace: %s", ", ".join(placed))
            self.book.note = "Old stop put back: " + ", ".join(placed)
            text += " The old stop was put back: " + ", ".join(placed) + "."
            self._restored.update(numbers)
            asyncio.get_running_loop().create_task(self._watch_restored(symbol, numbers)).add_done_callback(_log_task_error)
        if skipped:
            text += " Not put back, the price is through it: " + ", ".join(skipped) + ". The position is unprotected."
        covered = sum(int(float(t.order.totalQuantity)) - int(_filled(t)) for t in self._long_stops(symbol) if t.orderStatus.status != "PendingCancel")
        most = math.floor(max(self.counts.high(symbol), 0))
        if covered < most:
            self._bare(symbol, f"The old stop was cancelled and {f'only {covered} shares have one again' if covered else 'could not be put back'}. "
                               f"IBKR reports {self.counts.told(symbol):g} shares, the desk expected {self.counts.expected(symbol):g}.")
        if text or any(t.orderStatus.status not in DONE for t in old):
            return text  # an unconfirmed cancel is told by the refusal itself
        return " No old stop could be put back: check the position is protected."

    async def _watch_restored(self, symbol: str, numbers: list[int]) -> None:
        """A stop that was put back only counts once IB says that it works."""
        link, end = self.ib, time.monotonic() + CANCEL_WAIT_SECONDS
        while True:
            rows = {number: self._trades[number] for number in numbers}
            refused = [n for n, t in rows.items() if t.orderStatus.status in DONE and not _filled(t) and n not in self._leaving]
            waiting = [n for n, t in rows.items() if t.orderStatus.status not in DONE | RESTING | {"PendingCancel"}]
            lost = self.ib is not link or not link.isConnected()
            if refused:
                return self._bare(symbol, f"IBKR did not accept the stop that was put back (#{refused[0]}).")
            if waiting and (lost or time.monotonic() >= end):
                return self._bare(symbol, f"IBKR has not confirmed the stop that was put back (#{waiting[0]}).")
            if not waiting:
                return None
            await asyncio.sleep(0.02)

    def _bare(self, symbol: str, why: str) -> None:
        self._emit("bare", symbol, "", status=f"{why} Your {symbol} shares may have NO stop. Check now in TWS or IBKR Mobile, and place a stop or sell there.")

    def is_safe(self, symbol: str, now: Reading) -> bool:
        """Every share held has a stop that IBKR lists as working, wherever it was placed, or none is held. And the
        count is certain."""
        if not self.ready or self._doubt_about(symbol):
            return False
        holdings, orders = now.of(symbol)
        asleep = {(o.client, o.id) for o in orders if o.filled <= 0}
        covered = sum(o.left for o in orders if is_protective(o.side, o.kind) and o.status in RESTING and (o.client, o.parent) not in asleep)
        return covered >= sum(h.qty for h in holdings)

    async def _cut_after_buy(self, parent) -> None:
        """A buy that stopped part-filled leaves its attached stop sized for the whole order. Take off what the
        stops cover beyond the shares held."""
        symbol, number = parent.contract.symbol, int(parent.order.orderId)

        async def work() -> str:
            async with self._turns[symbol]:
                now = await self._agree(symbol, "The desk checks your stops again now.", orders=True)
                want, _outside = self._shares_to_cover(symbol, now)
                stops = self._long_stops(symbol)
                over = sum(int(float(t.order.totalQuantity)) - int(_filled(t)) for t in stops) - max(0, want)
                for trade in [t for t in stops if int(t.order.parentId or 0) == number and t.orderStatus.status in RESTING]:
                    size = int(float(trade.order.totalQuantity))
                    if 0 < over < size - int(_filled(trade)):
                        await self._change_stops(symbol, {id(trade): {"to": float(trade.order.auxPrice), "size": size - over}},
                                                 [trade], time.monotonic() + MOVE_SECONDS)
                        log.warning("cut stop %s from %s to %s shares after a part-filled buy", trade.order.orderId, size, size - over)
                        self.book.note = f"{symbol}: buy part-filled, exit cut to {size - over} shares"
                        break
            return ""

        try:
            await self._unless_exit(work(), symbol, False)
        except DeskError as exc:
            log.warning("the stop of buy %s was not cut: %s", number, exc.message)
            if not self._exiting(symbol) and self.on_unsure is not None:
                self.on_unsure()  # the stop check goes on with it, and tells the trader

    async def _wait_cancelled(self, trades: list, timeout: float) -> bool:
        """True once every trade is done. IB updates each trade's status in place."""
        if not trades:
            return True
        loop = asyncio.get_running_loop()
        finished = loop.create_future()

        def check(_trade=None):
            if all(t.orderStatus.status in DONE for t in trades) and not finished.done():
                finished.set_result(True)

        self.ib.orderStatusEvent += check
        check()
        try:
            await asyncio.wait_for(finished, timeout)
            return True
        except asyncio.TimeoutError:
            pending = [int(t.order.orderId) for t in trades if t.orderStatus.status not in DONE]
            log.warning("cancel not confirmed for %s", sorted(pending))
            return False
        finally:
            self.ib.orderStatusEvent -= check

    def set_stop_session(self, outside_rth: bool) -> int:
        """Apply the trigger-hours choice to every working sell stop. Returns how many changed."""
        changed = 0
        for trade in list(self._trades.values()):
            order = trade.order
            if order.action != "SELL" or order.orderType not in STOP_TYPES:
                continue
            status = trade.orderStatus.status
            if status not in WORKING or status == "PendingCancel" or bool(order.outsideRth) == outside_rth:
                continue
            self._send_change(trade, outsideRth=outside_rth)
            changed += 1
        return changed

    def _modify(self, change) -> None:
        if not str(change.order_id).isdigit():
            raise DeskError("That order is gone")
        trade = self._trades.get(int(change.order_id))
        if trade is None:
            raise DeskError("That order is gone")
        if change.qty == 0:
            self._cancel(trade)
            return
        values = {}
        if change.qty is not None:
            values["totalQuantity"] = change.qty
        if trade.order.orderType in STOP_TYPES and change.stop_price is not None:
            values["auxPrice"] = change.stop_price
        if trade.order.orderType in {"LMT", "STP LMT"} and change.limit_price is not None:
            values["lmtPrice"] = change.limit_price
        self._send_change(trade, **values)

    def _touch(self, symbol: str) -> None:
        self.moves[symbol] = self.moves.get(symbol, 0) + 1

    def _cancel(self, trade) -> None:
        # From here on "Cancelled" is what was asked for, not a complaint about a live order.
        order_id = int(trade.order.orderId)
        self._live.pop(order_id, None)
        self._changed.pop(order_id, None)
        self._leaving.add(order_id)
        # A change still on its way no longer matters, and nobody has to hear that it failed.
        self._change_no[order_id] = self._change_no.get(order_id, 0) + 1
        self._answered.set()
        self._touch(trade.contract.symbol)
        self.ib.cancelOrder(trade.order)

    def _send_change(self, trade, **values) -> None:
        """Change an order in place, keeping its number. The old values are kept until IB echoes the new
        ones, because a refused change leaves the old order working."""
        order, order_id = trade.order, int(trade.order.orderId)
        if trade.orderStatus.status in DONE | {"PendingCancel"}:
            # Checked first: the library writes to IB before it notices that the order is over.
            raise DeskError("That order is gone")
        old = {name: getattr(order, name) for name in values}
        for name, value in values.items():
            setattr(order, name, value)
        try:
            self.ib.placeOrder(trade.contract, order)
        except Exception:
            for name, value in old.items():
                setattr(order, name, value)
            raise
        before = self._changed.get(order_id)
        if before is not None:
            old, values = {**old, **before[0]}, {**before[1], **values}
        self._change_no[order_id] = self._change_no.get(order_id, 0) + 1
        rows = self._held_back()
        self._changed[order_id] = (old, values, time.perf_counter(), rows, len(rows))
        self._sent_at[order_id] = time.perf_counter()
        self._touch(trade.contract.symbol)

    def _take_position(self, position) -> None:
        contract = position.contract
        if contract.secType != "STK":
            return
        if self.book.account_id and position.account != self.book.account_id:
            return
        qty = int(position.position)
        if qty == 0:
            self.book.positions.pop(contract.symbol, None)
            self._drop_pnl_single(contract.symbol)
            return
        con_id = int(getattr(contract, "conId", 0) or 0)
        if con_id and self._position_conids.get(contract.symbol) != con_id:
            # IB's own contract for the holding: a London-listed ETF is not a SMART/USD stock.
            self._position_conids[contract.symbol] = con_id
            self._contracts.pop(contract.symbol, None)
        currency = str(getattr(contract, "currency", "") or "USD").upper()
        self.book.positions[contract.symbol] = Position(contract.symbol, qty, float(position.avgCost), currency)
        self.ensure_quote(contract.symbol)
        self._want_pnl_single(contract.symbol, con_id)

    def _want_pnl_single(self, symbol: str, con_id: int) -> None:
        """Stream IB's own day P&L for a held position. It matches the account's Day P&L."""
        if not con_id or not self.book.account_id or self.ib is None:
            return
        held = self._pnl_single.get(symbol)
        if held is not None and held[0] == con_id:
            return
        self._drop_pnl_single(symbol)
        try:
            self._pnl_single[symbol] = (con_id, self.ib.reqPnLSingle(self.book.account_id, "", con_id))
        except Exception as exc:
            log.warning("day P&L stream for %s failed: %s", symbol, exc)

    def _drop_pnl_single(self, symbol: str) -> None:
        self.book.day_pnl.pop(symbol, None)
        self.book.realized_pnl.pop(symbol, None)
        self.book.unrealized_pnl.pop(symbol, None)
        held = self._pnl_single.pop(symbol, None)
        if held is None or self.ib is None:
            return
        try:
            self.ib.cancelPnLSingle(self.book.account_id, "", held[0])
        except Exception:
            pass

    def _on_pnl_single(self, value) -> None:
        if getattr(value, "account", self.book.account_id) != self.book.account_id:
            return
        con_id = int(getattr(value, "conId", 0) or 0)
        symbol = next((symbol for symbol, held in self._pnl_single.items() if held[0] == con_id), None)
        if symbol is None:
            return
        daily = _num(getattr(value, "dailyPnL", None))
        if daily is None:
            self.book.day_pnl.pop(symbol, None)
        else:
            self.book.day_pnl[symbol] = daily
        for field_name, store in (("realizedPnL", self.book.realized_pnl), ("unrealizedPnL", self.book.unrealized_pnl)):
            amount = _num(getattr(value, field_name, None))
            if amount is None:
                store.pop(symbol, None)
            else:
                store[symbol] = amount
        self.on_change()

    def _take_trade(self, trade) -> None:
        contract = trade.contract
        if getattr(contract, "secType", "STK") not in {"STK", None}:
            return
        status = trade.orderStatus.status or "Submitted"
        self._trades[trade.order.orderId] = trade
        self._unlisted.pop(int(trade.order.orderId), None)
        if status in RESTING:
            self._live[int(trade.order.orderId)] = status
            self._leaving.discard(int(trade.order.orderId))
        elif status in DONE or status == "PendingCancel":
            self._live.pop(int(trade.order.orderId), None)
            self._changed.pop(int(trade.order.orderId), None)
            self._answered.set()
        if status in DONE or status not in WORKING:
            known = next((order for order in self.book.orders if order.id == str(trade.order.orderId)), None)
            self.book.orders = [order for order in self.book.orders if order.id != str(trade.order.orderId)]
            order_id = int(trade.order.orderId)
            if status in DONE:
                self._placed_at.pop(order_id, None)
            if status in DONE and order_id not in self._retired:
                self._retired.add(order_id)
                record = known or Order(
                    id=str(order_id),
                    symbol=contract.symbol,
                    side=trade.order.action,
                    qty=int(float(trade.order.totalQuantity)),
                    order_type=trade.order.orderType,
                    limit_price=_num(trade.order.lmtPrice) if trade.order.orderType in {"LMT", "STP LMT"} else None,
                    stop_price=_num(trade.order.auxPrice) if trade.order.orderType in STOP_TYPES else None,
                    status=status,
                    tif=trade.order.tif or "DAY",
                    label=trade.order.orderRef or "",
                )
                retire(
                    self.book,
                    record,
                    status,
                    _num(trade.orderStatus.filled, 0),
                    _num(trade.orderStatus.avgFillPrice),
                )
            return
        order_type = trade.order.orderType
        order = Order(
            id=str(trade.order.orderId),
            symbol=contract.symbol,
            side=trade.order.action,
            qty=int(float(trade.order.totalQuantity)),
            order_type=order_type,
            limit_price=_num(trade.order.lmtPrice) if order_type in {"LMT", "STP LMT"} else None,
            stop_price=_num(trade.order.auxPrice) if order_type in STOP_TYPES else None,
            status=status,
            tif=trade.order.tif or "DAY",
            ref=trade.order.orderRef or "",
            label=trade.order.orderRef or "",
            parent=str(trade.order.parentId) if getattr(trade.order, "parentId", 0) else "",
            filled=int(_filled(trade)),
            perm=int(getattr(trade.order, "permId", 0) or 0),
        )
        self.book.orders = [item for item in self.book.orders if item.id != order.id]
        self.book.orders.append(order)

    def _take_summary(self, tag: str, value: str) -> None:
        number = _num(value)
        if number is None:
            return
        if tag == "NetLiquidation":
            self.book.net_override = number
        elif tag == "TotalCashValue":
            self.book.cash = number
        elif tag == "BuyingPower":
            self.book.buying_override = number
        elif tag == "ExcessLiquidity":
            self.book.excess_override = number
        elif tag == "UnrealizedPnL":
            self.book.unreal_override = number
        elif tag == "RealizedPnL":
            self.book.realized = number

    def _take_rate(self, value) -> bool:
        """IB's ExchangeRate account value: dollars per unit of a currency the account holds."""
        # Account updates call it ExchangeRate; the live account sends it as $LEDGER-ExchangeRate.
        if not str(getattr(value, "tag", "")).endswith("ExchangeRate"):
            return False
        currency = str(getattr(value, "currency", "") or "").upper()
        rate = _num(getattr(value, "value", None))
        if currency and currency not in {"BASE", "USD"} and rate and rate > 0:
            self.book.fx[currency] = rate
        return True

    def _on_account_value(self, value) -> None:
        if self.book.account_id and getattr(value, "account", "") not in {"", self.book.account_id}:
            return
        if self._take_rate(value):
            self.on_change()
            return
        if getattr(value, "currency", "") not in {"", "USD"}:
            return
        self._take_summary(value.tag, value.value)
        self.on_change()

    def _on_position(self, position) -> None:
        # Every row of every list comes through here, so only a new share count is news.
        contract, now = position.contract, time.monotonic()
        listing = int(getattr(contract, "conId", 0) or 0)
        self._rows[(position.account, listing, contract.symbol)] = (now, position)
        if contract.secType == "STK" and position.account == self.book.account_id:
            self.counts.row(contract.symbol, listing, float(position.position), now)
            self._watch_count()
        symbol = position.contract.symbol
        before = self.book.positions.get(symbol)
        self._take_position(position)
        after = self.book.positions.get(symbol)
        if (before.qty if before else 0) != (after.qty if after else 0):
            self._touch(symbol)
        self.on_change()

    def _on_pnl(self, pnl) -> None:
        if getattr(pnl, "account", self.book.account_id) != self.book.account_id:
            return
        daily = _num(getattr(pnl, "dailyPnL", None))
        unrealized = _num(getattr(pnl, "unrealizedPnL", None))
        realized = _num(getattr(pnl, "realizedPnL", None))
        if daily is not None:
            self.book.day_override = daily
            self.book.day_override_day = datetime.now(NY).date().isoformat()
        if unrealized is not None:
            self.book.unreal_override = unrealized
        if realized is not None:
            self.book.realized = realized
        self.on_change()

    def _emit(self, kind: str, symbol: str, ref, **data) -> None:
        if self.events is not None:
            self.events(kind, symbol, str(ref), **data)

    def _on_echo(self, trade, asked: float | None = None) -> None:
        """IB sent the order itself, with the values it works with. `asked`: when the list it came in was
        requested. A change sent after that can not be in it."""
        order_id = int(trade.order.orderId)
        change = self._changed.get(order_id)
        if change is not None and self._own(trade) and (asked is None or change[2] < asked):
            if all(getattr(trade.order, name) == value for name, value in change[1].items()):
                del self._changed[order_id]
                self._answered.set()
        self._on_status(trade)

    def _keep_live(self, trade) -> None:
        """ib_async calls an order Cancelled or ValidationError on any error about it, also when IB only
        refused a change and the old order still works. The order then left the book and the cancel keys,
        and a trail could put a second stop next to it. Keep it, and ask IB."""
        order_id = int(trade.order.orderId)
        was = self._live.get(order_id)
        entries = getattr(trade, "log", None)
        code = getattr(entries[-1], "errorCode", 0) if entries else 0
        status = trade.orderStatus.status
        if order_id in self._leaving and status == "Cancelled" and code and code not in GONE_CODES:
            # IB refused a change that was sent before the cancel. The order works until IB confirms the cancel.
            trade.orderStatus.status = "PendingCancel"
            if order_id not in self._looking:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
                task = self._looking[order_id] = loop.create_task(self._ask_if_gone(trade))
                task.add_done_callback(lambda _task: self._looking.pop(order_id, None))
                task.add_done_callback(_log_task_error)
            return
        if was is None:
            return
        if status != "ValidationError" and not (status == "Cancelled" and code and code not in GONE_CODES):
            return
        trade.orderStatus.status = was
        if status == "Cancelled" or code in CHANGE_REFUSED_CODES:
            change = self._changed.pop(order_id, None)
            for name, value in (change[0] if change else {}).items():
                setattr(trade.order, name, value)
            if order_id in self._awaited:
                # Also when IB showed the new values first and refused them after.
                self._refused[(order_id, self._change_no.get(order_id, 0))] = str(getattr(entries[-1], "message", "") or code)
            self._answered.set()
        if order_id not in self._looking:
            try:
                task = asyncio.get_running_loop().create_task(self._ask_if_live(trade))
            except RuntimeError:
                return
            self._looking[order_id] = task
            task.add_done_callback(lambda _task: self._looking.pop(order_id, None))
            task.add_done_callback(_log_task_error)

    async def _ask_if_gone(self, trade) -> None:
        """IB answered a cancel with an error that does not say the order is gone. Its own list decides,
        or an exit would wait for a confirmation that never comes. Missing twice in a row: it is gone."""
        link, order_id, missing = self.ib, int(trade.order.orderId), 0
        while self.ib is link and link.isConnected() and trade.orderStatus.status == "PendingCancel" and missing < 2:
            trades = await self._open_orders() if self.ready else None
            if trades is not None:
                missing = 0 if any(item is trade for item in trades) else missing + 1
            if missing < 2:
                await asyncio.sleep(GONE_LOOK_SECONDS if missing else LIVE_LOOK_SECONDS / 2)
        if missing >= 2 and self.ib is link and trade.orderStatus.status == "PendingCancel":
            self._leaving.discard(order_id)
            trade.orderStatus.status = "Cancelled"
            link.orderStatusEvent.emit(trade)

    async def _ask_if_live(self, trade) -> None:
        """IB's own list decides. Missing from two full lists in a row: the order is gone, and the trader is told."""
        link, order_id, missing = self.ib, int(trade.order.orderId), 0
        while self.ib is link and link.isConnected() and order_id in self._live:
            trades = await self._open_orders() if self.ready else None
            if trades is not None:
                if any(item is trade for item in trades):
                    return
                missing += 1
                if missing >= 2 and order_id in self._live:
                    self._live.pop(order_id)
                    trade.orderStatus.status = "Cancelled"
                    self._on_status(trade)
                    self._emit("reject", trade.contract.symbol, order_id, status=(
                        f"IBKR no longer has {trade.order.action.lower()} order #{order_id}. "
                        "If it was your stop, the shares are not protected by it any more"))
                    if order_id in self._restored:
                        self._bare(trade.contract.symbol, f"IBKR dropped the stop that was put back (#{order_id}).")
                    return
            await asyncio.sleep(LIVE_LOOK_SECONDS)

    def _on_status(self, trade) -> None:
        if not self._own(trade):
            self._count_order(trade)
            return
        self._keep_live(trade)
        self._take_trade(trade)
        order_id = int(trade.order.orderId)
        seen = (trade.orderStatus.status, _filled(trade), trade.order.totalQuantity, trade.order.auxPrice, trade.order.lmtPrice)
        if self._order_seen.get(order_id) != seen:
            self._count_order(trade)
            self._order_seen[order_id] = seen
            self._touch(trade.contract.symbol)
            filled, total = _filled(trade), float(trade.order.totalQuantity)
            if trade.orderStatus.status in DONE and filled < total:
                if order_id in self._leaving and _last_code(trade) in TOO_LATE_CODES:
                    said = str(trade.log[-1].message).lower()
                    if "state: cancelled" not in said and "state: apicancelled" not in said:
                        since = float("-inf") if _last_code(trade) in NOT_FOUND_CODES else time.monotonic()
                        self._maybe_filled[order_id] = (trade.contract.symbol, since, "state: filled" in said)
                if trade.order.action == "BUY" and filled > 0:
                    try:
                        asyncio.get_running_loop().create_task(self._cut_after_buy(trade)).add_done_callback(_log_task_error)
                    except RuntimeError:
                        pass  # no loop, so no link either
        status = trade.orderStatus.status or ""
        ack = None
        sent = self._sent_at.get(order_id)
        if sent is not None and status in {"PreSubmitted", "Submitted", "Filled", "Cancelled", "Inactive"}:
            # First word back from IB after a place or a modify.
            del self._sent_at[order_id]
            ack = round((time.perf_counter() - sent) * 1000, 1)
            self.ack_ms.append(ack)
        if self._last_status.get(order_id) != status or ack is not None:
            self._last_status[order_id] = status
            self._emit(
                "status",
                trade.contract.symbol,
                order_id,
                status=status,
                filled=_num(trade.orderStatus.filled, 0),
                remaining=_num(trade.orderStatus.remaining, 0),
                why=getattr(trade.orderStatus, "whyHeld", "") or "",
                ack_ms=ack,
            )
        self.on_change()

    def _on_commission(self, trade, fill, report) -> None:
        # IB sends realized P&L with the commission report. Opening fills carry an unset value.
        value = _num(getattr(report, "realizedPNL", None))
        if value is not None and value != 0:
            exec_id = getattr(getattr(fill, "execution", None), "execId", "") or ""
            for row in self.book.fills:
                if exec_id and row.exec_id == exec_id:
                    row.pnl = value
                    break
            self._emit("realized", trade.contract.symbol, trade.order.orderId, value=round(value, 2))
            self.on_change()

    def _on_open(self, trade) -> None:
        if not self._own(trade):
            return
        self._take_trade(trade)
        self.on_change()

    def _on_exec(self, trade, fill) -> None:
        execution = fill.execution
        self._count_order(trade, fill)
        self.book.fills.insert(
            0,
            Fill(
                datetime.now(NY).strftime("%H:%M:%S"),
                trade.contract.symbol,
                trade.order.action,
                int(float(execution.shares)),
                float(execution.price),
                exec_id=getattr(execution, "execId", "") or "",
            ),
        )
        self.book.fills = self.book.fills[:40]
        self._emit(
            "fill",
            trade.contract.symbol,
            trade.order.orderId,
            side=trade.order.action,
            qty=int(float(execution.shares)),
            price=float(execution.price),
            exec_id=getattr(execution, "execId", ""),
            label=trade.order.orderRef or "",
            since_sent_ms=self._since_placed(int(trade.order.orderId)),
        )
        self._touch(trade.contract.symbol)
        if self._own(trade):
            self._take_trade(trade)
        self.on_change()

    def _load_fills(self) -> None:
        """Today's executions from IB, newest first, so the Fills tab and its P/L survive a desk restart."""
        try:
            rows = list(self.ib.fills())
        except Exception as exc:
            log.warning("loading fills failed: %s", exc)
            return
        fills = []
        for row in rows:
            execution = row.execution
            if getattr(row.contract, "secType", "STK") != "STK":
                continue
            account = getattr(execution, "acctNumber", "")
            if self.book.account_id and account and account != self.book.account_id:
                continue
            stamp = getattr(row, "time", None)
            when = stamp.astimezone(NY) if isinstance(stamp, datetime) else datetime.now(NY)
            pnl = _num(getattr(getattr(row, "commissionReport", None), "realizedPNL", None))
            fills.append((when, Fill(
                when.strftime("%H:%M:%S"),
                row.contract.symbol,
                "BUY" if execution.side == "BOT" else "SELL",
                int(float(execution.shares)),
                float(execution.price),
                exec_id=getattr(execution, "execId", "") or "",
                pnl=pnl if pnl else None,
            )))
        fills.sort(key=lambda item: item[0], reverse=True)
        self.book.fills = [fill for _when, fill in fills][:40]

    def _since_placed(self, order_id: int) -> float | None:
        placed = self._placed_at.get(order_id)
        return None if placed is None else round((time.perf_counter() - placed) * 1000, 1)

    def _on_ticker(self, symbol: str, ticker) -> None:
        quote = self.book.quotes.setdefault(symbol, Quote(0, 0, 0, 0, 0, 0, 0))
        last = _num(ticker.last) or _num(ticker.marketPrice())
        bid = _num(ticker.bid)
        ask = _num(ticker.ask)
        kind = _num(getattr(ticker, "marketDataType", None))
        if kind:
            self.data_type[symbol] = int(kind)
        # Only a real price counts as fresh. An empty update must not hide a dead stream.
        if (last and last > 0) or (bid and bid > 0) or (ask and ask > 0):
            self.quote_ts[symbol] = time.monotonic()
            if self._delayed and getattr(ticker, "marketDataType", 1) == 1:
                self._delayed = False
                self.book.delayed = False
                self.book.note = self.label
        if last and last > 0:
            quote.last = last
        if bid and bid > 0:
            quote.bid = bid
        if ask and ask > 0:
            quote.ask = ask
        close = _num(ticker.close)
        if close and close > 0:
            quote.prev = close
            if not quote.last:
                # Market closed and no trade since the stream opened: IB sends only the close.
                quote.last = close
        high = _num(ticker.high)
        low = _num(ticker.low)
        if high and high > 0:
            quote.high = high
        if low and low > 0:
            quote.low = low
        volume = _num(ticker.volume)
        if volume:
            quote.volume = int(volume)
        vwap = _num(getattr(ticker, "vwap", None))
        if vwap and vwap > 0:
            quote.vwap = vwap
        opened = _num(getattr(ticker, "open", None))
        if opened and opened > 0:
            quote.open = opened
        # Tick 49: 0 trading, 1 halted, 2 volatility (LULD) pause. NaN until IB says.
        halted = _num(getattr(ticker, "halted", None))
        quote.halted = bool(halted and halted > 0)
        if quote.prev <= 0 or quote.high <= 0 or quote.low <= 0:
            self._backfill(symbol)
        if symbol == self._depth_symbol:
            self._take_depth(ticker)
            self._take_tape(ticker, quote)
        self.on_change()

    def _backfill(self, symbol: str) -> None:
        """Fill a quote's previous close and day range from the daily bars when IB has not sent them.

        IB sends those three only once, when a stream opens. If one is missed the header would
        show the whole price as the day's change and the low-of-day stop would have no level.
        """
        quote = self.book.quotes.get(symbol)
        bars = self.book.daily.get(symbol)
        if quote is None or not bars:
            return
        today = ny_today()
        before = [bar for bar in bars if datetime.fromtimestamp(bar.time, timezone.utc).date() < today]
        if quote.prev <= 0 and before:
            quote.prev = before[-1].close
        last = bars[-1]
        if datetime.fromtimestamp(last.time, timezone.utc).date() == today:
            if quote.high <= 0 and last.high > 0:
                quote.high = max(last.high, quote.last)
            if quote.low <= 0 and last.low > 0:
                quote.low = min(last.low, quote.last) if quote.last > 0 else last.low

    def _take_depth(self, ticker) -> None:
        bids = getattr(ticker, "domBids", None) or []
        asks = getattr(ticker, "domAsks", None) or []
        if bids or asks:
            self.book.depth_bids = [{"price": level.price, "size": level.size} for level in bids[:10]]
            self.book.depth_asks = [{"price": level.price, "size": level.size} for level in asks[:10]]

    def _take_tape(self, ticker, quote: Quote) -> None:
        # ib_async clears tickByTicks on every network batch, so keep a rolling tape here.
        rows = []
        for tick in list(getattr(ticker, "tickByTicks", None) or []):
            price = _num(getattr(tick, "price", None))
            if price is None:
                continue
            size = _num(getattr(tick, "size", None), 0)
            stamp = getattr(tick, "time", None)
            text = stamp.strftime("%H:%M:%S") if isinstance(stamp, datetime) else datetime.now().strftime("%H:%M:%S")
            if quote.ask and price >= quote.ask:
                side = "buy"
            elif quote.bid and price <= quote.bid:
                side = "sell"
            else:
                side = "mid"
            rows.append({"time": text, "price": price, "size": int(size or 0), "side": side})
        if rows:
            self.book.tape = (list(reversed(rows)) + self.book.tape)[:40]

    def _on_hist(self, pane_id: str, bars, handle=None) -> None:
        if handle is not None and self._histories.get(pane_id) is not handle:
            return  # an update from a chart that has since been replaced
        pane = next((item for item in self.book.panes if item.id == pane_id), None)
        if pane is None:
            return
        pane.bars = [_ib_bar(bar) for bar in bars]
        self.on_change()

    def _on_error(self, *args) -> None:
        req_id = args[0] if args else -1
        code = args[1] if len(args) > 1 else 0
        message = args[2] if len(args) > 2 else ""
        text = f"{code}: {message}"
        if code in INFO_CODES:
            return
        if code in {162, 366} and req_id in self._cancelling:
            self._cancel_answered(req_id, code)
            return
        if code in NO_DATA_CODES:
            log.warning("market data refused: %s", text)
        if code in DELAYED_CODES and not self._delayed:
            self._delayed = True
            self.book.delayed = True
            try:
                self.ib.reqMarketDataType(3)
            except Exception:
                pass
            self.book.note = "Delayed quotes. " + text
            # IB never resends a stream it refused; the ones refused before this switch stay empty.
            try:
                asyncio.get_running_loop().create_task(self._reopen_unpriced())
            except RuntimeError:
                pass
        if code in {1100, 2110}:
            self.ready = False
            self.counts.link_lost()
            self.book.note = "Gateway connection lost. Orders are off."
        elif code in {1101, 1102}:
            asyncio.get_running_loop().create_task(self._restore(code == 1101))
        elif code in DELAYED_CODES | {2152, 309}:
            self.book.depth_error = text
            self.book.tape_error = text
        elif isinstance(req_id, int) and req_id in self._trades:
            # Order rejects arrive here, not as an exception from placeOrder.
            self.book.note = f"Order {req_id}: {message}"
            if code not in QUIET_ORDER_CODES and (req_id, self._change_no.get(req_id, 0)) not in self._refused:
                words = REJECT_TEXT.get(code, "Order error")
                trade = self._trades[req_id]
                self._emit("reject", trade.contract.symbol, req_id, status=f"{words} ({code}: {message})", code=code)
        self.on_change()

    async def _restore(self, resubscribe: bool) -> None:
        try:
            await self.sync()
            if resubscribe:
                self._forget_streams()
                await self.open_streams()
            self.book.note = self.label
            if self.on_resync is not None:
                self.on_resync()
        except Exception as exc:
            self.ready = False
            self.book.note = f"Sync failed. {exc}"
        self.on_change()

    def _on_disconnect(self) -> None:
        log.warning("Gateway connection lost (want=%s, reconnecting=%s)", self.want, self._reconnecting)
        self.ready = False
        self._asked.clear()
        self._asked_at.clear()
        self._doubt.clear()
        self._live.clear()
        for number, change in self._changed.items():
            if "auxPrice" in change[1] and number in self._trades:
                self._lost[number] = (self._trades[number].contract.symbol, float(change[1]["auxPrice"]))
        self._changed.clear()
        self._answered.set()
        self._rows.clear()
        self.counts.link_lost()
        self.book.note = "Gateway disconnected. Orders are off until it syncs again."
        if self.mode == "live":
            # A Gateway restart logs in again and may wait on the phone. Disconnect would cancel that login.
            self.book.note += " If IB asks, approve the login in IBKR Mobile and leave the desk running."
        # Reconnect first: nothing below may stand in its way.
        self.ensure_reconnect()
        try:
            if self.on_drop is not None:
                self.on_drop()
            if self.want:
                self._emit("disconnect", "", "", status="Gateway dropped the connection")
            self._forget_streams()
            self._histories.clear()
            self._pnl = None
            # The streams died with the link. The next sync asks for them again.
            self._pnl_single.clear()
            self.book.day_pnl.clear()
            self.book.realized_pnl.clear()
            self.book.unrealized_pnl.clear()
            self.on_change()
        except Exception:
            log.exception("cleanup after the Gateway drop failed")

    def ensure_reconnect(self) -> bool:
        """Start the reconnect loop when the desk wants IB and none is running. True if it started one."""
        if not self.want or self.ready:
            return False
        task = self._reconnect_task
        if task is not None and not task.done():
            return False
        self._reconnecting = False
        self._reconnect_task = asyncio.get_running_loop().create_task(self._reconnect())
        self._reconnect_task.add_done_callback(_log_task_error)
        return True

    async def _resume(self, host: str, port: int, client_id: int) -> None:
        # Request ids start over on a new link, so an old cancel must not hit a new request.
        self._cancelling.clear()
        await self.ib.connectAsync(host, port, clientId=client_id, timeout=8)
        await self.sync()
        await self.open_streams()

    async def _reconnect(self) -> None:
        log.warning("Gateway reconnect loop started")
        self._reconnecting = True
        host, port, client_id = self._endpoint
        try:
            while self.want:
                self._attempt += 1
                await asyncio.sleep(reconnect_delay(self._attempt))
                if not self.want:
                    return
                try:
                    # A Gateway that is still logging in can take the socket and then never answer
                    # (account summary has no timeout of its own). Bound the whole attempt and retry.
                    await asyncio.wait_for(self._resume(host, port, client_id), RESUME_SECONDS)
                    self.book.note = self.label
                    log.warning("Gateway reconnected after %s tries", self._attempt)
                    self._emit("connect", "", "", status=f"Reconnected after {self._attempt} tries")
                    if self.on_resync is not None:
                        self.on_resync()
                    self._attempt = 0
                    self.timeouts = 0
                    self.on_change()
                    return
                except DeskError as exc:
                    # Wrong account for this mode: stop for good instead of retrying into it.
                    log.error("reconnect refused: %s", exc)
                    self.want = False
                    self.ready = False
                    self.book.note = f"{exc} Reconnect stopped."
                    self._emit("disconnect", "", "", status=str(exc))
                    if self.ib.isConnected():
                        self.ib.disconnect()
                    self.on_change()
                    return
                except Exception as exc:
                    self.timeouts = self.timeouts + 1 if isinstance(exc, TimeoutError) else 0
                    log.warning("reconnect attempt %s failed: %s", self._attempt, repr(exc) if isinstance(exc, TimeoutError) else exc)
                    if self.ib.isConnected():
                        self.ib.disconnect()
        finally:
            self._reconnecting = False


def _log_task_error(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error("reconnect loop died", exc_info=task.exception())


def _stop_text(trade) -> str:
    return f"{int(float(trade.order.totalQuantity))} shares at {float(trade.order.auxPrice or 0):g}"


def _stop_values(order, price: float) -> dict:
    """The new trigger. A stop-limit keeps the gap between trigger and limit."""
    if order.orderType != "STP LMT":
        return {"auxPrice": price}
    return {"auxPrice": price, "lmtPrice": round_px(float(order.lmtPrice) + price - float(order.auxPrice))}


def _share_out(want: int, stops: list) -> dict[int, int]:
    """Split the shares over the stops: each keeps its size as far as the shares go, the first takes the rest."""
    out, left = {}, want
    for trade in stops:
        out[id(trade)] = min(left, int(float(trade.order.totalQuantity)))
        left -= out[id(trade)]
    if stops:
        out[id(stops[0])] += left
    return out


def is_protective(action: str, order_type: str) -> bool:
    """A sell stop guards a long; the kill switch never pulls one."""
    return action == "SELL" and order_type in STOP_TYPES


def _shows(trade, aim: str) -> bool:
    """Does the stop have the values a change asked for? "16.99" or "40 shares at 16.99"."""
    words = aim.split()
    return f"{float(trade.order.auxPrice):g}" == words[-1] and (len(words) == 1 or f"{float(trade.order.totalQuantity):g}" == words[0])


def _last_code(trade) -> int:
    """The error code of the last word about an order, or 0."""
    entries = getattr(trade, "log", None)
    return getattr(entries[-1], "errorCode", 0) if entries else 0


def _execution(execution) -> tuple[float, dict]:
    """The order's filled total after an execution, and what tells that execution apart."""
    made = getattr(execution, "time", None)
    if isinstance(made, datetime) and made.year > 2000:
        made = (made if made.tzinfo else made.replace(tzinfo=timezone.utc)).timestamp()
    else:
        made = None
    return float(getattr(execution, "cumQty", 0) or 0), {
        "shares": float(execution.shares), "made": made, "name": str(getattr(execution, "execId", "") or ""),
    }


def _filled(trade) -> float:
    return float(getattr(trade.orderStatus, "filled", 0) or 0)


def _ib_bar(bar) -> Bar:
    return Bar(
        time=_unix(bar.date),
        open=float(bar.open),
        high=float(bar.high),
        low=float(bar.low),
        close=float(bar.close),
        volume=int(bar.volume),
    )
