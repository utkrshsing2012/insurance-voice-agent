from datetime import date, datetime, timedelta, timezone

import pytest

from premium_agent.rules import INDIA, CaseView, Next, check_promise, next_action

LAST = date(2027, 2, 15)


def at(day, hour=11, minute=0):
    return datetime(2027, 2, day, hour, minute, tzinfo=INDIA)


def case(**changes):
    return CaseView(**{"status": "open", "do_not_call": False, "last_date": LAST, **changes})


@pytest.mark.parametrize("view, now, expected", [
    (case(), at(5), Next.CALL),
    (case(), at(5, 9, 59), Next.WAIT),
    (case(), at(5, 10), Next.CALL),
    (case(), at(5, 18, 59), Next.CALL),
    (case(), at(5, 19), Next.WAIT),
    (case(), at(15), Next.CALL),                      # last date itself is allowed
    (case(), at(16), Next.STAFF),
    (case(do_not_call=True), at(5), Next.NOTHING),
    (case(do_not_call=True), at(16), Next.NOTHING),
    (case(status="with_staff"), at(5), Next.NOTHING),
    (case(status="paid"), at(16), Next.NOTHING),
    (case(tries=1, last_call_date=date(2027, 2, 5)), at(5), Next.WAIT),
    (case(tries=2, last_call_date=date(2027, 2, 5)), at(6), Next.CALL),
    (case(tries=3, last_call_date=date(2027, 2, 5)), at(6), Next.STAFF),
    (case(tries=1, call_back_at=at(6, 17)), at(6, 16), Next.WAIT),
    (case(tries=1, call_back_at=at(6, 17)), at(6, 17), Next.CALL),
    # promises
    (case(open_promise=date(2027, 2, 10)), at(10), Next.WAIT),
    (case(open_promise=date(2027, 2, 10)), at(11), Next.CALL),
    (case(open_promise=LAST), at(16), Next.STAFF),    # no call after the last date
    (case(missed_promises=2, last_missed=date(2027, 2, 8)), at(9), Next.STAFF),
    (case(missed_promises=1, last_missed=date(2027, 2, 8), open_promise=date(2027, 2, 10)), at(11), Next.STAFF),
    (case(missed_promises=1, last_missed=date(2027, 2, 8), tries=3), at(9), Next.CALL),
    (case(missed_promises=1, last_missed=date(2027, 2, 8), last_call_date=date(2027, 2, 9)), at(10), Next.STAFF),
])
def test_next_action(view, now, expected):
    assert next_action(view, now)[0] is expected


def test_uses_india_time_whatever_zone_it_is_given():
    # 8 pm UTC on the 15th is already the 16th in India.
    assert next_action(case(), datetime(2027, 2, 15, 20, tzinfo=timezone.utc))[0] is Next.STAFF
    assert next_action(case(), datetime(2027, 2, 5, 5, tzinfo=timezone.utc))[0] is Next.CALL


def test_time_without_a_zone_is_refused():
    with pytest.raises(ValueError):
        next_action(case(), datetime(2027, 2, 5, 11))


def test_promise_dates():
    today = date(2027, 2, 5)
    assert check_promise(today - timedelta(days=1), today, LAST) == "past"
    assert check_promise(today, today, LAST) == "ok"
    assert check_promise(LAST, today, LAST) == "ok"
    assert check_promise(LAST + timedelta(days=1), today, LAST) == "too_late"
