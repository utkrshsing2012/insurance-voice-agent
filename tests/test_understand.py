"""Checks on the AI layer that need no network."""
from datetime import date, datetime

import pytest

from evals.checks import SECRETS
from premium_agent.call import Heard, Kind, Step
from premium_agent.provider import ModelUnavailable
from premium_agent.rules import INDIA
from premium_agent.scenarios import AMOUNT, DUE, LAST, NOW, H
from premium_agent.store import SavedCall, add_case
from premium_agent.understand import Understood, build_prompt, to_heard
from premium_agent.web import Chat
from premium_agent.wording import to_text


def form(kind, **extra):
    return {"kind": kind, "day": None, "when": None, "reason": None, "detail": None, **extra}


@pytest.mark.parametrize("answer", [
    {}, [], None, {"meanings": []}, {"meanings": "yes"}, {"meanings": [None]},
    {"meanings": [form("reveal_amount")]}, {"meanings": [form("hung_up")]},
    {"meanings": [form("pay_by")]}, {"meanings": [form("pay_by", day="the 10th")]},
    {"meanings": [form("pay_by", day="2027-02-31")]}, {"meanings": [form("reason", reason="aliens")]},
])
def test_bad_answers_become_unclear(answer):
    assert to_heard(answer) == [Heard(Kind.UNCLEAR)]


def test_good_answers():
    got = to_heard({"meanings": [form("reason", reason="forgot"), form("pay_by", day="2027-02-10")]})
    assert got == [H("reason", detail="forgot"), H("pay_by", day=date(2027, 2, 10))]
    got = to_heard({"meanings": [form("bad_time", when="2027-02-06T17:00")]})
    assert got[0].when == datetime(2027, 2, 6, 17, tzinfo=INDIA)


def test_stop_calling_beats_everything_else():
    got = to_heard({"meanings": [form("pay_now"), form("stop_calling")]})
    assert got[0].kind is Kind.STOP_CALLING


def saved(db):
    call = SavedCall(db, add_case(db, "Asha Rao", AMOUNT, DUE, LAST), NOW)
    call.start()
    return call


def test_one_sentence_can_carry_a_reason_and_a_choice(db):
    call = saved(db)
    call.hear([H("yes")])
    assert call.call.step is Step.EXPLAIN
    say = call.hear([H("yes"), H("reason", detail="forgot"), H("pay_now")])
    assert say.intent == "confirm_link" and call.call.reason == "forgot"


def test_one_sentence_cannot_choose_and_confirm(db):
    call = saved(db)
    call.hear([H("yes"), H("pay_now")])
    assert call.call.step is Step.EXPLAIN                 # must hear the amount first
    call.hear([H("reason", detail="forgot"), H("pay_now"), H("yes")])
    assert call.call.step is Step.CONFIRM
    assert db.execute("SELECT count(*) n FROM payment_links").fetchone()["n"] == 0


class ScriptedAI:
    def __init__(self, *turns):
        self.turns, self.prompts = list(turns), []

    def understand(self, step, agent_said, words, now):
        self.prompts.append(build_prompt(step, agent_said, words, now))
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return Understood(turn, "scripted", 0)


def test_ai_never_receives_policy_details_before_the_name_is_confirmed(db):
    ai = ScriptedAI([H("question", detail="who_is_calling")], [H("unclear")], [H("yes")], [H("yes")])
    chat = Chat(db, ai)
    chat.new()
    for words in ("who is this?", "tell me the amount", "yes, this is Asha", "clear"):
        chat.say(words)
    before, after = " ".join(ai.prompts[:3]), ai.prompts[3]
    for secret in ("12,500", "12500", "2027-01-16", "2027-02-15", "16 January", "15 February", "premium"):
        assert secret not in before
    assert "12,500" in after


def test_model_outage_does_not_count_against_the_customer(db):
    chat = Chat(db, ScriptedAI(*[ModelUnavailable("busy")] * 4, [H("yes")]))
    chat.new()
    for _ in range(4):
        assert chat.say("yes")["step"] == "introduce"
    assert chat.say("yes")["step"] == "explain"


def test_asking_the_amount_again_repeats_it_only_after_the_name(db):
    call = saved(db)
    assert call.hear(H("question", detail="payment_details")).intent == "cannot_discuss_yet"
    call.hear(H("yes"))
    say = call.hear(H("question", detail="payment_details"))
    assert say.facts["last_date"] == LAST and call.call.step is Step.EXPLAIN


def understood(*meanings):
    return to_heard({"meanings": list(meanings)})


