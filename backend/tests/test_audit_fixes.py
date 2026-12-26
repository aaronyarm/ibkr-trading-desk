"""Fixes from the IBKR API audit: stop lifetime, adds, data checks, rejects, rounding, debounce, timing, kill switch."""

from contextlib import nullcontext
import pytest

from app.hotkeys import View, build_plan


def _view(**extra):
    base = dict(symbol="RKLB", qty=100, avg=17.0, bid=18.40, ask=18.42, last=18.41, high=19.0, low=17.5,
                account_size=30_000, r_dollars=100, or_high_1=19.5)
    base.update(extra)
    return View(**base)


@pytest.mark.parametrize(
    "action,price",
    [("buy_100_lod", None), ("buy_orh_1", None), ("buy_10", None), ("freeroll", 18.0), ("test_open", 17.9)],
)
def test_every_attached_stop_lives_past_the_close(action, price):
    plan = build_plan(_view(), action, price, None)
    stops = [intent for intent in plan.intents if intent.attach]
    assert stops, action
    assert all(intent.tif == "GTC" for intent in stops), action


# Fix 3: an add keeps the held long protected even if the entry never fills.


def test_add_to_a_held_long_gives_the_old_shares_their_own_stop():
    plan = build_plan(_view(qty=100), "buy_100_lod", None, None)
    alone = [intent for intent in plan.intents if intent.side == "SELL" and not intent.attach]
    child = [intent for intent in plan.intents if intent.side == "SELL" and intent.attach]
    buy = next(intent for intent in plan.intents if intent.side == "BUY")
    assert plan.intents[0] is alone[0], "the held long is protected before the entry goes out"
    assert alone[0].qty == 100 and alone[0].tif == "GTC"
    assert child[0].qty == buy.qty
    assert alone[0].stop_price == child[0].stop_price


def test_entry_from_flat_has_only_the_attached_stop():
    plan = build_plan(_view(qty=0, avg=0), "buy_100_lod", None, None)
    sells = [intent for intent in plan.intents if intent.side == "SELL"]
    assert len(sells) == 1 and sells[0].attach


def _two_stops_desk():
    from app.book import Order, Position, Quote
    from app.desk import Desk

    desk = Desk()
    book = desk.fake.book
    book.symbol = "RKLB"
    book.quotes["RKLB"] = Quote(18.41, 18.43, 18.42, 18.3, 19, 17, 1000)
    book.positions["RKLB"] = Position("RKLB", 150, 17.8)
    book.orders = [
        Order(id="1", symbol="RKLB", side="SELL", qty=100, order_type="STP", limit_price=None, stop_price=17.5, status="Submitted", tif="GTC"),
        Order(id="2", symbol="RKLB", side="SELL", qty=50, order_type="STP", limit_price=None, stop_price=17.5, status="Submitted", tif="GTC"),
        Order(id="3", symbol="RKLB", side="SELL", qty=10, order_type="STP", limit_price=None, stop_price=16.0, status="Submitted", tif="GTC"),
    ]
    return desk, book


def test_dragging_a_stop_moves_its_twin_at_the_same_price():
    from app.book import plan_moves

    _, book = _two_stops_desk()
    moves = plan_moves(book, "1", 18.0)
    assert sorted((move.order_id, move.stop_price) for move in moves) == [("1", 18.0), ("2", 18.0)]


def test_trail_raises_every_stop_on_the_symbol(monkeypatch):
    import asyncio

    from app import desk as desk_module
    from app.trail import Trail

    desk, book = _two_stops_desk()
    sent = []

    class _IB:
        ready = True
        def __init__(self, book):
            self.book = book
        def exit_first(self, _symbols):
            return nullcontext()

        async def send(self, plan):
            sent.append(plan)

    desk.ib = _IB(book)
    desk.mode = "paper"
    desk.trails = {"RKLB": Trail("RKLB", "ema", 10, 1.0, "ema")}
    monkeypatch.setattr(desk_module, "trail_level", lambda *args: 18.0)
    monkeypatch.setattr(desk, "push_book", lambda: asyncio.sleep(0))
    asyncio.run(desk.trail_once())
    moved = sorted((m.order_id, m.stop_price) for plan in sent for m in plan.modifies)
    assert moved == [("1", 18.0), ("2", 18.0), ("3", 18.0)]


