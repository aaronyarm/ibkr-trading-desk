"""NYSE trading calendar: full holidays and 1 pm early closes, by rule, for any year.

Rules (NYSE since 2022):
  New Year's Day        Jan 1; on a Sunday the Monday after. On a Saturday it is not moved.
  Martin Luther King    3rd Monday of January
  Washington's Birthday 3rd Monday of February
  Good Friday           2 days before Easter Sunday
  Memorial Day          last Monday of May
  Juneteenth            Jun 19, observed (from 2022)
  Independence Day      Jul 4, observed
  Labor Day             1st Monday of September
  Thanksgiving          4th Thursday of November
  Christmas             Dec 25, observed
Observed: a Saturday holiday moves to the Friday before, a Sunday one to the Monday after.
Early close at 13:00 New York: Jul 3 when Jul 4 falls Tuesday to Friday; the Friday after
Thanksgiving; Dec 24 when it is a Monday to Thursday.
One-off closures (national days of mourning and the like) are not in any rule; add them to EXTRA.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from functools import lru_cache

OPEN = time(9, 30)
CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
# Unscheduled closures announced by NYSE: date -> name.
EXTRA: dict[date, str] = {}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    """Anonymous Gregorian algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@lru_cache(maxsize=64)
def holidays(year: int) -> dict[date, str]:
    days = {}
    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:
        days[_observed(new_year)] = "New Year's Day"
    days[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    days[_nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    days[_easter(year) - timedelta(days=2)] = "Good Friday"
    days[_last_weekday(year, 5, 0)] = "Memorial Day"
    if year >= 2022:
        days[_observed(date(year, 6, 19))] = "Juneteenth"
    days[_observed(date(year, 7, 4))] = "Independence Day"
    days[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    days[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving"
    days[_observed(date(year, 12, 25))] = "Christmas"
    days.update({day: name for day, name in EXTRA.items() if day.year == year})
    return days


@lru_cache(maxsize=64)
def early_closes(year: int) -> dict[date, str]:
    days = {}
    july4 = date(year, 7, 4)
    if 1 <= july4.weekday() <= 4:
        days[date(year, 7, 3)] = "Day before Independence Day"
    days[_nth_weekday(year, 11, 3, 4) + timedelta(days=1)] = "Day after Thanksgiving"
    eve = date(year, 12, 24)
    if eve.weekday() <= 3:
        days[eve] = "Christmas Eve"
    return days


def holiday_name(day: date) -> str | None:
    return holidays(day.year).get(day)


def is_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in holidays(day.year)


def close_time(day: date) -> time:
    return EARLY_CLOSE if day in early_closes(day.year) else CLOSE


def trading_days(start: date, end: date) -> int:
    """Trading days from start to end, both counted. 0 when end is before start."""
    count = 0
    current = start
    while current <= end:
        if is_trading_day(current):
            count += 1
        current += timedelta(days=1)
    return count


def next_trading_day(day: date) -> date:
    current = day + timedelta(days=1)
    while not is_trading_day(current):
        current += timedelta(days=1)
    return current


def upcoming(start: date, days: int = 400) -> list[dict]:
    """Holidays and early closes from `start` on, for the page's session clock."""
    out = []
    end = start + timedelta(days=days)
    for year in range(start.year, end.year + 1):
        for day, name in holidays(year).items():
            if start <= day <= end:
                out.append({"date": day.isoformat(), "name": name, "close": None})
        for day, name in early_closes(year).items():
            if start <= day <= end and is_trading_day(day):
                out.append({"date": day.isoformat(), "name": name, "close": "13:00"})
    return sorted(out, key=lambda item: item["date"])
