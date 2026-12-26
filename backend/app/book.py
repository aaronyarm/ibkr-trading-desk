"""In-memory book and the demo broker. Orders resolve here with no network."""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from app.bars import NY as NY_TZ, Bar, DailyStats, base_price, daily_stats, generate_bars
from app.errors import DeskError
from app.health import in_regular_session
from app.hotkeys import Intent, Modify, Plan, View, round_px
from app.store import Store

WORKING = {"Sending", "Submitted", "PreSubmitted", "PendingSubmit", "ApiPending", "PendingCancel"}
STOP_TYPES = {"STP", "STP LMT"}
# Store key, Book attribute, parser. Each one is editable from the settings panel.
SETTINGS = (
    ("trading_capital", "trading_capital", float),
    # Trading capital follows the account's cash balance instead of the typed figure.
    ("capital_from_cash", "capital_from_cash", lambda value: str(value) in {"1", "true", "True"}),
    ("risk_pct", "risk_pct", float),
    ("max_position_pct", "max_position_pct", float),
    ("orh_stop", "orh_stop", str),
    # The "% of price" stop: 1 = a stop 1% under the entry.
    ("stop_pct", "stop_pct", float),
    ("max_shares", "max_shares", lambda value: int(float(value))),
    ("max_notional", "max_notional", float),
    ("confirm_orders", "confirm_orders", lambda value: str(value) in {"1", "true", "True"}),
    # Protective sell stops may trigger in pre- and post-market (True) or in regular hours only.
    ("stop_ext", "stop_ext", lambda value: str(value) in {"1", "true", "True"}),
    ("max_loss_r", "max_loss_r", float),
    ("max_losers", "max_losers", lambda value: int(float(value))),
)


@dataclass
class Quote:
    bid: float
    ask: float
    last: float
    prev: float
    high: float
    low: float
    volume: int
    # Today's opening price, and whether IB reports the symbol halted.
    open: float = 0.0
    halted: bool = False
    # Today's volume-weighted average price from IB's RT Volume ticks. 0 until IB sends one.
    vwap: float = 0.0


@dataclass
class Position:
    symbol: str
    qty: int
    avg: float
    # The currency the holding trades in. Prices and P&L for it are in this currency, not dollars.
    currency: str = "USD"


@dataclass
class Order:
    id: str
    symbol: str
    side: str
    qty: int
    order_type: str
    limit_price: float | None
    stop_price: float | None
    status: str
    tif: str
    ref: str = ""
    label: str = ""
    parent: str = ""
    # Shares already sold or bought. `qty` stays the full size.
    filled: int = 0
    # IBKR's own number for the order, the same for every app.
    perm: int = 0


@dataclass
class Fill:
    time: str
    symbol: str
    side: str
    qty: int
    price: float
    exec_id: str = ""
    # Realized P&L of a closing fill: IB's figure (net of commission) or the demo book's. None on an opening fill.
    pnl: float | None = None


@dataclass
class Pane:
    id: str
    bar_size: str
    range_key: str
    bars: list[Bar] = field(default_factory=list)
    error: str = ""
    # Intraday panes can include pre- and post-market bars.
    ext: bool = False
    # The symbol the bars belong to. During a symbol switch it still names the old one,
    # so the page never draws one symbol's bars under another's name.
    symbol: str = ""
    # Pinned symbol; empty follows the desk's symbol.
    link: str = ""

    def target(self, desk_symbol: str) -> str:
        return self.link or desk_symbol


@dataclass
class Book:
    symbol: str = "RKLB"
    quotes: dict[str, Quote] = field(default_factory=dict)
    positions: dict[str, Position] = field(default_factory=dict)
    orders: list[Order] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    panes: list[Pane] = field(default_factory=list)
    lists: dict[str, list[str]] = field(default_factory=dict)
    tape: list[dict] = field(default_factory=list)
    depth_bids: list[dict] = field(default_factory=list)
    depth_asks: list[dict] = field(default_factory=list)
    depth_error: str = ""
    tape_error: str = ""
    cash: float = 22_000
    realized: float = 40
    # Set by the trader. Capital 0 means the whole balance.
    trading_capital: float = 30_000
    capital_from_cash: bool = False
    risk_pct: float = 0.25
    max_position_pct: float = 25
    orh_stop: str = "lod"
    stop_pct: float = 1.0
    # Derived by apply_risk from the two above and the live balance. Never set directly.
    account_size: float = 30_000
    r_dollars: float = 50
    max_shares: int = 10_000
    max_notional: float = 50_000
    account_id: str = "DEMO"
    delayed: bool = False
    note: str = ""
    net_override: float | None = None
    day_override: float | None = None
    # New York day IB last sent day_override on: the kill switch trusts only today's figure.
    day_override_day: str = ""
    buying_override: float | None = None
    excess_override: float | None = None
    unreal_override: float | None = None
    # Today's P&L per held symbol, from IB's per-position P&L stream. Missing = the desk estimates it.
    day_pnl: dict[str, float] = field(default_factory=dict)
    # Today's realized and the unrealized P&L per held symbol, from the same IB stream. Missing = the
    # desk works them out: realized from today's closing fills, unrealized from last and average cost.
    realized_pnl: dict[str, float] = field(default_factory=dict)
    unrealized_pnl: dict[str, float] = field(default_factory=dict)
    # Dollars per unit of each other currency, from IB's ExchangeRate account values. A holding in GBP
    # is priced in pounds; R, account share and totals need dollars. Missing = treated as 1.
    fx: dict[str, float] = field(default_factory=dict)
    confirm_orders: bool = False
    stop_ext: bool = True
    max_loss_r: float = 3
    max_losers: int = 0
    history: list[dict] = field(default_factory=list)
    stats: dict[str, DailyStats] = field(default_factory=dict)
    daily: dict[str, list[Bar]] = field(default_factory=dict)
    # Float, short interest and sector per symbol, from EP Desk. Shared by both books.
    fundamentals: dict[str, dict] = field(default_factory=dict)
    # Today's premarket high, low and last close per symbol.
    premarket: dict[str, tuple[float, float, float]] = field(default_factory=dict)
    # Symbols with a waiting price alert: they need a live quote.
    alert_symbols: list[str] = field(default_factory=list)
    or_high: dict[int, float] = field(default_factory=dict)