# Fix 4: entries need live, fresh quotes in every session, not only 9:30-16:00.


def test_entry_check_blocks_delayed_frozen_and_stale_quotes():
    from datetime import datetime

    from app.bars import NY
    from app.health import entry_check, extended_hours

    premarket = datetime(2026, 10, 16, 8, 0, tzinfo=NY)
    night = datetime(2026, 10, 16, 21, 0, tzinfo=NY)
    assert extended_hours(premarket) and not extended_hours(night)
    assert entry_check(1, 2.0, 15, extended_hours(premarket)) == ""
    assert "delayed" in entry_check(3, 1.0, 15, True)
    assert "frozen" in entry_check(2, 1.0, 15, True)
    assert "20 s old" in entry_check(1, 20.0, 15, True)
    assert "no quote" in entry_check(1, None, 15, True)
    # Outside 4:00-20:00 nothing trades, so age is not judged; delayed still is.
    assert entry_check(1, 500.0, 15, extended_hours(night)) == ""
    assert "delayed" in entry_check(3, 1.0, 15, False)


def _health_desk(monkeypatch, data_type=1, age=1.0):
    from app.book import Book
    from app.desk import Desk

    desk = Desk()
    book = Book(symbol="RKLB")
    desk.ib = type("IB", (), {"book": book, "data_type": {"RKLB": data_type}, "quote_age": lambda self, s: age})()
    desk.mode = "paper"
    monkeypatch.setattr(desk, "health", lambda: {"ok": True, "reason": ""})
    monkeypatch.setattr(desk, "_link_problem", lambda: "")
    monkeypatch.setattr("app.desk.extended_hours", lambda now=None: True)
    return desk


def _buy_plan():
    from app.hotkeys import Intent, Plan

    return Plan(intents=[Intent("RKLB", "BUY", 10, "LMT", limit_price=18.4)])


def _sell_plan():
    from app.hotkeys import Intent, Plan

    return Plan(intents=[Intent("RKLB", "SELL", 10, "LMT", limit_price=18.3)])


def test_delayed_quotes_block_entries_but_never_exits(monkeypatch):
    from app.errors import DeskError

    desk = _health_desk(monkeypatch, data_type=3)
    with pytest.raises(DeskError, match="delayed"):
        desk._enforce_health(_buy_plan())
    desk._enforce_health(_sell_plan())


def test_stale_premarket_quote_blocks_an_entry_at_the_set_age(monkeypatch):
    from app.errors import DeskError

    desk = _health_desk(monkeypatch, age=8.0)
    desk._enforce_health(_buy_plan())
    desk.store.set_setting("stale_seconds", "5")
    with pytest.raises(DeskError, match="8 s old"):
        desk._enforce_health(_buy_plan())


# Fix 7: the double-press window is a setting; 0 turns it off.


def test_double_press_window_follows_the_setting():
    import time

    from app.desk import Desk
    from app.errors import DeskError

    desk = Desk()
    plan = _buy_plan()
    desk._last_buy = (desk._enforce_repeat(plan), time.monotonic() - 3)
    desk._enforce_repeat(plan)  # 3 s ago passes the 2 s default
    desk.store.set_setting("repeat_seconds", "5")
    with pytest.raises(DeskError, match="moment ago"):
        desk._enforce_repeat(plan)
    desk.store.set_setting("repeat_seconds", "0")
    desk._last_buy = (desk._last_buy[0], time.monotonic())
    desk._enforce_repeat(plan)


def test_new_settings_are_editable_and_checked():
    import asyncio

    from app.desk import Desk
    from app.errors import DeskError

    desk = Desk()
    asyncio.run(desk.update_settings({"staleSeconds": 5, "repeatSeconds": 1}))
    assert desk.state()["settings"]["staleSeconds"] == 5
    assert desk.state()["settings"]["repeatSeconds"] == 1
    with pytest.raises(DeskError):
        asyncio.run(desk.update_settings({"staleSeconds": 0}))


