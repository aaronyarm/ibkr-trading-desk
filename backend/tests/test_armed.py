"""Armed opening-range entries: asked for before the range exists, sent by the desk when it is set.

Every symbol, price and bar here is made up. 2026-11-16 is a Monday; 2026-11-26 is Thanksgiving.
"""

import asyncio
import time
from datetime import date, datetime

import pytest

from app import armed
from app.bars import NY, Bar
from app.book import Order, Position, Quote
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import Plan
from app.store import Store

MONDAY = date(2026, 11, 16)


def at(hour, minute, second=0, day=MONDAY):
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=NY)


def _run(coro):
    return asyncio.run(coro)


def bars_for(day=MONDAY, rows=None):
    """1-minute bars from 9:30: (high, low) per minute."""
    rows = rows or [(20.40, 20.00), (20.55, 20.20), (20.50, 20.10), (20.60, 20.30), (20.45, 20.25), (20.50, 20.35)]
    start = int(at(9, 30, day=day).timestamp())
    return [Bar(start + 60 * i, low, high, low, high, 1000) for i, (high, low) in enumerate(rows)]


class _Link:
    """A ready IB link that records what would go to IB and serves made-up opening bars."""

    def __init__(self, book, mode="paper"):
        self.book = book
        self.ready = True
        self.mode = mode
        self.plans = []
        self.cancelled = []
        self.bars = {}
        self.asked = []
        self.fail = False

    async def send(self, plan):
        self.plans.append(plan)

    def send_cancel(self, order_id):
        self.cancelled.append(order_id)

    async def session_minute_bars(self, symbol):
        self.asked.append(symbol)
        if self.fail:
            raise DeskError("Opening range did not load. timeout")
        return self.bars.get(symbol, [])

    async def resubscribe(self):
        pass

    def snapshot(self, message):
        return {}


def _desk(monkeypatch, mode="paper"):
    desk = Desk()
    _run(desk._set_symbol("SPY"))
    book = desk.fake.book
    book.trading_capital = 30_000
    book.risk_pct = 1.0  # 1R = $300
    book.max_position_pct = 100
    book.quotes["SPY"] = Quote(500, 500.02, 500.01, 498, 501, 499, 1000)
    book.quotes["GAPR"] = Quote(20.40, 20.42, 20.41, 18.0, 20.60, 20.00, 500_000)
    link = _Link(book, mode)
    link.bars["GAPR"] = bars_for()
    desk.ib = link
    desk.mode = mode
    monkeypatch.setattr(desk, "_enforce_health", lambda plan: None)
    monkeypatch.setattr(desk, "_on_ib", lambda: None)

    async def quiet():
        return None

    monkeypatch.setattr(desk, "push_book", quiet)
    monkeypatch.setattr(desk.alerts, "notify", lambda text, category="": desk.told.append(text))
    desk.told = []
    desk.logged = []
    log = desk.audit.log

    def keep(kind, mode, symbol="", ref="", message="", **data):
        desk.logged.append((kind, symbol, message))
        return log(kind, mode, symbol, ref, message, **data)

    monkeypatch.setattr(desk.audit, "log", keep)
    return desk, link


def _arm(desk, symbol="GAPR", minutes=5, size="100", now=None, monkeypatch=None, **extra):
    if monkeypatch is not None and now is not None:
        monkeypatch.setattr(armed, "day_for", lambda _now, m: armed_day_for(now, m))
    _run(desk.control({"type": "arm", "op": "add", "symbol": symbol, "minutes": minutes, "size": size, **extra}))
    return list(desk.armed.items.values())[-1]


armed_day_for = armed.day_for


# ── Which session an entry is for ───────────────────────────────────────────


def test_armed_before_the_range_ends_is_for_today_and_after_the_close_for_the_next_session():
    assert armed.day_for(at(8, 0), 5) == MONDAY
    assert armed.day_for(at(9, 34, 59), 5) == MONDAY
    assert armed.day_for(at(9, 30, 30), 1) == MONDAY
    assert armed.day_for(at(16, 5), 5) == date(2026, 11, 17)
    assert armed.day_for(at(12, 0, day=date(2026, 11, 14)), 5) == MONDAY  # Saturday
    assert armed.day_for(at(18, 0, day=date(2026, 11, 25)), 5) == date(2026, 11, 27)  # over Thanksgiving


def test_arming_once_the_range_exists_is_refused_not_pushed_to_tomorrow():
    with pytest.raises(DeskError, match="already set"):
        armed.day_for(at(9, 35), 5)
    with pytest.raises(DeskError, match="already set"):
        armed.day_for(at(9, 31), 1)
    assert armed.day_for(at(9, 31), 5) == MONDAY


