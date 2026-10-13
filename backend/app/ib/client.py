"""IB Gateway adapter. placeOrder runs on the asyncio loop and is never replayed."""

from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timezone

from app.bars import Bar, ib_history_params, to_12h
from app.book import Book, Fill, Order, Pane, Position, Quote, public_state
from app.errors import DeskError
from app.hotkeys import Intent, Plan
from app.ib.session import assert_local_paper, reconnect_delay
from app.store import Store

WORKING = {"Sending", "Submitted", "PreSubmitted", "PendingSubmit", "ApiPending"}


def _num(value, fallback=None):
    if value is None:
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if math.isnan(number) or math.isinf(number):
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


class IbBroker:
    def __init__(self, store: Store, on_change):
        self.store = store
        self.on_change = on_change
        self.book = Book(
            account_size=float(store.get_setting("account_size") or 30000),
            r_dollars=float(store.get_setting("r_dollars") or 50),
            max_shares=int(float(store.get_setting("max_shares") or 10000)),
            max_notional=float(store.get_setting("max_notional") or 50000),
            account_id="",
            note="Paper",
        )
        self.book.lists = {
            name: [symbol for symbol in symbols if symbol] for name, symbols in store.lists().items()
        }
        self.book.panes = [Pane(pane_id, bar_size, range_key) for pane_id, bar_size, range_key in store.panes()]
        self.ready = False
        self.ib = None
        self.want = False
        self._trades: dict[int, object] = {}
        self._histories: dict[str, object] = {}
        self._attempt = 0
        self._delayed = False

    async def connect(self, host: str, port: int, client_id: int) -> None:
        assert_local_paper(host, port)
        from ib_async import IB

        self.ib = IB()
        self.want = True
        await asyncio.wait_for(
            self.ib.connectAsync(host, port, clientId=client_id, timeout=8, readonly=False),
            timeout=10,
        )
        self._bind()
        await self.sync()
        self.ready = True
        self._attempt = 0

    def close(self) -> None:
        self.want = False
        self.ready = False
        if self.ib is not None and self.ib.isConnected():
            self.ib.disconnect()

    def _bind(self) -> None:
        self.ib.errorEvent += self._on_error
        self.ib.disconnectedEvent += self._on_disconnect
        self.ib.orderStatusEvent += self._on_status
        self.ib.execDetailsEvent += self._on_exec
        self.ib.newOrderEvent += self._on_open

    async def sync(self) -> None:
        accounts = self.ib.managedAccounts()
        self.book.account_id = accounts[0] if accounts else ""
        self.book.positions.clear()
        for position in self.ib.positions():
            if position.contract.secType != "STK":
                continue
            qty = int(position.position)
            if qty <= 0:
                continue
            self.book.positions[position.contract.symbol] = Position(
                position.contract.symbol, qty, float(position.avgCost)
            )
            self.ensure_quote(position.contract.symbol)
        self.book.orders = []
        for trade in self.ib.openTrades():
            self._take_trade(trade)
        try:
            for item in await self.ib.accountSummaryAsync():
                self._take_summary(item.tag, item.value)
        except Exception:
            pass
        if self.book.account_id:
            try:
                pnl = self.ib.reqPnL(self.book.account_id)
                pnl.updateEvent += self._on_pnl
            except Exception:
                pass
        self.ready = True

    async def open_streams(self) -> None:
        await self.resubscribe()
        for pane in list(self.book.panes):
            await self.set_pane(pane.id, pane.bar_size, pane.range_key)

    async def resubscribe(self) -> None:
        if self.ib is None or not self.ib.isConnected():
            return
        from ib_async import Stock

        symbols = {self.book.symbol}
        for listed in self.book.lists.values():
            symbols.update(listed)
        for symbol in list(symbols)[:20]:
            self.ensure_quote(symbol)
            contract = Stock(symbol, "SMART", "USD")
            ticker = self.ib.reqMktData(contract, "", False, False)
            ticker.updateEvent += lambda ticker, symbol=symbol: self._on_ticker(symbol, ticker)
        await self._depth_and_tape(self.book.symbol)

    async def _depth_and_tape(self, symbol: str) -> None:
        from ib_async import Stock

        contract = Stock(symbol, "SMART", "USD")
        try:
            depth = self.ib.reqMktDepth(contract, numRows=5, isSmartDepth=True)
            depth.updateEvent += lambda ticker: self._on_depth(ticker)
            self.book.depth_error = ""
        except Exception as exc:
            self.book.depth_error = str(exc)
        try:
            tape = self.ib.reqTickByTickData(contract, "AllLast", 0, False)
            tape.updateEvent += lambda ticker: self._on_tape(ticker)
            self.book.tape_error = ""
        except Exception as exc:
            self.book.tape_error = str(exc)

    async def set_pane(self, pane_id: str, bar_size: str, range_key: str) -> None:
        pane = next(item for item in self.book.panes if item.id == pane_id)
        previous = self._histories.pop(pane_id, None)
        if previous is not None and self.ib is not None:
            try:
                self.ib.cancelHistoricalData(previous)
            except Exception:
                pass
        pane.bar_size = bar_size
        pane.range_key = range_key
        self.store.save_pane(pane_id, bar_size, range_key)
        try:
            bars, handle = await self._history(self.book.symbol, bar_size, range_key)
            pane.bars = bars
            pane.error = ""
            self._histories[pane_id] = handle
            if handle is not None:
                handle.updateEvent += lambda bars, has_new, pane_id=pane_id: self._on_hist(pane_id, bars)
        except Exception as exc:
            pane.bars = []
            pane.error = str(exc)

    async def _history(self, symbol: str, bar_size: str, range_key: str):
        from ib_async import Stock

        size, duration, aggregate = ib_history_params(bar_size, range_key)
        contract = Stock(symbol, "SMART", "USD")
        await self.ib.qualifyContractsAsync(contract)
        handle = await self.ib.reqHistoricalDataAsync(
            contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=size,
            whatToShow="TRADES",
            useRTH=True,
            formatDate=2,
            keepUpToDate=not aggregate,
        )
        bars = [_ib_bar(bar) for bar in handle]
        if aggregate:
            bars = to_12h(bars)[-160:]
            try:
                self.ib.cancelHistoricalData(handle)
            except Exception:
                pass
            handle = None
        return bars, handle

    async def send(self, plan: Plan) -> None:
        if self.ib is None or not self.ib.isConnected():
            self.ready = False
            raise DeskError("Orders are off until the book syncs")
        if plan.cancel == "all":
            ids = self._cancel_working(None)
            if plan.wait_cancel:
                await self._wait_cancelled(ids, 0.4)
        elif plan.cancel == "symbol":
            symbol = plan.intents[0].symbol if plan.intents else self.book.symbol
            self._cancel_working(symbol)
        for change in plan.modifies:
            self._modify(change)
        parent = 0
        intents = [intent for intent in plan.intents if intent.qty >= 1]
        for index, intent in enumerate(intents):
            nxt = intents[index + 1] if index + 1 < len(intents) else None
            hold = nxt is not None and nxt.attach
            parent = self._place(intent, parent if intent.attach else 0, transmit=not hold)

    def send_cancel(self, order_id: str) -> None:
        if self.ib is None or not self.ib.isConnected():
            self.ready = False
            raise DeskError("Orders are off until the book syncs")
        if not str(order_id).isdigit():
            raise DeskError("That order is gone")
        trade = self._trades.get(int(order_id))
        if trade is None:
            raise DeskError("That order is gone")
        self.ib.cancelOrder(trade.order)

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

    def snapshot(self, message: str) -> dict:
        return public_state(self.book, "paper", self.ready, message)

    def _place(self, intent: Intent, parent_id: int, transmit: bool = True) -> int:
        from ib_async import LimitOrder, MarketOrder, Stock, StopOrder

        contract = Stock(intent.symbol, "SMART", "USD")
        if intent.order_type == "MKT":
            order = MarketOrder(intent.side, intent.qty)
        elif intent.order_type == "LMT":
            order = LimitOrder(intent.side, intent.qty, intent.limit_price)
        elif intent.order_type == "STP":
            order = StopOrder(intent.side, intent.qty, intent.stop_price)
        else:
            raise DeskError("Unknown order type")
        order.tif = intent.tif
        order.outsideRth = intent.outside_rth
        order.orderRef = intent.label[:32]
        order.transmit = transmit
        if intent.attach and parent_id:
            order.parentId = parent_id
        trade = self.ib.placeOrder(contract, order)
        self._trades[trade.order.orderId] = trade
        self._take_trade(trade)
        return int(trade.order.orderId)

    def _cancel_working(self, symbol: str | None) -> list[int]:
        ids = []
        for trade in list(self.ib.openTrades()):
            if symbol and trade.contract.symbol != symbol:
                continue
            self.ib.cancelOrder(trade.order)
            ids.append(int(trade.order.orderId))
        return ids

    async def _wait_cancelled(self, ids: list[int], timeout: float) -> None:
        if not ids:
            return
        pending = set(ids)
        loop = asyncio.get_running_loop()
        finished = loop.create_future()

        def check(_trade=None):
            for order_id in list(pending):
                trade = self._trades.get(order_id)
                status = getattr(getattr(trade, "orderStatus", None), "status", "")
                if status in {"Cancelled", "ApiCancelled", "Filled", "Inactive"}:
                    pending.discard(order_id)
            if not pending and not finished.done():
                finished.set_result(True)

        self.ib.orderStatusEvent += check
        check()
        try:
            await asyncio.wait_for(finished, timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            self.ib.orderStatusEvent -= check

    def _modify(self, change) -> None:
        if change.qty == 0:
            trade = self._trades.get(int(change.order_id)) if str(change.order_id).isdigit() else None
            if trade is not None:
                self.ib.cancelOrder(trade.order)
            return
        if not str(change.order_id).isdigit():
            return
        trade = self._trades.get(int(change.order_id))
        if trade is None:
            return
        if change.qty is not None:
            trade.order.totalQuantity = change.qty
        if trade.order.orderType == "STP" and change.stop_price is not None:
            trade.order.auxPrice = change.stop_price
        elif trade.order.orderType == "LMT" and change.limit_price is not None:
            trade.order.lmtPrice = change.limit_price
        self.ib.placeOrder(trade.contract, trade.order)

    def _take_trade(self, trade) -> None:
        contract = trade.contract
        if getattr(contract, "secType", "STK") not in {"STK", None}:
            return
        status = trade.orderStatus.status or "Submitted"
        if status in {"Filled", "Cancelled", "ApiCancelled", "Inactive"}:
            self.book.orders = [order for order in self.book.orders if order.id != str(trade.order.orderId)]
            self._trades[trade.order.orderId] = trade
            return
        order = Order(
            id=str(trade.order.orderId),
            symbol=contract.symbol,
            side=trade.order.action,
            qty=int(float(trade.order.totalQuantity)),
            order_type=trade.order.orderType,
            limit_price=_num(trade.order.lmtPrice),
            stop_price=_num(trade.order.auxPrice) if trade.order.orderType == "STP" else None,
            status=status,
            tif=trade.order.tif or "DAY",
            ref=trade.order.orderRef or "",
            label=trade.order.orderRef or "",
        )
        self.book.orders = [item for item in self.book.orders if item.id != order.id]
        self.book.orders.append(order)
        self._trades[trade.order.orderId] = trade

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

    def _on_pnl(self, pnl) -> None:
        number = _num(getattr(pnl, "dailyPnL", None))
        if number is None:
            return
        self.book.day_override = number
        self.on_change()

    def _on_status(self, trade) -> None:
        self._take_trade(trade)
        self.on_change()

    def _on_open(self, trade) -> None:
        self._take_trade(trade)
        self.on_change()

    def _on_exec(self, trade, fill) -> None:
        execution = fill.execution
        self.book.fills.insert(
            0,
            Fill(
                datetime.now().strftime("%H:%M:%S"),
                execution.symbol or trade.contract.symbol,
                execution.side if execution.side in {"BUY", "SELL"} else trade.order.action,
                int(float(execution.shares)),
                float(execution.price),
            ),
        )
        self.book.fills = self.book.fills[:40]
        self._take_trade(trade)
        self.on_change()

    def _on_ticker(self, symbol: str, ticker) -> None:
        quote = self.book.quotes.setdefault(symbol, Quote(0, 0, 0, 0, 0, 0, 0))
        last = _num(ticker.last, None) or _num(ticker.marketPrice(), None)
        if last:
            quote.last = last
        bid = _num(ticker.bid, None)
        ask = _num(ticker.ask, None)
        if bid and bid > 0:
            quote.bid = bid
        if ask and ask > 0:
            quote.ask = ask
        close = _num(ticker.close, None)
        if close and close > 0:
            quote.prev = close
        high = _num(ticker.high, None)
        low = _num(ticker.low, None)
        if high:
            quote.high = high
        if low:
            quote.low = low
        volume = _num(ticker.volume, None)
        if volume:
            quote.volume = int(volume)
        self.on_change()

    def _on_depth(self, ticker) -> None:
        self.book.depth_bids = [
            {"price": level.price, "size": level.size}
            for level in (ticker.domBids or [])[:10]
        ]
        self.book.depth_asks = [
            {"price": level.price, "size": level.size}
            for level in (ticker.domAsks or [])[:10]
        ]
        self.on_change()

    def _on_tape(self, ticker) -> None:
        ticks = list(getattr(ticker, "tickByTicks", []) or [])[-40:]
        rows = []
        for tick in ticks:
            price = _num(getattr(tick, "price", None))
            size = _num(getattr(tick, "size", None), 0)
            if price is None:
                continue
            stamp = getattr(tick, "time", None)
            if isinstance(stamp, datetime):
                text = stamp.strftime("%H:%M:%S")
            else:
                text = datetime.now().strftime("%H:%M:%S")
            rows.append({"time": text, "price": price, "size": int(size or 0), "side": "buy"})
        if rows:
            self.book.tape = list(reversed(rows))
            self.on_change()

    def _on_hist(self, pane_id: str, bars) -> None:
        pane = next((item for item in self.book.panes if item.id == pane_id), None)
        if pane is None:
            return
        pane.bars = [_ib_bar(bar) for bar in bars]
        self.on_change()

    def _on_error(self, *args) -> None:
        code = args[1] if len(args) > 1 else 0
        message = args[2] if len(args) > 2 else ""
        text = f"{code}: {message}"
        if code in {354, 10089, 10167} and not self._delayed:
            self._delayed = True
            self.book.delayed = True
            try:
                self.ib.reqMarketDataType(3)
            except Exception:
                pass
            self.book.note = "Delayed quotes. " + text
        if code in {2104, 2106, 2158}:
            return
        if code in {1100, 2110}:
            self.ready = False
            self.book.note = "Gateway connection lost. Orders are off."
        if code == 1102:
            loop = asyncio.get_running_loop()
            loop.create_task(self._restore())
        if code in {354, 10089, 10167, 2152}:
            self.book.depth_error = text
            self.book.tape_error = text
        self.on_change()

    async def _restore(self) -> None:
        try:
            await self.sync()
            self.book.note = "Paper"
        except Exception as exc:
            self.ready = False
            self.book.note = f"Sync failed. {exc}"
        self.on_change()

    def _on_disconnect(self) -> None:
        self.ready = False
        self.book.note = "Gateway disconnected. Orders are off until it syncs again."
        self.on_change()
        if self.want:
            loop = asyncio.get_running_loop()
            loop.create_task(self._reconnect())

    async def _reconnect(self) -> None:
        self._attempt += 1
        await asyncio.sleep(reconnect_delay(self._attempt))
        if not self.want:
            return
        try:
            await self.ib.connectAsync(self.ib.client.host, self.ib.client.port, clientId=self.ib.client.clientId)
            await self.sync()
            await self.open_streams()
            self.book.note = "Paper"
        except Exception:
            if self.want:
                asyncio.get_running_loop().create_task(self._reconnect())


def _ib_bar(bar) -> Bar:
    return Bar(
        time=_unix(bar.date),
        open=float(bar.open),
        high=float(bar.high),
        low=float(bar.low),
        close=float(bar.close),
        volume=int(bar.volume),
    )