def test_ib_records_each_symbols_data_type_and_asks_for_live():
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    asked = []
    broker.ib = SimpleNamespace(reqMarketDataType=asked.append)
    broker._backfill = lambda symbol: None
    nan = float("nan")
    ticker = SimpleNamespace(last=18.4, bid=18.39, ask=18.41, close=18.0, high=19.0, low=17.5, volume=1000,
                             open=18.1, halted=nan, marketDataType=3, marketPrice=lambda: 18.4)
    broker._on_ticker("RKLB", ticker)
    assert broker.data_type["RKLB"] == 3

    async def nothing(*args, **kwargs):
        return None

    import asyncio

    broker.resubscribe = nothing
    broker.reload_panes = nothing
    broker.load_daily = lambda symbols: None
    asyncio.run(broker.open_streams())
    assert asked == [1]


# Fix 5: rejections are loud.


def _reject_broker():
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    broker._trades[7] = SimpleNamespace(contract=SimpleNamespace(symbol="RKLB"), order=SimpleNamespace(orderId=7))
    events = []
    broker.events = lambda kind, symbol, ref, **data: events.append((kind, symbol, ref, data))
    return broker, events


@pytest.mark.parametrize(
    "code,words",
    [(110, "not on a valid price tick"), (201, "IB rejected the order"), (103, "Duplicate order id")],
)
def test_order_reject_is_raised_with_plain_words(code, words):
    broker, events = _reject_broker()
    broker._on_error(7, code, "raw IB text", None)
    assert events and events[0][0] == "reject" and events[0][1] == "RKLB"
    assert words in events[0][3]["status"] and "raw IB text" in events[0][3]["status"]
    assert events[0][3]["code"] == code


def test_a_normal_cancel_confirmation_is_not_a_reject():
    broker, events = _reject_broker()
    broker._on_error(7, 202, "Order Canceled - reason:", None)
    assert events == []


def test_desk_sends_a_reject_to_telegram_and_the_log():
    from app.desk import Desk

    desk = Desk()
    desk.mode = "paper"
    sent = []
    desk.alerts.notify = lambda text, **kw: sent.append((text, kw.get("category")))
    desk._broker_event("reject", "RKLB", "7", status="IB rejected the order (201: margin)", code=201)
    assert sent == [("Order rejected · RKLB · IB rejected the order (201: margin)", "rejects")]
    desk.audit.flush()
    kinds = [row[0] for row in desk.store.conn.execute("select kind from audit").fetchall()]
    assert "reject" in kinds


# Fix 6: prices land on a valid tick, rounded the safe way, with no float artifacts.


def test_directional_rounding_on_the_tick():
    from app.hotkeys import round_down, round_up

    assert round_up(12.341) == 12.35
    assert round_down(12.349) == 12.34
    assert round_down(12.34 - 0.01) == 12.33  # 12.329999999999998 in float
    assert round_up(0.1 + 0.2) == 0.3  # 0.30000000000000004 in float
    assert round_up(0.51234) == 0.5124 and round_down(0.51236) == 0.5123
    assert round_up(18.42) == 18.42 and round_down(18.42) == 18.42


def test_entry_limit_rounds_up_and_stop_rounds_down():
    plan = build_plan(_view(qty=0, avg=0, ask=18.4212, low=17.5061), "buy_100_lod", None, None)
    buy = next(i for i in plan.intents if i.side == "BUY")
    stop = next(i for i in plan.intents if i.side == "SELL")
    assert buy.limit_price == 18.43
    assert stop.stop_price == 17.49


def test_sub_dollar_stock_keeps_four_decimals():
    plan = build_plan(_view(qty=0, avg=0, bid=0.5121, ask=0.5123, last=0.5122, high=0.55, low=0.48016, r_dollars=50),
                      "buy_100_lod", None, None)
    stop = next(i for i in plan.intents if i.side == "SELL")
    assert stop.stop_price == 0.4701


def test_risk_shares_are_floored_without_float_drift():
    from app.hotkeys import size_for_risk

    # 10 / (1.07 - 1.06) is 1000 exactly; raw float gives 999.9999999999...
    assert size_for_risk(10, 1.07, 1.06, 1.07, 1_000_000, 100) == 1000
    assert size_for_risk(10, 1.07, 1.03, 1.07, 1_000_000, 100) == 250


