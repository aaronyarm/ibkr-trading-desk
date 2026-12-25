"""Part-covered positions, working buys under the kill switch, and the checks on a moved buy."""

import asyncio
from types import SimpleNamespace

import pytest

from app import desk as desk_module
from app.audit import ny_day
from app.book import Book, Order, Position, Quote, _positions, public_state, uncovered
from app.desk import Desk, portfolio
from app.errors import DeskError


def _run(coro):
    return asyncio.run(coro)


def _stop(order_id, qty, price, parent="", symbol="RKLB"):
    return Order(order_id, symbol, "SELL", qty, "STP", None, price, "Submitted", "GTC", parent=parent)


def _buy(order_id="9", qty=10, limit=18.0, stop=None, kind="LMT", symbol="RKLB", status="Submitted"):
    return Order(order_id, symbol, "BUY", qty, kind, limit, stop, status, "DAY")


class _Link:
    """A ready IB link that records what would go out."""

    def __init__(self, book):
        self.book = book
        self.ready = True
        self.want = False  # no reconnect to start
        self.cancelled = []
        self.plans = []

    def send_cancel(self, order_id):
        self.cancelled.append(order_id)

    def snapshot(self, message):
        return public_state(self.book, "paper", self.ready, message)

    async def send(self, plan):
        self.plans.append(plan)


def _desk(mode="paper", held=0, orders=()):
    desk = Desk()
    book = Book(account_id="DU1", note="")
    book.symbol = "RKLB"
    book.quotes["RKLB"] = Quote(20.0, 20.02, 20.01, 19.5, 20.5, 19.0, 1000)
    book.r_dollars = 100
    book.max_loss_r = 3
    book.max_shares, book.max_notional = 1000, 5000
    if held:
        book.positions["RKLB"] = Position("RKLB", held, 20.0)
    book.orders.extend(orders)
    book.day_override, book.day_override_day = 0.0, ny_day()
    desk.ib = _Link(book)
    desk.mode = mode
    desk.health = lambda: {"ok": True, "reason": ""}
    desk._enforce_health = lambda plan: None
    desk._on_ib = lambda: None
    return desk


def _lock(desk):
    desk.ib.book.day_override = -100_000.0
    assert desk.guard()["locked"]


# Part-covered positions


def test_a_stop_for_part_of_the_position_alerts_with_the_count():
    desk = _desk(held=100, orders=[_stop("1", 20, 19.0)])
    desk.watch_once(now=100.0)
    assert not desk.alerts.queue
    desk.watch_once(now=131.0)
    desk.watch_once(now=200.0)
    assert list(desk.alerts.queue) == ["Desk · RKLB: 80 of 100 shares held have NO protective stop."]
    desk.ib.book.orders[0].qty = 100
    desk.watch_once(now=205.0)
    assert desk.alerts.queue[-1] == "Desk · RKLB is protected again."


def test_losing_the_rest_of_the_cover_alerts_again_after_its_own_grace():
    desk = _desk(held=100, orders=[_stop("1", 20, 19.0)])
    for now in (0.0, 31.0, 100.0):
        desk.watch_once(now=now)
    desk.ib.book.orders.clear()
    desk.watch_once(now=105.0)
    assert len(desk.alerts.queue) == 1
    desk.watch_once(now=131.0)
    assert desk.alerts.queue[-1] == "Desk · RKLB: 100 shares held with NO protective stop."


def test_a_gap_after_a_reconnect_is_told_again():
    desk = _desk(held=100)
    desk.watch_once(now=0.0)
    desk.watch_once(now=31.0)
    desk.ib.ready = False
    desk.watch_once(now=40.0)
    desk.ib.ready = True
    desk.ib.book.orders.append(_stop("1", 100, 19.0))
    desk.watch_once(now=50.0)
    desk.ib.book.orders.clear()
    desk.watch_once(now=60.0)
    desk.watch_once(now=91.0)
    assert sum("NO protective stop" in text for text in desk.alerts.queue) == 2


def test_two_stops_add_up_and_a_waiting_stop_does_not_count():
    book = _desk(held=100, orders=[_stop("1", 60, 19.0), _stop("2", 40, 18.0)]).ib.book
    assert uncovered(book, "RKLB") == 0
    book.orders[1].parent = "9"
    book.orders.append(_buy())
    assert uncovered(book, "RKLB") == 40


def test_risk_counts_each_stop_for_its_own_shares():
    book = _desk(held=100, orders=[_stop("1", 60, 19.0), _stop("2", 20, 21.0)]).ib.book
    row = _positions(book)[0]
    assert row["uncovered"] == 20
    assert row["openRisk"] == 40.0  # 60 x $1 at risk less 20 x $1 locked in
    assert row["riskDollars"] == 60.6  # 60 x (20.01 - 19); the stop over the last adds nothing
    assert row["breakeven"] is False and row["lockedR"] is None
    assert portfolio([row], {"netLiq": 30000, "rDollars": 100}, set(), {})["unprotected"] == ["RKLB"]


