"""The share count by itself: pure, with the clock given by the test."""

import random

import pytest

from app.share_count import CLOCK_SLACK_SECONDS, STEADY_AFTER_FILL_SECONDS, STEADY_SECONDS, ShareCount

WALL = 1_800_000_000.0


def held(shares, listing=1):
    counts = ShareCount()
    counts.full_list({("RKLB", listing): shares}, 0.0)
    return counts


def look(counts, shares, now):
    """A full list from IB, and the review that follows it."""
    counts.full_list({("RKLB", 1): shares} if shares is not None else {}, now)
    return counts.review(now, WALL + now)


def test_the_constants_are_the_approved_ones():
    assert (STEADY_SECONDS, STEADY_AFTER_FILL_SECONDS) == (30, 300)


def test_a_fill_and_its_count_agree_in_either_order():
    counts = held(100)
    counts.fill("RKLB", "1:5", False, 40, 1.0)
    assert not counts.trusted("RKLB") and (counts.told("RKLB"), counts.expected("RKLB")) == (100, 60)
    counts.row("RKLB", 1, 60, 2.0)
    assert counts.trusted("RKLB")
    counts.row("RKLB", 1, 20, 3.0)
    assert not counts.trusted("RKLB")
    counts.fill("RKLB", "1:6", False, 40, 4.0)
    assert counts.trusted("RKLB")


def test_a_repeated_late_or_out_of_order_total_never_counts_twice():
    counts = held(100)
    for total in (30, 10, 30, 50, 30, 50):
        counts.fill("RKLB", "1:5", False, total, 1.0)
    assert counts.expected("RKLB") == 50


def test_a_trade_made_elsewhere_is_taken_over_after_half_a_minute():
    counts = held(100)
    look(counts, 60, 10.0)
    assert look(counts, 60, 39.0) == [] and not counts.trusted("RKLB")
    assert look(counts, 60, 40.0) == [("RKLB", 100, 60)] and counts.trusted("RKLB")


def test_a_count_that_keeps_moving_is_not_taken_over():
    counts = held(100)
    for step in range(20):
        assert look(counts, 90 - step, 10.0 + 20 * step) == []


def test_a_known_fill_the_count_does_not_show_takes_five_minutes():
    counts = held(100)
    counts.fill("RKLB", "1:5", False, 40, 10.0)
    assert look(counts, 100, 300.0) == []
    assert look(counts, 100, 310.0) == [("RKLB", 60, 100)]


def test_a_lost_link_starts_the_wait_again():
    counts = held(100)
    look(counts, 60, 10.0)
    counts.link_lost()
    assert not counts.trusted("RKLB") and counts.review(39.0, WALL) == []
    assert look(counts, 60, 45.0) == [] and look(counts, 60, 74.0) == []
    assert look(counts, 60, 75.0) == [("RKLB", 100, 60)]


@pytest.mark.parametrize("hours", [1, 48])
def test_a_missing_holding_is_never_taken_for_sold_by_waiting(hours):
    counts = held(100)
    look(counts, None, 10.0)
    assert look(counts, None, 10.0 + hours * 3600) == [] and counts.missing("RKLB") and counts.high("RKLB") == 100
    look(counts, 100, 11.0 + hours * 3600)
    assert counts.trusted("RKLB")


def test_a_row_with_no_shares_is_a_sale_and_not_a_missing_holding():
    counts = held(100)
    look(counts, 0, 10.0)
    assert not counts.missing("RKLB") and look(counts, 0, 40.0) == [("RKLB", 100, 0)]


# A fill that comes after a new count was taken over.


def taken(after_fill):
    """100 held, and IB's count of 60 is taken over: 40 were sold by an order the desk did not hear about, or
    after a known buy that the count never showed."""
    counts = held(100)
    if after_fill:
        counts.fill("RKLB", "1:9", True, 10, 10.0)
        look(counts, 60, 10.0)
        assert look(counts, 60, 309.0) == []
        at = 310.0
    else:
        look(counts, 60, 10.0)
        at = 40.0
    assert look(counts, 60, at)[0][2] == 60 and counts.trusted("RKLB")
    return counts, at


