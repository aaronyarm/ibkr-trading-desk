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
                account_size=30_000, r_dollars=100, max_position_pct=100, low3=17.0, now=PREMARKET,
                premarket=(18.9, 17.5))
    base.update(extra)
    return View(**base)


def test_moo_is_a_market_order_for_the_opening_auction():
    plan = build_plan(_view(), "moo_100_lod", None, None)
    buy = next(intent for intent in plan.intents if intent.side == "BUY")
    assert buy.order_type == "MKT"
    assert buy.tif == "OPG"
    assert buy.outside_rth is False
    assert buy.limit_price is None


def test_moo_sizes_to_the_risk_off_the_ask_with_an_attached_gtc_stop():
    plan = build_plan(_view(), "moo_100_lod", None, None)
    buy = next(intent for intent in plan.intents if intent.side == "BUY")
    stop = next(intent for intent in plan.intents if intent.attach)
    assert stop.stop_price == 17.49
    assert stop.tif == "GTC" and stop.qty == buy.qty
    # $100 risk over 18.42 - 17.49 = 0.93 a share.
    assert buy.qty == 107


def test_half_r_moo_and_other_stop_bases():
    half = build_plan(_view(), "moo_50_lod", None, None)
    assert next(i for i in half.intents if i.side == "BUY").qty == 53
    l3 = build_plan(_view(), "moo_100_l3", None, None)
    assert next(i for i in l3.intents if i.attach).stop_price == 16.99
    mid = build_plan(_view(), "moo_100_mid", None, None)
    assert next(i for i in mid.intents if i.attach).stop_price == 18.19


@pytest.mark.parametrize("now", [PREMARKET, AFTER_CLOSE, SATURDAY])
def test_moo_on_the_3_day_low_is_accepted_outside_the_session(now):
    assert build_plan(_view(now=now), "moo_100_l3", None, None).intents


def test_moo_low_of_day_before_the_open_is_the_premarket_low():
    plan = build_plan(_view(low=0, high=0, premarket=(19.2, 18.0)), "moo_100_lod", None, None)
    stop = next(intent for intent in plan.intents if intent.attach)
    assert stop.stop_price == 17.99
    assert stop.label == "pre-market low stop"


def test_moo_half_range_before_the_open_is_the_middle_of_the_premarket():
    plan = build_plan(_view(low=0, high=0, premarket=(18.8, 17.6)), "moo_100_mid", None, None)
    assert next(intent for intent in plan.intents if intent.attach).stop_price == 18.19


def test_moo_low_of_day_needs_the_premarket():
    with pytest.raises(DeskError, match="pre-market range"):
        build_plan(_view(premarket=None), "moo_100_lod", None, None)


@pytest.mark.parametrize("now", [AFTER_CLOSE, SATURDAY])
def test_moo_low_of_day_is_refused_away_from_the_premarket(now):
    # Today's low or Friday's low is not the premarket of the day the order fills.
    with pytest.raises(DeskError, match="4:00 New York"):
        build_plan(_view(now=now), "moo_100_lod", None, None)


def test_moo_is_refused_after_the_auction_cutoff():
    with pytest.raises(DeskError, match="9:28"):
        build_plan(_view(now=AFTER_CUTOFF), "moo_100_lod", None, None)


def test_moo_adding_to_a_long_protects_the_held_shares_on_their_own():
    plan = build_plan(_view(qty=50, avg=17.8), "moo_100_lod", None, None)
    alone = [intent for intent in plan.intents if intent.side == "SELL" and not intent.attach]
    assert plan.intents[0] is alone[0] and alone[0].qty == 50


def test_moo_respects_the_size_cap():
    with pytest.raises(DeskError, match="size cap"):
        build_plan(_view(max_shares=50), "moo_100_lod", None, None)


def _stop_pct(avg, stop_price):
    book = Book()
    book.r_dollars = 100
    position = Position("RKLB", 10, avg)
    stop = None if stop_price is None else Order("1", "RKLB", "SELL", 10, "STP", None, stop_price, "Submitted", "GTC")
    return _position_dict(book, position, avg, stop)["stopPct"]


def test_stop_pct_is_the_stop_distance_from_cost():
    assert _stop_pct(100.0, 99.0) == 1.0
    assert _stop_pct(50.0, 47.5) == 5.0


def test_stop_pct_goes_negative_when_the_stop_is_over_cost():
    assert _stop_pct(100.0, 101.0) == -1.0


def test_stop_pct_is_empty_without_a_stop():
    assert _stop_pct(100.0, None) is None