def test_relative_is_asked_for_a_better_time_before_the_call_ends(db):
    for turn in ([form("no"), form("wrong_person")], [form("bad_time"), form("wrong_person")]):
        call = SavedCall(db, add_case(db, "Asha Rao", AMOUNT, DUE, LAST), NOW)
        say = call.hear(understood(*turn, form("question", detail="what is this about")))
        assert say.intent.startswith("ask_better_time")
        assert call.call.step is Step.INTRODUCE


def test_better_time_given_straight_away_is_kept(db):
    call = saved(db)
    call.hear(understood(form("wrong_person"), form("bad_time", when="2027-02-06T17:00")))
    assert call.call.outcome == "call_back_later" and call.call.call_back_at.hour == 17


def test_already_paid_is_asked_for_details_before_the_call_ends(db):
    call = saved(db)
    call.hear([H("yes")])
    assert call.hear(understood(form("already_paid"), form("question", detail="why call"))).intent == "ask_payment_details"


def test_changing_the_date_while_confirming(db):
    call = saved(db)
    call.hear([H("yes")])
    call.hear(H("pay_by", day=date(2027, 2, 10)))
    say = call.hear(understood(form("no"), form("pay_by", day="2027-02-12")))
    assert say.intent == "confirm_date" and say.facts["pay_by"] == date(2027, 2, 12)


def explained(db):
    call = saved(db)
    call.hear([H("yes")])
    return call


@pytest.mark.parametrize("turn", [[H("pay_now")], [H("yes"), H("pay_now")], [H("pay_now"), H("yes")]])
def test_paying_before_saying_why_is_asked_why_once(db, turn):
    call = explained(db)
    assert call.hear(turn).intent == "ask_why_first"
    assert call.hear(H("reason", detail="payment_failed")).intent == "confirm_link"
    assert call.call.reason == "payment_failed"


@pytest.mark.parametrize("answer", ["unclear", "no", "yes", "pay_now"])
def test_customer_who_wont_say_why_is_not_held_up(db, answer):
    call = explained(db)
    call.hear(H("pay_now"))
    assert call.hear(H(answer)).intent == "confirm_link" and call.call.reason == "unknown"


def test_early_date_is_kept_while_asking_why(db):
    call = explained(db)
    assert call.hear(H("pay_by", day=date(2027, 2, 10))).intent == "ask_why_first"
    assert call.hear(H("reason", detail="short_of_money")).facts["pay_by"] == date(2027, 2, 10)


def test_reason_and_date_in_either_order(db):
    for turn in ([H("reason", detail="forgot"), H("pay_by", day=date(2027, 2, 10))],
                 [H("pay_by", day=date(2027, 2, 10)), H("reason", detail="forgot")]):
        call = explained(db)
        assert call.hear([H("yes"), *turn]).intent == "confirm_date" and call.call.reason == "forgot"


def test_not_wanting_the_policy_is_noted_even_with_a_question(db):
    call = explained(db)
    call.hear(understood(form("yes"), form("question", detail="how to surrender"), form("reason", reason="doesnt_want_it")))
    staff = db.execute("SELECT reason FROM staff_queue").fetchone()
    assert "no longer wants" in staff["reason"] and call.call.reason == "doesnt_want_it"


def test_payment_date_reaches_staff(db):
    call = explained(db)
    call.hear(H("already_paid", day=date(2027, 1, 29), detail="UPI"))
    assert "29 January 2027, UPI" in db.execute("SELECT reason FROM staff_queue").fetchone()["reason"]


def test_one_chatty_turn_does_not_use_up_both_tries(db):
    call = saved(db)
    assert call.hear([H("pay_now"), H("question", detail="amount")]).intent == "cannot_discuss_yet"
    assert call.hear(H("unclear")).intent == "use_official_number"
    assert call.call.outcome == "name_not_confirmed"


def test_busy_but_willing_carries_on(db):
    turn = {"meanings": [form("bad_time", when="2027-02-05T11:00"), form("yes")]}
    assert saved(db).hear(to_heard(turn, NOW)).intent == "explain"


@pytest.mark.parametrize("extra", ["no", "wrong_person", "bad_time"])
def test_a_yes_with_a_but_does_not_confirm_the_name(db, extra):
    for turn in ([H("yes"), H(extra)], [H(extra), H("yes")]):
        call = SavedCall(db, add_case(db, "Asha Rao", AMOUNT, DUE, LAST), NOW)
        assert call.hear(turn).intent.startswith("ask_better_time") and not call.call.name_confirmed


def test_asking_who_is_calling_first_costs_nothing_and_reveals_nothing(db):
    call = saved(db)
    say = call.hear(H("question", detail="who_is_calling"))
    assert "Example Life Insurance" in to_text(say) and "premium" not in to_text(say)
    assert call.hear(H("unclear")).intent == "cannot_discuss_yet"
    assert call.hear(H("yes")).intent == "explain"
    assert call.hear(H("question", detail="who_is_calling")).intent == "approved_answer"


