"""The desk's warnings: they may warn, ask, or block buys and "All". They never touch an order themselves."""

import ast
import asyncio
import itertools
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import caution, macros
from app import desk as desk_module
from app.book import Order, Position, Quote
from app.desk import HOLDINGS_WARNING, Desk
from app.errors import DeskError, NeedsCheck
from app.ib.client import IbBroker
from app.store import Store
from tests.test_review_fixes import _FakeIB


def _run(coro):
    return asyncio.run(coro)


class _IB(_FakeIB):
    """Answers cancels at once and keeps a list of every call that touches an order, in order."""

    def __init__(self, broker, held):
        super().__init__()
        self.broker, self.held, self.calls, self.trades = broker, held, [], []

    def openTrades(self):
        return [trade for trade in self.trades if trade.orderStatus.status != "Cancelled"]

    def add(self, number, symbol, side, qty, kind, price=0.0, status="Submitted"):
        order = SimpleNamespace(orderId=number, action=side, totalQuantity=qty, orderType=kind, lmtPrice=price, auxPrice=price,
                                tif="GTC", orderRef="", parentId=0, clientId=1)
        trade = SimpleNamespace(order=order, contract=SimpleNamespace(symbol=symbol, secType="STK"),
                                orderStatus=SimpleNamespace(status=status, filled=0, remaining=qty, avgFillPrice=0, whyHeld=""))
        self.trades.append(trade)
        self.broker._take_trade(trade)
        return trade

    def placeOrder(self, contract, order):
        self.calls.append(("place", contract.symbol, order.action, float(order.totalQuantity), order.orderType))
        trade = super().placeOrder(contract, order)
        old = next((item for item in self.trades if item.order.orderId == order.orderId), None)
        if old is not None:
            return old
        trade.orderStatus = SimpleNamespace(status="PreSubmitted", filled=0, remaining=order.totalQuantity, avgFillPrice=0, whyHeld="")
        self.trades.append(trade)
        return trade

    def cancelOrder(self, order):
        self.calls.append(("cancel", order.orderId))
        trade = next(item for item in self.trades if item.order.orderId == order.orderId)
        trade.orderStatus.status = "Cancelled"
        self.broker._take_trade(trade)

    def reqGlobalCancel(self):
        self.calls.append(("cancel everything",))

    async def reqPositionsAsync(self):
        return [SimpleNamespace(account="DU1", contract=SimpleNamespace(symbol=symbol, secType="STK", conId=1, currency="USD"), position=qty, avgCost=17.0)
                for symbol, qty in self.held.items()]


def _desk(held=None, synced=False):
    held = {"RKLB": 100} if held is None else held
    desk = Desk()
    broker = IbBroker(Store(), lambda: None)
    broker.ib = _IB(broker, held)
    broker.ready = True
    broker.book.symbol, broker.book.account_id = "RKLB", "DU1"
    broker.syncs = 1 if synced else 0
    for symbol in ("RKLB", "NVDL"):
        broker.book.quotes[symbol] = Quote(18.41, 18.43, 18.42, 18.3, 19, 17, 1000)
        broker.quote_ts[symbol] = time.monotonic()
    for symbol, qty in held.items():
        broker.book.positions[symbol] = Position(symbol, qty, 17.0)
    desk.ib, desk.mode = broker, "paper"
    return desk, broker.ib


def _key(action, number, **extra):
    return {"type": "order", "id": f"k{number}", "action": action, **extra}


BUY = {"type": "manual", "side": "BUY", "qty": 5, "orderType": "LMT", "price": 18.0}


# ── "All" is off ────────────────────────────────────────────────────────────


