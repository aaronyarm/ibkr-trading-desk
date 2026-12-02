import asyncio
from datetime import date, datetime

import pytest

from app.bars import NY, Bar, atr, daily_stats, opening_range
from app.book import plan_modify
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import View, build_manual, build_plan
from app.store import Store
from app.trail import Trail, make_trail, next_stop, trail_level


def _run(coro):
    return asyncio.run(coro)


def _minute_bars(day: date, count: int, highs=None) -> list[Bar]:
    start = int(datetime(day.year, day.month, day.day, 9, 30, tzinfo=NY).timestamp())
    highs = highs or [10 + i * 0.01 for i in range(count)]
    return [Bar(start + 60 * i, 10, highs[i], 9.9, 10, 100) for i in range(count)]


def _daily(count=60, start=10.0, step=0.1) -> list[Bar]:
    bars = []
    for i in range(count):
        close = start + step * i
        bars.append(Bar(86400 * i, close - 0.05, close + 0.2, close - 0.2, close, 1000 + i))
    return bars


def test_store_keeps_its_panes_and_drops_an_old_one():
    store = Store()
    store.conn.execute("insert into panes (id, bar_size, range_key) values ('h', '4 hour', '6M')")
    store.conn.execute("update panes set bar_size = '1 min' where id = 'm'")
    store._seed()
    assert store.panes() == [("d", "1 day", "1Y"), ("m", "1 min", "5D"), ("g3", "1 day", "1Y"), ("g4", "5 min", "5D")]
    assert store.pane_links() == {"d": "", "m": "", "g3": "SPY", "g4": "QQQ"}


def test_opening_range_waits_for_the_range_to_close():
    day = date(2026, 10, 13)
    assert opening_range(_minute_bars(day, 5), 5, day) is None
    bars = _minute_bars(day, 6, [10.1, 10.5, 10.2, 10.3, 10.4, 11])
    assert opening_range(bars, 1, day) == 10.1
    assert opening_range(bars, 5, day) == 10.5
    assert opening_range(bars, 5, date(2026, 10, 14)) is None


def test_daily_stats_and_atr():
    bars = _daily()
    stats = daily_stats(bars)
    assert stats.ema10 > stats.ema20 > stats.sma50
    assert round(atr(bars), 2) == 0.4
    assert stats.adr is not None and stats.high_52w == bars[-1].high
    prior = bars[-21:-1]
    assert stats.adr_dollars == round(sum(bar.high - bar.low for bar in prior) / len(prior), 2)


def _view(**extra):
    base = dict(symbol="X", qty=0, avg=0, bid=10.0, ask=10.02, last=10.01, high=10.5, low=9.5,
                account_size=30_000, r_dollars=50, or_high_1=10.2, or_high_5=10.4)
    base.update(extra)
    return View(**base)


def test_orh_is_a_buy_stop_limit_bracket_sized_to_one_r():
    plan = build_plan(_view(), "buy_orh_5", None, None)
    buy, stop = plan.intents
    assert buy.order_type == "STP LMT" and buy.stop_price == 10.41 and buy.limit_price == 10.47  # 10.462 rounds up for a buy
    assert buy.outside_rth is False
    assert stop.attach and stop.stop_price == 9.49
    assert buy.qty == int(50 / (10.41 - 9.49))
    with pytest.raises(DeskError, match="already over"):
        build_plan(_view(last=10.5), "buy_orh_1", None, None)
    with pytest.raises(DeskError, match="not set yet"):
        build_plan(_view(or_high_5=None), "buy_orh_5", None, None)


def test_orh_half_r_and_pct_stop():
    full = build_plan(_view(), "buy_orh_5", None, None).intents[0]
    half = build_plan(_view(), "buy_orh_5_50", None, None).intents
    assert half[0].order_type == "STP LMT" and half[0].stop_price == 10.41
    assert half[0].qty == int(25 / (10.41 - 9.49)) and half[0].qty < full.qty
    assert half[1].attach and half[1].qty == half[0].qty
    assert build_plan(_view(), "buy_orh_1_50", None, None).intents[0].stop_price == 10.21
    # % stop sits under the trigger, not the last: 2% under 10.41 = 10.2018 -> 10.20
    plan = build_plan(_view(orh_stop="pct", stop_pct=2.0), "buy_orh_5_50", None, None)
    buy, stop = plan.intents
    assert stop.stop_price == 10.20
    assert buy.qty == int(25 / (10.41 - 10.20))
    # Holding shares, the same stop would sell them at once: refused.
    with pytest.raises(DeskError, match="would sell the shares you hold"):
        build_plan(_view(qty=100, orh_stop="pct", stop_pct=2.0), "buy_orh_5_50", None, None)
    # A wide enough % works while holding: 5% under 10.41 = 9.88, under the last.
    held = build_plan(_view(qty=100, orh_stop="pct", stop_pct=5.0), "buy_orh_5_50", None, None)
    assert all(i.stop_price == 9.88 for i in held.intents if i.side == "SELL")


