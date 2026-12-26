"""Live trading: the account gate, the port gate, the live order guard and live-only settings."""

from contextlib import nullcontext
import asyncio

import pytest

from app.book import Position, Quote, load_settings
from app.desk import Desk
from app.errors import DeskError
from app.hotkeys import Intent, Plan
from app.ib import client as ib_client
from app.ib.client import IbBroker
from app.ib.session import assert_local
from app.store import Store


def _run(coro):
    return asyncio.run(coro)


class _Accounts:
    def __init__(self, accounts):
        self.accounts = accounts
        self.connected = True

    def managedAccounts(self):
        return list(self.accounts)

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False

    async def connectAsync(self, *args, **kwargs):
        self.connected = True


def _live_broker(accounts, expected="U1234567"):
    broker = IbBroker(Store(), lambda: None, "live", expected)
    broker.ib = _Accounts(accounts)
    return broker


@pytest.mark.parametrize("accounts", [["DU1234567"], ["U7654321"], ["U1234567", "U7654321"], [], ["DU1", "U1234567"]])
def test_live_refuses_any_login_but_the_one_account(accounts):
    broker = _live_broker(accounts)
    with pytest.raises(DeskError, match="not the live account"):
        broker._check_accounts()
    assert broker.ready is False


def test_live_takes_the_one_account_whatever_its_case():
    broker = _live_broker(["u1234567"])
    broker._check_accounts()


def test_paper_still_refuses_a_real_account():
    broker = IbBroker(Store(), lambda: None)
    broker.ib = _Accounts(["U1234567"])
    with pytest.raises(DeskError, match="not a paper account"):
        broker._check_accounts()


def test_live_broker_needs_an_account_and_a_known_mode():
    with pytest.raises(DeskError):
        IbBroker(Store(), lambda: None, "live", "")
    with pytest.raises(DeskError):
        IbBroker(Store(), lambda: None, "cash", "U1")


def test_live_reconnect_into_the_wrong_account_stops_for_good(monkeypatch):
    monkeypatch.setattr(ib_client, "reconnect_delay", lambda attempt: 0)
    broker = _live_broker(["U7654321"])
    broker.ib.connected = False
    broker.want = True
    broker._endpoint = ("127.0.0.1", 4001, 1)
    _run(broker._reconnect())
    assert broker.want is False
    assert broker.ready is False
    assert "Reconnect stopped" in broker.book.note


def test_ports_match_the_mode():
    assert_local("127.0.0.1", 4001, "live")
    assert_local("127.0.0.1", 7496, "live")
    assert_local("127.0.0.1", 4002, "paper")
    for port in (4002, 7497, 5000):
        with pytest.raises(DeskError, match="not a live session"):
            assert_local("127.0.0.1", port, "live")
    for port in (4001, 7496):
        with pytest.raises(DeskError, match="not a paper session"):
            assert_local("127.0.0.1", port, "paper")
    with pytest.raises(DeskError, match="this computer"):
        assert_local("10.0.0.5", 4001, "live")


def test_live_settings_are_kept_apart_from_paper():
    store = Store()
    store.set_setting("max_notional", "50000")
    store.set_setting("risk_pct", "1")
    paper = IbBroker(store, lambda: None)
    live = IbBroker(store, lambda: None, "live", "U1")
    assert paper.book.max_notional == 50000
    assert live.book.max_notional == 5000
    assert live.book.trading_capital == 0
    assert live.book.risk_pct == 0.25
    store.set_setting("live.max_notional", "8000")
    load_settings(live.book, store, "live")
    load_settings(paper.book, store, "paper")
    assert live.book.max_notional == 8000
    assert paper.book.max_notional == 50000


def test_settings_saved_while_live_land_on_live_only():
    async def go():
        desk = Desk()
        desk.ib = IbBroker(desk.store, lambda: None, "live", "U1")
        desk.mode = "live"
        await desk.update_settings({"maxNotional": 7000, "riskPct": 0.5})
        assert desk.store.get_setting("live.max_notional") == "7000.0"
        assert desk.store.get_setting("max_notional") == "50000"
        assert desk.ib.book.max_notional == 7000
        assert desk.fake.book.max_notional == 50000

    _run(go())


