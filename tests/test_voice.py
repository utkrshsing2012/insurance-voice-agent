"""The recorded voice: nothing the agent can say is missing, and only recordings are served."""
import re

from premium_agent import voice
from premium_agent.scenarios import SCENARIOS
from premium_agent.voice import FOLDER, everything, file_name, recordings, sentences

from test_web import ask  # noqa: F401  (a running server)


def test_every_sentence_has_a_recording_and_none_is_left_over():
    wanted = {file_name(s) for s in everything()}
    assert {p.name for p in FOLDER.glob("*.m4a")} == wanted, "run: python -m premium_agent.record_voice"


def test_every_scripted_reply_is_fully_recorded(db):
    from premium_agent.replay import record
    for scenario in SCENARIOS:
        for turn in record(db, scenario)["turns"]:
            if turn["state"]["reply"]:
                assert len(turn["state"]["voice"]) == len(sentences(turn["state"]["reply"]))


def test_a_missing_recording_falls_back_to_the_browser_voice(monkeypatch, tmp_path):
    assert recordings("Thank you. Is that clear?") and recordings(None) == []
    assert recordings("Thank you. Your premium of ₹99,999 was due on 16 January.") == []
    monkeypatch.setattr(voice, "FOLDER", tmp_path)
    assert recordings("Thank you.") == []


def test_the_server_gives_recordings_whole_or_in_parts(ask):  # noqa: F811
    send = ask()
    path = f"/voice/{file_name('Thank you.')}"
    size = (FOLDER / file_name("Thank you.")).stat().st_size
    assert send("GET", path, raw=True)[0] == 200
    status, body = send("GET", path, raw=True, Range="bytes=0-1")
    assert status == 206 and len(body) == 2
    status, body = send("GET", path, raw=True, Range="bytes=100-")
    assert status == 206 and len(body) == size - 100
    assert send("GET", path, raw=True, Range=f"bytes={size}-")[0] == 416
    for other in ("/voice/", "/voice/../index.html", "/voice/none.m4a"):
        assert send("GET", other)[0] == 404


def test_the_page_uses_the_recordings():
    page = (voice.FOLDER.parent / "index.html").read_text()
    assert re.search(r"const SPEED=1;", page) and '"voice":["' in page