def test_ema_stops_and_manual_buy_stop():
    plan = build_plan(_view(qty=100, ema10=9.8, ema20=9.6), "stop_ema20", None, None)
    assert plan.intents[0].stop_price == 9.59 and plan.cancel == "symbol"
    with pytest.raises(DeskError, match="20 EMA"):
        build_plan(_view(qty=100), "stop_ema20", None, None)
    buy = build_manual(_view(), "BUY", 10, "STP", 10.5).intents[0]
    assert buy.side == "BUY" and buy.stop_price == 10.5
    with pytest.raises(DeskError, match="above the last"):
        build_manual(_view(), "BUY", 10, "STP", 10.0)


def test_stop_limit_drag_keeps_its_gap_and_buy_stop_stays_above():
    async def go():
        desk = Desk()
        await desk._set_symbol("SOUN")
        await desk.submit({"type": "order", "id": "o", "action": "buy_orh_5"})
        book = desk.fake.book
        entry = next(o for o in book.orders if o.order_type == "STP LMT")
        gap = round(entry.limit_price - entry.stop_price, 4)
        change = plan_modify(book, entry.id, entry.stop_price + 0.1)
        assert round(change.limit_price - change.stop_price, 4) == gap
        with pytest.raises(DeskError, match="above the last"):
            plan_modify(book, entry.id, book.quotes["SOUN"].last - 0.1)

    _run(go())


def test_demo_orh_child_stop_waits_then_protects():
    async def go():
        desk = Desk()
        await desk._set_symbol("SOUN")
        await desk.submit({"type": "order", "id": "o", "action": "buy_orh_1"})
        book = desk.fake.book
        entry = next(o for o in book.orders if o.order_type == "STP LMT")
        child = next(o for o in book.orders if o.parent == entry.id)
        qty = entry.qty
        state = desk.state()
        assert next(o for o in state["orders"] if o["id"] == child.id)["active"] is False
        assert "SOUN" not in book.positions
        quote = book.quotes["SOUN"]
        quote.last = quote.ask = entry.stop_price
        quote.bid = round(entry.stop_price - 0.01, 2)
        desk.fake._work_resting()
        assert book.positions["SOUN"].qty == qty
        assert child.qty == qty and child.status == "Submitted"

    _run(go())


def test_cancelling_an_entry_cancels_its_stop():
    async def go():
        desk = Desk()
        await desk._set_symbol("SOUN")
        await desk.submit({"type": "order", "id": "o", "action": "buy_orh_1"})
        entry = next(o for o in desk.fake.book.orders if o.order_type == "STP LMT")
        await desk.submit({"type": "cancel", "id": "c", "orderId": entry.id})
        assert not [o for o in desk.fake.book.orders if o.symbol == "SOUN"]

    _run(go())


def test_preview_describes_risk_and_changes_nothing():
    async def go():
        desk = Desk()
        await desk._set_symbol("SOUN")
        before = len(desk.fake.book.orders)
        reply = await desk.preview({"type": "preview", "kind": "order", "action": "buy_50_lod", "key": "k"})
        assert reply["ok"] and reply["key"] == "k"
        assert reply["shares"] > 0 and 0 < reply["riskR"] <= 1.05
        assert reply["stopAdr"] is not None and reply["lines"]
        assert len(desk.fake.book.orders) == before and "SOUN" not in desk.fake.book.positions
        # The size % is of trading capital, the base max position % caps against; net liq stays alongside.
        book = desk.fake.book
        assert reply["pctCapital"] == round(reply["notional"] / book.account_size * 100, 2)
        assert reply["pctAccount"] != reply["pctCapital"] or book.account_size == desk.state()["account"]["netLiq"]
        bad = await desk.preview({"type": "preview", "kind": "order", "action": "flatten"})
        assert bad["ok"] is False

    _run(go())