class _Sent:
    """A ready live link that records what would go to IB."""

    def __init__(self, book):
        self.book = book
        self.ready = True
        self.mode = "live"
        self.plans = []

    def exit_first(self, _symbols):
        return nullcontext()

    async def send(self, plan):
        self.plans.append(plan)

    def snapshot(self, message):
        return {}


def _live_desk(monkeypatch, notional=5000):
    desk = Desk()
    _run(desk._set_symbol("SOUN"))
    book = desk.fake.book
    book.quotes["SOUN"] = Quote(10, 10.02, 10.01, 9.8, 10.5, 9.5, 1000)
    book.positions["SOUN"] = Position("SOUN", 100, 9.5)
    book.max_notional = notional
    sent = _Sent(book)
    desk.ib = sent
    desk.mode = "live"
    monkeypatch.setattr(desk, "_enforce_health", lambda plan: None)
    monkeypatch.setattr(desk, "_on_ib", lambda: None)
    return desk, sent


def test_live_buy_without_a_confirm_is_refused(monkeypatch):
    desk, sent = _live_desk(monkeypatch)
    with pytest.raises(DeskError, match="need a confirm"):
        _run(desk.submit({"type": "order", "id": "a", "action": "buy_10"}))
    assert sent.plans == []


def test_live_buy_with_a_confirm_goes_out(monkeypatch):
    desk, sent = _live_desk(monkeypatch)
    reply = _run(desk.submit({"type": "order", "id": "a", "action": "buy_10", "confirmed": True}))
    assert reply["ok"]
    assert "BUY" in [intent.side for intent in sent.plans[0].intents]


def test_live_sells_and_stops_never_wait_for_a_confirm(monkeypatch):
    desk, sent = _live_desk(monkeypatch)
    _run(desk.submit({"type": "order", "id": "s", "action": "sell_50"}))
    _run(desk.submit({"type": "order", "id": "f", "action": "flatten"}))
    assert len(sent.plans) == 2
    assert all(intent.side == "SELL" for plan in sent.plans for intent in plan.intents)


def test_live_cap_is_checked_on_the_server_for_every_buy(monkeypatch):
    desk, _ = _live_desk(monkeypatch, notional=5000)
    book = desk.fake.book
    over = Plan(intents=[Intent("SOUN", "BUY", 501, "LMT", limit_price=10.0)])
    under = Plan(intents=[Intent("SOUN", "BUY", 499, "LMT", limit_price=10.0)])
    with pytest.raises(DeskError, match=r"\$5,010 is over the live cap of \$5,000"):
        desk._enforce_live(book, over, {"confirmed": True})
    desk._enforce_live(book, under, {"confirmed": True})
    sell = Plan(intents=[Intent("SOUN", "SELL", 5000, "STP", stop_price=9.0)])
    desk._enforce_live(book, sell, {})


def test_live_guard_is_off_on_paper(monkeypatch):
    desk, _ = _live_desk(monkeypatch)
    desk.mode = "paper"
    plan = Plan(intents=[Intent("SOUN", "BUY", 10_000, "LMT", limit_price=10.0)])
    desk._enforce_live(desk.fake.book, plan, {})


def test_live_alert_entry_runs_only_with_the_traders_ok(monkeypatch):
    desk, sent = _live_desk(monkeypatch)
    notes = []
    monkeypatch.setattr(desk.alerts, "notify", lambda text, **kw: notes.append(text))

    async def go():
        await desk.run_alert_action(1, "SOUN", "buy_10")
        assert sent.plans == []
        assert "need a confirm" in notes[-1]
        await desk.run_alert_action(2, "SOUN", "buy_10", confirmed=True)
        assert len(sent.plans) == 1

    _run(go())


def test_live_cap_prices_a_market_buy_off_its_own_symbol(monkeypatch):
    """A market buy on another symbol (an alert, an armed entry) is capped at that symbol's price, not the chart's."""
    from app.book import Quote

    desk, _ = _live_desk(monkeypatch, notional=5000)
    book = desk.fake.book
    book.quotes["CHEAP"] = Quote(1.0, 1.01, 1.0, 1.0, 1.0, 1.0, 0)
    book.quotes["DEAR"] = Quote(100.0, 100.1, 100.0, 100.0, 100.0, 100.0, 0)
    book.symbol = "CHEAP"
    with pytest.raises(DeskError, match="over the live cap"):
        desk._enforce_live(book, Plan(intents=[Intent("DEAR", "BUY", 60, "MKT")]), {"confirmed": True})