def test_all_at_the_bid_is_off_and_points_to_flatten():
    async def go():
        desk, ib = _desk()
        ib.add(11, "RKLB", "SELL", 100, "STP", 16.0)
        with pytest.raises(DeskError, match="Use Flatten"):
            await desk.submit(_key("sell_100", 1))
        assert "Use Flatten" in (await desk.preview({"kind": "order", "action": "sell_100"}))["message"]
        item = macros.check_macro({"name": "Out", "steps": [{"do": "cancel_entries"}, {"do": "sell", "pct": 100}]})
        with pytest.raises(DeskError, match="Use Flatten"):
            await desk.run_macro(item, "m")
        assert ib.calls == []

    _run(go())


# ── A second exit or stop key asks first ────────────────────────────────────


@pytest.mark.parametrize("first,second", [("flatten", "flatten"), ("sell_50", "flatten"), ("stop_lod", "sell_33"), ("sell_33", "stop_lod")])
def test_another_exit_or_stop_key_within_ten_seconds_asks_first(first, second):
    async def go():
        desk, ib = _desk()
        await desk.submit(_key(first, 1))
        calls = list(ib.calls)
        desk.ib.book.orders.clear()  # the first one is finished: only the time is left to ask about
        with pytest.raises(NeedsCheck, match="Check your shares and orders in IBKR") as asked:
            await desk.submit(_key(second, 2))
        assert asked.value.symbols == ["RKLB"] and ib.calls == calls
        ack = await desk.submit(_key(second, 3, checked=["RKLB"]))
        assert ack["ok"] and len(ib.calls) > len(calls)

    _run(go())


def test_after_ten_seconds_a_finished_exit_is_not_asked_about(monkeypatch):
    async def go():
        desk, ib = _desk()
        await desk.submit(_key("flatten", 1))
        desk.ib.book.orders.clear()
        clock = time.monotonic()
        monkeypatch.setattr(desk_module.time, "monotonic", lambda: clock + 9)
        with pytest.raises(NeedsCheck):
            await desk.submit(_key("flatten", 2))
        monkeypatch.setattr(desk_module.time, "monotonic", lambda: clock + 11)
        assert (await desk.submit(_key("flatten", 3)))["ok"]

    _run(go())


@pytest.mark.parametrize("order", [("SELL", 40, "LMT", 19.0, "Submitted"), ("SELL", 100, "MKT", 0.0, "PreSubmitted"),
                                   ("SELL", 100, "STP", 16.0, "PendingCancel"), ("SELL", 100, "STP", 16.0, "PendingSubmit")])
def test_an_unfinished_exit_asks_however_old_it_is(order):
    side, qty, kind, price, status = order
    desk, ib = _desk()
    ib.add(12, "RKLB", side, qty, kind, price, status)
    with pytest.raises(NeedsCheck, match="is not finished"):
        _run(desk.submit(_key("flatten", 1)))
    assert ib.calls == []


def test_a_resting_stop_another_symbol_and_buys_are_not_asked_about():
    async def go():
        desk, ib = _desk({"RKLB": 100, "NVDL": 50})
        ib.add(11, "RKLB", "SELL", 100, "STP", 16.0)
        ib.add(12, "NVDL", "SELL", 50, "LMT", 19.0)
        assert (await desk.submit(_key("flatten", 1)))["ok"]
        desk.ib.book.symbol = "NVDL"
        desk.ib.book.orders.clear()
        assert (await desk.submit(_key("flatten", 2)))["ok"]
        desk.ib.book.orders.clear()
        assert (await desk.submit({**BUY, "id": "b"}))["ok"]

    _run(go())


def test_an_exit_that_failed_halfway_is_asked_about_too():
    async def go():
        desk, ib = _desk()

        async def fail(_plan):
            raise DeskError("IB has not confirmed the old orders are cancelled")

        real, desk.ib.send = desk.ib.send, fail
        with pytest.raises(DeskError, match="not confirmed"):
            await desk.submit(_key("flatten", 1))
        desk.ib.send = real
        with pytest.raises(NeedsCheck):
            await desk.submit(_key("flatten", 2))

    _run(go())