@pytest.mark.parametrize("after_fill", [False, True], ids=["after 30 s", "after 5 min"])
def test_a_late_fill_that_is_in_the_accepted_count_is_not_counted_again(after_fill):
    counts, at = taken(after_fill)
    counts.fill("RKLB", "1:5", False, 40, at + 5, shares=40, made=WALL + 5, name="e1")
    assert counts.told("RKLB") == counts.expected("RKLB") == 60, "not taken off once more"
    assert not counts.trusted("RKLB"), "the desk can not tell, so it is uncertain"
    assert look(counts, 60, at + 300) == [] and look(counts, 60, at + 305) == [("RKLB", 60, 60)]
    assert counts.trusted("RKLB")


@pytest.mark.parametrize("after_fill", [False, True], ids=["after 30 s", "after 5 min"])
def test_a_late_fill_without_its_time_waits_for_the_time(after_fill):
    counts, at = taken(after_fill)
    counts.fill("RKLB", "1:5", False, 40, at + 5)
    assert counts.expected("RKLB") == 60 and not counts.trusted("RKLB") and counts.low("RKLB") == 20
    counts.fill("RKLB", "1:5", False, 40, at + 6, shares=40, made=WALL + at + CLOCK_SLACK_SECONDS + 1, name="e1")
    assert counts.expected("RKLB") == 20, "made after the count was taken over, so it is new"
    look(counts, 20, at + 7)
    assert counts.trusted("RKLB")


def test_a_fill_on_the_edge_of_the_accepted_count_is_uncertain():
    counts, at = taken(False)
    counts.fill("RKLB", "1:5", False, 40, at + 5, shares=40, made=WALL + at + CLOCK_SLACK_SECONDS - 1, name="e1")
    assert not counts.trusted("RKLB")


def test_an_order_sent_after_the_count_was_taken_over_counts_at_once():
    counts, at = taken(False)
    counts.fill("RKLB", "1:7", False, 60, at + 5, placed=WALL + at + 1)
    assert counts.expected("RKLB") == 0


def test_a_late_fill_told_by_status_execution_and_again_counts_for_one():
    counts, at = taken(False)
    for _ in range(3):
        counts.fill("RKLB", "1:5", False, 40, at + 5)
        counts.fill("RKLB", "1:5", False, 40, at + 5, shares=40, made=WALL + 5, name="e1")
    assert counts.open_fills("RKLB") == -40


def test_known_limit_an_outside_trade_of_the_same_size_hides_a_fill_until_ibs_count_shows_it():
    """Not what we want, but what happens today. 50 sold in TWS without a word, then the desk's own 50 fill. While
    IB's list still trails that fill, 50 and 50 look right although nothing is held. A test, so that a change shows."""
    counts = held(100)
    look(counts, 50, 10.0)
    assert not counts.trusted("RKLB")
    counts.fill("RKLB", "1:5", False, 50, 20.0, shares=50, made=WALL + 20, name="e1")
    look(counts, 50, 20.5)
    assert counts.trusted("RKLB"), "wrong: 0 are held"
    look(counts, 0, 21.0)
    assert not counts.trusted("RKLB"), "right as soon as IB's count shows the fill"


# A restart of the desk.


def test_the_count_survives_a_restart():
    counts = held(100)
    counts.fill("RKLB", "1:5", False, 40, 10.0)
    again = ShareCount()
    again.load(counts.dump())
    again.full_list({("RKLB", 1): 100}, 5.0)
    assert again.expected("RKLB") == 60 and not again.trusted("RKLB")
    again.fill("RKLB", "1:5", False, 40, 6.0)
    again.row("RKLB", 1, 60, 7.0)
    assert again.trusted("RKLB")