def test_settings_validate_and_persist():
    async def go():
        desk = Desk()
        await desk.control({"type": "settings", "values": {"tradingCapital": 10_000, "riskPct": 1, "confirmOrders": True}})
        book = desk.fake.book
        assert book.r_dollars == 100 and book.account_size == 10_000 and book.confirm_orders is True
        assert desk.store.get_setting("risk_pct") == "1.0"
        settings = desk.state()["settings"]
        assert settings["rDollars"] == 100 and settings["capitalUsed"] == 10_000 and settings["balance"] > 10_000
        with pytest.raises(DeskError):
            await desk.control({"type": "settings", "values": {"riskPct": 0}})
        with pytest.raises(DeskError):
            await desk.control({"type": "settings", "values": {"tradingCapital": -5}})

    _run(go())


def test_capital_zero_means_whole_balance_and_never_exceeds_it():
    async def go():
        desk = Desk()
        balance = desk.state()["settings"]["balance"]
        await desk.control({"type": "settings", "values": {"tradingCapital": 0, "riskPct": 0.5}})
        assert desk.fake.book.r_dollars == round(balance * 0.005, 2)
        await desk.control({"type": "settings", "values": {"tradingCapital": 10_000_000, "riskPct": 1}})
        assert desk.fake.book.account_size == pytest.approx(balance, rel=0.01)

    _run(go())


def test_risk_keys_risk_one_r_and_half_r():
    async def go():
        desk = Desk()
        await desk.control({"type": "settings", "values": {"tradingCapital": 10_000, "riskPct": 1}})
        await desk._set_symbol("SOUN")
        full = await desk.preview({"kind": "order", "action": "buy_100_lod", "key": "a"})
        half = await desk.preview({"kind": "order", "action": "buy_50_lod", "key": "b"})
        # A risk buy never holds more than a quarter of capital, so 1R can come out smaller.
        assert half["riskR"] == pytest.approx(0.5, abs=0.05)
        assert half["riskR"] < full["riskR"] <= 1.0 and full["risk"] <= 100
        assert full["notional"] <= 10_000 / 4

    _run(go())


def test_old_fixed_r_carries_over(tmp_path):
    path = str(tmp_path / "old.sqlite")
    old = Store(path)
    old.conn.execute("delete from settings where key in ('trading_capital', 'risk_pct')")
    old.set_setting("account_size", "40000")
    old.set_setting("r_dollars", "80")
    old.conn.close()
    store = Store(path)
    assert float(store.get_setting("trading_capital")) == 40000
    assert float(store.get_setting("risk_pct")) == pytest.approx(0.2)


def test_orders_tab_keeps_cancelled_and_filled_orders():
    async def go():
        desk = Desk()
        quote = desk.fake.book.quotes["RKLB"]
        await desk.submit({"type": "manual", "id": "l1", "side": "BUY", "qty": 5, "orderType": "LMT", "price": round(quote.bid - 1, 2)})
        resting = next(o for o in desk.fake.book.orders if o.side == "BUY")
        await desk.submit({"type": "cancel", "id": "c1", "orderId": resting.id})
        await desk.submit({"type": "manual", "id": "m1", "side": "BUY", "qty": 3, "orderType": "MKT"})
        history = desk.state()["history"]
        assert history[0]["status"] == "Filled" and history[0]["filled"] == 3
        assert history[1]["id"] == resting.id and history[1]["status"] == "Cancelled"

    _run(go())


def test_trail_levels():
    daily = _daily()
    width = atr(daily)
    chandelier = trail_level(Trail("X", "chandelier", 22, 3), daily, 15.9, 16.5)
    assert chandelier == round(16.5 - 3 * width - 0.01, 2)
    by_atr = trail_level(Trail("X", "atr", 22, 2), daily, 15.9, 16.0)
    assert by_atr == round(15.9 - 2 * width - 0.01, 2)
    by_ma = trail_level(Trail("X", "ma", 10, 0, "sma"), daily, 15.9, 16.0)
    closes = [bar.close for bar in daily[:-1]] + [15.9]
    assert by_ma == round(sum(closes[-10:]) / 10 - 0.01, 2)
    assert next_stop(12.0, 12.5, 15) is None
    assert next_stop(16.0, 12.5, 15) is None
    assert next_stop(13.0, 12.5, 15) == 13.0
    with pytest.raises(DeskError):
        make_trail("X", "atr", 22, 0)


