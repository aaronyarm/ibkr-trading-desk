"""NYSE calendar against the exchange's published schedule."""

from datetime import date, datetime, time

from app import calendar
from app.bars import NY
from app.health import before_open, in_regular_session
from app.held import sessions_held


def test_2025_and_2026_match_the_published_nyse_holidays():
    assert sorted(calendar.holidays(2025)) == [
        date(2025, 1, 1), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18), date(2025, 5, 26),
        date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
    ]
    assert sorted(calendar.holidays(2026)) == [
        date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
        date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    ]
    assert sorted(calendar.early_closes(2025)) == [date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)]
    assert sorted(calendar.early_closes(2026)) == [date(2026, 11, 27), date(2026, 12, 24)]


def test_observed_rules():
    assert date(2027, 6, 18) in calendar.holidays(2027)  # Juneteenth on a Saturday
    assert date(2027, 12, 24) in calendar.holidays(2027)  # Christmas on a Saturday
    assert date(2027, 12, 31) not in calendar.holidays(2027)  # New Year 2028 on a Saturday is not moved
    assert date(2023, 1, 2) in calendar.holidays(2023)  # New Year on a Sunday


def test_days_in_trade_skip_weekends_and_holidays():
    # Entry Wed 2026-11-25, Thanksgiving Thu closed, Fri half day: day 2 on Friday, day 3 on Monday.
    assert sessions_held(date(2026, 11, 25), date(2026, 11, 27)) == 2
    assert sessions_held(date(2026, 11, 25), date(2026, 11, 30)) == 3


def test_session_checks_know_holidays_and_early_closes():
    assert not in_regular_session(datetime(2026, 11, 26, 11, 0, tzinfo=NY))  # Thanksgiving
    assert in_regular_session(datetime(2026, 11, 27, 12, 59, tzinfo=NY))
    assert not in_regular_session(datetime(2026, 11, 27, 13, 0, tzinfo=NY))  # early close
    assert not before_open(datetime(2026, 12, 25, 8, 0, tzinfo=NY))
    assert calendar.close_time(date(2026, 12, 24)) == time(13, 0)


def test_upcoming_lists_holidays_and_early_closes():
    items = calendar.upcoming(date(2026, 11, 1), 60)
    assert {"date": "2026-11-26", "name": "Thanksgiving", "close": None} in items
    assert {"date": "2026-11-27", "name": "Day after Thanksgiving", "close": "13:00"} in items