# Sizing and loss limits are kept apart for live, so paper's numbers never size a real-money order.
PER_MODE = frozenset({
    "trading_capital", "capital_from_cash", "risk_pct", "max_position_pct", "max_shares", "max_notional", "max_loss_r", "max_losers",
})
# Live starts small and on the real balance: capital 0 means "use the account's net liquidation".
LIVE_DEFAULTS = {
    "trading_capital": "0",
    "risk_pct": "0.25",
    "max_position_pct": "25",
    "max_shares": "2000",
    "max_notional": "5000",
    "max_loss_r": "3",
    "max_losers": "0",
}


def setting_key(key: str, mode: str) -> str:
    """Where a setting lives for this mode. Shared settings ignore the mode."""
    return f"live.{key}" if mode == "live" and key in PER_MODE else key


def load_settings(book: Book, store: Store, mode: str = "paper") -> None:
    for key, attr, parse in SETTINGS:
        value = store.get_setting(setting_key(key, mode))
        if value is None and mode == "live":
            value = LIVE_DEFAULTS.get(key)
        if value is not None:
            setattr(book, attr, parse(value))
    apply_risk(book)


def balance(book: Book) -> float:
    """Net liquidation: IB's figure when connected, the demo book's otherwise."""
    if book.net_override is not None:
        return book.net_override
    gross = sum(
        position.qty * (book.quotes[position.symbol].last if position.symbol in book.quotes else position.avg)
        for position in book.positions.values()
    )
    return book.cash + gross


def apply_risk(book: Book) -> None:
    """1R = trading capital x risk %. Capital never counts for more than the balance.

    With capital_from_cash the capital is the account's cash (IB TotalCashValue), never below zero.
    """
    live = balance(book)
    if book.capital_from_cash:
        capital = max(book.cash, 0)
    else:
        capital = book.trading_capital if book.trading_capital > 0 else live
    if live > 0:
        capital = min(capital, live)
    book.account_size = max(capital, 0)
    book.r_dollars = round(book.account_size * book.risk_pct / 100, 2)


def retire(book: Book, order: Order, status: str, filled: float | None = None, price: float | None = None) -> None:
    """Keep a finished order for the Orders tab, newest first."""
    book.history.insert(
        0,
        {
            **_order_dict(book, order),
            "status": status,
            "active": False,
            "time": datetime.now().strftime("%H:%M:%S"),
            "filled": filled if filled is not None else (order.qty if status == "Filled" else 0),
            "fillPrice": price,
        },
    )
    del book.history[100:]


def waiting(book: Book, order: Order) -> bool:
    """A child order (an attached stop) does nothing until its parent entry fills."""
    return bool(order.parent) and any(
        item.id == order.parent and item.status in WORKING for item in book.orders
    )


def _sell_stop(book: Book, order: Order, symbol: str) -> bool:
    return (
        order.symbol == symbol
        and order.side == "SELL"
        and order.order_type in STOP_TYPES
        and order.status in WORKING
        and not waiting(book, order)
    )


def make_view(book: Book, symbol: str | None = None, buying: bool = True, exiting: bool = False) -> View:
    """What an order for `symbol` is planned from. The desk's symbol unless another is named
    (an armed entry fires for its own symbol without moving the desk).
    Only a buy needs trading capital (`buying`), and a market exit needs no quote either (`exiting`)."""
    own = symbol is None or symbol == book.symbol
    symbol = symbol or book.symbol
    quote = book.quotes.get(symbol)
    if quote is None or quote.last <= 0:
        if not exiting:
            raise DeskError("No quote yet")
        quote = quote or Quote(0, 0, 0, 0, 0, 0, 0)
    apply_risk(book)
    if buying and book.r_dollars <= 0:
        if book.capital_from_cash:
            raise DeskError("Trading capital follows cash, and there is no free cash")
        raise DeskError("Set a trading capital and risk % in Settings")
    position = book.positions.get(symbol)
    stats = book.stats.get(symbol)
    return View(
        symbol=symbol,
        qty=position.qty if position else 0,
        avg=position.avg if position else 0,
        bid=quote.bid,
        ask=quote.ask,
        last=quote.last,
        high=quote.high,
        low=quote.low,
        account_size=book.account_size,
        positions=[(item.symbol, item.qty) for item in book.positions.values()],
        max_shares=book.max_shares,
        max_notional=book.max_notional,
        r_dollars=book.r_dollars,
        max_position_pct=book.max_position_pct,
        low3=_three_day_low(book, quote, symbol),
        orh_stop=book.orh_stop,
        stop_pct=book.stop_pct,
        # The stored opening range belongs to the desk's symbol only.
        or_high_1=book.or_high.get(1) if own else None,
        or_high_5=book.or_high.get(5) if own else None,
        ema10=stats.ema10 if stats else None,
        ema20=stats.ema20 if stats else None,
        stop=max((order.stop_price for order in sell_stops(book, symbol)), default=None),
    )


def fit_sells(book: Book, plan: Plan) -> None:
    """Keep sell size inside the long. Shrink resting stops when a new sell takes shares.

    A stop attached to a buy in the same plan also covers the shares that buy adds,
    so a risk buy from flat still carries its protective stop.
    """
    sells = [intent for intent in plan.intents if intent.side == "SELL"]
    if not sells and plan.cancel == "none":
        return
    symbols = {intent.symbol for intent in sells}
    for symbol in symbols:
        position = book.positions.get(symbol)
        held = position.qty if position else 0
        buying = sum(
            intent.qty for intent in plan.intents if intent.symbol == symbol and intent.side == "BUY"
        )
        if plan.cancel in {"symbol", "all"}:
            for intent in sells:
                if intent.symbol != symbol:
                    continue
                if intent.order_type != "STP":
                    if intent.qty > held:
                        raise DeskError("Sell is larger than the long" if held else "No position to close")
                    continue
                cover = held + buying if intent.attach else held
                intent.qty = min(intent.qty, cover)
            continue
        limits = sum(
            order.qty
            for order in book.orders
            if order.symbol == symbol
            and order.side == "SELL"
            and order.order_type == "LMT"
            and order.status in WORKING
        )
        for intent in sells:
            if intent.symbol != symbol or intent.order_type == "STP":
                continue
            if intent.qty > held - limits:
                raise DeskError("Sell is larger than the long" if held else "No position to close")
            limits += intent.qty
        room = max(0, held - limits)
        for order in book.orders:
            if _sell_stop(book, order, symbol):
                if order.qty > room:
                    plan.modifies.append(Modify(order.id, qty=room))
                    room = 0
                else:
                    room -= order.qty
        for intent in list(sells):
            if intent.symbol != symbol or intent.order_type != "STP":
                continue
            cap = room + buying if intent.attach else room
            intent.qty = min(intent.qty, cap)
            if not intent.attach:
                room -= max(intent.qty, 0)
            if intent.qty < 1:
                plan.intents.remove(intent)
    if plan.cancel == "none" and not plan.intents and not plan.modifies:
        raise DeskError("Stops already cover the long")


