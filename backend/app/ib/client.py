"""IB Gateway adapter. placeOrder runs on the asyncio loop and is never replayed."""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import replace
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
# How long a sell waits for IB's own position count before it falls back to the last one streamed.
POSITIONS_WAIT_SECONDS = 1.5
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
# IB's share count can trail a fill. How long a stop's size waits for the count to catch up, and how long
# shares that a fill sold are not sold again by an exit, whatever the count says.
FILL_SETTLE_SECONDS = 1.0
SOLD_SECONDS = 3.0
# "Too late to cancel" can come before the word about the fill. An exit waits this long for it.
TOO_LATE_WAIT_SECONDS = 0.5
MOVE_SECONDS = 3.5
# With these the order really is over. After any other error the desk asks IB before it believes that.
GONE_CODES = {104, 135, 136, 161, 202, 10147, 10148}
# Of those, the ones that can mean the order filled.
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
        # Flatten and Close all on their way. While there is one, nothing waits for a stop to move.
        self._exits = 0
        self._exit_first = asyncio.Event()
        self._looking_up: set[asyncio.Task] = set()
        # Stops whose change was open when the link went: {order id: (symbol, price)}. Told after the reconnect.
        self._lost: dict[int, tuple[str, float]] = {}
        # Counts fills and new share counts per symbol.
        self._news: dict[str, int] = {}
        self._fewer: dict[str, int] = {}  # only the news that shares were sold
        # Fills that IB's share count does not show yet, and changes of the count that came before their fill:
        # {symbol: [[time, shares, minus for a sell], ...]}.
        self._late: dict[str, list[list[float]]] = {}
        self._early: dict[str, list[list[float]]] = {}
        self._order_filled: dict[tuple[int, int], float] = {}
        # Orders the desk asked IB to cancel.
        self._leaving: set[int] = set()
        # Orders IB complained about, while the desk asks whether they still exist.
        self._looking: dict[int, asyncio.Task] = {}
        # Buys whose unfilled part was already taken off their stops. Once only, however often IB tells the end.
        self._trimmed: set[int] = set()
        # Own buys missing from the last full order list.
        self._absent: set[int] = set()
        self._last_list: list | None = None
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

    async def sync(self, blip: bool = False) -> None:
        """`blip`: the Gateway lost IB for a moment. Its share count can still miss the last fills."""
        # Checked here too, so a reconnect or a restored link can never come back on a live login.
        self._check_accounts()
        accounts = self.ib.managedAccounts()
        self.book.account_id = accounts[0] if accounts else ""
        self.book.positions.clear()
        for position in self.ib.positions():
            self._take_position(position)
        for symbol in [symbol for symbol in self._pnl_single if symbol not in self.book.positions]:
            self._drop_pnl_single(symbol)
        self._load_fills()
        self.book.orders = []
        if not blip:
            # A new link sends a new count, with everything that filled before now.
            self._late.clear()
            self._early.clear()
        for trade in self._open_trades():
            self._take_trade(trade)
            self._order_filled[(int(getattr(trade.order, "clientId", 0) or 0), int(trade.order.orderId))] = _filled(trade)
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
        self.ready = True
        try:
            self._tell_lost()
        except Exception:
            log.exception("telling where the stops are failed")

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
        """Returns what the trader should know besides "Sent", or ""."""
        if self.ib is None or not self.ib.isConnected():
            self.ready = False
            raise DeskError("Orders are off until the book syncs")
        moving = next((intent for intent in plan.intents if intent.move), None) if plan.cancel == "symbol" else None
        if moving is not None:
            return await self._unless_exit(self._move_and_place(plan, moving), moving.symbol, any(i.side == "BUY" for i in plan.intents))
        buy = next((intent for intent in plan.intents if intent.side == "BUY"), None)
        if plan.cancel == "symbol" and buy is not None:
            await self._unless_exit(self._clear_and_buy(plan, buy.symbol), buy.symbol, True)
            return ""
        sells = any(intent.side == "SELL" and intent.order_type != "STP" for intent in plan.intents)
        fresh_stops = [i for i in plan.intents if i.side == "SELL" and i.order_type == "STP" and not i.attach and i.qty >= 1]
        if plan.cancel == "none" and fresh_stops and not sells:
            await self._unless_exit(self._leave_room(plan, fresh_stops), fresh_stops[0].symbol, any(i.side == "BUY" for i in plan.intents))
        waited, said = False, ""
        if plan.cancel in {"all", "symbol"}:
            symbol = None
            if plan.cancel == "symbol":
                symbol = plan.intents[0].symbol if plan.intents else self.book.symbol
            trades = self._cancel_working(symbol)
            # An old order must be gone before its replacement, or both can fill and leave a short.
            # A new stop waits too: the old stop can fill while its cancel is still in flight.
            if trades and (sells or plan.wait_cancel or plan.intents):
                try:
                    await self._confirm_cancelled(trades, True)
                except DeskError as exc:
                    raise DeskError(exc.message + await self._restore_stops(trades)) from exc
                waited = True
        if waited or sells:
            # The streamed long can trail a fill by a moment; ask IB for its count right before checking.
            await self._fresh_positions()
            said = await self._late_buys(plan)
            try:
                said = " ".join(filter(None, (said, self._fit_exit(plan))))
                self._check_held(plan)
            except DeskError as exc:
                raise DeskError(exc.message + await self._restore_stops(trades if plan.cancel in {"all", "symbol"} else [], fresh=False)) from exc
        if plan.cancel == "entries":
            for trade in self._open_trades():
                if trade.orderStatus.status in DONE or trade.orderStatus.status == "PendingCancel":
                    continue
                if is_protective(trade.order.action, trade.order.orderType):
                    continue
                self._cancel(trade)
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
        self._place_all(plan.intents)
        return said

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
    def exit_first(self):
        """Held by Flatten and Close all from the key press on. They need the order lock too, so that nothing
        is sized off shares they are selling, but they do not wait for a stop to move: that work ends here."""
        self._exits += 1
        self._exit_first.set()
        try:
            yield
        finally:
            self._exits -= 1
            if not self._exits:
                self._exit_first.clear()

    async def _unless_exit(self, work, symbol: str, buying: bool) -> str:
        """Do the work, or drop it at the wait it is in once an exit comes. Between two waits it always
        finishes, so an order is either sent and known, or never sent."""
        task = asyncio.ensure_future(work)
        waiting = asyncio.ensure_future(self._exit_first.wait())
        try:
            await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
        finally:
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

    async def _move_and_place(self, plan: Plan, moving: Intent) -> str:
        buying = any(intent.side == "BUY" for intent in plan.intents)
        if self._exits:
            raise DeskError(self._exit_text(moving.symbol, buying))
        said = await self._move_long_stop(moving, buying)
        self._place_all([intent for intent in plan.intents if intent is not moving])
        return said

    async def _clear_and_buy(self, plan: Plan, symbol: str) -> None:
        """A buy with no shares held first clears the symbol's old orders. When an old buy filled after all, its
        stop is all that guards those shares: it stays, and the new buy is not sent."""
        if self._exits:
            raise DeskError(self._exit_text(symbol, True))
        if self._long_stops(symbol):
            await self._fresh_positions()
        self._not_just_bought(symbol)
        await self._clear_others(symbol, [], time.monotonic() + MOVE_SECONDS, "", flat=True)
        self._not_just_bought(symbol)
        self._place_all(plan.intents)

    def _bought_late(self, symbol: str) -> float:
        """Shares a buy brought that IB's count does not show yet."""
        return sum(row[1] for row in self._late.get(symbol, []) if row[1] > 0 and time.monotonic() - row[0] < SOLD_SECONDS)

    def _not_just_bought(self, symbol: str) -> None:
        if self._held(symbol) > 0 or self._bought_late(symbol):
            raise DeskError(f"An earlier {symbol} buy just filled, so the new buy was not sent. "
                            "Check your shares and their stop, then press the key again.")

    async def _late_buys(self, plan: Plan) -> str:
        """An exit cancels every stop, so it also has to sell what was bought a moment ago. Wait shortly for
        IB's count to show it. Returns what to tell when it does not."""
        whole = {intent.symbol for intent in plan.intents if intent.whole}

        def missing() -> list[str]:
            return [s for s in (list(self._late) if plan.cancel == "all" else whole) if self._bought_late(s)] if whole else []

        if not missing():
            return ""
        end = time.monotonic() + FILL_SETTLE_SECONDS
        while missing() and time.monotonic() < end:
            await asyncio.sleep(0.02)
        await self._fresh_positions()
        names = missing()
        for symbol in names:
            self._emit("reject", symbol, 0, stop=True, status=(
                f"{self._bought_late(symbol):g} shares were just bought, but IBKR's share count does not show them yet. "
                "They may be left over without a stop. Check IBKR and press Flatten again."))
        return f"IBKR's count does not show {', '.join(names)} shares just bought. Check that none are left without a stop." if names else ""

    async def _leave_room(self, plan: Plan, stops: list[Intent]) -> None:
        """A new stop may only cover shares that no other working sell covers, wherever that one was placed."""
        buying = any(intent.side == "BUY" for intent in plan.intents)
        not_bought = " The buy was not sent." if buying else ""
        if self._exits:
            raise DeskError(self._exit_text(stops[0].symbol, buying))
        end = time.monotonic() + MOVE_SECONDS
        for intent in stops:
            now = await self._count(intent.symbol, end, low=True)
            if now is None:
                raise DeskError(f"IBKR did not send a full and steady list, so no {intent.symbol} stop was placed. Try again.{not_bought}")
            room, outside = self._shares_to_cover(intent.symbol, now)
            working = [t for t in self._open_trades() if t.contract.symbol == intent.symbol]
            asleep = {int(t.order.orderId) for t in working if _filled(t) <= 0}
            room -= sum(int(float(t.order.totalQuantity)) - int(_filled(t)) for t in working
                        if t.order.action == "SELL" and int(t.order.parentId or 0) not in asleep)
            if room < 1 and not buying:
                raise DeskError(f"Other orders already sell all {intent.symbol} shares{f' ({outside}, placed outside the desk)' if outside else ''}, "
                                "so no stop was placed.")
            intent.qty = max(0, min(intent.qty, room))

    async def _count(self, symbol: str, end: float, low: bool = False) -> Reading | None:
        """IB's shares and orders at a moment when nothing about the symbol changed. None when there was none in time.
        `low`: a count that misses shares just bought will do, so a buy that keeps filling holds nothing up."""
        news = self._fewer if low else self._news
        while self.ib is not None and self.ib.isConnected() and time.monotonic() < end:
            if self._unsettled(symbol, sells_only=low):
                await asyncio.sleep(0.02)
                continue
            seen = news.get(symbol, 0)
            now = await self.read_account(end)
            if now is not None and news.get(symbol, 0) == seen:
                return now
            await asyncio.sleep(0.02)
        return None

    async def _move_long_stop(self, moving: Intent, buying: bool) -> str:
        """Give every share held a stop at the new price by changing the stops that are there.

        Order of work, so that no share is without a stop at any point, whatever IB answers or when the link
        goes: move the stops, wait for IB's yes, only then cancel the symbol's other orders, count the shares
        again, and only then change a size. Raises when anything did not work, before a buy goes out."""
        symbol, end = moving.symbol, time.monotonic() + MOVE_SECONDS
        not_bought = " The buy was not sent." if buying else ""
        stops = self._long_stops(symbol)
        if any(_filled(t) for t in stops):
            raise DeskError(f"The {symbol} stop is filling at IBKR, so nothing was sent. Check your shares.{not_bought}")
        if any(t.orderStatus.status not in RESTING or int(t.order.orderId) in self._looking for t in stops):
            raise DeskError(f"The {symbol} stop is still changing at IBKR, so nothing was sent. Try again in a moment.")
        seen = self._news.get(symbol, 0)
        now = await (self.read_account(end) if stops else self._count(symbol, end, low=True))
        if now is None:
            if stops and not buying:
                await self._change_stops(symbol, {id(t): {"to": moving.stop_price} for t in stops}, stops, end)
                raise DeskError(f"The {symbol} stop moved to {moving.stop_price:g}, but IBKR did not send its full list. "
                                "So its size was not checked and other orders were left alone.")
            # Without the list the desk can not know whether a stop placed elsewhere is there already.
            raise DeskError(f"IBKR did not send its full list, so nothing was changed or sent for {symbol}. Try again.")
        want, outside = self._shares_to_cover(symbol, now)
        if want < 1:
            if outside and buying and not stops:
                await self._clear_others(symbol, [], end, not_bought)
                return f"The {symbol} stop placed outside the desk stays where it is."
            if outside:
                raise DeskError(f"Orders placed outside the desk ({outside}) already sell all {symbol} shares, so the desk "
                                f"did not touch the stop. Move it where it was placed.{not_bought}")
            raise DeskError(f"IBKR shows no {symbol} shares to protect, so nothing was changed.{not_bought}")
        # The price first, every size as it is: the count above can be out of date by now.
        await self._change_stops(symbol, {id(t): {"to": moving.stop_price} for t in stops}, stops, end, not_bought)
        cleared = await self._clear_others(symbol, stops, end, not_bought)
        self._still_there(symbol, stops, not_bought)
        keep = self._long_stops(symbol)
        have = sum(int(float(t.order.totalQuantity)) for t in keep)
        news = self._unsettled(symbol) or self._news.get(symbol, 0) != seen
        if cleared or len(keep) != len(stops) or stops and (have != want or news):
            # What was cancelled or was open may have filled, and a cancelled buy shrinks its own stop.
            now = await self._count(symbol, end, low=not stops)
            if now is None:
                if stops:
                    raise DeskError(f"The {symbol} stop moved to {moving.stop_price:g}, but IBKR did not send a steady share count. "
                                    f"Its size was not changed. Check that the stop covers your shares, or press the key again.{not_bought}")
                raise DeskError(f"IBKR did not send a steady share count, so no {symbol} stop was placed. Try again.{not_bought}")
            want, outside = self._shares_to_cover(symbol, now)
            self._still_there(symbol, stops, not_bought)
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
        else:
            sizes = _share_out(want, keep)
            surplus = [t for t in keep if sizes[id(t)] < 1]
            keep = [t for t in keep if sizes[id(t)] > 0]
            changes = {id(t): {"to": moving.stop_price, "size": sizes[id(t)]} for t in keep}
            short = f" It covers {min(have, want)} of {want} shares." if have < want else ""
            await self._change_stops(symbol, changes, keep, end, short + not_bought)
            self._still_there(symbol, stops, not_bought)
            for trade in surplus:
                # The others cover every share by now.
                self._cancel(trade)
        return f"The {symbol} order placed outside the desk ({outside}) stays as it is." if outside else ""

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

    async def _clear_others(self, symbol: str, keep: list, end: float, not_bought: str, flat: bool = False) -> bool:
        """Cancel the symbol's other orders and wait until IB says they are gone. True when there were any.
        `flat`: no shares are held, so a stop that guards nothing goes as well."""
        # A buy that filled since the key was pressed has a live stop of its own by now. It stays too.
        others = self._other_orders(symbol, keep if flat else [*keep, *self._long_stops(symbol)])
        numbers = {int(trade.order.orderId): trade for trade in others}
        filled = {id(trade): _filled(trade) for trade in others}
        # IB cancels the stop of a buy together with the buy. Should the buy fill first, its stop must stay.
        children = [trade for trade in others if int(trade.order.parentId or 0) in numbers]
        first = [trade for trade in others if not any(trade is child for child in children)]
        for trade in first:
            if trade.orderStatus.status not in DONE | {"PendingCancel"}:
                self._cancel(trade)

        async def gone(trades: list) -> bool:
            return await self._wait_cancelled(trades, max(0.05, min(CANCEL_WAIT_SECONDS, end - time.monotonic())))

        def maybe_filled(trade) -> bool:
            # "Too late to cancel" can be the first word about a fill.
            return _filled(trade) > filled[id(trade)] or _last_code(trade) in TOO_LATE_CODES

        done = await gone(first)
        if any(maybe_filled(trade) for trade in others):
            # IB's share count can trail that fill, so no size is worked out from it now.
            text = (f"An order for {symbol} filled while it was being cancelled. The {symbol} stop is in place, but its size was "
                    f"not changed. Check that your stops cover your shares, or press the key again.{not_bought}")
            if flat:
                text = (f"An order for {symbol} filled while it was being cancelled, so the new buy was not sent. "
                        "Check your shares and their stop, then press the key again.")
            self._emit("reject", symbol, int(first[0].order.orderId), status=text, stop=True)
            raise DeskError(text)
        if not done or not await gone(children):
            if flat:
                raise DeskError(f"IBKR has not confirmed that the old {symbol} orders are cancelled, so the new buy was not sent.")
            raise DeskError(
                f"The {symbol} stop is in place, but IBKR has not confirmed that the other {symbol} orders are cancelled. "
                f"So the size of the stop was not raised.{not_bought}"
            )
        return bool(others)

    async def _change_stops(self, symbol: str, changes: dict, stops: list, end: float, then: str = "") -> None:
        """Send the changes and wait for IB. Any that did not work is told and raised; the old stop stays."""
        sent = {}
        before = {id(trade): int(float(trade.order.totalQuantity)) for trade in stops}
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
        try:
            failed = await self._unmoved(sent, end)
        finally:
            for trade in stops:
                size = int(float(trade.order.totalQuantity))
                if trade.order.parentId and size < before[id(trade)]:
                    # Already cut to the shares held. The end of its buy must not cut it again.
                    self._trimmed.add(int(trade.order.parentId))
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
            if self._exits:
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
        self._order_filled[(int(getattr(trade.order, "clientId", 0) or 0), int(trade.order.orderId))] = 0.0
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
        rows = await self._position_rows(wait()) if trades is not None else None
        if rows is None or self.ib is not link or not self.ready or not link.isConnected():
            return None
        account = self.book.account_id
        # A position that moves while the list is on its way is in it twice. The last row counts.
        last = {(row.account, int(row.contract.conId or 0), row.contract.symbol): row for row in rows}
        holdings = tuple(
            Holding(row.contract.symbol, float(row.position), int(row.contract.conId or 0))
            for row in last.values()
            if row.contract.secType == "STK" and row.account == account and row.position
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
        listed = set()
        for trade in trades:
            if self._own(trade):
                listed.add(int(trade.order.orderId))
                self._on_echo(trade, asked)
        if raw is self._last_list:
            # Two waited for one answer. It counts once.
            return trades
        self._last_list = raw
        absent = {
            int(trade.order.orderId) for trade in self._open_trades()
            if trade.order.action == "BUY" and int(trade.order.orderId) not in listed
        }
        # A buy that ended while the link was down: its stop is judged by the shares held, so a late
        # word about its end must not take the same shares off a second time.
        self._trimmed |= absent & self._absent
        self._absent = absent
        return trades

    async def _position_rows(self, wait: float) -> list | None:
        """IB's full list of positions, or None. IB also streams every change, so a list that misses a
        holding from the stream may be cut short. Then a second list has to say the same."""
        link, end = self.ib, time.monotonic() + wait
        for _ in range(2):
            rows = await self._list("positions", link.reqPositionsAsync, max(0.0, end - time.monotonic()))
            if rows is None or self.ib is not link:
                return None
            listed = {(row.account, getattr(row.contract, "conId", 0), row.contract.symbol) for row in rows}
            streamed = link.positions() if hasattr(link, "positions") else []
            if all((row.account, getattr(row.contract, "conId", 0), row.contract.symbol) in listed for row in streamed):
                break
        return rows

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
            self._asked_at.pop(name, None)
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
        ):
            raise DeskError(f"Stop #{order_id} changed in the meantime")
        try:
            self._send_change(trade, totalQuantity=to)
        except DeskError:
            raise
        except Exception as exc:
            raise DeskError(f"The change to stop #{order_id} did not reach IB. {exc}") from exc
        parent = int(getattr(trade.order, "parentId", 0) or 0)
        if parent:
            self._trimmed.add(parent)

    def _cancel_working(self, symbol: str | None) -> list:
        """Cancel every working order (for one symbol, or all). Returns the trades still on
        their way out, including any already PendingCancel, so the caller can wait on them."""
        trades = []
        for trade in self._open_trades():
            if symbol and trade.contract.symbol != symbol:
                continue
            status = trade.orderStatus.status
            if status in DONE:
                continue
            if status != "PendingCancel":
                self._cancel(trade)
            trades.append(trade)
        return trades

    async def _confirm_cancelled(self, trades: list, sells: bool) -> None:
        """Refuse the replacement unless IB confirmed every cancel and no old sell filled meanwhile."""
        before = {id(trade): _filled(trade) for trade in trades}
        if not await self._wait_cancelled(trades, CANCEL_WAIT_SECONDS):
            raise DeskError(
                "IB has not confirmed the old orders are cancelled, so nothing new was sent. "
                "The old stop may already be gone: check the position is protected."
            )
        if not sells:
            return
        unsure = [t for t in trades if _filled(t) <= before[id(t)] and _last_code(t) in TOO_LATE_CODES]
        end = time.monotonic() + TOO_LATE_WAIT_SECONDS
        while any(_filled(t) <= before[id(t)] for t in unsure) and time.monotonic() < end:
            await asyncio.sleep(0.02)
        sold = [t for t in trades if t.order.action == "SELL" and _filled(t) > before[id(t)]]
        if sold:
            raise DeskError(
                f"{sold[0].contract.symbol}: an old sell filled while it was being cancelled, "
                "so the new order was not sent. Check the position and try again."
            )

    async def _restore_stops(self, trades: list, fresh: bool = True) -> str:
        """A replacement was refused after its old orders were cancelled: put the old stops back.

        Only stops IB confirmed Cancelled come back, at their old price and time in force. Together
        with every sell still working or still on its way out, they never cover more than the long
        IB reports now, so a restored stop can never sell into a short. Returns a sentence for the
        refusal, or "" when nothing came back. Never raises: the refusal itself must reach the trader.
        """
        try:
            stops = [
                t for t in trades
                if is_protective(t.order.action, t.order.orderType) and t.orderStatus.status == "Cancelled"
            ]
            if not stops:
                return ""
            if fresh:
                await self._fresh_positions()
            placed: list[str] = []
            skipped: list[str] = []
            for symbol in dict.fromkeys(t.contract.symbol for t in stops):
                room = self._held(symbol)
                for trade in self._open_trades():
                    if trade.contract.symbol != symbol or trade.order.action != "SELL" or trade.orderStatus.status in DONE:
                        continue
                    room -= max(0, int(float(trade.order.totalQuantity)) - int(_filled(trade)))
                quote = self.book.quotes.get(symbol)
                last = quote.last if quote else 0
                for trade in [t for t in stops if t.contract.symbol == symbol]:
                    qty = min(int(float(trade.order.totalQuantity)) - int(_filled(trade)), room)
                    if qty < 1:
                        continue
                    price = float(trade.order.auxPrice)
                    if last > 0 and price >= last:
                        # The price fell through the old stop during the wait: put back, it would sell at once.
                        skipped.append(f"{qty} {symbol} @ {price:g} (at or over the last {last:g})")
                        continue
                    tif = str(getattr(trade.order, "tif", "") or "GTC")
                    self._place(Intent(symbol, "SELL", qty, "STP", stop_price=price, tif=tif, label="restored stop"), 0)
                    room -= qty
                    placed.append(f"{qty} {symbol} @ {price:g}")
            text = ""
            if placed:
                log.warning("restored stops after a refused replace: %s", ", ".join(placed))
                self.book.note = "Old stop put back: " + ", ".join(placed)
                text += " The old stop was put back: " + ", ".join(placed) + "."
            if skipped:
                text += " Not put back, the price is through it: " + ", ".join(skipped) + ". The position is unprotected."
            return text or " No old stop could be put back: check the position is protected."
        except Exception:
            log.exception("restoring the old stops failed")
            return " Putting the old stop back failed: check the position is protected."

    def _held(self, symbol: str) -> int:
        """Shares held: IB's count, less what the desk saw sold and the count does not show yet."""
        position = self.book.positions.get(symbol)
        qty = position.qty if position else 0
        late = sum(row[1] for row in self._late.get(symbol, []) if time.monotonic() - row[0] < SOLD_SECONDS)
        return max(0, qty + math.floor(min(0, late))) if qty > 0 else qty

    def _unsettled(self, symbol: str, sells_only: bool = False) -> bool:
        """A fill that IB's share count does not show yet."""
        return any(time.monotonic() - at < FILL_SETTLE_SECONDS and (qty < 0 or not sells_only) for at, qty in self._late.get(symbol, []))

    def _fit_exit(self, plan: Plan) -> str:
        """Flatten and Close all sell what is held now: not what a fill sold a moment ago, and also what a buy
        brought just before it was cancelled, because its stop is cancelled too. Returns what to tell when it
        sells less than IB's count shows."""
        whole = [intent for intent in plan.intents if intent.whole]
        if not whole:
            return ""
        if plan.cancel == "all":
            known = {intent.symbol for intent in whole}
            for symbol, position in self.book.positions.items():
                if position.qty > 0 and symbol not in known:
                    whole.append(replace(whole[0], symbol=symbol))
        for intent in whole:
            intent.qty = max(0, self._held(intent.symbol))
        plan.intents[:] = [intent for intent in whole if intent.qty > 0]
        if not plan.intents:
            raise DeskError("The shares were sold a moment ago, so nothing was sent.")
        less = [
            f"{intent.qty} of {self.book.positions[intent.symbol].qty} {intent.symbol}" for intent in plan.intents
            if intent.symbol in self.book.positions and intent.qty < self.book.positions[intent.symbol].qty
        ]
        return f"Selling {', '.join(less)}: the rest filled a moment ago. Check that no shares are left." if less else ""

    def _check_held(self, plan: Plan) -> None:
        """After the wait, the long may have changed. Sells must still fit inside it."""
        selling: dict[str, int] = {}
        for intent in plan.intents:
            # An attached stop belongs to a buy in this same plan, so it is not sized off the old long.
            if intent.side == "SELL" and not intent.attach and intent.qty >= 1:
                selling[intent.symbol] = selling.get(intent.symbol, 0) + intent.qty
        for symbol, qty in selling.items():
            held = self._held(symbol)
            if qty > held:
                raise DeskError(
                    f"{symbol}: the long is now {held} shares, so the {qty}-share sell was not sent."
                )

    async def _fresh_positions(self) -> None:
        """Replace the stock positions with IB's current list. On a timeout the streamed ones stay."""
        deadline = time.monotonic() + POSITIONS_WAIT_SECONDS
        if self._doubt.get("positions"):
            return
        rows = None
        if "positions" in self._asked:
            # The stop check is asking. Its answer may have been on its way before the last fill, so it
            # only counts when there is no time left for one of our own.
            rows = await self._position_rows(POSITIONS_WAIT_SECONDS)
        left = deadline - time.monotonic()
        if left > 0:
            try:
                own = await self._position_rows(left)
                rows = rows if own is None else own
            except Exception as exc:
                log.warning("position refresh failed: %s", exc)
        if rows is None:
            log.warning("position refresh got no full list, using the streamed positions")
            return
        seen = set()
        for row in {(row.account, getattr(row.contract, "conId", 0), row.contract.symbol): row for row in rows}.values():
            if row.contract.secType != "STK":
                continue
            if self.book.account_id and row.account != self.book.account_id:
                continue
            seen.add(row.contract.symbol)
            self._take_position(row)
        for symbol in [symbol for symbol in self.book.positions if symbol not in seen]:
            gone = self.book.positions.pop(symbol)
            self._count_moved(symbol, -gone.qty)

    def _trim_children(self, parent) -> None:
        """A buy that stopped part-filled leaves its attached exits sized for the whole order.
        Take off only the shares that never came: an attached stop also covers the long held
        before the buy, so it is cut by the unfilled part, never down to the fill."""
        filled = int(_filled(parent))
        total = int(float(parent.order.totalQuantity))
        unfilled = total - filled
        if filled <= 0 or unfilled <= 0:
            return
        parent_id = int(parent.order.orderId)
        if parent_id in self._trimmed:
            return
        self._trimmed.add(parent_id)
        for child in list(self._trades.values()):
            if int(getattr(child.order, "parentId", 0) or 0) != parent_id:
                continue
            status = child.orderStatus.status
            if status not in WORKING or status == "PendingCancel":
                continue
            size = int(float(child.order.totalQuantity))
            # Never below what this buy bought: it may have been cut already, before a restart.
            target = max(size - unfilled, filled)
            if target >= size:
                continue
            try:
                self._send_change(child, totalQuantity=target)
            except Exception:
                log.exception("trimming order %s failed", child.order.orderId)
                self._not_trimmed(child, target)
                continue
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._watch_trim(child, target)).add_done_callback(_log_task_error)
            except RuntimeError:
                pass  # no loop, so no link either
            log.warning("trimmed order %s from %s to %s shares after a part-filled buy", child.order.orderId, size, target)
            self.book.note = f"{child.contract.symbol}: buy part-filled, exit cut to {target} shares"

    async def _watch_trim(self, child, target: int) -> None:
        """Did IB take the cut? Its own list decides."""
        link = self.ib
        for _ in range(3):
            await asyncio.sleep(LIVE_LOOK_SECONDS)
            if self.ib is not link or not link.isConnected() or child.orderStatus.status in DONE | {"PendingCancel"}:
                return  # a reconnect runs the stop check anyway
            trades = await self._open_orders() if self.ready else None
            if trades is not None and any(item is child for item in trades) and int(child.order.totalQuantity) <= target:
                return
        self._not_trimmed(child, target)

    def _not_trimmed(self, child, target: int) -> None:
        self._emit("reject", child.contract.symbol, int(child.order.orderId), status=(
            f"IBKR did not cut stop #{child.order.orderId} from {child.order.totalQuantity:g} to {target} shares after a part-filled buy. "
            "The desk checks your stops again now"))
        if self.on_unsure is not None:
            self.on_unsure()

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
        symbol = position.contract.symbol
        before = self.book.positions.get(symbol)
        self._take_position(position)
        after = self.book.positions.get(symbol)
        if (before.qty if before else 0) != (after.qty if after else 0):
            self._touch(symbol)
            self._count_moved(symbol, (after.qty if after else 0) - (before.qty if before else 0))
        self.on_change()

    def _filled_now(self, trade, total: float, before: float | None = None) -> None:
        """An order has filled `total` shares by now. IB says each fill twice, as a status and as an execution."""
        if getattr(trade.contract, "secType", "STK") not in ("", "STK"):
            return
        symbol, number = trade.contract.symbol, int(trade.order.orderId)
        # Orders placed by hand share the number 0. Their permanent number tells them apart.
        key = (int(getattr(trade.order, "clientId", 0) or 0), number) if number > 0 else (-1, int(getattr(trade.order, "permId", 0) or 0))
        known = self._order_filled.get(key, total if before is None else before)
        self._order_filled[key] = max(known, total)
        if total <= known:
            return
        qty = (total - known) * (1 if trade.order.action == "BUY" else -1)
        self._news[symbol] = self._news.get(symbol, 0) + 1
        if qty < 0:
            self._fewer[symbol] = self._fewer.get(symbol, 0) + 1
        qty = _use_up(self._early.get(symbol, []), qty, FILL_SETTLE_SECONDS)
        if qty:
            self._late.setdefault(symbol, []).append([time.monotonic(), qty])

    def _count_moved(self, symbol: str, qty: float) -> None:
        """IB's share count changed by `qty`. Match it with the fills it shows."""
        self._news[symbol] = self._news.get(symbol, 0) + 1
        if qty < 0:
            self._fewer[symbol] = self._fewer.get(symbol, 0) + 1
        rest = _use_up(self._late.get(symbol, []), qty, SOLD_SECONDS)
        if rest:
            self._early.setdefault(symbol, []).append([time.monotonic(), rest])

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
                    return
            await asyncio.sleep(LIVE_LOOK_SECONDS)

    def _on_status(self, trade) -> None:
        if not self._own(trade):
            return
        self._keep_live(trade)
        self._take_trade(trade)
        order_id = int(trade.order.orderId)
        seen = (trade.orderStatus.status, _filled(trade), trade.order.totalQuantity, trade.order.auxPrice, trade.order.lmtPrice)
        if self._order_seen.get(order_id) != seen:
            self._filled_now(trade, _filled(trade))
            self._order_seen[order_id] = seen
            self._touch(trade.contract.symbol)
        status = trade.orderStatus.status or ""
        if status in DONE and trade.order.action == "BUY":
            try:
                self._trim_children(trade)
            except Exception:
                log.exception("trimming the exits of order %s failed", order_id)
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
        total = float(getattr(execution, "cumQty", 0) or 0)
        self._filled_now(trade, total, before=max(0.0, total - float(execution.shares)))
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
            await self.sync(blip=True)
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
        self._absent.clear()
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


def _use_up(rows: list[list[float]], qty: float, seconds: float) -> float:
    """Take `qty` off the young rows of the same sign, oldest first. Returns what no row explains."""
    now = time.monotonic()
    rows[:] = [row for row in rows if now - row[0] < seconds]
    for row in rows:
        if row[1] * qty > 0:
            part = min(abs(row[1]), abs(qty)) * (1 if qty > 0 else -1)
            row[1] -= part
            qty -= part
    rows[:] = [row for row in rows if row[1]]
    return qty


def _last_code(trade) -> int:
    """The error code of the last word about an order, or 0."""
    entries = getattr(trade, "log", None)
    return getattr(entries[-1], "errorCode", 0) if entries else 0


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
