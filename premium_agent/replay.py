"""Build docs/index.html, the online demo of recorded calls:  python -m premium_agent.replay

It is the same page with the 15 scripted calls inside, so it needs no server, key or AI.
"""
import json
import tempfile
from pathlib import Path

from .demo import earlier_missed_call
from .call import Kind
from .scenarios import SCENARIOS
from .store import connect, create_tables
from .understand import Understood
from .web import PAGE, Chat

DOCS = Path(__file__).resolve().parent.parent / "docs" / "index.html"


class Script:
    """Stands in for the AI: gives each line the meaning written in the scenario."""

    def __init__(self, scenario):
        self.meanings = iter([heard for _, heard in scenario.lines])

    def understand(self, *_):
        return Understood([next(self.meanings)], "scripted", 0.0)


def record(db, scenario) -> dict:
    chat = Chat(db, Script(scenario))
    turns = [{"state": chat.new(earlier_missed_call if scenario.earlier_missed_promise else None)}]
    for words, heard in scenario.lines:
        state = chat.hang_up() if heard.kind is Kind.HUNG_UP else chat.say(words)
        turns.append({"customer": words, "state": state})
    return {"title": scenario.title, "turns": turns}


def build(db) -> str:
    calls = json.dumps([record(db, s) for s in SCENARIOS], default=str, ensure_ascii=False, separators=(",", ":"))
    return PAGE.read_text().replace("/*CALLS*/", "const CALLS=" + calls.replace("<", "\\u003c"))


def main():
    with tempfile.TemporaryDirectory() as folder:
        db = connect(Path(folder))
        create_tables(db)
        DOCS.parent.mkdir(exist_ok=True)
        DOCS.write_text(build(db))
        db.close()
    print(f"Saved {DOCS}")


if __name__ == "__main__":
    main()