def test_cap_binds_before_risk():
    from app.hotkeys import size_for_risk

    shares = size_for_risk(1000, 10.0, 9.9, 10.0, 10_000, 25)
    assert shares * 10.0 <= 2500


# Fix 8: every step from the key press to the fill carries a timestamp.


def test_sent_entry_records_press_receive_and_place_times(monkeypatch):
    import asyncio
    import json
    import time

    from app.book import Position, Quote
    from app.desk import Desk

    desk = Desk()
    asyncio.run(desk._set_symbol("SOUN"))
    book = desk.fake.book
    book.quotes["SOUN"] = Quote(10, 10.02, 10.01, 9.8, 10.5, 9.5, 1000)
    book.positions["SOUN"] = Position("SOUN", 100, 9.5)

    class _IB:
        ready = True
        mode = "paper"
        def __init__(self, book):
            self.book = book
        def exit_first(self, _symbols):
            return nullcontext()

        async def send(self, plan):
            return None
        def snapshot(self, message):
            return {}

    desk.ib = _IB(book)
    desk.mode = "paper"
    monkeypatch.setattr(desk, "_enforce_health", lambda plan: None)
    monkeypatch.setattr(desk, "_on_ib", lambda: None)
    pressed = time.time() * 1000 - 40
    asyncio.run(desk.submit({"type": "order", "id": "t1", "action": "sell_50", "pressedAt": pressed}))
    desk.audit.flush()
    row = desk.store.conn.execute("select data from audit where kind = 'sent' and ref = 't1'").fetchone()
    data = json.loads(row[0])
    assert data["pressed_at"] == pressed
    assert data["received_at"] >= pressed and data["placed_at"] >= data["received_at"]
    assert data["page_ms"] >= 0


def test_fill_carries_the_time_since_the_order_went_out():
    import time
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    events = []
    broker.events = lambda kind, symbol, ref, **data: events.append((kind, data))
    broker._placed_at[5] = time.perf_counter() - 0.25
    trade = SimpleNamespace(
        contract=SimpleNamespace(symbol="RKLB", secType="STK"),
        order=SimpleNamespace(orderId=5, action="BUY", orderRef="", totalQuantity=10, orderType="LMT",
                              lmtPrice=18.4, auxPrice=None, tif="DAY", parentId=0),
        orderStatus=SimpleNamespace(status="Filled", filled=10, remaining=0, avgFillPrice=18.4, whyHeld=""),
    )
    fill = SimpleNamespace(execution=SimpleNamespace(shares=10, price=18.4, execId="e1"))
    broker._on_exec(trade, fill)
    data = next(data for kind, data in events if kind == "fill")
    assert 200 <= data["since_sent_ms"] < 1000


# Fix 9: a kill switch that pulls every entry and every sell limit but leaves the protective stops.


def test_cancel_entries_plan():
    plan = build_plan(_view(), "cancel_entries", None, None)
    assert plan.cancel == "entries" and not plan.intents


def test_ib_cancel_entries_keeps_sell_stops():
    import asyncio
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    def trade(order_id, symbol, action, order_type, status="Submitted"):
        return SimpleNamespace(
            order=SimpleNamespace(orderId=order_id, action=action, orderType=order_type),
            contract=SimpleNamespace(symbol=symbol),
            orderStatus=SimpleNamespace(status=status, filled=0),
        )

    trades = [
        trade(1, "RKLB", "BUY", "LMT"),
        trade(2, "RKLB", "SELL", "STP"),
        trade(3, "SOUN", "SELL", "LMT"),
        trade(4, "SOUN", "SELL", "STP LMT"),
        trade(5, "TSLL", "BUY", "STP LMT"),
    ]
    cancelled = []
    broker = IbBroker(Store(), lambda: None)
    broker.ib = SimpleNamespace(isConnected=lambda: True, openTrades=lambda: trades,
                                cancelOrder=lambda order: cancelled.append(order.orderId))
    from app.hotkeys import Plan

    asyncio.run(broker.send(Plan(cancel="entries")))
    assert sorted(cancelled) == [1, 3, 5]


