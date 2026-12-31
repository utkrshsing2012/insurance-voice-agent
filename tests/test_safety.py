"""Tests that try to break the rules, not just follow the script."""
import random
from datetime import date, datetime, timedelta

import pytest

from premium_agent.call import REASONS, Call, Heard, Kind, Step
from premium_agent.demo import play
from premium_agent.rules import INDIA
from premium_agent.scenarios import AMOUNT, DUE, LAST, NOW, SCENARIOS, H
from premium_agent.store import CallNotAllowed, SavedCall, add_case, daily_check, record_payment
from premium_agent.wording import to_text


def new_case(db):
    return add_case(db, "Asha Rao", AMOUNT, DUE, LAST)


def count(db, table):
    return db.execute(f"SELECT count(*) n FROM {table}").fetchone()["n"]


def status(db, case):
    return db.execute("SELECT status FROM cases WHERE id = %s", (case,)).fetchone()["status"]


class FakeActions:
    def __init__(self):
        self.log = []

    def policy_facts(self):
        self.log.append("facts")
        return {"amount_rupees": AMOUNT, "due_date": DUE, "last_date": LAST}

    def send_payment_link(self):
        self.log.append("link")

    def save_promise(self, pay_by):
        assert NOW.date() <= pay_by <= LAST
        self.log.append("promise")

    def hand_to_person(self, reason, summary):
        self.log.append("staff")

    def stop_calling(self):
        self.log.append("stop")


def test_20000_random_conversations_never_break_a_rule():
    rng = random.Random(7)
    days = [None, date(1991, 1, 1), NOW.date() - timedelta(days=1), date(2027, 2, 10), LAST, date(2027, 2, 20)]
    details = ["", "what_is_a_lapse", "who_is_calling", "payment_details", "policy number", *REASONS]
    not_a_clear_yes = {Kind.NO, Kind.WRONG_PERSON, Kind.BAD_TIME}
    confirmed_calls, upset_replies = 0, set()
    for _ in range(20000):
        do = FakeActions()
        call = Call("Asha Rao", NOW.date(), do)
        said_yes = False                                  # a clear yes to the name, worked out by the test itself
        turns, last = 0, call.start()
        call.said(last)
        while call.step is not Step.ENDED:
            turns += 1
            assert turns < 60, "the call never ends"
            meanings = [Heard(rng.choice(list(Kind)), day=rng.choice(days), detail=rng.choice(details))
                        for _ in range(rng.choice((1, 1, 2, 3)))]
            if call.step is Step.INTRODUCE and rng.random() < 0.3:
                meanings = [H("yes")]
            kinds = {h.kind for h in meanings}
            if call.step is Step.INTRODUCE:
                # "Yes" to a call from a person isn't a yes to the name.
                said_yes = Kind.YES in kinds and not kinds & not_a_clear_yes and last.intent != "offer_person"
            for heard in call.new_turn(meanings):
                before = call.step
                say = call.hear(heard)
                if say:
                    last = say
                    call.said(say)
                    to_text(say)                              # every line can be spoken
                    if heard.kind is Kind.UPSET:
                        upset_replies.add((call.name_confirmed, say.opening or say.intent))
                    if not said_yes:
                        assert say.facts.keys() <= {"name"}      # the greeting already says it
                if not said_yes:
                    assert not call.name_confirmed and "facts" not in do.log
                    assert "link" not in do.log and "promise" not in do.log
                if before is not Step.INTRODUCE and call.step is Step.INTRODUCE:
                    assert heard.kind is Kind.WRONG_PERSON and not call.name_confirmed
                    said_yes, do.log = False, []              # locked again
                if call.step is not before:
                    break
        assert call.outcome and call.next_step
        assert not ("link" in do.log and "promise" in do.log)
        assert do.log.count("staff") <= 1 and do.log.count("promise") <= 1
        confirmed_calls += call.name_confirmed
    assert confirmed_calls > 1000                         # the test reached the later steps
    assert upset_replies >= {(named, reply) for named in (True, False) for reply in ("sorry", "offer_person")}


