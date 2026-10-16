"""Fixes from the IBKR API audit: stop lifetime, adds, data checks, rejects, rounding, debounce, timing, kill switch."""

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
