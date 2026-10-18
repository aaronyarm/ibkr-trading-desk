"""Trading capital that follows the account's cash."""

import asyncio

import pytest

from app.book import Book, Quote, apply_risk, make_view, public_state
from app.desk import Desk
from app.errors import DeskError


def _book(**extra):
    book = Book()
    book.cash = 12_000
    book.net_override = 100_000
    book.trading_capital = 20_000
    book.risk_pct = 1.0
    for key, value in extra.items():
        setattr(book, key, value)
    return book


def test_typed_capital_is_used_when_the_switch_is_off():
    book = _book()
    apply_risk(book)
    assert book.account_size == 20_000 and book.r_dollars == 200


def test_capital_follows_cash_when_the_switch_is_on():
    book = _book(capital_from_cash=True)
    apply_risk(book)
    assert book.account_size == 12_000 and book.r_dollars == 120
    book.cash = 8_000
    apply_risk(book)
    assert book.r_dollars == 80


def test_negative_cash_counts_as_no_capital_and_blocks_entries():
    book = _book(capital_from_cash=True, cash=-500)
    book.quotes[book.symbol] = Quote(18.4, 18.42, 18.41, 18.0, 19.0, 17.5, 1000)
    apply_risk(book)
    assert book.account_size == 0 and book.r_dollars == 0
    with pytest.raises(DeskError, match="no free cash"):
        make_view(book)


def test_state_carries_cash_and_the_switch():
    settings = public_state(_book(capital_from_cash=True), "paper", True, "")["settings"]
    assert settings["capitalFromCash"] is True and settings["cash"] == 12_000


def test_switch_is_a_saved_setting():
    desk = Desk()
    asyncio.run(desk.update_settings({"capitalFromCash": True}))
    assert desk.fake.book.capital_from_cash is True
    asyncio.run(desk.update_settings({"capitalFromCash": False}))
    assert desk.fake.book.capital_from_cash is False