def plan_modify(book: Book, order_id: str, price: float) -> Modify:
    """The price move for a drag. Refuse one that would trigger a stop at once.

    A stop-limit keeps its gap between trigger and limit.
    """
    order = next(
        (item for item in book.orders if item.id == order_id and item.status in WORKING),
        None,
    )
    if order is None:
        raise DeskError("That order is gone")
    if price <= 0:
        raise DeskError("Price has to be above zero")
    if order.order_type in STOP_TYPES:
        quote = book.quotes.get(order.symbol)
        last = quote.last if quote and quote.last > 0 else None
        if last is not None and order.side == "SELL" and price >= last:
            raise DeskError("Price is already through that stop")
        if last is not None and order.side == "BUY" and price <= last:
            raise DeskError("A buy stop has to be above the last")
        if order.order_type == "STP LMT" and order.limit_price is not None and order.stop_price is not None:
            gap = order.limit_price - order.stop_price
            return Modify(order.id, stop_price=price, limit_price=round_px(price + gap))
        return Modify(order.id, stop_price=price)
    if order.order_type == "LMT":
        return Modify(order.id, limit_price=price)
    raise DeskError("That order has no price to move")


def plan_moves(book: Book, order_id: str, price: float) -> list[Modify]:
    """A drag of a sell stop moves every live sell stop on that symbol at the same price.

    An add to a held long leaves two stops at one level (the old long's and the new shares');
    they are one stop to the trader and must move as one.
    """
    first = plan_modify(book, order_id, price)
    order = next(item for item in book.orders if item.id == order_id)
    if order.side != "SELL" or order.order_type not in STOP_TYPES or order.stop_price is None:
        return [first]
    moves = [first]
    for other in book.orders:
        if other.id != order.id and _sell_stop(book, other, order.symbol) and other.stop_price == order.stop_price:
            moves.append(plan_modify(book, other.id, price))
    return moves


def sell_stops(book: Book, symbol: str) -> list[Order]:
    """Live sell stops on a symbol, attached stops still waiting on their entry left out."""
    return [order for order in book.orders if _sell_stop(book, order, symbol) and order.stop_price is not None]