def test_vwap_trail_level_and_hours():
    from datetime import datetime
    from app.trail import NY, regular_hours

    daily = _daily()
    width = atr(daily)
    assert trail_level(Trail("X", "vwap", 22, 0), daily, 15.9, 16.0, 15.5) == 15.49
    assert trail_level(Trail("X", "vwap", 22, 0.5), daily, 15.9, 16.0, 15.5) == round(15.5 - 0.5 * width - 0.01, 2)
    # No VWAP (outside regular hours, or IB has not sent one): no level, the stop stays.
    assert trail_level(Trail("X", "vwap", 22, 0), daily, 15.9, 16.0, 0.0) is None
    assert make_trail("X", "vwap", 22, 0).mode == "vwap"
    assert regular_hours(datetime(2026, 10, 21, 10, 0, tzinfo=NY))
    assert not regular_hours(datetime(2026, 10, 21, 9, 0, tzinfo=NY))
    assert not regular_hours(datetime(2026, 10, 21, 16, 0, tzinfo=NY))
    assert not regular_hours(datetime(2026, 10, 24, 11, 0, tzinfo=NY))


def test_vwap_trail_raises_the_demo_stop():
    async def go():
        desk = Desk()
        stop = next(o for o in desk.fake.book.orders if o.id == "s1")
        quote = desk.fake.book.quotes["RKLB"]
        quote.vwap = round(quote.last - 0.30, 2)
        await desk.control({"type": "trail", "symbol": "RKLB", "mode": "vwap", "length": 22, "mult": 0})
        assert stop.stop_price == round(quote.vwap - 0.01, 2)
        assert desk.state()["trails"]["RKLB"]["mode"] == "vwap"

    _run(go())


def test_trail_raises_the_demo_stop_and_never_lowers_it():
    async def go():
        desk = Desk()
        stop = next(o for o in desk.fake.book.orders if o.id == "s1")
        await desk.control({"type": "trail", "symbol": "RKLB", "mode": "atr", "length": 22, "mult": 0.5})
        raised = stop.stop_price
        assert 16.40 < raised < desk.fake.book.quotes["RKLB"].last
        await desk.control({"type": "trail", "symbol": "RKLB", "mode": "atr", "length": 22, "mult": 5})
        assert stop.stop_price == raised
        assert desk.state()["trails"]["RKLB"]["mode"] == "atr"
        await desk.control({"type": "trail", "symbol": "RKLB", "mode": "off"})
        assert "RKLB" not in desk.state()["trails"]

    _run(go())


def test_trail_places_a_stop_when_the_long_has_none():
    async def go():
        desk = Desk()
        await desk.control({"type": "trail", "symbol": "NVDL", "mode": "atr", "length": 22, "mult": 3})
        stops = [o for o in desk.fake.book.orders if o.symbol == "NVDL" and o.order_type == "STP"]
        assert len(stops) == 1 and stops[0].qty == 80

    _run(go())


def test_paper_orh_sends_a_stop_limit_parent_with_attached_stop():
    from tests.test_review_fixes import _paper_broker
    from app.book import fit_sells, make_view

    async def go():
        broker = _paper_broker()
        broker.book.or_high = {1: 18.6, 5: 18.8}
        plan = build_plan(make_view(broker.book), "buy_orh_1", None, None)
        fit_sells(broker.book, plan)
        await broker.send(plan)
        entry, stop = broker.ib.placed
        assert entry.orderType == "STP LMT" and entry.auxPrice == 18.61 and entry.outsideRth is False
        assert stop.parentId == entry.orderId and stop.orderType == "STP"
        row = next(o for o in broker.book.orders if o.id == str(stop.orderId))
        assert row.parent == str(entry.orderId)

    _run(go())


