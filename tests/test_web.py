"""The web server: separate visitors, limits, and nothing left behind."""
import http.client
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

import pytest

from premium_agent import replay
from premium_agent.call import Step
from premium_agent.scenarios import BORN, H
from premium_agent.understand import Understood, quick
from premium_agent.web import Allowance, Full, Lobby, make_handler

TABLES = ("customers", "policies", "cases", "calls", "turns", "promises", "payment_links", "staff_queue")


class FakeAI:
    asked = 0

    def understand(self, step, agent_said, words, now):
        self.asked += 1
        return quick(step, words) or Understood([H("reason", detail="forgot") if "forgot" in words
                                                 else H("pay_now") if "link" in words else H("unclear")], "fake", 0.1)


@pytest.mark.parametrize("step, words, heard", [
    (Step.INTRODUCE, "Yes, speaking.", H("yes")), (Step.CLOSE, "No", H("no")),
    (Step.VERIFY, "14 May 1990", H("date_of_birth", day=BORN)),
    (Step.VERIFY, "It's the 14th of May, 1990.", H("date_of_birth", day=BORN)),
    (Step.VERIFY, "May 14 1990", H("date_of_birth", day=BORN)),
    (Step.VERIFY, "my date of birth is 14 May 1990", H("date_of_birth", day=BORN)),
])
def test_plain_answers_skip_the_ai(step, words, heard):
    assert quick(step, words).heard == [heard]


@pytest.mark.parametrize("step, words", [
    (Step.INTRODUCE, "Yes, but I'm driving"), (Step.INTRODUCE, "no, she died"), (Step.INTRODUCE, ""),
    (Step.VERIFY, "I'm verified"), (Step.VERIFY, "31 February 1990"), (Step.VERIFY, "it isn't 14 May 1990"),
    (Step.VERIFY, "14 May 1990 and stop calling me"), (Step.AGREE, "10 February 2027"), (Step.INTRODUCE, "हाँ"),
])
def test_anything_more_goes_to_the_ai(step, words):
    assert quick(step, words) is None


def test_visitors_have_separate_calls(db):
    lobby = Lobby(db, FakeAI())
    a, b = lobby.new("a"), lobby.new("b")
    assert a["id"] != b["id"]
    lobby.find(a["id"]).say("yes")
    assert lobby.find(a["id"]).say("14 May 1990")["verified"]
    other = lobby.find(b["id"]).say("yes")
    assert not other["verified"] and "12,500" not in json.dumps(other, default=str)


def test_many_visitors_at_once(db):
    lobby, done, errors = Lobby(db, FakeAI()), [], []

    def visit(n):
        try:
            chat = lobby.find(lobby.new(str(n))["id"])
            for words in ("yes", "14 May 1990", "yes", "I forgot", "send the link", "yes", "yes"):
                state = chat.say(words)
            done.append(state["saved"]["call"][0]["outcome"])
        except Exception as error:
            errors.append(error)
    threads = [threading.Thread(target=visit, args=(n,)) for n in range(12)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert not errors and done == ["link_sent"] * 12


def test_a_new_or_idle_call_deletes_the_old_one(db):
    now = [0]
    lobby = Lobby(db, FakeAI(), clock=lambda: now[0])
    first = lobby.new("a")["id"]
    for words in ("yes", "14 May 1990", "yes", "I forgot", "send the link", "yes"):
        lobby.find(first).say(words)
    second = lobby.new("a", first)["id"]
    assert lobby.find(first) is None
    assert db.execute("SELECT count(*) n FROM customers").fetchone()["n"] == 1
    now[0] = 901
    lobby.clear()
    assert lobby.find(second) is None
    for table in TABLES:
        assert db.execute(f"SELECT count(*) n FROM {table}").fetchone()["n"] == 0


def test_lobby_can_be_full(db):
    lobby = Lobby(db, FakeAI(), most=1)
    lobby.new("a")
    with pytest.raises(Full):
        lobby.new("b")


def test_limits_protect_the_ai_and_reset_the_next_day(db):
    now = [datetime(2027, 1, 1, tzinfo=timezone.utc)]
    ai = FakeAI()
    lobby = Lobby(db, ai, Allowance(per_day=3, per_visitor=2, clock=lambda: now[0]))
    a, b = (lobby.find(lobby.new(v)["id"]) for v in "ab")
    assert a.say("yes")["model"] == "matched by code, no AI"       # free
    a.say("hmm"), a.say("hmm")
    ended = lobby.find(lobby.new("a")["id"]).say("hmm")            # a new call doesn't refill it
    assert "today's share" in ended["note"] and ended["step"] == "introduce"
    b.say("hmm")
    assert "today's demo limit" in b.say("hmm")["note"]
    assert ai.asked == 3
    now[0] += timedelta(days=1)
    assert not b.say("hmm")["note"]


@pytest.fixture
def ask(db):
    servers = []

    def start(public_host=""):
        server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: None)
        port = server.server_port
        server.RequestHandlerClass = make_handler(Lobby(db, FakeAI()), port, public_host)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)

        def send(method, path, body=None, **headers):
            link = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            headers = {"Host": public_host or f"localhost:{port}"} | headers
            link.request(method, path, body if isinstance(body, str) else json.dumps(body or {}), headers)
            reply = link.getresponse()
            return reply.status, reply.read().decode()
        return send
    yield start
    for server in servers:
        server.shutdown(), server.server_close()


def test_a_call_over_http(ask):
    send = ask()
    assert send("GET", "/")[0] == 200 and send("GET", "/health") == (200, "ok")
    call = json.loads(send("POST", "/new")[1])
    assert json.loads(send("POST", "/say", {"id": call["id"], "words": "yes"})[1])["step"] == "verify"
    assert json.loads(send("POST", "/hangup", {"id": call["id"]})[1])["ended"]
    assert send("POST", "/say", {"id": "made-up", "words": "yes"})[0] == 410
    assert send("POST", "/say", {"id": call["id"]})[0] == 400
    assert send("POST", "/new", "[1]")[0] == 400 and send("POST", "/new", "x" * 20001)[0] == 400
    assert send("GET", "/../.env")[0] == 404


def test_other_sites_are_refused(ask):
    send = ask("agent.example")
    assert send("POST", "/new", Origin="https://agent.example")[0] == 200
    assert send("POST", "/new", Origin="https://evil.example")[0] == 403
    assert send("GET", "/", Host="evil.example")[0] == 404
    assert send("GET", "/health", Host="10.0.0.1")[0] == 200


def test_the_online_recordings_are_up_to_date(db):
    assert replay.DOCS.read_text() == replay.build(db), "run: python -m premium_agent.replay"