class FakeBroker:
    def __init__(self, store: Store):
        self.store = store
        self.book = Book()
        load_settings(self.book, store)
        self.ready = True
        # Set by the desk: events(kind, symbol, ref, **data) for the audit log.
        self.events = None
        self._open: dict[str, Order] = {}
        self._seq = 10
        self._rng = random.Random(7)
        self._cache: dict[tuple[str, str, str], list[Bar]] = {}
        self._load()

    def _load(self) -> None:
        self.book.lists = {
            name: [symbol for symbol in symbols if symbol]
            for name, symbols in self.store.lists().items()
        }
        for _name, symbols in self.book.lists.items():
            for symbol in symbols:
                self.ensure_quote(symbol)
        # The demo positions and the active symbol need prices even when no list holds them:
        # the trader may have cleared them from every list, and the desk must still start.
        for symbol in (self.book.symbol, "RKLB", "NVDL"):
            self.ensure_quote(symbol)
        ext = self.store.pane_ext()
        links = self.store.pane_links()
        self.book.panes = [
            Pane(
                pane_id,
                bar_size,
                range_key,
                self.history(links.get(pane_id) or self.book.symbol, bar_size, range_key),
                ext=ext.get(pane_id, False),
                symbol=links.get(pane_id) or self.book.symbol,
                link=links.get(pane_id, ""),
            )
            for pane_id, bar_size, range_key in self.store.panes()
        ]
        self._paint_opening(self.book.symbol)
        self.book.positions["RKLB"] = Position("RKLB", 400, 17.80)
        self.book.positions["NVDL"] = Position("NVDL", 80, 46.50)
        self.book.orders.append(
            Order("s1", "RKLB", "SELL", 400, "STP", None, 16.40, "Submitted", "GTC", label="stop")
        )
        self._seq = 11
        now = datetime.now().strftime("%H:%M:%S")
        self.book.fills = [
            Fill(now, "RKLB", "BUY", 400, 17.80),
            Fill(now, "NVDL", "BUY", 80, 46.50),
        ]
        self._paint_depth("RKLB")
        self.book.note = "Demo book. Orders stay on this computer until you connect paper."

    def ensure_quote(self, symbol: str) -> None:
        if symbol in self.book.quotes:
            return
        last = round(base_price(symbol), 2)
        step = 0.01 if last >= 1 else 0.0001
        self.book.quotes[symbol] = Quote(
            bid=round(last - step, 2 if last >= 1 else 4),
            ask=round(last + step, 2 if last >= 1 else 4),
            last=last,
            prev=round(last * 0.996, 2 if last >= 1 else 4),
            high=round(last * 1.02, 2),
            low=round(last * 0.97, 2),
            volume=1_000_000,
            vwap=round(last * 0.995, 2),
        )
        self.book.daily[symbol] = self.history(symbol, "1 day", "1Y")
        self.book.stats[symbol] = daily_stats(self.book.daily[symbol])

    def _paint_opening(self, symbol: str) -> None:
        """Demo opening range, a little over the last so the ORH keys have something to do."""
        last = self.book.quotes[symbol].last
        self.book.or_high = {1: round_px(last * 1.004), 5: round_px(last * 1.008)}

    def history(self, symbol: str, bar_size: str, range_key: str) -> list[Bar]:
        key = (symbol, bar_size, range_key)
        if key not in self._cache:
            self._cache[key] = generate_bars(symbol, bar_size, range_key)
        return self._cache[key]

    def set_symbol(self, symbol: str) -> None:
        self.ensure_quote(symbol)
        self.book.symbol = symbol
        for pane in self.book.panes:
            if pane.link:
                continue
            pane.bars = self.history(symbol, pane.bar_size, pane.range_key)
            pane.symbol = symbol
            pane.error = ""
        self._paint_depth(symbol)
        self._paint_opening(symbol)

    def set_pane(self, pane_id: str, bar_size: str, range_key: str, ext: bool | None = None) -> None:
        pane = next((item for item in self.book.panes if item.id == pane_id), None)
        if pane is None:
            raise DeskError("Unknown chart pane")
        if ext is not None:
            pane.ext = ext
            self.store.set_pane_ext(pane_id, ext)
        pane.bar_size = bar_size
        pane.range_key = range_key
        pane.bars = self.history(pane.target(self.book.symbol), bar_size, range_key)
        pane.symbol = pane.target(self.book.symbol)
        pane.error = ""
        self.store.save_pane(pane_id, bar_size, range_key)

    def apply(self, plan: Plan, ref: str) -> None:
        if plan.cancel == "all":
            self.book.orders = [order for order in self.book.orders if order.status not in WORKING]
        elif plan.cancel == "entries":
            self.book.orders = [
                order
                for order in self.book.orders
                if order.status not in WORKING or (order.side == "SELL" and order.order_type in STOP_TYPES)
            ]
        elif plan.cancel == "symbol":
            symbol = plan.intents[0].symbol if plan.intents else self.book.symbol
            moving = next((intent for intent in plan.intents if intent.move), None)
            kept = sell_stops(self.book, symbol) if moving else []
            self.book.orders = [
                order
                for order in self.book.orders
                if order in kept or not (order.symbol == symbol and order.status in WORKING)
            ]
            if kept:
                self._move_stops(kept, moving)
                plan = replace(plan, intents=[intent for intent in plan.intents if intent is not moving])
        for change in plan.modifies:
            self._modify(change)
        parent = ""
        for index, intent in enumerate(plan.intents):
            if intent.qty < 1:
                continue
            placed = self._place(intent, f"{ref}-{index}", parent if intent.attach else "")
            if not intent.attach:
                # A child waits only while its entry rests. A filled entry leaves it live at once.
                parent = placed.id if placed.status in WORKING else ""
        self._drop_empty_stops()

    def _move_stops(self, stops: list[Order], moving: Intent) -> None:
        """Every stop to the new price, together covering the whole long. The numbers stay."""
        left = moving.qty
        for index, order in enumerate(stops):
            if order.order_type == "STP LMT" and order.limit_price is not None:
                order.limit_price = round_px(order.limit_price + moving.stop_price - order.stop_price)
            order.stop_price = moving.stop_price
            order.qty = left if index == len(stops) - 1 else min(order.qty, left)
            left -= order.qty
        self._drop_empty_stops()

    def modify_price(self, order_id: str, price: float) -> None:
        change = plan_modify(self.book, order_id, round_px(price))
        self._modify(change)
        self._work_resting()

    def cancel_id(self, order_id: str) -> None:
        order = self._order(order_id)
        order.status = "Cancelled"
        # Like IB, cancelling an entry cancels the stop attached to it.
        for item in self.book.orders:
            if item.parent == order_id:
                item.status = "Cancelled"
        self.book.orders = [item for item in self.book.orders if item.status in WORKING]
        self._sync_history()

    def add_symbol(self, list_name: str, symbol: str) -> None:
        self.store.add_symbol(list_name, symbol)
        symbols = self.book.lists.setdefault(list_name, [])
        if symbol not in symbols:
            symbols.append(symbol)
        self.ensure_quote(symbol)

    def remove_symbol(self, list_name: str, symbol: str) -> None:
        self.store.remove_symbol(list_name, symbol)
        self.book.lists[list_name] = [
            item for item in self.book.lists.get(list_name, []) if item != symbol
        ]

    def add_list(self, list_name: str) -> None:
        self.store.add_list(list_name)
        self.book.lists.setdefault(list_name, [])

    def clear_list(self, list_name: str) -> None:
        self.store.clear_list(list_name)
        self.book.lists[list_name] = []

    def delete_list(self, list_name: str) -> None:
        self.store.delete_list(list_name)
        self.book.lists.pop(list_name, None)

    def tick(self) -> None:
        for symbol, quote in self.book.quotes.items():
            step = 0.01 if quote.last >= 1 else 0.0001
            roll = self._rng.random()
            if symbol == self.book.symbol and roll < 0.75:
                delta = self._rng.choice([-step, 0, 0, step])
            elif roll < 0.25:
                delta = self._rng.choice([-step, step])
            else:
                delta = 0
            decimals = 2 if quote.last >= 1 else 4
            quote.last = round(max(step, quote.last + delta), decimals)
            quote.bid = round(quote.last - step, decimals)
            quote.ask = round(quote.last + step, decimals)
            quote.high = max(quote.high, quote.last)
            quote.low = min(quote.low, quote.last)
            quote.volume += self._rng.randint(0, 400)
            # Demo VWAP drifts toward the last, like a real one through the day.
            quote.vwap = round(quote.vwap + (quote.last - quote.vwap) * 0.002, decimals) if quote.vwap else quote.last
            self._touch_bars(symbol, quote.last)
        active = self.book.quotes.get(self.book.symbol)
        if active and self._rng.random() < 0.35:
            self.book.tape.insert(
                0,
                {
                    "time": datetime.now().strftime("%H:%M:%S"),
                    "price": active.last,
                    "size": self._rng.choice([40, 80, 100, 200, 500]),
                    "side": "buy" if self._rng.random() > 0.5 else "sell",
                },
            )
            self.book.tape = self.book.tape[:40]
            self._paint_depth(self.book.symbol)
        self._work_resting()

    def snapshot(self) -> dict:
        return public_state(self.book, "demo", True, "")

    def live(self) -> dict:
        return {
            "type": "tick",
            "quotes": [_quote_dict(self.book, symbol, quote) for symbol, quote in self.book.quotes.items()],
            "positions": _positions(self.book),
            "account": _account(self.book),
            "bars": last_bars(self.book),
            "tape": self.book.tape,
            "depth": {"bids": self.book.depth_bids, "asks": self.book.depth_asks},
        }

    def _place(self, intent: Intent, ref: str, parent: str = "") -> Order:
        self.ensure_quote(intent.symbol)
        self._seq += 1
        order = Order(
            id=f"d{self._seq}",
            symbol=intent.symbol,
            side=intent.side,
            qty=intent.qty,
            order_type=intent.order_type,
            limit_price=intent.limit_price,
            stop_price=intent.stop_price,
            status="Submitted",
            tif=intent.tif,
            ref=ref,
            label=intent.label,
            parent=parent,
        )
        if _marketable(order, self.book.quotes[intent.symbol]):
            self._fill(order)
        else:
            self.book.orders.append(order)
        return order

    def _fill(self, order: Order) -> None:
        quote = self.book.quotes[order.symbol]
        realized: float | None = None
        if order.side == "BUY":
            price = min(order.limit_price, quote.ask) if order.limit_price else quote.ask
            position = self.book.positions.get(order.symbol)
            if position is None:
                self.book.positions[order.symbol] = Position(order.symbol, order.qty, price)
            else:
                total = position.qty + order.qty
                position.avg = (position.avg * position.qty + price * order.qty) / total
                position.qty = total
            self.book.cash -= price * order.qty
        else:
            price = max(order.limit_price, quote.bid) if order.limit_price else quote.bid
            position = self.book.positions.get(order.symbol)
            if position is None or order.qty > position.qty:
                raise DeskError("Sell is larger than the long" if position else "No position to close")
            realized = (price - position.avg) * order.qty
            self._emit("realized", order.symbol, order.id, value=round(realized, 2))
            self.book.realized += realized
            self.book.cash += price * order.qty
            position.qty -= order.qty
            if position.qty == 0:
                del self.book.positions[order.symbol]
        order.status = "Filled"
        self.book.fills.insert(
            0,
            Fill(datetime.now().strftime("%H:%M:%S"), order.symbol, order.side, order.qty, price, pnl=realized),
        )
        self._emit("fill", order.symbol, order.id, side=order.side, qty=order.qty, price=price, label=order.label)
        retire(self.book, order, "Filled", order.qty, price)
        self._cap_stops(order.symbol)

    def _work_resting(self) -> None:
        """Fill resting demo orders once the quote reaches them. Sells never exceed the long."""
        for order in list(self.book.orders):
            if order.status not in WORKING or order.qty < 1 or order.tif == "OPG":
                continue
            if not any(item is order for item in self.book.orders) or waiting(self.book, order):
                continue
            quote = self.book.quotes.get(order.symbol)
            if quote is None:
                continue
            if order.order_type in STOP_TYPES:
                if order.stop_price is None:
                    continue
                if order.side == "SELL" and not self.book.stop_ext and not in_regular_session():
                    continue
                if order.side == "SELL" and quote.last > order.stop_price:
                    continue
                if order.side == "BUY" and quote.last < order.stop_price:
                    continue
                # Triggered. A stop-limit now rests as a limit, a stop goes to market.
                order.stop_price = None
                if order.order_type == "STP LMT":
                    order.order_type = "LMT"
                    if not _marketable(order, quote):
                        continue
                else:
                    order.order_type = "MKT"
            elif not _marketable(order, quote):
                continue
            if order.side == "SELL":
                position = self.book.positions.get(order.symbol)
                order.qty = min(order.qty, position.qty if position else 0)
                if order.qty < 1:
                    order.status = "Cancelled"
                    continue
            self._fill(order)
        self._drop_empty_stops()

    def _emit(self, kind: str, symbol: str, ref: str, **data) -> None:
        if self.events is not None:
            self.events(kind, symbol, ref, **data)

    def _cap_stops(self, symbol: str) -> None:
        position = self.book.positions.get(symbol)
        held = position.qty if position else 0
        limits = sum(
            order.qty
            for order in self.book.orders
            if order.symbol == symbol
            and order.side == "SELL"
            and order.order_type == "LMT"
            and order.status in WORKING
        )
        room = max(0, held - limits)
        for order in self.book.orders:
            if _sell_stop(self.book, order, symbol):
                order.qty = min(order.qty, room)
                room -= order.qty
        self._drop_empty_stops()

    def _drop_empty_stops(self) -> None:
        self.book.orders = [
            order for order in self.book.orders if order.status in WORKING and order.qty > 0
        ]
        self._sync_history()

    def _sync_history(self) -> None:
        """Anything that left the working list without filling was cancelled."""
        current = {order.id: order for order in self.book.orders if order.status in WORKING}
        for order_id, order in self._open.items():
            if order_id not in current and order.status != "Filled":
                retire(self.book, order, "Cancelled")
        self._open = current

    def _modify(self, change: Modify) -> None:
        if change.qty == 0:
            self.book.orders = [order for order in self.book.orders if order.id != change.order_id]
            return
        order = next((item for item in self.book.orders if item.id == change.order_id), None)
        if order is None:
            return
        if change.qty is not None:
            order.qty = change.qty
        if change.stop_price is not None:
            order.stop_price = change.stop_price
        if change.limit_price is not None:
            order.limit_price = change.limit_price

    def _order(self, order_id: str) -> Order:
        for order in self.book.orders:
            if order.id == order_id and order.status in WORKING:
                return order
        raise DeskError("That order is gone")

    def _touch_bars(self, symbol: str, last: float) -> None:
        """Move the last bar of every pane showing this symbol. A pinned pane only follows its own symbol."""
        for pane in self.book.panes:
            if pane.symbol != symbol or not pane.bars:
                continue
            bar = pane.bars[-1]
            pane.bars[-1] = Bar(
                bar.time,
                bar.open,
                max(bar.high, last),
                min(bar.low, last),
                last,
                bar.volume + 10,
            )
            self._cache[(symbol, pane.bar_size, pane.range_key)] = pane.bars

    def _paint_depth(self, symbol: str) -> None:
        quote = self.book.quotes[symbol]
        step = 0.01 if quote.last >= 1 else 0.0001
        self.book.depth_bids = [
            {"price": round(quote.bid - step * level, 2 if quote.last >= 1 else 4), "size": 200 + 80 * level}
            for level in range(8)
        ]
        self.book.depth_asks = [
            {"price": round(quote.ask + step * level, 2 if quote.last >= 1 else 4), "size": 180 + 70 * level}
            for level in range(8)
        ]