def test_position_cap_is_a_setting():
    from app.hotkeys import size_for_risk

    # $50 risk, 1 cent stop wants 5,000 shares ($500k). The cap decides.
    assert size_for_risk(50, 100, 99.99, 100, 30_000, 25) == 72
    assert size_for_risk(50, 100, 99.99, 100, 30_000, 50) == 145
    assert size_for_risk(50, 100, 99.99, 100, 30_000, 100) == 5_000  # exactly 1R; float drift used to make it 4,999

    async def go():
        desk = Desk()
        await desk.control({"type": "settings", "values": {"tradingCapital": 10_000, "riskPct": 1, "maxPositionPct": 10}})
        await desk._set_symbol("SOUN")
        capped = await desk.preview({"kind": "order", "action": "buy_100_lod", "key": "a"})
        assert capped["notional"] <= 1_000
        await desk.control({"type": "settings", "values": {"maxPositionPct": 100}})
        free = await desk.preview({"kind": "order", "action": "buy_100_lod", "key": "b"})
        assert free["riskR"] == pytest.approx(1, abs=0.05) and free["notional"] > capped["notional"]
        assert desk.state()["settings"]["maxPositionPct"] == 100
        with pytest.raises(DeskError):
            await desk.control({"type": "settings", "values": {"maxPositionPct": 0}})

    _run(go())


def test_three_stop_levels_and_orh_stop_choice():
    from app.hotkeys import stop_level

    view = _view(qty=100, low3=9.2)
    assert stop_level(view, "lod") == pytest.approx(9.49)
    assert stop_level(view, "mid") == pytest.approx(9.99)
    assert stop_level(view, "l3") == pytest.approx(9.19)
    with pytest.raises(DeskError, match="3-day low"):
        stop_level(_view(), "l3")
    plan = build_plan(view, "stop_l3", None, None)
    assert plan.intents[0].stop_price == 9.19 and plan.intents[0].qty == 100
    buy = build_plan(view, "buy_100_l3", None, None)
    assert all(i.stop_price == 9.19 for i in buy.intents if i.side == "SELL")
    orh = build_plan(_view(low3=9.2, orh_stop="mid"), "buy_orh_5", None, None)
    assert [i.stop_price for i in orh.intents if i.side == "SELL"] == [9.99]


def test_three_day_low_reaches_the_page_and_orh_stop_saves():
    async def go():
        desk = Desk()
        daily = desk.state()["daily"]
        bars = desk.fake.book.daily["RKLB"][-3:]
        expected = min([bar.low for bar in bars] + [desk.fake.book.quotes["RKLB"].low])
        assert daily["low3"] == pytest.approx(expected, abs=0.01)
        await desk.control({"type": "settings", "values": {"orhStop": "l3"}})
        assert desk.state()["settings"]["orhStop"] == "l3"
        with pytest.raises(DeskError):
            await desk.control({"type": "settings", "values": {"orhStop": "ema"}})

    _run(go())


def test_positions_show_day_pnl_from_ib_or_an_estimate():
    """Each position row carries today's P&L: IB's own figure in live, an estimate in the demo book."""
    from types import SimpleNamespace

    from app.book import Fill, Position, Quote, public_state
    from app.ib.client import IbBroker
    from app.store import Store

    asked, cancelled = [], []
    broker = IbBroker(Store(), lambda: None)
    broker.ib = SimpleNamespace(
        reqPnLSingle=lambda account, model, con_id: asked.append((account, con_id)) or object(),
        cancelPnLSingle=lambda account, model, con_id: cancelled.append(con_id),
    )
    broker.book.account_id = "U1"
    contract = SimpleNamespace(symbol="LMT", secType="STK", conId=77, currency="USD")
    broker._take_position(SimpleNamespace(contract=contract, account="U1", position=10, avgCost=550.0))
    broker._take_position(SimpleNamespace(contract=contract, account="U1", position=12, avgCost=551.0))
    assert asked == [("U1", 77)]
    broker.book.quotes["LMT"] = Quote(580, 580.1, 580, 551.5, 582, 577, 1000)

    # No IB figure yet: estimated from yesterday's close.
    row = public_state(broker.book, "live", True, "")["positions"][0]
    assert row["dayPnl"] == round((580 - 551.5) * 12, 2)

    broker._on_pnl_single(SimpleNamespace(account="U2", conId=77, dailyPnL=1.0))
    broker._on_pnl_single(SimpleNamespace(account="U1", conId=77, dailyPnL=342.5))
    row = public_state(broker.book, "live", True, "")["positions"][0]
    assert row["dayPnl"] == 342.5
    assert row["dayR"] == round(342.5 / broker.book.r_dollars, 2)

    # Closed: the stream is cancelled and the figure dropped.
    broker._take_position(SimpleNamespace(contract=contract, account="U1", position=0, avgCost=0.0))
    assert cancelled == [77] and "LMT" not in broker.book.day_pnl

    # Demo estimate: shares bought today count from their fill, not yesterday's close.
    book = broker.book
    book.positions["ABC"] = Position("ABC", 15, 10.0)
    book.quotes["ABC"] = Quote(12, 12.1, 12, 10, 12, 9, 1000)
    book.fills = [Fill("10:00:00", "ABC", "BUY", 5, 11.0)]
    row = next(item for item in public_state(book, "paper", True, "")["positions"] if item["symbol"] == "ABC")
    assert row["dayPnl"] == round(10 * 2 + 5 * 1, 2)