def test_only_one_call_a_day(db):
    case = new_case(db)
    SavedCall(db, case, NOW).no_answer()
    with pytest.raises(CallNotAllowed):
        SavedCall(db, case, NOW + timedelta(hours=2))


def test_three_unanswered_calls_then_staff(db):
    case = new_case(db)
    for day in range(3):
        now = NOW + timedelta(days=day)
        assert daily_check(db, now) == [case]
        SavedCall(db, case, now).no_answer()
    assert daily_check(db, NOW + timedelta(days=3)) == []
    assert status(db, case) == "with_staff"
    daily_check(db, NOW + timedelta(days=4))
    assert count(db, "staff_queue") == 1


def test_stop_calling_lasts_forever(db):
    case, _, _ = play(db, SCENARIOS[12])
    for day in range(1, 15):
        assert daily_check(db, NOW + timedelta(days=day)) == []
    with pytest.raises(CallNotAllowed):
        SavedCall(db, case, NOW + timedelta(days=1))


def test_second_missed_promise_goes_to_staff(db):
    case, _, _ = play(db, SCENARIOS[14])                  # second promise is for the 9th
    assert daily_check(db, datetime(2027, 2, 9, 11, tzinfo=INDIA)) == []
    assert status(db, case) == "open"
    assert daily_check(db, datetime(2027, 2, 10, 11, tzinfo=INDIA)) == []
    assert status(db, case) == "with_staff"


def test_promise_for_the_last_date_gets_no_late_call(db):
    case = new_case(db)
    call = SavedCall(db, case, NOW)
    for h in (H("yes"), H("reason", detail="forgot"), H("pay_by", day=LAST), H("yes")):
        call.hear(h)
    assert call.call.outcome == "promise_saved"
    assert daily_check(db, datetime(2027, 2, 16, 11, tzinfo=INDIA)) == []
    assert status(db, case) == "with_staff"


def test_link_unpaid_next_day_gets_a_follow_up(db):
    case, _, _ = play(db, SCENARIOS[0])
    assert daily_check(db, NOW + timedelta(days=1)) == [case]


def test_link_that_did_not_arrive_is_resent_not_duplicated(db):
    case = new_case(db)
    call = SavedCall(db, case, NOW)
    for h in (H("yes"), H("reason", detail="forgot"), H("pay_now"), H("yes"), H("no"), H("yes")):
        call.hear(h)
    assert count(db, "payment_links") == count(db, "promises") == 1


def test_payment_reports_can_repeat_or_arrive_late(db):
    case, _, _ = play(db, SCENARIOS[0])
    link = db.execute("SELECT id FROM payment_links").fetchone()["id"]
    record_payment(db, link, paid=False)
    assert status(db, case) == "open"
    for paid in (True, True, False):
        record_payment(db, link, paid)
    assert status(db, case) == "paid"
    assert db.execute("SELECT status FROM payment_links").fetchone()["status"] == "paid"
    assert db.execute("SELECT status FROM promises").fetchone()["status"] == "kept"
    assert daily_check(db, NOW + timedelta(days=1)) == []


def test_failed_save_can_be_retried_without_repeating_the_action(db, monkeypatch):
    case = new_case(db)
    call = SavedCall(db, case, NOW)
    for h in (H("yes"), H("reason", detail="forgot"), H("pay_now")):
        call.hear(h)
    real = call._save_progress

    def broken():
        raise ConnectionError("database went away")
    monkeypatch.setattr(call, "_save_progress", broken)
    with pytest.raises(ConnectionError):
        call.hear(H("yes"))
    assert count(db, "payment_links") == 0                # nothing half-saved
    monkeypatch.setattr(call, "_save_progress", real)
    assert call.hear(H("yes")).intent == "link_sent_ask_received"
    assert count(db, "payment_links") == 1


def test_hanging_up_after_the_link_keeps_the_result(db):
    case = new_case(db)
    call = SavedCall(db, case, NOW)
    for h in (H("yes"), H("reason", detail="forgot"), H("pay_now"), H("yes"), H("hung_up")):
        call.hear(h)
    row = db.execute("SELECT outcome, step FROM calls").fetchone()
    assert row == {"outcome": "link_sent", "step": "close"}
