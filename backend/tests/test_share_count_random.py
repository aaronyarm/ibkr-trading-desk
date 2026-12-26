"""Random days on the desk: fills told late, twice, in any order or not at all, a share list that
trails them, link blips, trades made elsewhere,
and keys pressed in between. Fakes only, and the same days every time (seeded).

What must hold:
- a market or limit sell of the desk never sells more than IB holds at that moment;
- after every key press each share that had a stop has one again, or is on its way out;
- in the end every count is certain and right, and Flatten closes each symbol exactly."""

import asyncio
import random

import pytest
from ib_async import Execution

from app import share_count
from app.book import Quote
from app.ib import client as ib_client
from tests.test_move_stop import Market, fast, order  # noqa: F401
from tests.test_share_count import blip, try_press
from tests.test_stop_check import _run, phone, quick, restart, until  # noqa: F401

SYMBOLS = ("RKLB", "NVDL")


class Day:
    def __init__(self, seed):
        self.dice = random.Random(seed)
        self.held = {symbol: self.dice.randint(5, 20) * 10 for symbol in SYMBOLS}
        orders = []
        for index, symbol in enumerate(SYMBOLS):
            base, whole = 11 + 20 * index, self.held[symbol]
            limit = self.dice.choice([0, whole // 2])
            orders.append(order(base, "SELL", whole - limit, stop=16, symbol=symbol))
            if limit:
                orders.append(order(base + 1, "SELL", limit, "LMT", symbol=symbol))
            if self.dice.random() < 0.5:
                orders += [order(base + 2, "BUY", 30, "LMT", symbol=symbol), order(base + 3, "SELL", 30, parent=base + 2, stop=15, symbol=symbol)]
        self.server = Market(self.held, orders)
        # What IB's position list says. It trails the fills, like the rows it streams.
        self.shown = dict(self.held)
        self.untold = {symbol: 0 for symbol in SYMBOLS}  # outside trades that IB's count does not show yet
        self.server._positions = self.positions
        self.server.ib.client.reqPositions = lambda: self.server._soon(self.positions)
        self.told = 0
        self.sold = {symbol: 0 for symbol in SYMBOLS}
        self.log = []

    # What the desk hears of a fill, and when.

    def later(self, call, most=0.12):
        asyncio.get_running_loop().call_later(self.dice.uniform(0, most), call)

    def positions(self):
        for symbol, shares in self.shown.items():
            self.server.row(symbol, shares)
        self.server.ib.wrapper.positionEnd()

    def change(self, symbol, shares, outside=False):
        """IB's count follows a moment later, in the order of the trades."""
        self.server.held[symbol] = self.server.held.get(symbol, 0) + shares
        self.untold[symbol] += outside
        loop = asyncio.get_running_loop()
        self.row_at = max(getattr(self, "row_at", 0), loop.time() + self.dice.uniform(0, 0.12)) + 0.001

        def show():
            self.shown[symbol] += shares
            self.untold[symbol] -= outside
            self.server.row(symbol, self.shown[symbol])

        loop.call_at(self.row_at, show)

    def fill(self, number):
        server, row = self.server, self.server.orders[(1, number)]
        item, symbol, wrapper = row["order"], row["contract"].symbol, server.ib.wrapper
        left = item.totalQuantity - row["filled"]
        # Ten or more, and trades made elsewhere one: the same size by coincidence has its own test.
        shares = left if left < 30 or self.dice.random() < 0.5 else self.dice.randint(10, int(left) - 10)
        row["filled"] += shares
        total, left = row["filled"], left - shares
        row["status"] = "Submitted" if left else "Filled"
        if not left:
            del server.orders[(1, number)]
        self.change(symbol, shares if item.action == "BUY" else -shares)
        self.told += 1
        if item.action == "SELL":
            self.sold[symbol] += shares
        execution = Execution(execId=f"f{self.told}", orderId=number, clientId=1, permId=item.permId, shares=shares, cumQty=total, price=18,
                              side="BOT" if item.action == "BUY" else "SLD", acctNumber="DU1")
        server.executions.append((row["contract"], execution))  # IB knows it at once, when it is asked
        self.log.append(("fill", number, symbol, shares))

        def status():
            now = server.orders.get((1, number))
            if now is None or now["filled"] == total:  # an older total never comes after a newer one ended
                wrapper.orderStatus(number, row["status"], total, left, 18, item.permId, item.parentId, 18, 1, "")

        for _ in range(self.dice.randint(0, 2)):
            self.later(status)
        for _ in range(self.dice.randint(0, 2)):
            self.later(lambda: wrapper.execDetails(-1, row["contract"], execution))
        if not left:
            self.later(status, 0.15)  # the end of an order is told at least once

    def fill_all(self, number):
        while (1, number) in self.server.orders:
            self.fill(number)

    def outside(self):
        """A trade in TWS, on the phone or in another program. IB tells the execution, or it does not."""
        server, symbol = self.server, self.dice.choice(SYMBOLS)
        spare = server.held.get(symbol, 0) - self.sells(symbol)
        buy = self.dice.random() < 0.6 or spare < 2
        shares = 1
        self.change(symbol, shares if buy else -shares, outside=True)
        self.told += 1
        if self.dice.random() < 0.5:
            contract = order(1, "BUY", 1, symbol=symbol)["contract"]
            server.executions.append((contract, Execution(execId=f"o{self.told}", orderId=0, clientId=0, permId=70_000 + self.told, shares=shares,
                                                          cumQty=shares, price=18, side="BOT" if buy else "SLD", acctNumber="DU1")))
        self.log.append(("outside", symbol, shares if buy else -shares))

    def mine(self, symbol, kinds):
        return [row for row in self.server.live().values() if row["contract"].symbol == symbol and row["order"].action == "SELL" and row["order"].orderType in kinds]

    def sells(self, symbol):
        return sum(row["order"].totalQuantity - row["filled"] for row in self.mine(symbol, {"MKT", "LMT", "STP"}))

    def leaving(self, symbol):
        return sum(row["order"].totalQuantity - row["filled"] for row in self.mine(symbol, {"MKT", "LMT"}))

    def covered(self, symbol):
        live = self.server.live()
        asleep = {number for (_, number), row in live.items() if row["filled"] <= 0}
        return sum(row["order"].totalQuantity - row["filled"] for row in self.mine(symbol, {"STP"}) if row["order"].parentId not in asleep)


@pytest.mark.parametrize("seed", range(60))
def test_a_random_day_never_oversells_or_leaves_shares_bare(seed, monkeypatch):
    monkeypatch.setattr(share_count, "STEADY_SECONDS", 0.25)
    monkeypatch.setattr(share_count, "STEADY_AFTER_FILL_SECONDS", 0.5)

    async def go():
        day = Day(seed)
        server, dice = day.server, day.dice
        desk, broker = await restart(server)
        for symbol in SYMBOLS:
            broker.book.quotes[symbol] = Quote(18, 18.02, 18.01, 18, 19, 17, 1000)
        too_much = []
        place = server._place

        def placed(number, contract, item):
            place(number, contract, item)
            if item.action == "SELL" and item.orderType == "MKT" and day.leaving(contract.symbol) > server.held.get(contract.symbol, 0) + day.untold[contract.symbol]:
                too_much.append((contract.symbol, item.totalQuantity, server.held.get(contract.symbol, 0)))

        server.ib.client.placeOrder = placed

        async def fresh():
            for symbol in SYMBOLS:
                broker.quote_ts[symbol] = ib_client.time.monotonic()
            broker.beat_fails = 0

        async def key():
            symbol = dice.choice(SYMBOLS)
            broker.book.symbol = symbol
            await fresh()
            before = {name: day.covered(name) + day.leaving(name) + day.sold[name] for name in SYMBOLS}
            action, more = dice.choice([("flatten", {}), ("flatten", {}), ("stop_lod", {}), ("sell_33", {}), ("buy_10", {}), ("panic", {"confirmed": True})])
            for _ in range(dice.choice([0, 0, 1, 2])):
                # Something fills while the desk is at it.
                asyncio.get_running_loop().call_later(dice.uniform(0, 0.1), some_fill)
            said = await try_press(desk, action, symbol=symbol, **more)
            await asyncio.sleep(0.2)
            day.log.append((action, symbol, said[:200]))
            for name in SYMBOLS:
                safe = day.covered(name) + day.leaving(name)
                need = min(before[name] - day.sold[name], server.held.get(name, 0))
                assert safe >= need, f"{name}: {safe} of {need} safe. {day.log[-6:]}"

        def some_fill():
            live = [number for (client, number), row in server.live().items() if client == 1 and row["order"].orderType in {"LMT", "MKT"}]
            if live:
                day.fill(dice.choice(live))

        for _ in range(7):
            step = dice.choice(["fill", "fill", "outside", "blip", "key", "key", "key", "pause"])
            if step == "fill":
                some_fill()
            elif step == "outside":
                day.outside()
            elif step == "blip":
                await blip(server, broker, dice.uniform(0, 0.05))
            elif step == "key":
                await key()
            await asyncio.sleep(dice.uniform(0, 0.05))
        assert not too_much, (too_much, day.log)

        # Quiet again: everything is told.
        await asyncio.sleep(0.3)
        assert await until(lambda: not broker.unsure(), 4), (broker.unsure(), day.log)
        for symbol in SYMBOLS:
            assert broker.counts.told(symbol) == server.held.get(symbol, 0), day.log
        for symbol in SYMBOLS:
            broker.book.symbol = symbol
            await fresh()
            if server.held.get(symbol, 0):
                said = await try_press(desk, "flatten", symbol=symbol)
                await asyncio.sleep(0.05)
                assert day.leaving(symbol) == server.held[symbol] and not day.covered(symbol), (said, day.log)
        assert not too_much, (too_much, day.log)
        # Nothing here takes a stop away for good, so no urgent alert may hide a fault. It has its own tests.
        assert "URGENT" not in phone(desk)
        # Every sell fills. Then no shares are left.
        for symbol in SYMBOLS:
            for row in day.mine(symbol, {"MKT", "LMT", "STP"}):
                day.fill_all(row["order"].orderId)
        await asyncio.sleep(0.4)
        assert await until(lambda: not broker.unsure(), 4), (broker.unsure(), day.log)
        assert not any(server.held.values()) and not broker.book.positions, day.log

    _run(go())