def test_a_holding_that_is_missing_after_a_restart_is_not_forgotten():
    again = ShareCount()
    again.load(held(100).dump())
    again.full_list({}, 5.0)
    assert again.missing("RKLB") and again.review(5000.0, WALL) == []


def test_a_restart_never_makes_an_unshown_fill_look_older():
    counts = held(100)
    counts.fill("RKLB", "1:5", False, 40, 10.0)
    again = ShareCount()
    again.load(counts.dump())
    again.full_list({("RKLB", 1): 100}, 5.0)
    assert again.review(36.0, WALL) == [] and again.review(306.0, WALL) != []


def test_only_so_many_orders_are_kept():
    from app.share_count import KEEP_ORDERS

    counts = held(100_000)
    for number in range(KEEP_ORDERS + 50):
        counts.fill("RKLB", f"1:{number}", False, 1, 1.0)
    assert len(counts.totals) == KEEP_ORDERS


# Whatever comes late, twice or in another order.


@pytest.mark.parametrize("seed", range(400))
def test_random_messages_never_make_a_wrong_count_look_certain(seed):
    """Fills reach the desk as a status and an execution, each late, more than once and in any order. IB's share
    rows come late too, but in their own order, as one link sends them. The count may only look certain and be
    wrong while IB has told neither the fill nor the shares. In the end it is always certain again, and right.

    Trades made elsewhere have odd sizes here. One of exactly the size of a fill that IB's rows do not show yet
    would match by coincidence. An exit asks IB for a new list before it believes a match, which is what guards that."""
    dice = random.Random(seed)
    counts, true, now, mail = held(200), 200, 0.0, []
    totals, untold, row_at = {}, set(), 0.0

    def deliver(item):
        at, _, kind, *rest = item
        if kind == "row":
            counts.row("RKLB", 1, rest[0], at)
            untold.difference_update(rest[1])
            return
        step, number, buy, total, more = rest
        counts.fill("RKLB", f"1:{number}", buy, total, at, **more)
        untold.discard(step)

    def right():
        if counts.trusted("RKLB") and not untold:
            assert counts.told("RKLB") == true, "certain and wrong"

    for step in range(dice.randint(5, 40)):
        now += dice.uniform(0.1, 20)
        kind = dice.choice(["fill", "fill", "outside", "list", "blip", "nothing"])
        while mail and mail[0][0] <= now:
            deliver(mail.pop(0))
            right()
        if kind in {"fill", "outside"}:
            number = dice.randint(1, 6)
            buy = number % 2 == 0
            shares = dice.randint(1, 30) + (2.0 ** -(step + 1) if kind == "outside" else 0)
            if not buy and shares > true:
                continue
            true += shares if buy else -shares
            row_at = max(row_at, now + dice.uniform(0, 8))
            if kind == "fill":
                totals[number] = totals.get(number, 0) + shares
                more = {"shares": shares, "made": WALL + now, "name": f"e{step}"}
                mail += [(now + dice.uniform(0, 8), dice.random(), "fill", step, number, buy, totals[number], how)
                         for how in [{}, more] * dice.randint(1, 3)]
            untold.add(step)
            # IB's own row ends the doubt about everything before it, also about a trade made elsewhere.
            mail.append((row_at, step, "row", true, set(range(step + 1))))
            mail.sort()
        if kind == "blip":
            counts.link_lost()
        if kind in {"list", "blip"}:
            # IB's list trails a fill just as its rows do.
            counts.full_list({("RKLB", 1): counts.told("RKLB")}, now)
            counts.review(now, WALL + now)
        right()
    for item in mail:
        now = max(now, item[0])
        deliver(item)
        right()
    for _ in range(80):
        now += 5
        counts.full_list({("RKLB", 1): true}, now)
        counts.review(now, WALL + now)
    assert counts.trusted("RKLB") and counts.told("RKLB") == counts.expected("RKLB") == true