def test_close_all_asks_once_and_names_every_symbol():
    async def go():
        desk, ib = _desk({"RKLB": 100, "NVDL": 50})
        ib.add(12, "RKLB", "SELL", 40, "LMT", 19.0)
        ib.add(13, "NVDL", "SELL", 50, "LMT", 19.0)
        assert set(desk.state()["exitChecks"]) == {"RKLB", "NVDL"}
        with pytest.raises(NeedsCheck) as asked:
            await desk.submit(_key("panic", 1, confirmed=True))
        assert sorted(asked.value.symbols) == ["NVDL", "RKLB"] and "RKLB" in asked.value.message and "NVDL" in asked.value.message
        assert ib.calls == []
        # The page's own Close all box already names them, so one confirm is enough.
        await desk.submit(_key("panic", 2, confirmed=True, checked=["RKLB", "NVDL"]))
        assert {call[1] for call in ib.calls if call[0] == "place"} == {"RKLB", "NVDL"}

    _run(go())


def test_a_custom_button_is_asked_about_once_not_between_its_steps():
    async def go():
        desk, ib = _desk()
        item = macros.check_macro({"name": "Third", "steps": [{"do": "sell", "pct": 33}, {"do": "stop", "at": "lod"}]})
        await desk.run_macro(item, "m1")
        desk.ib.book.orders.clear()
        calls = list(ib.calls)
        with pytest.raises(NeedsCheck):
            await desk.run_macro(item, "m2", {})
        assert ib.calls == calls
        await desk.run_macro(item, "m3", {"checked": ["RKLB"]})
        assert len(ib.calls) > len(calls)

    _run(go())


def test_only_the_desk_itself_can_skip_the_question_and_the_page_is_told_what_to_ask(monkeypatch):
    async def go():
        from app import main

        desk, ib = _desk()
        monkeypatch.setattr(main, "desk", desk)
        ib.add(12, "RKLB", "SELL", 40, "LMT", 19.0)
        for forged in (True, "AUTO", {}, 1):
            ack = await main._handle(json.loads(json.dumps(_key("flatten", str(forged), _auto=forged))))
            assert ack["ok"] is False and ack["check"] == ["RKLB"]
        assert ib.calls == []
        # An alert's button has nobody to ask, so it runs.
        item = macros.check_macro({"name": "Out", "steps": [{"do": "flatten"}]})
        await desk.run_macro(item, "a", {"_auto": caution.AUTO})
        assert ("place", "RKLB", "SELL", 100.0, "MKT") in ib.calls

    _run(go())


# ── One buy at a time per symbol ────────────────────────────────────────────


def test_a_buy_waits_while_another_buy_is_open_on_the_symbol():
    async def go():
        desk, ib = _desk()
        old = ib.add(12, "RKLB", "BUY", 10, "LMT", 17.5)
        for message in ({**BUY, "id": "b1"}, _key("buy_10", 2)):
            with pytest.raises(DeskError, match="BUY 10 LMT @ 17.5 is still open"):
                await desk.submit(message)
        assert "still open" in (await desk.preview({"kind": "order", "action": "buy_10"}))["message"]
        assert ib.calls == []
        desk.ib.book.symbol = "NVDL"
        assert (await desk.submit({**BUY, "id": "b3"}))["ok"]
        old.orderStatus.status = "Cancelled"
        desk.ib._take_trade(old)
        desk.ib.book.symbol = "RKLB"
        assert (await desk.submit({**BUY, "id": "b4"}))["ok"]

    _run(go())


# ── Holdings are confirmed after every sync ─────────────────────────────────


