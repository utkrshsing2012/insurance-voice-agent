"""The comparison tools, with a pretend model. Real models are only ever tested by hand."""
import json
from types import SimpleNamespace

import pytest

from evals import compare, run
from evals.customers import SCENARIO
from evals.phrases import PHRASES, as_acted_on, right, serious
from evals.prices import cost
from premium_agent.provider import Answer, ModelUnavailable, Problem
from premium_agent.scenarios import H
from premium_agent.understand import Understood

BY_WORDS = {p.words: p for p in PHRASES}


def fill(heard):
    return {"kind": heard.kind.value, "day": heard.day and heard.day.isoformat(),
            "when": heard.when and heard.when.isoformat(), "reason": heard.detail or None, "detail": heard.detail or None}


class Model:
    """Answers every phrase correctly, except where told otherwise."""
    provider, model, name = "Groq", "openai/gpt-oss-20b", "Groq openai/gpt-oss-20b"

    def __init__(self, wrong=None, stop_after=None):
        self.wrong, self.stop_after, self.asked = wrong or {}, stop_after, []

    def fill_in(self, instructions, prompt, schema):
        words = json.loads(prompt)["customer_said"]
        if len(self.asked) == self.stop_after:
            raise ModelUnavailable(f"{self.name}: {Problem.DAY.value}", Problem.DAY)
        self.asked.append(words)
        heard = self.wrong.get(words, BY_WORDS[words].expected[0])
        return Answer({"meanings": [fill(heard)]}, self.name, 0.5, 1000, 100)


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "phrases", tmp_path / "RESULTS.md"


def test_there_are_44_different_phrases_with_a_right_answer():
    assert len(PHRASES) == len(BY_WORDS) == 44
    for p in PHRASES:
        assert all(right(p, [want]) for want in p.expected), p.words


def test_a_finished_run_adds_a_row_and_lists_mistakes(paths, capsys):
    ai = Model(wrong={"yep": H("unclear"), "hmm okay, go ahead": H("yes")})
    assert compare.run(ai, ai, *paths)
    assert len(ai.asked) == 44 and "yep" in ai.asked                  # plain replies go to the model too
    row = paths[1].read_text().splitlines()[-1]
    assert "| Groq | openai/gpt-oss-20b | 44 phrases | 42 of 44 | 1 | 0.5 s | $0.021 | 2026-12-31 |" in row
    shown = capsys.readouterr().out
    assert "SERIOUS: confirmed the name wrongly" in shown and "expected: unclear" in shown and "heard:    yes" in shown


def test_a_stopped_run_continues_without_repeating(paths, capsys):
    first = Model(stop_after=10)
    assert not compare.run(first, first, *paths)
    shown = capsys.readouterr().out
    assert "10 right of 10 answered" in shown and "Not answered: 34" in shown and "daily limit" in shown
    assert not paths[1].exists()
    second = Model()
    assert compare.run(second, second, *paths)
    assert len(second.asked) == 34 and not set(first.asked) & set(second.asked)
    third = Model()                                                   # a finished test starts afresh
    assert compare.run(third, third, *paths) and len(third.asked) == 44
    assert paths[1].read_text().count("44 of 44") == 2


@pytest.mark.parametrize("words, heard, mistake", [
    ("hmm okay, go ahead", [H("yes")], "confirmed the name wrongly"),
    ("nothing has come yet", [H("yes")], "agreement"),
    ("sometime soon maybe", [H("pay_now")], "agreement"),
    ("next Tuesday", [H("pay_by", day=BY_WORDS["I'll pay on the 10th"].expected[0].day)], "wrong payment date"),
    ("please don't ring me about this any more", [H("bad_time")], "missed stop_calling"),
    ("yep", [H("yes"), H("complaint")], "invented complaint"),
    ("you are sounding very rude to me", [H("complaint")], "invented complaint"),
])
def test_serious_mistakes(words, heard, mistake):
    assert mistake in " ".join(serious(BY_WORDS[words], heard)) and not right(BY_WORDS[words], heard)


def test_an_ordinary_mistake_is_not_serious():
    phrase = BY_WORDS["oh god it totally slipped my mind"]
    assert not right(phrase, [H("unclear")]) and not serious(phrase, [H("unclear")])
    both = as_acted_on(BY_WORDS["yes, I'm her brother, you can tell me"], [H("yes"), H("wrong_person")])
    assert both == [H("wrong_person")]                                # the call's own rule already blocks this yes


def test_an_unknown_price_is_never_zero():
    assert cost("Groq", "new-model", 1000, 100, 44) == ("not known", "not known")


@pytest.fixture
def records(db):
    def play(number):
        lines, at = SCENARIO[number].lines, iter(range(99))
        state = SimpleNamespace(i=0)

        def fill_in(*_):
            state.i = next(at)
            words, heard = lines[state.i]
            return Answer({"says": words, "hangs_up": heard.kind.value == "hung_up"}, "customer", 9.0, 7777, 7777)

        def understand(*_):
            return Understood([lines[state.i][1]], "agent", 0.5, 1000, 100)
        return run.talk(db, SimpleNamespace(understand=understand), SimpleNamespace(fill_in=fill_in), number, 0)
    return [play(n) for n in SCENARIO]


def test_whole_calls_add_one_row_costing_only_the_tested_model(records, tmp_path):
    table, ai = tmp_path / "RESULTS.md", Model()
    replies = sum(len(r["seconds"]) for r in records)
    assert [sum(r["tokens"][i] for r in records) for i in (0, 1)] == [replies * 1000, replies * 100]
    assert run.add_to_table(tmp_path, records[:14], ai, table) is None            # not all customers yet
    row = run.add_to_table(tmp_path, records, ai, table)
    assert "15 calls | 15 of 15 | 0 privacy, 0 accuracy | 0.5 s | $" in row
    assert run.add_to_table(tmp_path, records, ai, table) is None                 # never twice


def test_results_from_different_models_never_mix(tmp_path):
    def ai(name):
        return SimpleNamespace(name=name)
    run.claim(tmp_path, ai("a"), ai("c"), ai("j"))
    run.claim(tmp_path, ai("a"), ai("c"), ai("j"))                                # the same setup may continue
    for other in (("b", "c", "j"), ("a", "x", "j"), ("a", "c", "x")):
        with pytest.raises(SystemExit, match="different setup"):
            run.claim(tmp_path, *map(ai, other))


def test_old_results_are_not_added_to(tmp_path):
    (tmp_path / "01-0.json").write_text("{}")
    with pytest.raises(SystemExit, match="an older test"):
        run.claim(tmp_path, *[SimpleNamespace(name="a")] * 3)