def test_foreign_holdings_count_in_dollars_for_r_and_account_share():
    """A GBP holding shows pounds on its row, but its R, account share and the totals are in dollars."""
    from types import SimpleNamespace

    from app.book import Position, Quote, public_state
    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    broker.book.account_id = "U1"
    broker._on_account_value(SimpleNamespace(account="U1", tag="ExchangeRate", currency="GBP", value="1.25"))
    broker._on_account_value(SimpleNamespace(account="U1", tag="ExchangeRate", currency="BASE", value="1"))
    broker._on_account_value(SimpleNamespace(account="U1", tag="$LEDGER-ExchangeRate", currency="EUR", value="1.12"))
    assert broker.book.fx == {"GBP": 1.25, "EUR": 1.12}

    book = broker.book
    book.net_override = 10_000
    book.positions = {"VWRP": Position("VWRP", 100, 100.0, "GBP")}
    book.quotes["VWRP"] = Quote(108, 108.1, 108, 104, 109, 103, 1000)
    book.day_pnl["VWRP"] = 400.0
    row = public_state(book, "live", True, "")["positions"][0]
    assert row["openPnl"] == 800.0  # pounds, as IB shows it
    r = book.r_dollars  # recomputed from the risk settings by public_state
    assert row["openR"] == round(1000 / r, 2)  # £800 = $1,000
    assert row["dayPnl"] == 400.0 and row["dayR"] == round(500 / r, 2)
    assert row["pctAccount"] == 135.0  # £10,800 = $13,500 of $10,000


def test_core_holdings_leave_trade_risk_and_stop_warnings():
    """A long-term holding marked core has no stop by design: no warning, and it stays out of trade risk."""
    import asyncio

    from app.desk import Desk, portfolio

    rows = [
        {"symbol": "RKLB", "pctAccount": 20.0, "stop": 16.4, "riskDollars": 150.0},
        {"symbol": "NVDL", "pctAccount": 10.0, "stop": None, "riskDollars": None},
        {"symbol": "KO", "pctAccount": 6.5, "stop": None, "riskDollars": None},
    ]
    summary = portfolio(rows, {"netLiq": 10_000, "rDollars": 100}, {"KO"}, {"RKLB": {"sector": "Industrials"}})
    assert [row["core"] for row in rows] == [False, False, True]
    assert summary["trades"] == 2 and summary["core"] == 1
    assert summary["riskDollars"] == 150.0 and summary["riskR"] == 1.5 and summary["riskPct"] == 1.5
    assert summary["exposurePct"] == 30.0 and summary["coreExposurePct"] == 6.5
    assert summary["unprotected"] == ["NVDL"]
    assert summary["sectors"][0] == {"name": "Industrials", "pct": 20.0}

    desk = Desk()

    async def go():
        await desk.control({"type": "core", "symbol": "nvdl", "on": True})
        state = desk.state()
        assert "NVDL" in desk.core
        row = next(item for item in state["positions"] if item["symbol"] == "NVDL")
        assert row["core"] is True
        assert "NVDL" not in state["portfolio"]["unprotected"]
        await desk.control({"type": "core", "symbol": "NVDL", "on": False})
        assert "NVDL" not in desk.core

    asyncio.run(go())
    # Saved as a setting and read back on start; junk in it is ignored.
    from app.desk import _load_core

    assert desk.store.get_setting("core_symbols") == "[]"
    assert _load_core('["ko", 3, ""]') == {"KO"} and _load_core("not json") == set()