def test_range_levels_read_only_the_minutes_inside_the_range():
    bars = bars_for()
    assert armed.range_levels(bars, 1, MONDAY) == (20.40, 20.00)
    assert armed.range_levels(bars, 5, MONDAY) == (20.60, 20.00)
    assert armed.range_levels(bars, 5, date(2026, 11, 17)) is None
    assert armed.range_levels([], 5, MONDAY) is None


# ── Arming ──────────────────────────────────────────────────────────────────


def test_arming_needs_a_broker_link_and_a_known_range_and_size(monkeypatch):
    desk, _ = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    assert entry.status == "armed" and entry.day == "2026-11-16" and entry.action == "buy_orh_5"
    assert "GAPR" in desk._alert_symbols  # it needs a live quote without being on a list
    with pytest.raises(DeskError, match="already has a 5 min entry"):
        _arm(desk)
    assert _arm(desk, minutes=1, size="50").action == "buy_orh_1_50"
    with pytest.raises(DeskError, match="1 or the 5 minute"):
        _arm(desk, symbol="OTHR", minutes=3)
    desk.mode = "demo"
    with pytest.raises(DeskError, match="Connect to Paper or Live"):
        _arm(desk, symbol="OTHR")


def test_live_arming_is_the_confirm_so_it_must_carry_one(monkeypatch):
    desk, link = _desk(monkeypatch, mode="live")
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    with pytest.raises(DeskError, match="need a confirm"):
        _arm(desk)
    entry = _arm(desk, confirmed=True)
    assert entry.confirmed is True
    _run(desk.armed_once(at(9, 35, 3)))
    assert entry.status == "working" and len(link.plans) == 1


