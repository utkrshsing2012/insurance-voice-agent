"""Checks on the AI layer that need no network."""
import json
from datetime import date, datetime

import httpx
import pytest

from premium_agent.call import Heard, Kind, Step
from premium_agent.rules import INDIA
from premium_agent.scenarios import AMOUNT, BORN, DUE, LAST, NOW, H
from premium_agent.store import SavedCall, add_case
from premium_agent.understand import AI, ModelUnavailable, Understood, build_prompt, to_heard
from premium_agent.web import Chat


def form(kind, **extra):
    return {"kind": kind, "day": None, "when": None, "reason": None, "detail": None, **extra}


@pytest.mark.parametrize("answer", [
    {}, [], None, {"meanings": []}, {"meanings": "yes"}, {"meanings": [None]},
    {"meanings": [form("reveal_amount")]}, {"meanings": [form("hung_up")]},
    {"meanings": [form("pay_by")]}, {"meanings": [form("pay_by", day="the 10th")]},
    {"meanings": [form("date_of_birth", day="1990-02-31")]}, {"meanings": [form("reason", reason="aliens")]},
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


def ai(handler, models="a,b"):
    return AI("test-key", models, httpx.Client(transport=httpx.MockTransport(handler)))


def ok(*meanings):
    text = json.dumps({"meanings": list(meanings)})
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def test_uses_the_backup_model_when_the_first_is_busy():
    got = ai(lambda r: httpx.Response(503) if "/a:" in str(r.url) else ok(form("yes"))).understand(
        Step.INTRODUCE, "Hello", "yes, who is this?", NOW)
    assert got.model == "b" and got.heard == [H("yes")]


def test_gives_up_cleanly_and_never_shows_the_key():
    with pytest.raises(ModelUnavailable) as error:
        ai(lambda r: httpx.Response(429)).understand(Step.INTRODUCE, "Hello", "yes, who is this?", NOW)
    assert "test-key" not in str(error.value)


def saved(db):
    return SavedCall(db, add_case(db, "Asha Rao", BORN, AMOUNT, DUE, LAST), NOW)


def test_one_sentence_can_carry_a_reason_and_a_choice(db):
    call = saved(db)
    call.hear([H("yes"), H("date_of_birth", day=BORN)])
    assert call.call.step is Step.EXPLAIN
    say = call.hear([H("yes"), H("reason", detail="forgot"), H("pay_now")])
    assert say.intent == "confirm_link" and call.call.reason == "forgot"


def test_one_sentence_cannot_choose_and_confirm(db):
    call = saved(db)
    call.hear([H("yes"), H("date_of_birth", day=BORN), H("pay_now")])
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


def test_ai_never_receives_policy_or_birth_date_before_verification(db):
    ai = ScriptedAI([H("yes")], [H("unclear")], [H("date_of_birth", day=date(1990, 1, 1))])
    chat = Chat(db, ai)
    chat.new()
    for words in ("yes", "tell me the amount", "1 Jan 1990"):
        chat.say(words)
    sent = " ".join(ai.prompts)
    for secret in ("12,500", "12500", "2027-01-16", "2027-02-15", "16 January", "15 February", "1990-05-14", "14 May"):
        assert secret not in sent


def test_model_outage_does_not_count_against_the_customer(db):
    chat = Chat(db, ScriptedAI(*[ModelUnavailable("busy")] * 4, [H("yes")]))
    chat.new()
    for _ in range(4):
        assert chat.say("yes")["step"] == "introduce"
    assert chat.say("yes")["step"] == "verify"


def test_asking_the_amount_again_repeats_it_only_after_verification(db):
    call = saved(db)
    assert not call.hear([H("yes"), H("question", detail="payment_details")]).facts
    call.hear(H("date_of_birth", day=BORN))
    say = call.hear(H("question", detail="payment_details"))
    assert say.facts["last_date"] == LAST and call.call.step is Step.EXPLAIN


def understood(*meanings):
    return to_heard({"meanings": list(meanings)})


def test_relative_is_asked_for_a_better_time_before_the_call_ends(db):
    for turn in ([form("no"), form("wrong_person")], [form("bad_time"), form("wrong_person")]):
        call = SavedCall(db, add_case(db, "Asha Rao", BORN, AMOUNT, DUE, LAST), NOW)
        say = call.hear(understood(*turn, form("question", detail="what is this about")))
        assert say.intent.startswith("ask_better_time")
        assert call.call.step is Step.INTRODUCE


def test_better_time_given_straight_away_is_kept(db):
    call = saved(db)
    call.hear(understood(form("wrong_person"), form("bad_time", when="2027-02-06T17:00")))
    assert call.call.outcome == "call_back_later" and call.call.call_back_at.hour == 17


def test_already_paid_is_asked_for_details_before_the_call_ends(db):
    call = saved(db)
    call.hear([H("yes"), H("date_of_birth", day=BORN)])
    assert call.hear(understood(form("already_paid"), form("question", detail="why call"))).intent == "ask_payment_details"


def test_changing_the_date_while_confirming(db):
    call = saved(db)
    call.hear([H("yes"), H("date_of_birth", day=BORN)])
    call.hear(H("pay_by", day=date(2027, 2, 10)))
    say = call.hear(understood(form("no"), form("pay_by", day="2027-02-12")))
    assert say.intent == "confirm_date" and say.facts["pay_by"] == date(2027, 2, 12)


def explained(db):
    call = saved(db)
    call.hear([H("yes"), H("date_of_birth", day=BORN)])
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
    say = call.hear(understood(form("yes"), form("bad_time"), form("question", detail="who is calling")))
    assert say.intent == "need_birth_date_first" and call.call.step is Step.VERIFY
    assert call.hear([H("unclear"), H("question", detail="amount")]).intent == "need_birth_date_first"
    assert call.hear(H("unclear")).intent == "use_official_number"


def test_busy_but_willing_carries_on(db):
    turn = {"meanings": [form("bad_time", when="2027-02-05T11:00"), form("yes")]}
    call = saved(db)
    assert call.hear(to_heard(turn, NOW)).intent == "ask_date_of_birth"
    # If they then can't talk after all, ask for a better time.
    assert call.hear(H("bad_time")).intent == "ask_better_time"
    call.hear(H("bad_time", when=datetime(2027, 2, 6, 17, tzinfo=INDIA)))
    assert call.call.outcome == "call_back_later" and call.call.call_back_at.hour == 17


def test_daily_limit_is_named():
    limit = httpx.Response(429, json={"error": {"details": [{"violations": [{"quotaId": "RequestsPerDay-FreeTier"}]}]}})
    with pytest.raises(ModelUnavailable, match="daily free limit"):
        ai(lambda r: limit).understand(Step.INTRODUCE, "Hello", "yes, who is this?", NOW)


def two_companies(gemini, groq, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return groq if request.url.host == "api.groq.com" else gemini
    return AI("gemini-key", "a,openai/gpt-oss-20b", httpx.Client(transport=httpx.MockTransport(handler)), groq_key="groq-key")


def test_groq_takes_over_and_the_empty_model_rests():
    seen = []
    limit = httpx.Response(429, json={"error": {"quotaId": "RequestsPerDay-FreeTier"}})
    groq = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"meanings": [form("pay_now")]})}}]})
    both = two_companies(limit, groq, seen)
    for _ in range(2):
        got = both.understand(Step.AGREE, "How?", "send me the link", NOW)
        assert got.model == "openai/gpt-oss-20b" and got.heard == [H("pay_now")]
    assert [r.url.host for r in seen].count("api.groq.com") == 2 and len(seen) == 3    # Gemini wasn't asked twice
    for request in seen:                                 # each company only ever sees its own key
        text = str(dict(request.headers)) + str(request.url) + request.content.decode()
        assert ("groq-key" in text) == (request.url.host == "api.groq.com") == ("gemini-key" not in text)
    schema = json.loads(seen[-1].content)["response_format"]["json_schema"]["schema"]
    assert schema["additionalProperties"] is False and "maxItems" not in json.dumps(schema)
    assert schema["properties"]["meanings"]["items"]["additionalProperties"] is False


def test_a_refused_gemini_key_still_leaves_groq():
    groq = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"meanings": [form("pay_now")]})}}]})
    assert two_companies(httpx.Response(403), groq).understand(Step.AGREE, "How?", "the link please", NOW).model.startswith("openai/")


def test_groq_is_skipped_without_a_key():
    assert AI("gemini-key", "a,openai/gpt-oss-20b").models == ["a"]
