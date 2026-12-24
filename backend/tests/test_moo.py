"""Market-on-open entries and the stop % on positions."""

from datetime import datetime

import pytest

from app.book import Book, Order, Position, _position_dict
from app.errors import DeskError
from app.hotkeys import NY, View, build_plan

# Tuesday 2026-10-20, a trading day.
PREMARKET = datetime(2026, 10, 20, 8, 0, tzinfo=NY)
AFTER_CUTOFF = datetime(2026, 10, 20, 9, 29, tzinfo=NY)
AFTER_CLOSE = datetime(2026, 10, 20, 17, 0, tzinfo=NY)
SATURDAY = datetime(2026, 10, 24, 12, 0, tzinfo=NY)


def _view(**extra):
    base = dict(symbol="RKLB", qty=0, avg=0.0, bid=18.40, ask=18.42, last=18.41, high=19.0, low=17.5,
                account_size=30_000, r_dollars=100, max_position_pct=100, low3=17.0, now=PREMARKET, stop_pct=2.0)
    base.update(extra)
    return View(**base)


def test_moo_is_a_market_order_for_the_opening_auction():
    plan = build_plan(_view(), "moo_100_pct", None, None)
    buy = next(intent for intent in plan.intents if intent.side == "BUY")
    assert buy.order_type == "MKT"
    assert buy.tif == "OPG"
    assert buy.outside_rth is False
    assert buy.limit_price is None


def test_moo_sizes_to_the_risk_off_the_ask_with_an_attached_gtc_stop():
    plan = build_plan(_view(), "moo_100_pct", None, None)
    buy = next(intent for intent in plan.intents if intent.side == "BUY")
    stop = next(intent for intent in plan.intents if intent.attach)
    # 2% under the 18.42 ask, rounded down: 18.05.
    assert stop.stop_price == 18.05
    assert stop.tif == "GTC" and stop.qty == buy.qty
    # $100 risk over 18.42 - 18.05 = 0.37 a share.
    assert buy.qty == 270


def test_half_r_moo_and_other_stop_bases():
    half = build_plan(_view(), "moo_50_pct", None, None)
    assert next(i for i in half.intents if i.side == "BUY").qty == 135
    l3 = build_plan(_view(), "moo_100_l3", None, None)
    assert next(i for i in l3.intents if i.attach).stop_price == 16.99


@pytest.mark.parametrize("action", ["moo_100_lod", "moo_100_mid", "moo_50_lod", "moo_50_mid"])
def test_moo_has_no_regular_hours_stops(action):
    # Low of day and half range exist only in regular hours, so the open cannot use them.
    with pytest.raises(DeskError, match="Unknown action"):
        build_plan(_view(), action, None, None)


@pytest.mark.parametrize("now", [PREMARKET, AFTER_CLOSE, SATURDAY])
def test_moo_is_accepted_outside_the_session(now):
    assert build_plan(_view(now=now), "moo_100_pct", None, None).intents


def test_moo_is_refused_after_the_auction_cutoff():
    with pytest.raises(DeskError, match="9:28"):
        build_plan(_view(now=AFTER_CUTOFF), "moo_100_pct", None, None)


def test_moo_adding_to_a_long_protects_the_held_shares_on_their_own():
    plan = build_plan(_view(qty=50, avg=17.8), "moo_100_pct", None, None)
    alone = [intent for intent in plan.intents if intent.side == "SELL" and not intent.attach]
    assert plan.intents[0] is alone[0] and alone[0].qty == 50


def test_moo_respects_the_size_cap():
    with pytest.raises(DeskError, match="size cap"):
        build_plan(_view(max_shares=50), "moo_100_pct", None, None)


def test_percent_stop_buy_now_is_the_percent_under_the_limit():
    # $100 stock, 1% stop = $1 a share; 1R of $100 buys 100 shares.
    view = _view(bid=99.99, ask=100.0, last=100.0, high=101, low=95, stop_pct=1.0, account_size=100_000)
    plan = build_plan(view, "buy_100_pct", None, None)
    buy = next(intent for intent in plan.intents if intent.side == "BUY")
    stop = next(intent for intent in plan.intents if intent.attach)
    assert buy.order_type == "LMT" and buy.limit_price == 100.0
    assert stop.stop_price == 99.0
    assert buy.qty == 100
    assert next(i for i in build_plan(view, "buy_50_pct", None, None).intents if i.side == "BUY").qty == 50


def test_percent_stop_size_is_held_under_the_position_cap():
    # 0.1% stop on 1R = $100 wants 1000 shares ($100k); a 25% cap of $30k allows about $7.3k.
    view = _view(bid=99.99, ask=100.0, last=100.0, high=101, low=95, stop_pct=0.1, max_position_pct=25)
    buy = next(i for i in build_plan(view, "buy_100_pct", None, None).intents if i.side == "BUY")
    assert buy.qty * 100 <= 30_000 * 0.25


def test_percent_stop_must_be_set():
    with pytest.raises(DeskError, match="stop %"):
        build_plan(_view(stop_pct=0), "buy_100_pct", None, None)


def _stop_row(avg, stop_price):
    book = Book()
    book.r_dollars = 100
    position = Position("RKLB", 10, avg)
    stop = None if stop_price is None else Order("1", "RKLB", "SELL", 10, "STP", None, stop_price, "Submitted", "GTC")
    book.positions["RKLB"] = position
    book.orders = [stop] if stop else []
    return _position_dict(book, position, avg, stop)


def _stop_pct(avg, stop_price):
    return _stop_row(avg, stop_price)["stopPct"]


def test_open_risk_follows_the_stop_against_cost():
    assert _stop_row(100.0, 90.0)["openRisk"] == 100.0
    assert _stop_row(100.0, 97.0)["openRisk"] == 30.0
    assert _stop_row(100.0, 100.0)["openRisk"] == 0
    assert _stop_row(100.0, 102.0)["openRisk"] == -20.0
    assert _stop_row(100.0, None)["openRisk"] is None


def test_stop_pct_is_the_stop_distance_from_cost():
    assert _stop_pct(100.0, 99.0) == 1.0
    assert _stop_pct(50.0, 47.5) == 5.0


def test_stop_pct_goes_negative_when_the_stop_is_over_cost():
    assert _stop_pct(100.0, 101.0) == -1.0


def test_stop_pct_is_empty_without_a_stop():
    assert _stop_pct(100.0, None) is None


def test_stop_pct_is_a_saved_setting():
    import asyncio

    from app.desk import Desk

    desk = Desk()
    asyncio.run(desk.update_settings({"stopPct": 1.5}))
    assert desk.fake.book.stop_pct == 1.5
    assert desk.state()["settings"]["stopPct"] == 1.5
    with pytest.raises(DeskError):
        asyncio.run(desk.update_settings({"stopPct": 80}))