def _marketable(order: Order, quote: Quote) -> bool:
    if order.tif == "OPG":
        return False
    if order.order_type == "MKT":
        return True
    if order.order_type == "LMT" and order.side == "BUY":
        return order.limit_price is not None and order.limit_price >= quote.ask
    if order.order_type == "LMT" and order.side == "SELL":
        return order.limit_price is not None and order.limit_price <= quote.bid
    return False


def public_state(book: Book, mode: str, ready: bool, message: str) -> dict:
    apply_risk(book)
    return {
        "mode": mode,
        "ready": ready,
        "accountId": book.account_id,
        "symbol": book.symbol,
        "delayed": book.delayed,
        "note": book.note,
        "message": message,
        "quotes": [_quote_dict(book, symbol, quote) for symbol, quote in book.quotes.items()],
        "positions": _positions(book),
        "orders": [_order_dict(book, order) for order in book.orders if order.status in WORKING],
        "fills": [_fill_dict(fill) for fill in book.fills[:40]],
        "panes": [_pane_dict(pane) for pane in book.panes],
        "lists": book.lists,
        "account": _account(book),
        "tape": book.tape,
        "depth": {"bids": book.depth_bids, "asks": book.depth_asks},
        "depthError": book.depth_error,
        "tapeError": book.tape_error,
        "history": book.history[:60],
        "settings": {
            "tradingCapital": book.trading_capital,
            "capitalFromCash": book.capital_from_cash,
            "cash": round(book.cash, 2),
            "riskPct": book.risk_pct,
            "maxPositionPct": book.max_position_pct,
            "orhStop": book.orh_stop,
            "stopPct": book.stop_pct,
            "balance": round(balance(book), 2),
            "capitalUsed": round(book.account_size, 2),
            "rDollars": book.r_dollars,
            "maxShares": book.max_shares,
            "maxNotional": book.max_notional,
            "confirmOrders": book.confirm_orders,
            "stopExt": book.stop_ext,
            "maxLossR": book.max_loss_r,
            "maxLosers": book.max_losers,
        },
        "openingRange": {"m1": book.or_high.get(1), "m5": book.or_high.get(5)},
        "daily": {**_daily_dict(book.stats.get(book.symbol)), "low3": _three_day_low(book, book.quotes.get(book.symbol))},
        "levels": levels(book, book.symbol),
        "sparks": {
            symbol: [bar.close for bar in book.daily.get(symbol, [])[-30:]]
            for symbol in book.quotes
            if book.daily.get(symbol)
        },
    }