def test_buys_wait_for_the_holdings_after_a_start_and_after_each_reconnect():
    async def go():
        desk, ib = _desk(synced=True)
        assert desk.state()["holdingsCheck"] is True
        with pytest.raises(DeskError, match="Buys are off until you confirm"):
            await desk.submit({**BUY, "id": "b1"})
        assert "Buys are off" in (await desk.preview({"kind": "order", "action": "buy_10"}))["message"]
        ack = await desk.submit(_key("sell_50", 1))
        assert ack["ok"] and ack["warning"] == HOLDINGS_WARNING
        calls = list(ib.calls)
        for wrong in (None, {}, {"RKLB": 99}, {"RKLB": 100, "NVDL": 1}):
            desk.reconcile = {"items": []}
            with pytest.raises(DeskError, match="holdings changed"):
                await desk.control({"type": "holdingsOk", "positions": wrong})
            assert desk.reconcile is not None
        await desk.control({"type": "holdingsOk", "positions": {"RKLB": 100}})
        assert desk.reconcile is None
        assert desk.state()["holdingsCheck"] is False and ib.calls == calls
        assert (await desk.submit({**BUY, "id": "b2"}))["ok"]
        desk.ib.syncs += 1
        desk.ib.book.orders.clear()
        with pytest.raises(DeskError, match="Buys are off until you confirm"):
            await desk.submit({**BUY, "id": "b3"})

    _run(go())


def test_moving_a_buy_up_waits_for_the_holdings_too():
    desk, ib = _desk(synced=True)
    ib.add(12, "RKLB", "BUY", 10, "LMT", 17.5)
    with pytest.raises(DeskError, match="Buys are off"):
        _run(desk.submit({"type": "modify", "id": "m", "orderId": "12", "price": 18.0}))
    assert ib.calls == []


def test_every_real_sync_counts():
    async def go():
        desk, ib = _desk()
        ib.managedAccounts = lambda: ["DU1"]
        ib.positions = ib.accountValues = lambda: []
        ib.fills = lambda: []
        ib.reqPnL = lambda _account: None

        async def summary():
            return []

        ib.accountSummaryAsync = summary
        await desk.ib.sync()
        await desk.ib.sync()
        assert desk.ib.syncs == 2 and desk.state()["holdingsCheck"] is True

    _run(go())


# ── Stops that are missing or do not match ──────────────────────────────────


def _alerts(desk):
    return [text for text in desk.alerts.queue]


def test_a_missing_or_short_stop_is_told_after_ten_seconds_on_the_page_and_telegram():
    desk, ib = _desk()
    ib.add(11, "RKLB", "SELL", 60, "STP", 16.0)
    desk.watch_once(100.0)
    desk.watch_once(109.0)
    assert not _alerts(desk) and desk.state()["stopAlerts"] == []
    desk.watch_once(110.0)
    desk.watch_once(200.0)
    assert _alerts(desk) == ["Desk · RKLB: 40 of 100 shares held have NO protective stop."]
    assert desk.state()["stopAlerts"] == ["RKLB: 40 of 100 shares have no stop."]
    ib.add(12, "RKLB", "SELL", 40, "STP", 16.0)
    desk.watch_once(205.0)
    assert desk.state()["stopAlerts"] == [] and "protected again" in _alerts(desk)[-1]
    assert ib.calls == []


@pytest.mark.parametrize("held", [40, 0])
def test_stops_for_more_shares_than_held_are_told_after_ten_seconds(held):
    desk, ib = _desk({"RKLB": held} if held else {})
    ib.add(11, "RKLB", "SELL", 100, "STP", 16.0)
    desk.watch_once(100.0)
    desk.watch_once(109.0)
    assert not _alerts(desk)
    desk.watch_once(110.0)
    desk.watch_once(120.0)
    [text] = _alerts(desk)
    assert f"stops are for 100 shares but you hold {held}" in text and "sell you short" in text
    assert len(desk.state()["stopAlerts"]) == 1
    desk.ib.book.positions["RKLB"] = Position("RKLB", 100, 17.0)
    desk.watch_once(125.0)
    assert desk.state()["stopAlerts"] == [] and ib.calls == []


def test_no_all_clear_when_the_position_went_short():
    desk, ib = _desk({"RKLB": 40})
    ib.add(11, "RKLB", "SELL", 100, "STP", 16.0)
    desk.watch_once(100.0)
    desk.watch_once(110.0)
    desk.ib.book.positions["RKLB"] = Position("RKLB", -60, 17.0)
    desk.watch_once(115.0)
    assert not any("no longer cover more" in text for text in _alerts(desk))