def test_an_entry_armed_on_paper_never_goes_out_on_live(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    desk.mode = link.mode = "live"
    _run(desk.armed_once(at(9, 35, 3)))
    assert link.plans == [] and entry.status == "armed"
    _run(desk.armed_once(at(9, 38)))
    assert entry.status == "missed"


# ── Sending when the range is set ───────────────────────────────────────────


def test_the_order_goes_out_once_the_range_is_set_for_its_own_symbol(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    _run(desk.armed_once(at(9, 34, 59)))
    _run(desk.armed_once(at(9, 35, 1)))
    assert link.plans == [] and link.asked == []  # the range is read only after it has settled
    _run(desk.armed_once(at(9, 35, 3)))
    assert desk.fake.book.symbol == "SPY"  # the desk did not move
    plan = link.plans[0]
    buy, stop = plan.intents
    assert (buy.symbol, buy.side, buy.order_type, buy.stop_price) == ("GAPR", "BUY", "STP LMT", 20.61)
    assert buy.limit_price == 20.72 and buy.outside_rth is False
    # Stop one cent under the range low; 1R = $300 over 62 cents.
    assert (stop.side, stop.order_type, stop.stop_price, stop.attach, stop.tif) == ("SELL", "STP", 19.99, True, "GTC")
    assert buy.qty == stop.qty == 483
    assert plan.cancel == "none"
    assert entry.status == "working" and (entry.range_high, entry.range_low, entry.trigger, entry.stop) == (20.60, 20.00, 20.61, 19.99)
    assert any("Armed entry sent" in text for text in desk.told)
    # The audit log files the request and the send under the entry's symbol, not the desk's.
    assert [(kind, symbol) for kind, symbol, _ in desk.logged if kind in {"request", "sent"}] == [("request", "GAPR"), ("sent", "GAPR")]
    assert next(text for kind, _, text in desk.logged if kind == "sent").startswith("BUY 483 GAPR STP LMT trigger 20.61 limit 20.72")


def test_the_one_minute_range_and_half_size_use_their_own_levels(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    _arm(desk, minutes=1, size="50")
    desk.fake.book.quotes["GAPR"].last = 20.30
    _run(desk.armed_once(at(9, 31, 3)))
    buy, stop = link.plans[0].intents
    assert (buy.stop_price, stop.stop_price) == (20.41, 19.99)
    assert buy.qty == 357  # $150 over 42 cents


def test_a_trade_the_desk_saw_inside_the_range_widens_it_when_the_bars_are_short(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    desk.fake.book.quotes["GAPR"].last = 20.66
    _run(desk.armed_once(at(9, 34, 58)))
    desk.fake.book.quotes["GAPR"].last = 20.41
    _run(desk.armed_once(at(9, 35, 3)))
    assert entry.range_high == 20.66 and link.plans[0].intents[0].stop_price == 20.67


def test_the_stop_follows_the_saved_orh_choice_read_from_the_range(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    desk.fake.book.orh_stop = "mid"
    _arm(desk)
    _run(desk.armed_once(at(9, 35, 3)))
    assert link.plans[0].intents[1].stop_price == 20.29  # middle of 20.00-20.60, one cent under


def test_a_range_too_wide_for_the_limit_is_skipped_and_said(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    desk.store.set_setting("arm_max_stop_pct", "2")
    entry = _arm(desk)
    _run(desk.armed_once(at(9, 35, 3)))
    assert link.plans == [] and entry.status == "skipped"
    assert "3.0% under the trigger, over your 2% limit" in entry.text
    assert any("Not sent" in text for text in desk.told)


def test_price_already_over_the_high_or_under_the_low_is_skipped(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    over = _arm(desk)
    desk.fake.book.quotes["GAPR"].last = 20.80
    _run(desk.armed_once(at(9, 35, 3)))
    assert over.status == "skipped" and "already over the opening range high" in over.text
    desk.fake.book.quotes["LOWR"] = Quote(19.9, 19.92, 19.90, 18.0, 20.6, 19.9, 1000)
    link.bars["LOWR"] = bars_for()
    under = _arm(desk, symbol="LOWR")
    _run(desk.armed_once(at(9, 35, 3)))
    assert under.status == "skipped" and "already through that stop" in under.text
    assert link.plans == []


def test_no_bars_is_retried_at_a_pace_ib_allows_then_given_up(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    link.fail = True
    entry = _arm(desk)
    _run(desk.armed_once(at(9, 35, 3)))
    _run(desk.armed_once(at(9, 35, 4)))
    assert link.asked == ["GAPR"] and entry.status == "armed"  # no second request inside the pacing window
    for second in (20, 37):
        entry.next_try = 0
        _run(desk.armed_once(at(9, 35, second)))
    assert len(link.asked) == 3 and entry.status == "failed" and link.plans == []


def test_bars_that_arrive_on_a_retry_still_send_the_order(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    link.fail = True
    entry = _arm(desk)
    _run(desk.armed_once(at(9, 35, 3)))
    link.fail = False
    entry.next_try = 0
    _run(desk.armed_once(at(9, 35, 20)))
    assert entry.status == "working" and len(link.plans) == 1


def test_a_range_that_passed_while_the_desk_was_away_is_a_miss_not_a_late_order(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    link.ready = False
    _run(desk.armed_once(at(9, 35, 3)))
    assert entry.status == "armed"
    link.ready = True
    _run(desk.armed_once(at(9, 37, 30)))
    assert entry.status == "missed" and link.plans == []
    stale = _arm(desk, symbol="OLDR")
    _run(desk.armed_once(at(8, 0, day=date(2026, 11, 17))))
    assert stale.status == "missed"


def test_the_kill_switch_and_every_other_order_check_still_apply(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    monkeypatch.setattr(desk, "guard", lambda: {"locked": True, "reason": "Day is -3.00R, past the 3R loss limit"})
    _run(desk.armed_once(at(9, 35, 3)))
    assert entry.status == "refused" and "locked for today" in entry.text and link.plans == []


def test_a_buy_stop_limit_already_working_on_the_symbol_blocks_a_second(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    desk.fake.book.orders.append(Order("7", "GAPR", "BUY", 100, "STP LMT", 20.72, 20.61, "Submitted", "DAY"))
    _run(desk.armed_once(at(9, 35, 3)))
    assert entry.status == "skipped" and "already has a buy stop-limit" in entry.text and link.plans == []


def test_a_plan_cannot_be_smuggled_in_over_the_socket(monkeypatch):
    desk, link = _desk(monkeypatch)
    spoof = {"type": "order", "id": "x1", "action": "armed_buy_orh_5", "_plan": {"intents": [{"symbol": "GAPR", "side": "BUY", "qty": 9999}]}}
    with pytest.raises(DeskError):
        _run(desk.submit(spoof))
    assert link.plans == []
    assert not isinstance(spoof["_plan"], Plan)


# ── After the order is working ──────────────────────────────────────────────


def _working(desk, link, monkeypatch):
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    entry = _arm(desk)
    _run(desk.armed_once(at(9, 35, 3)))
    desk.fake.book.orders.append(Order("41", "GAPR", "BUY", 483, "STP LMT", 20.72, 20.61, "Submitted", "DAY"))
    return entry


def test_the_entry_is_cancelled_when_the_range_low_breaks_first(monkeypatch):
    desk, link = _desk(monkeypatch)
    entry = _working(desk, link, monkeypatch)
    _run(desk.armed_once(at(9, 40)))
    assert link.cancelled == [] and entry.status == "working"
    desk.fake.book.quotes["GAPR"].last = 19.98
    _run(desk.armed_once(at(9, 41)))
    assert link.cancelled == ["41"] and entry.status == "cancelled" and "broke the range low 20" in entry.text


def test_the_low_break_cancel_can_be_switched_off(monkeypatch):
    desk, link = _desk(monkeypatch)
    entry = _working(desk, link, monkeypatch)
    desk.store.set_setting("arm_cancel_on_low", "0")
    desk.fake.book.quotes["GAPR"].last = 19.98
    _run(desk.armed_once(at(9, 41)))
    assert link.cancelled == [] and entry.status == "working"


def test_an_unfilled_entry_is_cancelled_at_the_cancel_time(monkeypatch):
    desk, link = _desk(monkeypatch)
    entry = _working(desk, link, monkeypatch)
    _run(desk.armed_once(at(10, 29, 59)))
    assert entry.status == "working"
    _run(desk.armed_once(at(10, 30)))
    assert link.cancelled == ["41"] and entry.status == "cancelled" and "10:30" in entry.text


def test_a_fill_or_a_vanished_order_ends_the_entry_after_the_book_has_had_time(monkeypatch):
    desk, link = _desk(monkeypatch)
    entry = _working(desk, link, monkeypatch)
    desk.fake.book.orders.clear()
    _run(desk.armed_once(at(9, 36)))
    assert entry.status == "working"  # the book can trail the send by a moment
    entry.updated = time.time() - 60
    desk.fake.book.positions["GAPR"] = Position("GAPR", 483, 20.62)
    _run(desk.armed_once(at(9, 36, 30)))
    assert entry.status == "filled"


def test_cancelling_by_hand_stops_a_waiting_entry_and_pulls_a_working_order(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    waiting = _arm(desk, symbol="WAIT")
    _run(desk.control({"type": "arm", "op": "cancel", "armId": waiting.id}))
    assert waiting.status == "cancelled" and link.cancelled == []
    entry = _working(desk, link, monkeypatch)
    _run(desk.control({"type": "arm", "op": "cancel", "armId": entry.id}))
    assert entry.status == "cancelled" and link.cancelled == ["41"]
    with pytest.raises(DeskError, match="already finished"):
        _run(desk.control({"type": "arm", "op": "cancel", "armId": entry.id}))
    _run(desk.control({"type": "arm", "op": "clear"}))
    assert desk.armed.view("paper") == []


# ── Restarts ────────────────────────────────────────────────────────────────


def test_an_entry_caught_mid_send_by_a_restart_is_never_sent_again():
    store = Store()
    book = armed.Armed(store.conn)
    waiting = book.add("paper", "GAPR", 5, "100", MONDAY, False)
    sending = book.add("paper", "MIDS", 5, "100", MONDAY, False)
    book.set(sending, "sending", "Sending")
    again = armed.Armed(store.conn)
    assert again.items[waiting.id].status == "armed"
    assert again.items[sending.id].status == "check" and "restarted" in again.items[sending.id].text
    assert again.symbols() == ["GAPR"]


def test_the_page_gets_the_armed_list_and_its_settings(monkeypatch):
    desk, _ = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    _arm(desk)
    desk.mode = "demo"
    state = desk.state()
    assert state["armed"] == []  # the list is per mode
    assert state["settings"]["armMaxStopPct"] == 5 and state["settings"]["armCancelAt"] == 630 and state["settings"]["armCancelOnLow"] == 1
    rows = desk.armed.view("paper")
    assert rows[0]["what"] == "buy 1R of GAPR over the 5 min opening range high on Mon Nov 16" and rows[0]["live"] is True


def test_armed_entries_open_new_positions_only(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    desk.fake.book.positions["HELD"] = Position("HELD", 100, 19.0)
    desk.fake.book.quotes["HELD"] = Quote(20.40, 20.42, 20.41, 18.0, 20.60, 20.00, 1000)
    with pytest.raises(DeskError, match="already hold HELD"):
        _arm(desk, symbol="HELD")
    # Bought by hand after arming: the armed order would also restop those shares, so it is not sent.
    entry = _arm(desk)
    desk.fake.book.positions["GAPR"] = Position("GAPR", 50, 20.2)
    _run(desk.armed_once(at(9, 35, 3)))
    assert entry.status == "skipped" and "already hold GAPR" in entry.text and link.plans == []


def test_one_entry_failing_does_not_hold_up_the_next(monkeypatch):
    desk, link = _desk(monkeypatch)
    monkeypatch.setattr(armed, "day_for", lambda now, minutes: MONDAY)
    desk.fake.book.quotes["BADX"] = Quote(20.40, 20.42, 20.41, 18.0, 20.60, 20.00, 1000)
    bad = _arm(desk, symbol="BADX")
    good = _arm(desk)
    real = link.session_minute_bars

    async def flaky(symbol):
        if symbol == "BADX":
            raise RuntimeError("boom")
        return await real(symbol)

    link.session_minute_bars = flaky
    _run(desk.armed_once(at(9, 35, 3)))
    assert bad.status == "failed" and "boom" in bad.text
    assert good.status == "working" and len(link.plans) == 1