def test_breakeven_needs_every_share_stopped_at_cost():
    book = _desk(held=100, orders=[_stop("1", 80, 20.0)]).ib.book
    assert _positions(book)[0]["breakeven"] is False
    book.orders[0].qty = 100
    assert _positions(book)[0]["breakeven"] is True


# Working buys under the kill switch


def test_the_kill_switch_cancels_working_buys_and_leaves_sells():
    limit = Order("3", "RKLB", "SELL", 10, "LMT", 25.0, None, "Submitted", "GTC")
    desk = _desk(held=100, orders=[_stop("1", 90, 19.0), limit, _buy("9"), _buy("10", status="PendingCancel")])
    _run(desk.push_book())
    assert desk.ib.cancelled == []
    _lock(desk)
    _run(desk.push_book())
    _run(desk.push_book())
    assert desk.ib.cancelled == ["9"]
    assert sum("cancelling working buys: BUY 10 RKLB" in text for text in desk.alerts.queue) == 1


def test_a_buy_that_covers_a_short_is_not_cancelled():
    desk = _desk(held=-10, orders=[_buy()])
    _lock(desk)
    _run(desk.push_book())
    assert desk.ib.cancelled == []


def test_a_cancel_that_does_not_land_is_retried_then_told(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(desk_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    desk = _desk(orders=[_buy()])
    _lock(desk)
    for _ in range(6):
        desk._pull_buys()
        clock[0] += desk_module.PULL_RETRY
    assert desk.ib.cancelled == ["9"] * desk_module.PULL_TRIES
    assert sum("STILL WORKING" in text for text in desk.alerts.queue) == 1


def test_nothing_is_cancelled_while_the_link_is_down():
    desk = _desk(orders=[_buy()])
    _lock(desk)
    desk.ib.ready = False
    assert desk._pull_buys() is False
    desk.ib.ready = True
    assert desk._pull_buys() is True


def test_the_demo_kill_switch_cancels_buys_too():
    desk = Desk()
    desk.fake.book.orders.append(_buy("b9", limit=1.0))
    desk.fake.book.max_loss_r = 1
    desk.fake.book.realized = -100_000
    _run(desk.push_book())
    assert not [order for order in desk.fake.book.orders if order.side == "BUY"]


# Moving a buy


def _move(desk, price, order_id="9", **extra):
    return _run(desk.submit({"type": "modify", "id": f"m{price}", "orderId": order_id, "price": price, **extra}))


def test_a_buy_limit_moves_down_but_not_up_while_locked():
    desk = _desk(orders=[_buy()])
    _lock(desk)
    with pytest.raises(DeskError, match="Entries are locked"):
        _move(desk, 20.5)
    assert desk.ib.plans == []
    assert _move(desk, 17.0)["ok"]


def test_a_sell_stop_moves_while_locked():
    desk = _desk(held=100, orders=[_stop("1", 100, 19.0)])
    _lock(desk)
    assert _move(desk, 19.5, order_id="1")["ok"]


def test_a_buy_stop_is_checked_both_ways():
    desk = _desk(orders=[_buy(kind="STP LMT", stop=22.0, limit=22.1)])
    _lock(desk)
    for price in (21.0, 23.0):
        with pytest.raises(DeskError, match="Entries are locked"):
            _move(desk, price)


def test_a_move_over_the_size_cap_is_refused():
    desk = _desk(orders=[_buy(qty=250)])
    with pytest.raises(DeskError, match="over the size cap"):
        _move(desk, 20.5)
    assert _move(desk, 19.0)["ok"]


def test_a_move_up_runs_the_quote_check():
    desk = _desk(orders=[_buy()])

    def stale(plan):
        raise DeskError("Entries are blocked: stale")

    desk._enforce_health = stale
    with pytest.raises(DeskError, match="blocked"):
        _move(desk, 19.0)
    assert _move(desk, 17.0)["ok"]


def test_a_live_move_up_needs_the_confirm():
    desk = _desk("live", orders=[_buy()])
    with pytest.raises(DeskError, match="need a confirm"):
        _move(desk, 19.0)
    assert _move(desk, 19.01, confirmed=True)["ok"]
    assert _move(desk, 17.0)["ok"]


def test_the_move_preview_shows_the_new_risk():
    desk = _desk("live", orders=[_buy(), _stop("10", 10, 17.0, parent="9")])
    reply = _run(desk.preview({"type": "preview", "kind": "modify", "orderId": "9", "price": 19.0, "key": "k"}))
    assert reply["ok"] and reply["lines"] == ["Move 9 limit to 19.0"]
    assert reply["shares"] == 10 and reply["risk"] == 20.0
    assert desk.ib.plans == []