def test_demo_cancel_entries_keeps_sell_stops():
    from app.book import Order
    from app.desk import Desk
    from app.hotkeys import Plan

    desk = Desk()
    book = desk.fake.book
    book.orders = [
        Order(id="1", symbol="RKLB", side="BUY", qty=10, order_type="LMT", limit_price=18.0, stop_price=None, status="Submitted", tif="DAY"),
        Order(id="2", symbol="RKLB", side="SELL", qty=10, order_type="STP", limit_price=None, stop_price=17.0, status="Submitted", tif="GTC"),
    ]
    desk.fake.apply(Plan(cancel="entries"), "x")
    assert [order.id for order in book.orders] == ["2"]


# Close all needs its typed confirm, on the server too, so no key or alert can fire it alone.


def _close_all_desk(monkeypatch):
    import asyncio

    from app.book import Position, Quote
    from app.desk import Desk

    desk = Desk()
    asyncio.run(desk._set_symbol("SOUN"))
    book = desk.fake.book
    book.quotes["SOUN"] = Quote(10, 10.02, 10.01, 9.8, 10.5, 9.5, 1000)
    book.positions["SOUN"] = Position("SOUN", 100, 9.5)
    sent = []

    class _IB:
        ready = True
        mode = "live"
        def __init__(self, book):
            self.book = book
        def exit_first(self, _symbols):
            return nullcontext()

        async def send(self, plan):
            sent.append(plan)
        def snapshot(self, message):
            return {}

    desk.ib = _IB(book)
    desk.mode = "live"
    monkeypatch.setattr(desk, "_on_ib", lambda: None)
    return desk, sent


def test_close_all_without_the_typed_confirm_is_refused(monkeypatch):
    import asyncio

    from app.errors import DeskError

    desk, sent = _close_all_desk(monkeypatch)
    with pytest.raises(DeskError, match="type Close all"):
        asyncio.run(desk.submit({"type": "order", "id": "p1", "action": "panic"}))
    assert sent == []


def test_close_all_with_the_typed_confirm_goes_out(monkeypatch):
    import asyncio

    desk, sent = _close_all_desk(monkeypatch)
    asyncio.run(desk.submit({"type": "order", "id": "p2", "action": "panic", "confirmed": True}))
    assert len(sent) == 1 and sent[0].cancel == "all"


def test_desk_starts_when_no_list_holds_the_demo_symbols():
    """The trader cleared RKLB and NVDL from every list; the demo book must still build."""
    from app.desk import Desk
    from app.store import Store

    store = Store()
    for name, symbols in store.lists().items():
        for symbol in symbols:
            store.remove_symbol(name, symbol)
    store.add_symbol("Main", "SOXL")
    desk = Desk(store)
    assert desk.fake.book.quotes["RKLB"].last > 0
    assert desk.state()["symbol"]


# Fills show realized P/L; positions quote on their own IB contract; tests never touch the live database.


def test_ib_fill_takes_realized_pnl_from_the_commission_report():
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    trade = SimpleNamespace(
        contract=SimpleNamespace(symbol="RKLB", secType="STK"),
        order=SimpleNamespace(orderId=5, action="SELL", orderRef="", totalQuantity=10, orderType="LMT",
                              lmtPrice=19.0, auxPrice=None, tif="DAY", parentId=0),
        orderStatus=SimpleNamespace(status="Filled", filled=10, remaining=0, avgFillPrice=19.0, whyHeld=""),
    )
    fill = SimpleNamespace(execution=SimpleNamespace(shares=10, price=19.0, execId="e9"))
    broker._on_exec(trade, fill)
    assert broker.book.fills[0].pnl is None
    broker._on_commission(trade, fill, SimpleNamespace(realizedPNL=11.5))
    assert broker.book.fills[0].pnl == 11.5
    from app.book import _fill_dict

    assert _fill_dict(broker.book.fills[0])["pnl"] == 11.5