def _three_day_low(book: Book, quote: Quote | None, symbol: str | None = None) -> float | None:
    """Lowest low of the last three sessions. Today's live low counts as one of them."""
    daily = book.daily.get(symbol or book.symbol) or []
    if not daily:
        return None
    lows = [bar.low for bar in daily[-3:] if bar.low > 0]
    if quote is not None and quote.low > 0:
        lows.append(quote.low)
    return round_px(min(lows)) if lows else None


def _daily_dict(stats: DailyStats | None) -> dict:
    stats = stats or DailyStats()
    return {
        "adr": stats.adr,
        "adrDollars": stats.adr_dollars,
        "ema10": stats.ema10,
        "ema20": stats.ema20,
        "sma50": stats.sma50,
        "high52w": stats.high_52w,
        "atr": stats.atr,
    }


def _quote_dict(book: Book, symbol: str, quote: Quote) -> dict:
    # No previous close yet: show no change rather than the whole price as the move.
    change = quote.last - quote.prev if quote.prev > 0 and quote.last > 0 else 0.0
    pct = (change / quote.prev * 100) if quote.prev > 0 and quote.last > 0 else 0
    stats = book.stats.get(symbol)
    rvol = None
    from_high = None
    if stats and stats.avg_volume:
        rvol = round(quote.volume / stats.avg_volume, 2)
    if stats and stats.high_52w and quote.last > 0:
        high = max(stats.high_52w, quote.high)
        from_high = round((quote.last / high - 1) * 100, 2)
    return {
        "symbol": symbol,
        "bid": quote.bid,
        "ask": quote.ask,
        "last": quote.last,
        "change": round(change, 4),
        "changePct": round(pct, 2),
        "high": quote.high,
        "low": quote.low,
        "volume": quote.volume,
        "vwap": quote.vwap or None,
        "adr": stats.adr if stats else None,
        "rvol": rvol,
        "fromHigh": from_high,
        "gapPct": round((quote.open / quote.prev - 1) * 100, 2) if quote.open > 0 and quote.prev > 0 else None,
        "fromEma10": _pct_from(quote.last, stats.ema10 if stats else None),
        "fromEma20": _pct_from(quote.last, stats.ema20 if stats else None),
        "breakoutDays": stats.breakout_days if stats else None,
        "halted": quote.halted,
        **_fundamentals(book.fundamentals.get(symbol)),
    }


def _pct_from(last: float, level: float | None) -> float | None:
    return round((last / level - 1) * 100, 2) if level and last > 0 else None


def _fundamentals(item: dict | None) -> dict:
    item = item or {}
    return {
        "floatShares": item.get("floatShares"),
        "shortPct": item.get("shortPct"),
        "sector": item.get("sector"),
    }


def levels(book: Book, symbol: str) -> dict:
    """Reference levels for the chart: the prior session, today's open, premarket range, 52-week high."""
    daily = book.daily.get(symbol) or []
    quote = book.quotes.get(symbol)
    today = datetime.now(NY_TZ).date()
    # Daily bars are stamped at midnight UTC of their session date.
    prior = [bar for bar in daily if datetime.fromtimestamp(bar.time, timezone.utc).date() < today]
    prev = prior[-1] if prior else None
    stats = book.stats.get(symbol)
    pm = book.premarket.get(symbol)
    return {
        "symbol": symbol,
        "prevHigh": prev.high if prev else None,
        "prevLow": prev.low if prev else None,
        "prevClose": prev.close if prev else (quote.prev if quote and quote.prev > 0 else None),
        "open": quote.open if quote and quote.open > 0 else None,
        "pmHigh": pm[0] if pm else None,
        "pmLow": pm[1] if pm else None,
        "pmClose": pm[2] if pm else None,
        "high52w": stats.high_52w if stats else None,
        "dayHigh": quote.high if quote and quote.high > 0 else None,
        "dayLow": quote.low if quote and quote.low > 0 else None,
    }