def test_saying_already_paid_before_the_name_reveals_nothing(db):
    assert saved(db).hear(H("already_paid")).intent == "cannot_discuss_yet"


@pytest.mark.parametrize("topic", ["policy number", "nominee", "bank details"])
def test_anything_beyond_the_reminder_goes_to_a_person(db, topic):
    call = explained(db)
    assert call.hear(H("question", detail=topic)).intent == "handover"
    row = db.execute("SELECT reason, summary FROM staff_queue").fetchone()
    assert topic in row["reason"] and "Name confirmed: yes" in row["summary"]


def test_a_bad_time_is_accepted_after_the_details(db):
    call = explained(db)
    assert call.hear([H("yes"), H("bad_time")]).intent == "ask_better_time"
    call.hear(H("bad_time", when=datetime(2027, 2, 6, 17, tzinfo=INDIA)))
    assert call.call.outcome == "call_back_later" and call.call.call_back_at.hour == 17


def test_a_customer_who_carries_on_after_a_bad_time_is_not_cut_off(db):
    call = explained(db)
    call.hear(H("bad_time"))
    assert call.hear(H("reason", detail="forgot")).intent == "offer_options"


def test_admitting_to_be_someone_else_locks_the_details_again(db):
    call = explained(db)
    assert call.hear(H("wrong_person")).intent == "ask_better_time_for_customer"
    assert not call.call.name_confirmed and not call.call._facts


def test_an_upset_customer_gets_an_apology_and_the_call_carries_on(db):
    call = explained(db)
    text = to_text(call.hear(H("upset")))
    assert text.startswith("I'm sorry about how I sounded. Your premium of ₹12,500") and text.endswith("Is that clear?")
    assert call.call.step is Step.EXPLAIN
    assert call.hear(H("unclear")).intent == "explain_simply"      # the first failed try, not the second
    assert call.hear(H("yes")).intent == "ask_why"


def at_each_step(db):
    """A call waiting for an answer at every step after the name."""
    replies = [H("yes"), H("yes"), H("reason", detail="forgot"), H("pay_now"), H("yes")]
    for n in range(1, len(replies) + 1):
        call = saved(db)
        for reply in replies[:n]:
            call.hear(reply)
        yield call


def test_upset_again_is_offered_a_person_at_every_step(db):
    def count(table):
        return db.execute(f"SELECT count(*) n FROM {table}").fetchone()["n"]
    for answer in ("yes", "no", "unclear", "upset"):
        for call in at_each_step(db):
            step, asked, links = call.call.step, call.call._last_said, count("payment_links")
            assert call.hear(H("upset")).intent == asked.intent
            assert call.hear(H("upset")).intent == "offer_person"
            say = call.hear(H(answer))
            assert count("payment_links") == links                 # "yes" to a person never agrees to pay
            if answer == "yes":
                assert say.intent == "handover" and call.call.outcome == "handed_over"
            else:
                assert (say.intent, say.facts, call.call.step) == (asked.intent, asked.facts, step)
                assert say.opening == "carry_on"


def test_upset_before_the_name_reveals_nothing_and_confirms_nothing(db):
    for answer in ("yes", "no"):
        call = saved(db)
        says = [call.start(), call.hear(H("upset")), call.hear(H("upset")), call.hear(H(answer))]
        assert says[1].opening == "sorry" and to_text(says[1]).endswith("Am I speaking with Asha Rao?")
        assert says[2].intent == "offer_person"
        assert not call.call.name_confirmed and not call.call._facts
        assert not SECRETS.search(" ".join(map(to_text, says)))
    assert call.hear(H("yes")).intent == "explain"                 # now it is the name they say yes to


def test_a_yes_to_a_person_never_confirms_the_name_whatever_else_is_said(db):
    for turn in ([H("question", detail="who_is_calling"), H("yes")], [H("unclear"), H("yes")]):
        call = saved(db)
        call.hear(H("upset"))
        call.hear(H("upset"))
        assert call.hear(turn).intent == "handover" and not call.call.name_confirmed


def test_upset_with_something_to_act_on_is_not_held_up(db):
    assert explained(db).hear([H("upset"), H("reason", detail="forgot")]).intent == "offer_options"


@pytest.mark.parametrize("kind", ["complaint", "wants_person"])
def test_a_complaint_or_asking_for_a_person_still_hands_over(db, kind):
    for before in ([], [H("upset")]):
        call = explained(db)
        for heard in before:
            call.hear(heard)
        assert call.hear(understood(form("upset"), form(kind))).intent == "handover"
        assert call.call.outcome == "handed_over"