def test_demo_sell_fill_carries_its_pnl():
    import asyncio

    from app.desk import Desk

    desk = Desk()
    asyncio.run(desk.submit({"type": "order", "id": "s", "action": "sell_50", "confirmed": True}))
    sells = [fill for fill in desk.fake.book.fills if fill.side == "SELL"]
    assert sells and sells[0].pnl is not None


def test_position_contract_is_used_for_its_quotes():
    import asyncio
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    asked = []

    async def qualify(contract):
        asked.append(contract)
        contract.symbol = "VWRP"
        contract.currency = "GBP"
        return [contract]

    broker.ib = SimpleNamespace(qualifyContractsAsync=qualify)
    broker.book.account_id = "U1"
    position = SimpleNamespace(
        contract=SimpleNamespace(symbol="VWRP", secType="STK", conId=4242, currency="GBP"),
        account="U1", position=110, avgCost=100.0,
    )
    broker._take_position(position)
    contract = asyncio.run(broker._contract("VWRP"))
    assert contract.conId == 4242 and contract.currency == "GBP"
    assert asked and asked[0].conId == 4242


def test_tests_use_their_own_database():
    import os
    from pathlib import Path

    from app import main

    live = Path(main.__file__).resolve().parent.parent / "data" / "desk.sqlite"
    assert Path(main.DATA).resolve() != live.resolve()
    assert os.environ.get("DESK_DB")


def test_switch_to_delayed_reopens_only_the_streams_with_no_price(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app.ib import client as ib_client
    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    cancelled = []
    broker.ib = SimpleNamespace(cancelMktData=lambda contract: cancelled.append(contract), isConnected=lambda: True)
    for symbol in ("VWRP", "IUAA"):
        t = SimpleNamespace(contract=symbol)
        t.updateEvent = _Handlers()
        broker._tickers[symbol] = (t, None)
    broker.quote_ts["IUAA"] = 1.0
    reopened = []

    async def resubscribe():
        reopened.append(sorted(broker._tickers))

    broker.resubscribe = resubscribe
    monkeypatch.setattr(ib_client, "DELAYED_RETRY_SECONDS", 0)
    asyncio.run(broker._reopen_unpriced())
    assert cancelled == ["VWRP"]
    assert reopened == [["IUAA"]]


class _Handlers:
    def __isub__(self, handler):
        return self


def test_sync_reloads_todays_fills_with_their_pnl():
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.ib.client import IbBroker
    from app.store import Store

    def ib_fill(exec_id, side, qty, price, pnl, minute):
        return SimpleNamespace(
            contract=SimpleNamespace(symbol="TSLA", secType="STK"),
            execution=SimpleNamespace(execId=exec_id, side="BOT" if side == "BUY" else "SLD", shares=qty, price=price, acctNumber="U1"),
            commissionReport=SimpleNamespace(realizedPNL=pnl),
            time=datetime(2026, 10, 16, 14, minute, tzinfo=timezone.utc),
        )

    rows = [ib_fill("a", "BUY", 1, 360.0, 1.7976931348623157e308, 0), ib_fill("b", "SELL", 1, 366.0, 5.0, 30)]
    broker = IbBroker(Store(), lambda: None)
    broker.ib = SimpleNamespace(fills=lambda: rows)
    broker.book.account_id = "U1"
    broker._load_fills()
    assert [(f.side, f.pnl) for f in broker.book.fills] == [("SELL", 5.0), ("BUY", None)]
    assert broker.book.fills[0].time == "10:30:00"


def test_positions_carry_their_trading_currency():
    from types import SimpleNamespace

    from app.book import Quote, public_state
    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    broker.book.account_id = "U1"
    for symbol, currency in (("VWRP", "GBP"), ("KO", "USD")):
        broker._take_position(SimpleNamespace(
            contract=SimpleNamespace(symbol=symbol, secType="STK", conId=0, currency=currency),
            account="U1", position=10, avgCost=100.0,
        ))
        broker.book.quotes[symbol] = Quote(100, 100.1, 100.05, 99, 101, 98, 1000)
    rows = {row["symbol"]: row for row in public_state(broker.book, "live", True, "")["positions"]}
    assert rows["VWRP"]["currency"] == "GBP"
    assert rows["KO"]["currency"] == "USD"