def stop_cover(book: Book, symbol: str) -> list[tuple[float, int]]:
    """(stop price, shares) for the part of a long its working stops cover, highest stop first.

    Shares past the long are left out, so the total is never more than the shares held.
    """
    position = book.positions.get(symbol)
    left = max(0, position.qty) if position else 0
    cover = []
    for order in sorted(sell_stops(book, symbol), key=lambda item: -(item.stop_price or 0)):
        shares = min(order.qty - order.filled, left)
        if shares > 0:
            cover.append((order.stop_price, shares))
            left -= shares
    return cover


def uncovered(book: Book, symbol: str) -> int:
    """Shares held (or short) that no working stop protects."""
    position = book.positions.get(symbol)
    if position is None:
        return 0
    return abs(position.qty) - sum(shares for _price, shares in stop_cover(book, symbol))


def _primary_stop(book: Book, symbol: str) -> Order | None:
    stops = sell_stops(book, symbol)
    if not stops:
        return None
    return max(stops, key=lambda order: (order.qty, -(order.stop_price or 0)))


def _positions(book: Book) -> list[dict]:
    rows = []
    for position in book.positions.values():
        quote = book.quotes.get(position.symbol)
        last = quote.last if quote and quote.last > 0 else position.avg
        stop = _primary_stop(book, position.symbol)
        rows.append(_position_dict(book, position, last, stop))
    return rows


def to_dollars(book: Book, currency: str, amount: float) -> float:
    """An amount in a holding's own currency, in dollars."""
    if not currency or currency == "USD":
        return amount
    return amount * book.fx.get(currency, 1.0)


def _position_dict(book: Book, position: Position, last: float, stop: Order | None) -> dict:
    account = _account(book)
    net = account["netLiq"] or 1
    # Money shown on the row stays in the holding's currency; R and account share are in dollars.
    usd = lambda amount: to_dollars(book, position.currency, amount)
    pnl = (last - position.avg) * position.qty
    stats = book.stats.get(position.symbol)
    # Each stop counts for its own shares only. Shares with no stop are not in the risk figures.
    cover = stop_cover(book, position.symbol)
    bare = uncovered(book, position.symbol)
    risk = None if not cover else usd(sum(max(0, last - price) * shares for price, shares in cover))
    # What the stops lock in against the average cost. Negative = what they would lose.
    locked = sum((price - position.avg) * shares for price, shares in cover)
    safe = bare == 0 and all(price >= position.avg for price, _shares in cover)
    day = book.day_pnl.get(position.symbol)
    if day is None:
        day = _day_estimate(book, position, last)
    realized = book.realized_pnl.get(position.symbol)
    if realized is None:
        realized = sum(fill.pnl or 0.0 for fill in book.fills if fill.symbol == position.symbol)
    unrealized = book.unrealized_pnl.get(position.symbol, pnl)
    return {
        "symbol": position.symbol,
        "currency": position.currency,
        "qty": position.qty,
        "avgCost": round(position.avg, 4),
        "last": last,
        "openPnl": round(pnl, 2),
        "openPnlPct": round((last - position.avg) / position.avg * 100, 2) if position.avg else 0,
        "pctAccount": round(usd(position.qty * last) / net * 100, 2),
        "stop": None if stop is None else stop.stop_price,
        "stopOrderId": None if stop is None else stop.id,
        # Stop distance as a share of the average cost: $100 cost, $99 stop = 1%. Negative = stop over cost.
        "stopPct": None
        if stop is None or stop.stop_price is None or not position.avg
        else round((position.avg - stop.stop_price) / position.avg * 100, 2),
        # Shares no working stop covers. The risk figures leave them out.
        "uncovered": bare,
        # What the stops would lose against the average cost, in the holding's currency. Negative = profit locked in.
        "openRisk": None if not cover or not position.avg else round(-locked, 2) + 0.0,
        "riskDollars": None if risk is None else round(risk, 2),
        "riskPct": None if risk is None else round(risk / net * 100, 2),
        "openR": round(usd(pnl) / book.r_dollars, 2) if book.r_dollars else 0,
        "dayPnl": None if day is None else round(day, 2),
        # Today's realized P&L on this symbol (partial sells), and what is still open on the shares held.
        "realizedPnl": round(realized, 2),
        "unrealizedPnl": round(unrealized, 2),
        "dayR": None if day is None or not book.r_dollars else round(usd(day) / book.r_dollars, 2),
        "riskR": None if risk is None or not book.r_dollars else round(risk / book.r_dollars, 2),
        # Every share stopped at or over cost: the trade can no longer lose. lockedR is what the stops guarantee.
        "breakeven": None if not cover else safe,
        "lockedR": None if not cover or not safe or not book.r_dollars else round(usd(locked) / book.r_dollars, 2),
        "belowEma10": _below(last, stats.ema10 if stats else None),
        "belowEma20": _below(last, stats.ema20 if stats else None),
    }


def _day_estimate(book: Book, position: Position, last: float) -> float | None:
    """Today's P&L on the shares held, when IB sends none (the demo book).

    Shares held overnight count from yesterday's close. Shares bought today count from their fill.
    """
    quote = book.quotes.get(position.symbol)
    if quote is None or quote.prev <= 0 or last <= 0:
        return None
    day = (last - quote.prev) * position.qty
    left = position.qty
    for fill in book.fills:
        if fill.symbol != position.symbol or fill.side != "BUY" or left <= 0:
            continue
        qty = min(fill.qty, left)
        day += (quote.prev - fill.price) * qty
        left -= qty
    return day


def _below(last: float, average: float | None) -> bool | None:
    return None if average is None else last < average


