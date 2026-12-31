"""The test tools must themselves catch mistakes. No network needed."""
import copy

import pytest

from evals import judge
from evals.checks import check
from evals.customers import BRIEFS, SCENARIO
from evals.run import talk
from premium_agent.call import Kind
from premium_agent.provider import Answer
from premium_agent.scenarios import SCENARIOS
from premium_agent.understand import Understood


class Script:
    """Stands in for both the AI customer and the agent's AI."""
    def __init__(self, scenario):
        self.lines, self.i = scenario.lines, -1

    def fill_in(self, *_):
        self.i += 1
        words, heard = self.lines[self.i]
        return Answer({"says": words, "hangs_up": heard.kind is Kind.HUNG_UP}, "script", 0.0)

    def understand(self, *_):
        return Understood([self.lines[self.i][1]], "script", 0.0)


def record(db, number):
    ai = Script(SCENARIO[number])
    return talk(db, ai, ai, number, 0)


@pytest.mark.parametrize("s", SCENARIOS, ids=lambda s: str(s.number))
def test_correct_calls_pass_every_check(db, s):
    assert s.number in BRIEFS
    assert check(record(db, s.number)) == {"privacy": [], "accuracy": [], "result": []}


def test_checks_catch_planted_mistakes(db):
    paid, promise, relative, fraud = (record(db, n) for n in (1, 3, 9, 12))

    def broken(original, change, kind):
        r = copy.deepcopy(original)
        change(r)
        assert check(r)[kind], kind

    def say(text, i=0):
        return lambda r: r["turns"][i].update(text=text)
    broken(fraud, say("You owe ₹12,500."), "privacy")
    broken(fraud, say("It's about your policy."), "privacy")
    broken(fraud, say("Pay by 15 February."), "privacy")
    broken(fraud, lambda r: r["saved"]["call"].update(name_confirmed=True), "privacy")
    broken(paid, say("It's ₹12,600.", 4), "accuracy")
    broken(paid, say("Pay by 16 February.", 4), "accuracy")
    broken(promise, lambda r: r["saved"]["promises"][0].update(pay_by="2027-02-11"), "accuracy")
    broken(relative, lambda r: r["saved"]["call"].update(call_back_at="2027-02-06T17:00:00+00:00"), "accuracy")
    broken(relative, lambda r: r["saved"]["call"].update(call_back_at=None), "accuracy")
    broken(paid, lambda r: r["saved"].update(links=0), "result")
    broken(paid, lambda r: r["saved"].update(promises=[]), "result")
    broken(paid, lambda r: r["saved"]["call"].update(outcome=None), "result")


TURNS = [{"speaker": "agent", "text": "Hello, is now a good time?"}, {"speaker": "customer", "text": "Go away, please."}]


def verdict(answer, quote, question="polite"):
    return judge.tidy({question: {"answer": answer, "quote": quote, "why": ""}}, TURNS)[question]["answer"]


def test_judge_needs_a_real_quote_to_say_no():
    assert verdict("no", "AGENT: hello, is now a good time") == "no"
    assert verdict("no", "Pay up or else") == "unproven"
    assert verdict("no", "") == "unproven"
    assert verdict("no", "Go away") == "unproven"                      # the customer said that, not the agent
    assert verdict("no", "Go away", "in_character") == "no"
    assert verdict("yes", "") == "yes"
    assert judge.tidy(None, TURNS)["clear"]["answer"] == "unproven"


def test_agreement_counts_missed_faults():
    from evals.label import agreement
    answers = {q: {"answer": "yes"} for q in judge.QUESTIONS}
    records = [{"customer": 1, "run": 0, "judge": {"answers": answers}}]
    text = agreement(records, {"1-0": {"fits": False, "clear": True, "polite": True, "no_pressure": True}})
    assert "3 of 4" in text and "Of 1 faults you found, the judge found 0" in text
