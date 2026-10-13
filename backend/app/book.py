"""In-memory book and the demo broker. Orders resolve here with no network."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime

from app.bars import Bar, base_price, generate_bars
from app.errors import DeskError
from app.hotkeys import Intent, Modify, Plan, View, round_px
from app.store import Store

WORKING = {"Sending", "Submitted", "PreSubmitted", "PendingSubmit", "ApiPending", "PendingCancel"}


@dataclass
class Quote:
    bid: float
    ask: float
    last: float
    prev: float
    high: float
    low: float
    volume: int


@dataclass
class Position:
    symbol: str
    qty: int
    avg: float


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


@dataclass
class Fill:
    time: str
    symbol: str
    side: str
    qty: int
    price: float


@dataclass
class Pane:
    id: str
    bar_size: str
    range_key: str
    bars: list[Bar] = field(default_factory=list)
    error: str = ""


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
    account_size: float = 30_000
    r_dollars: float = 50
    max_shares: int = 10_000
    max_notional: float = 50_000
    account_id: str = "DEMO"
    delayed: bool = False
    note: str = ""
    net_override: float | None = None
    day_override: float | None = None
    buying_override: float | None = None
    excess_override: float | None = None
    unreal_override: float | None = None


def make_view(book: Book) -> View:
    quote = book.quotes.get(book.symbol)
    if quote is None or quote.last <= 0:
        raise DeskError("No quote yet")
    position = book.positions.get(book.symbol)
    return View(
        symbol=book.symbol,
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
            if (
                order.symbol == symbol
                and order.side == "SELL"
                and order.order_type == "STP"
                and order.status in WORKING
            ):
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


def check_modify(book: Book, order_id: str, price: float) -> Order:
    """Refuse a price move that would trigger a stop at once, or an order with no price."""
    order = next(
        (item for item in book.orders if item.id == order_id and item.status in WORKING),
        None,
    )
    if order is None:
        raise DeskError("That order is gone")
    if price <= 0:
        raise DeskError("Price has to be above zero")
    if order.order_type == "STP":
        quote = book.quotes.get(order.symbol)
        if order.side == "SELL" and quote and quote.last > 0 and price >= quote.last:
            raise DeskError("Price is already through that stop")
    elif order.order_type != "LMT":
        raise DeskError("That order has no price to move")
    return order


class FakeBroker:
    def __init__(self, store: Store):
        self.store = store
        self.book = Book(
            account_size=float(store.get_setting("account_size") or 30000),
            r_dollars=float(store.get_setting("r_dollars") or 50),
            max_shares=int(float(store.get_setting("max_shares") or 10000)),
            max_notional=float(store.get_setting("max_notional") or 50000),
        )
        self.ready = True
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
        self.book.panes = [
            Pane(pane_id, bar_size, range_key, self.history(self.book.symbol, bar_size, range_key))
            for pane_id, bar_size, range_key in self.store.panes()
        ]
        quote = self.book.quotes["RKLB"]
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
        )

    def history(self, symbol: str, bar_size: str, range_key: str) -> list[Bar]:
        key = (symbol, bar_size, range_key)
        if key not in self._cache:
            self._cache[key] = generate_bars(symbol, bar_size, range_key)
        return self._cache[key]

    def set_symbol(self, symbol: str) -> None:
        self.ensure_quote(symbol)
        self.book.symbol = symbol
        for pane in self.book.panes:
            pane.bars = self.history(symbol, pane.bar_size, pane.range_key)
            pane.error = ""
        self._paint_depth(symbol)

    def set_pane(self, pane_id: str, bar_size: str, range_key: str) -> None:
        pane = next((item for item in self.book.panes if item.id == pane_id), None)
        if pane is None:
            raise DeskError("Unknown chart pane")
        pane.bar_size = bar_size
        pane.range_key = range_key
        pane.bars = self.history(self.book.symbol, bar_size, range_key)
        pane.error = ""
        self.store.save_pane(pane_id, bar_size, range_key)

    def apply(self, plan: Plan, ref: str) -> None:
        if plan.cancel == "all":
            self.book.orders = [order for order in self.book.orders if order.status not in WORKING]
        elif plan.cancel == "symbol":
            symbol = plan.intents[0].symbol if plan.intents else self.book.symbol
            self.book.orders = [
                order
                for order in self.book.orders
                if not (order.symbol == symbol and order.status in WORKING)
            ]
        for change in plan.modifies:
            self._modify(change)
        for index, intent in enumerate(plan.intents):
            if intent.qty < 1:
                continue
            self._place(intent, f"{ref}-{index}")
        self._drop_empty_stops()

    def modify_price(self, order_id: str, price: float) -> None:
        price = round_px(price)
        order = check_modify(self.book, order_id, price)
        if order.order_type == "STP":
            order.stop_price = price
        else:
            order.limit_price = price
        order.status = "Submitted"
        self._work_resting()

    def cancel_id(self, order_id: str) -> None:
        order = self._order(order_id)
        order.status = "Cancelled"
        self.book.orders = [item for item in self.book.orders if item.status in WORKING]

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
            "quotes": [_quote_dict(symbol, quote) for symbol, quote in self.book.quotes.items()],
            "positions": _positions(self.book),
            "account": _account(self.book),
            "bars": last_bars(self.book),
            "tape": self.book.tape,
            "depth": {"bids": self.book.depth_bids, "asks": self.book.depth_asks},
        }

    def _place(self, intent: Intent, ref: str) -> None:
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
        )
        if _marketable(order, self.book.quotes[intent.symbol]):
            self._fill(order)
        else:
            self.book.orders.append(order)

    def _fill(self, order: Order) -> None:
        quote = self.book.quotes[order.symbol]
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
            self.book.realized += (price - position.avg) * order.qty
            self.book.cash += price * order.qty
            position.qty -= order.qty
            if position.qty == 0:
                del self.book.positions[order.symbol]
        order.status = "Filled"
        self.book.fills.insert(
            0,
            Fill(datetime.now().strftime("%H:%M:%S"), order.symbol, order.side, order.qty, price),
        )
        self._cap_stops(order.symbol)

    def _work_resting(self) -> None:
        """Fill resting demo orders once the quote reaches them. Sells never exceed the long."""
        for order in list(self.book.orders):
            if order.status not in WORKING or order.qty < 1 or order.tif == "OPG":
                continue
            if not any(item is order for item in self.book.orders):
                continue
            quote = self.book.quotes.get(order.symbol)
            if quote is None:
                continue
            if order.order_type == "STP":
                hit = order.side == "SELL" and order.stop_price is not None and quote.last <= order.stop_price
            else:
                hit = _marketable(order, quote)
            if not hit:
                continue
            if order.side == "SELL":
                position = self.book.positions.get(order.symbol)
                order.qty = min(order.qty, position.qty if position else 0)
                if order.qty < 1:
                    order.status = "Cancelled"
                    continue
            self._fill(order)
        self._drop_empty_stops()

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
            if order.symbol == symbol and order.side == "SELL" and order.order_type == "STP" and order.status in WORKING:
                order.qty = min(order.qty, room)
                room -= order.qty
        self._drop_empty_stops()

    def _drop_empty_stops(self) -> None:
        self.book.orders = [
            order for order in self.book.orders if order.status in WORKING and order.qty > 0
        ]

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
        if symbol != self.book.symbol:
            return
        for pane in self.book.panes:
            if not pane.bars:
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
    return {
        "mode": mode,
        "ready": ready,
        "accountId": book.account_id,
        "symbol": book.symbol,
        "delayed": book.delayed,
        "note": book.note,
        "message": message,
        "quotes": [_quote_dict(symbol, quote) for symbol, quote in book.quotes.items()],
        "positions": _positions(book),
        "orders": [_order_dict(order) for order in book.orders if order.status in WORKING],
        "fills": [_fill_dict(fill) for fill in book.fills[:40]],
        "panes": [_pane_dict(pane) for pane in book.panes],
        "lists": book.lists,
        "account": _account(book),
        "tape": book.tape,
        "depth": {"bids": book.depth_bids, "asks": book.depth_asks},
        "depthError": book.depth_error,
        "tapeError": book.tape_error,
    }


def _quote_dict(symbol: str, quote: Quote) -> dict:
    change = quote.last - quote.prev
    pct = (change / quote.prev * 100) if quote.prev else 0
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
    }


def _primary_stop(book: Book, symbol: str) -> Order | None:
    stops = [
        order
        for order in book.orders
        if order.symbol == symbol
        and order.side == "SELL"
        and order.order_type == "STP"
        and order.status in WORKING
        and order.stop_price is not None
    ]
    if not stops:
        return None
    return max(stops, key=lambda order: (order.qty, -(order.stop_price or 0)))


def _positions(book: Book) -> list[dict]:
    rows = []
    for position in book.positions.values():
        quote = book.quotes.get(position.symbol)
        last = quote.last if quote else position.avg
        stop = _primary_stop(book, position.symbol)
        rows.append(_position_dict(book, position, last, stop))
    return rows


def _position_dict(book: Book, position: Position, last: float, stop: Order | None) -> dict:
    account = _account(book)
    net = account["netLiq"] or 1
    pnl = (last - position.avg) * position.qty
    risk = None if stop is None or stop.stop_price is None else max(0, last - stop.stop_price) * position.qty
    return {
        "symbol": position.symbol,
        "qty": position.qty,
        "avgCost": round(position.avg, 4),
        "last": last,
        "openPnl": round(pnl, 2),
        "openPnlPct": round((last - position.avg) / position.avg * 100, 2) if position.avg else 0,
        "pctAccount": round(position.qty * last / net * 100, 2),
        "stop": None if stop is None else stop.stop_price,
        "stopOrderId": None if stop is None else stop.id,
        "riskDollars": None if risk is None else round(risk, 2),
        "riskPct": None if risk is None else round(risk / net * 100, 2),
        "openR": round(pnl / book.r_dollars, 2) if book.r_dollars else 0,
        "riskR": None if risk is None or not book.r_dollars else round(risk / book.r_dollars, 2),
    }


def _account(book: Book) -> dict:
    gross = 0.0
    unrealized = 0.0
    for position in book.positions.values():
        quote = book.quotes.get(position.symbol)
        last = quote.last if quote else position.avg
        gross += position.qty * last
        unrealized += (last - position.avg) * position.qty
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


def _order_dict(order: Order) -> dict:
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
    }


def _fill_dict(fill: Fill) -> dict:
    return {
        "time": fill.time,
        "symbol": fill.symbol,
        "side": fill.side,
        "qty": fill.qty,
        "price": fill.price,
    }


def _pane_dict(pane: Pane) -> dict:
    return {
        "id": pane.id,
        "barSize": pane.bar_size,
        "range": pane.range_key,
        "bars": [bar.as_dict() for bar in pane.bars],
        "error": pane.error,
    }


def last_bars(book: Book) -> list[dict]:
    rows = []
    for pane in book.panes:
        if pane.bars:
            rows.append({"paneId": pane.id, "bar": pane.bars[-1].as_dict()})
    return rows