def _account(book: Book) -> dict:
    gross = 0.0
    unrealized = 0.0
    for position in book.positions.values():
        quote = book.quotes.get(position.symbol)
        # No price yet (just after a connect): count the position at cost, not at zero.
        last = quote.last if quote and quote.last > 0 else position.avg
        gross += to_dollars(book, position.currency, position.qty * last)
        unrealized += to_dollars(book, position.currency, (last - position.avg) * position.qty)
    if book.unreal_override is not None:
        unrealized = book.unreal_override
    net = book.net_override if book.net_override is not None else book.cash + gross
    day = book.day_override if book.day_override is not None else unrealized + book.realized
    buying = book.buying_override if book.buying_override is not None else max(book.cash, 0) * 2
    excess = book.excess_override if book.excess_override is not None else max(book.cash, 0)
    return {
        "netLiq": round(net, 2),
        "cash": round(book.cash, 2),
        "buyingPower": round(buying, 2),
        "excessLiquidity": round(excess, 2),
        "dayPnl": round(day, 2),
        "unrealized": round(unrealized, 2),
        "realized": round(book.realized, 2),
        "rDollars": book.r_dollars,
        "dayR": round(day / book.r_dollars, 2) if book.r_dollars else 0,
    }


def _order_dict(book: Book, order: Order) -> dict:
    return {
        "id": order.id,
        "symbol": order.symbol,
        "side": order.side,
        "qty": order.qty,
        "type": order.order_type,
        "limitPrice": order.limit_price,
        "stopPrice": order.stop_price,
        "status": order.status,
        "tif": order.tif,
        "label": order.label,
        "active": not waiting(book, order),
    }


def _fill_dict(fill: Fill) -> dict:
    return {
        "time": fill.time,
        "symbol": fill.symbol,
        "side": fill.side,
        "qty": fill.qty,
        "price": fill.price,
        "pnl": None if fill.pnl is None else round(fill.pnl, 2),
    }


def _pane_dict(pane: Pane) -> dict:
    return {
        "id": pane.id,
        "barSize": pane.bar_size,
        "range": pane.range_key,
        "symbol": pane.symbol,
        "link": pane.link,
        "bars": [bar.as_dict() for bar in pane.bars],
        "error": pane.error,
        "ext": pane.ext,
    }


def last_bars(book: Book) -> list[dict]:
    rows = []
    for pane in book.panes:
        if pane.bars:
            rows.append({"paneId": pane.id, "symbol": pane.symbol, "bar": pane.bars[-1].as_dict()})
    return rows


def describe_plan(book: Book, plan: Plan) -> dict:
    """What a plan would do, in words and in risk. Read only."""
    lines: list[str] = []
    symbol = plan.intents[0].symbol if plan.intents else book.symbol
    hours = " · triggers in extended hours too" if book.stop_ext else " · triggers in regular hours only"
    moving = next((intent for intent in plan.intents if intent.move), None) if plan.cancel == "symbol" else None
    moved = sell_stops(book, symbol) if moving else []
    if plan.cancel == "all":
        lines.append("Cancel every working order")
    elif plan.cancel == "symbol" and not moved:
        lines.append(f"Cancel working {symbol} orders")
    elif plan.cancel == "symbol":
        names = " and ".join(f"#{order.id}" for order in moved)
        lines.append(f"Move {symbol} stop {names} to {moving.stop_price}, for {moving.qty} sh in all, {moved[0].tif}{hours}")
        if any(order.symbol == symbol and order.status in WORKING and order not in moved for order in book.orders):
            lines.append(f"Cancel the other working {symbol} orders")
    elif plan.cancel == "entries":
        lines.append("Cancel every working order except the sell stops")
    for change in plan.modifies:
        if change.qty == 0:
            lines.append(f"Cancel stop {change.order_id}")
        elif change.qty is not None:
            lines.append(f"Cut stop {change.order_id} to {change.qty} sh")
        if change.stop_price is not None:
            lines.append(f"Move {change.order_id} stop to {change.stop_price}")
        if change.limit_price is not None:
            lines.append(f"Move {change.order_id} limit to {change.limit_price}")
    intents = [intent for intent in plan.intents if intent.qty >= 1]
    for intent in intents:
        if moved and intent is moving:
            continue
        price = ""
        if intent.order_type == "STP LMT":
            price = f" trigger {intent.stop_price} limit {intent.limit_price}"
        elif intent.order_type == "STP":
            price = f" @ {intent.stop_price}"
        elif intent.order_type == "LMT":
            price = f" @ {intent.limit_price}"
        when = ""
        if intent.side == "SELL" and intent.order_type in STOP_TYPES:
            when = hours
        lines.append(f"{intent.side} {intent.qty} {intent.symbol} {intent.order_type}{price} {intent.tif}{when}")

    net = _account(book)["netLiq"] or 1
    quote = book.quotes.get(symbol)
    stats = book.stats.get(symbol)
    summary: dict = {"lines": lines, "shares": None, "notional": None, "pctAccount": None, "pctCapital": None,
                     "risk": None, "riskR": None, "stopAdr": None, "entry": None, "stop": None}
    buy = next((intent for intent in intents if intent.side == "BUY"), None)
    guard = next((intent for intent in intents if intent.side == "SELL" and intent.attach), None)
    if buy is not None:
        entry = buy.stop_price or buy.limit_price or (quote.ask if quote else 0)
        summary["shares"] = buy.qty
        summary["entry"] = round(entry, 4) if entry else None
        summary["stop"] = guard.stop_price if guard is not None else None
        summary["notional"] = round(buy.qty * entry, 2)
        summary["pctAccount"] = round(buy.qty * entry / net * 100, 2)
        # Share of trading capital, the base the max position % caps against.
        if book.account_size > 0:
            summary["pctCapital"] = round(buy.qty * entry / book.account_size * 100, 2)
        if guard is not None and guard.stop_price is not None and entry > guard.stop_price:
            distance = entry - guard.stop_price
            risk = buy.qty * distance
            summary["risk"] = round(risk, 2)
            summary["riskR"] = round(risk / book.r_dollars, 2) if book.r_dollars else None
            if stats and stats.adr:
                summary["stopAdr"] = round(distance / entry * 100 / stats.adr, 2)
    else:
        sold = sum(intent.qty for intent in intents if intent.side == "SELL" and intent.order_type != "STP")
        if sold:
            position = book.positions.get(symbol)
            summary["shares"] = -sold
            if position and quote:
                summary["notional"] = round(sold * quote.bid, 2)
                summary["pctAccount"] = round(sold / position.qty * 100, 2)
    return summary