def test_positions_split_realized_and_unrealized_per_symbol():
    """Each row carries today's realized and the open P&L: IB's per-position figures in live, worked out otherwise."""
    from types import SimpleNamespace

    from app.book import Fill, Quote, public_state
    from app.ib.client import IbBroker
    from app.store import Store

    broker = IbBroker(Store(), lambda: None)
    broker.ib = SimpleNamespace(
        reqPnLSingle=lambda account, model, con_id: object(),
        cancelPnLSingle=lambda account, model, con_id: None,
    )
    broker.book.account_id = "U1"
    contract = SimpleNamespace(symbol="LMT", secType="STK", conId=77, currency="USD")
    broker._take_position(SimpleNamespace(contract=contract, account="U1", position=6, avgCost=550.0))
    broker.book.quotes["LMT"] = Quote(580, 580.1, 580, 551.5, 582, 577, 1000)

    # No IB figures yet: realized from today's closing fills, unrealized from last and cost.
    broker.book.fills = [
        Fill("10:00:00", "LMT", "SELL", 6, 575.0, pnl=149.0),
        Fill("09:31:00", "LMT", "BUY", 12, 550.0),
        Fill("09:40:00", "NVDA", "SELL", 5, 190.0, pnl=-20.0),
    ]
    row = public_state(broker.book, "live", True, "")["positions"][0]
    assert row["realizedPnl"] == 149.0
    assert row["unrealizedPnl"] == round((580 - 550) * 6, 2)

    # IB's figures win; IB's unset double drops back to the desk's own.
    broker._on_pnl_single(SimpleNamespace(account="U1", conId=77, dailyPnL=300.0, realizedPnL=147.5, unrealizedPnL=179.0))
    row = public_state(broker.book, "live", True, "")["positions"][0]
    assert row["realizedPnl"] == 147.5 and row["unrealizedPnl"] == 179.0
    broker._on_pnl_single(SimpleNamespace(account="U1", conId=77, dailyPnL=300.0, realizedPnL=1.7976931348623157e308, unrealizedPnL=179.0))
    assert public_state(broker.book, "live", True, "")["positions"][0]["realizedPnl"] == 149.0

    # Closed: both figures are dropped with the stream.
    broker._take_position(SimpleNamespace(contract=contract, account="U1", position=0, avgCost=0.0))
    assert "LMT" not in broker.book.realized_pnl and "LMT" not in broker.book.unrealized_pnl


@pytest.mark.parametrize("action", ["sell_33", "sell_50_last"])
def test_a_partial_sell_puts_a_stop_at_low_of_day_on_the_rest(action):
    plan = build_plan(_view(qty=100, avg=9.0), action, None, None)
    sell, stop = plan.intents
    assert plan.cancel == "symbol" and sell.order_type == "LMT"
    assert stop.side == "SELL" and stop.order_type == "STP" and stop.tif == "GTC"
    assert stop.qty == 100 - sell.qty and stop.stop_price == 9.49 and not stop.attach


def test_a_partial_sell_never_lowers_a_higher_stop():
    plan = build_plan(_view(qty=100, avg=9.0, stop=9.8), "sell_33", None, None)
    assert plan.intents[1].stop_price == 9.8
    # A working stop under the low of day is raised to it.
    plan = build_plan(_view(qty=100, avg=9.0, stop=9.2), "sell_33", None, None)
    assert plan.intents[1].stop_price == 9.49


def test_a_partial_sell_is_never_held_back_by_its_stop():
    # Price at the low: the low-of-day stop would be through the market, so the sell goes out alone.
    plan = build_plan(_view(qty=100, avg=9.0, last=9.49, bid=9.48, ask=9.5), "sell_33", None, None)
    assert [intent.order_type for intent in plan.intents] == ["LMT"]
    # No day range yet: same.
    plan = build_plan(_view(qty=100, avg=9.0, high=0, low=0), "sell_50_last", None, None)
    assert [intent.order_type for intent in plan.intents] == ["LMT"]
    # Selling the whole long leaves nothing to protect.
    plan = build_plan(_view(qty=1, avg=9.0), "sell_33", None, None)
    assert [intent.order_type for intent in plan.intents] == ["LMT"]


def test_sell_33_on_the_demo_book_leaves_the_rest_protected():
    async def go():
        desk = Desk()
        book = desk.fake.book
        held = book.positions[book.symbol].qty
        await desk.submit({"type": "order", "id": "s33", "action": "sell_33"})
        stops = [o for o in book.orders if o.symbol == book.symbol and o.side == "SELL" and o.order_type == "STP"]
        rest = book.positions[book.symbol].qty if book.symbol in book.positions else 0
        assert rest < held and sum(o.qty for o in stops) == rest

    _run(go())
