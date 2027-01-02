"""A pretend provider at the web address: switching, limits, failures and keys. No network."""
import json
import re
from pathlib import Path

import httpx
import pytest

from premium_agent import provider
from premium_agent.provider import AI, ModelUnavailable, Problem
from premium_agent.understand import Listener
from premium_agent.web import Allowance, Lobby

KEY = "secret-key-123"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai/"
GROQ = "https://api.groq.com/openai/v1"


def answers(*kinds, **extra):
    meanings = [{"kind": k, "day": None, "when": None, "reason": None, "detail": None, **extra} for k in kinds]
    return says(json.dumps({"meanings": meanings}))


def says(text):
    return httpx.Response(200, json={
        "id": "1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 40, "total_tokens": 1000}})


@pytest.fixture
def ai(monkeypatch, tmp_path):
    """Make an AI whose provider replies as told, and keep the requests it was sent."""
    monkeypatch.setattr(provider, "ROOT", tmp_path)              # never read the real .env

    def make(*replies, url=GROQ, model="openai/gpt-oss-20b", prefix="AI"):
        for name, value in (("URL", url), ("KEY", KEY), ("MODEL", model)):
            monkeypatch.setenv(f"{prefix}_{name}", value)
        waiting, sent = list(replies), []

        def handler(request):
            sent.append(request)
            reply = waiting.pop(0) if len(waiting) > 1 else waiting[0]
            if isinstance(reply, Exception):
                raise reply
            return reply
        made = AI(prefix, http=httpx.Client(transport=httpx.MockTransport(handler)))
        made.sent = sent
        return made
    return make


def talk(db, ai, *lines, allowance=None):
    lobby = Lobby(db, Listener(ai), allowance)
    chat = lobby.find(lobby.new("visitor")["id"])
    return [chat.say(words) for words in lines]


def refusal(status, text="", **headers):
    return httpx.Response(status, text=text, headers=headers)


@pytest.mark.parametrize("url, model, where, shown", [
    (GOOGLE, "gemini-3.5-flash-lite", GOOGLE + "chat/completions", "Google gemini-3.5-flash-lite"),
    (GROQ, "openai/gpt-oss-20b", GROQ + "/chat/completions", "Groq openai/gpt-oss-20b"),
    ("https://new.example/v1", "x", "https://new.example/v1/chat/completions", "new.example x"),
])
def test_three_settings_switch_the_provider(db, ai, url, model, where, shown):
    one = ai(answers("bad_time"), url=url, model=model)
    state = talk(db, one, "I'm driving")[0]
    assert state["understood"] == [{"kind": "bad_time"}] and state["model"] == shown
    [request] = one.sent
    body = json.loads(request.content)
    assert str(request.url) == where and body["model"] == model
    assert request.headers["authorization"] == f"Bearer {KEY}"


def test_every_field_of_the_format_is_strict(ai):
    one = ai(answers("yes"))
    Listener(one).ask_ai(provider_step(), "Hello", "hmm", now())
    wanted = json.loads(one.sent[0].content)["response_format"]["json_schema"]
    assert wanted["strict"] is True

    def objects(x):
        if isinstance(x, dict):
            if x.get("type") == "object":
                yield x
            for v in x.values():
                yield from objects(v)
    found = list(objects(wanted["schema"]))
    assert len(found) == 2
    for x in found:
        assert x["additionalProperties"] is False and x["required"] == list(x["properties"])


def provider_step():
    from premium_agent.call import Step
    return Step.INTRODUCE


def now():
    from premium_agent.scenarios import NOW
    return NOW


def test_answers_report_the_model_time_and_all_tokens(ai):
    got = Listener(ai(answers("yes"))).ask_ai(provider_step(), "Hello", "hmm", now())
    assert got.model == "Groq openai/gpt-oss-20b" and got.seconds >= 0
    assert (got.tokens_in, got.tokens_out) == (900, 100)         # hidden thinking is counted too


@pytest.mark.parametrize("reply", [
    says("not json"), says("[]"), says('{"meanings": [{"kind": "reveal_amount"}]}'), says(None),
    refusal(400, '{"error": {"code": "json_validate_failed"}}'),
])
def test_anything_off_the_list_becomes_unclear(db, ai, reply):
    assert talk(db, ai(reply), "tell me")[0]["understood"] == [{"kind": "unclear"}]


@pytest.mark.parametrize("name", ["AI_URL", "AI_KEY", "AI_MODEL"])
def test_a_missing_setting_is_named(ai, monkeypatch, name):
    ai(answers("yes"))
    monkeypatch.delenv(name)
    with pytest.raises(SystemExit, match=f"Missing setting: {name}\\."):
        AI()


def test_a_bad_address_is_named(ai):
    with pytest.raises(SystemExit, match="AI_URL must be"):
        ai(answers("yes"), url="api.groq.com/openai/v1")


def test_settings_can_come_from_the_env_file(ai, monkeypatch, tmp_path):
    ai(answers("yes"))
    monkeypatch.delenv("AI_MODEL")
    (tmp_path / ".env").write_text("OTHER=1\nAI_MODEL=from-file\n")
    assert AI().model == "from-file"


GROQ_DAY = '{"error":{"message":"Rate limit reached for model `m` on requests per day (RPD): Limit 100, Used 100. Upgrade today"}}'
GROQ_MINUTE = '{"error":{"message":"Rate limit reached for model `m` on tokens per minute (TPM): Limit 8000, Used 7900"}}'
GOOGLE_DAY = '[{"error":{"details":[{"violations":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}]'
GOOGLE_MINUTE = '[{"error":{"details":[{"violations":[{"quotaId":"GenerateRequestsPerMinutePerProjectPerModel"}]}]}}]'
GOOGLE_VAGUE = '[{"error":{"message":"You exceeded your current quota, please check your plan and billing details."}}]'


@pytest.mark.parametrize("reply, problem, text", [
    (refusal(429, GROQ_DAY), Problem.DAY, "daily limit reached"),
    (refusal(429, GOOGLE_DAY), Problem.DAY, "daily limit reached"),
    (refusal(429, GROQ_MINUTE), Problem.MINUTE, "this minute"),
    (refusal(429, GOOGLE_MINUTE), Problem.MINUTE, "this minute"),
    (refusal(429, GOOGLE_VAGUE), Problem.LIMIT, "limit reached. The provider didn't say which one"),
    (refusal(429), Problem.LIMIT, "limit reached"),
    (refusal(429, '{"error":{"code":"insufficient_quota"}}'), Problem.CREDIT, "out of credit"),
    (refusal(400, "Your credit balance is too low"), Problem.CREDIT, "out of credit"),
    (refusal(402), Problem.CREDIT, "out of credit"),
    (refusal(401, f"Incorrect API key provided: {KEY}"), Problem.SETTINGS, "Check AI_URL, AI_KEY, AI_MODEL"),
    (refusal(400, "API key not valid"), Problem.SETTINGS, "settings problem"),
    (refusal(404, "model not found"), Problem.SETTINGS, "settings problem"),
])
def test_refusals_say_which_model_and_why_and_are_not_retried(db, ai, reply, problem, text):
    one = ai(reply)
    with pytest.raises(ModelUnavailable) as error:
        one.fill_in("i", "p", {})
    assert error.value.problem is problem and len(one.sent) == 1
    state = talk(db, one, "hmm")[0]
    assert "Groq openai/gpt-oss-20b" in state["note"] and text in state["note"]
    assert KEY not in json.dumps(state, default=str) and state["show_recordings"]


@pytest.mark.parametrize("fault", [refusal(503), httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
def test_a_brief_fault_gets_one_retry_on_the_same_model(ai, fault):
    one = ai(fault, answers("yes"))
    assert one.fill_in("i", "p", {}).form["meanings"][0]["kind"] == "yes"
    assert len(one.sent) == 2 and {json.loads(r.content)["model"] for r in one.sent} == {one.model}
    broken = ai(fault)
    with pytest.raises(ModelUnavailable, match="temporary fault"):
        broken.fill_in("i", "p", {})
    assert len(broken.sent) == 2


def test_a_failed_reply_changes_nothing_and_plain_answers_still_work(db, ai):
    first, *_, last = talk(db, ai(refusal(429, GROQ_DAY)), "hmm", "hmm", "hmm", "yes")
    assert first["step"] == "introduce" and not first["ended"] and first["reply"] is None
    assert last["step"] != "introduce" and not last["note"]
    assert db.execute("SELECT count(*) n FROM turns WHERE speaker = 'customer'").fetchone()["n"] == 1


def test_the_public_caps_also_point_to_the_recordings(db, ai):
    state = talk(db, ai(answers("unclear")), "hmm", "hmm", allowance=Allowance(per_visitor=1))[1]
    assert "today's share" in state["note"] and state["show_recordings"]


def test_provider_details_live_in_one_file():
    root = Path(provider.__file__).resolve().parent
    for path in [*root.glob("*.py"), *(root.parent / "evals").glob("*.py"), root.parent / "render.yaml"]:
        if path.name not in ("provider.py", "prices.py", "record_voice.py"):
            assert not re.search(r"gemini|groq|googleapis|openai", path.read_text(), re.I), path
