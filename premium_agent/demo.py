"""Print scripted calls:  python -m premium_agent.demo 4   (or no number for all)"""
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from .scenarios import AMOUNT, BORN, DUE, LAST, NOW, SCENARIOS, H
from .store import SavedCall, connect, create_tables, add_case, daily_check


def earlier_missed_call(db, case):
    """Two days ago they promised to pay yesterday, and didn't."""
    first = SavedCall(db, case, NOW - timedelta(days=2))
    first.start()
    for heard in (H("yes"), H("date_of_birth", day=BORN), H("yes"), H("reason", detail="forgot"),
                  H("pay_by", day=(NOW - timedelta(days=1)).date()), H("yes")):
        first.hear(heard)
    assert case in daily_check(db, NOW)


def play(db, scenario):
    """Run one scripted call and return (case id, call, everything said)."""
    case = add_case(db, "Asha Rao", BORN, AMOUNT, DUE, LAST)
    if scenario.earlier_missed_promise:
        earlier_missed_call(db, case)
    call = SavedCall(db, case, NOW)
    said = [(call.start(), call.call.verified)]
    for words, heard in scenario.lines:
        say = call.hear(heard, words)
        if say:
            said.append((say, call.call.verified))
    return case, call, said


def main():
    wanted = {int(a) for a in sys.argv[1:]} or {s.number for s in SCENARIOS}
    with tempfile.TemporaryDirectory() as folder:
        db = connect(Path(folder))
        create_tables(db)
        for s in (s for s in SCENARIOS if s.number in wanted):
            _, call, _ = play(db, s)
            print(f"\n=== {s.number}. {s.title}")
            for t in db.execute("SELECT * FROM turns WHERE call_id = %s ORDER BY n", (call.id,)):
                print(f"{t['speaker']:>8}: {t['text']}")
            print(f"  result: {call.call.outcome}; next: {call.call.next_step}")
        db.close()


if __name__ == "__main__":
    main()