def test_long_term_holdings_are_skipped():
    desk, ib = _desk({"RKLB": 40, "NVDL": 10})
    desk.core = {"RKLB", "NVDL"}
    ib.add(11, "RKLB", "SELL", 100, "STP", 16.0)
    desk.watch_once(100.0)
    desk.watch_once(200.0)
    assert not _alerts(desk) and desk.state()["stopAlerts"] == []


# ── The hard rule ───────────────────────────────────────────────────────────


def test_the_caution_code_never_sees_the_broker():
    tree = ast.parse(Path(caution.__file__).read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported == {"__future__", "app.book"}
    called = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not called & {"send", "submit", "apply", "send_cancel", "cancel_id", "cancelOrder", "placeOrder", "reqGlobalCancel", "_modify", "_place"}


def _scene(old_exit, unconfirmed, open_buy, bad_stop):
    desk, ib = _desk({"RKLB": 100, "NVDL": 50}, synced=unconfirmed)
    if old_exit:
        desk.exits.mark("paper", ["RKLB", "NVDL"], time.monotonic())
        ib.add(21, "RKLB", "SELL", 40, "LMT", 19.0)
    if open_buy:
        ib.add(22, "RKLB", "BUY", 10, "LMT", 17.5)
    ib.add(23, "RKLB", "SELL", 30 if bad_stop else 100, "STP", 16.0)
    return desk, ib


@pytest.mark.parametrize("action", ["flatten", "panic"])
@pytest.mark.parametrize("scene", list(itertools.product([False, True], repeat=4)))
def test_hard_rule_getting_out_always_works_and_the_warnings_change_no_order(action, scene, monkeypatch):
    """In every mix of warnings: watching, warning, asking and confirming touch no order at all. Flatten and
    Close all go out after at most one confirm, with exactly the orders they send without the warnings."""

    async def go():
        desk, ib = _scene(*scene)
        now = 100.0
        for _ in range(4):
            desk.watch_once(now)
            desk.state()
            now += 10
        message = _key(action, 1, confirmed=True) if action == "panic" else _key(action, 1)
        asked = 0
        try:
            await desk.submit(message)
        except NeedsCheck as exc:
            asked = 1
            assert ib.calls == [], "asking must not touch an order"
            if scene[1]:
                await desk.control({"type": "holdingsOk", "positions": {"RKLB": 100, "NVDL": 50}})
            assert ib.calls == [], "confirming holdings must not touch an order"
            await desk.submit({**message, "id": "k2", "checked": exc.symbols})
        assert asked == int(scene[0])

        plain, plain_ib = _scene(*scene)
        monkeypatch.setattr(plain, "_ask_first", lambda *args: None)
        monkeypatch.setattr(plain, "_holdings_unconfirmed", lambda: False)
        await plain.submit({**message, "id": "p1"})
        assert ib.calls == plain_ib.calls and any(call[0] == "place" and call[2] == "SELL" for call in ib.calls)

    _run(go())


def test_hard_rule_a_blocked_buy_or_all_touches_no_order():
    async def go():
        for scene in itertools.product([False, True], repeat=4):
            desk, ib = _scene(*scene)
            blocked = [_key("sell_100", 1)]
            if scene[1] or scene[2]:
                blocked += [{**BUY, "id": "b"}, _key("buy_10", 2)]
            for message in blocked:
                with pytest.raises(DeskError):
                    await desk.submit(message)
            assert ib.calls == []

    _run(go())


def test_hard_rule_works_in_the_demo_book_too():
    async def go():
        desk = Desk()
        await desk.submit(_key("sell_50", 1))
        with pytest.raises(NeedsCheck):
            await desk.submit(_key("flatten", 2))
        await desk.submit(_key("flatten", 3, checked=["RKLB"]))
        assert "RKLB" not in desk.fake.book.positions

    _run(go())
