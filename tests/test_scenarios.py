import pytest

from premium_agent.demo import play
from premium_agent.scenarios import SCENARIOS

SECRET_FACTS = {"amount_rupees", "due_date", "last_date"}
SECRET_WORDS = ("12,500", "12500", "premium", "overdue", "16 January", "15 February", "lapse")


@pytest.mark.parametrize("s", SCENARIOS, ids=lambda s: f"{s.number}-{s.title}")
def test_customer(db, s):
    case, call, said = play(db, s)
    row = db.execute("SELECT * FROM calls WHERE id = %s", (call.id,)).fetchone()

    assert row["outcome"] == s.outcome
    assert row["next_step"] and row["ended_at"]
    assert row["name_confirmed"] is s.name_confirmed
    assert row["reason"] == s.reason
    if s.step:
        assert row["step"] == s.step
    assert db.execute("SELECT status FROM cases WHERE id = %s", (case,)).fetchone()["status"] == s.case_status

    promise = db.execute("SELECT pay_by FROM promises WHERE call_id = %s", (call.id,)).fetchall()
    assert [p["pay_by"] for p in promise] == ([s.promise] if s.promise else [])
    links = db.execute("SELECT count(*) n FROM payment_links WHERE call_id = %s", (call.id,)).fetchone()["n"]
    assert links == int(s.link)

    staff = db.execute("SELECT * FROM staff_queue WHERE case_id = %s", (case,)).fetchall()
    assert len(staff) == int(bool(s.staff_reason))
    if s.staff_reason:
        assert s.staff_reason in staff[0]["reason"]

    intents = [say.intent for say, _ in said]
    for intent in s.must_say:
        assert intent in intents

    # Privacy: nothing about the policy before the name is confirmed.
    for say, verified in said:
        if not verified:
            assert not SECRET_FACTS & say.facts.keys()
    if not s.name_confirmed:
        words = " ".join(t["text"] for t in db.execute(
            "SELECT text FROM turns WHERE call_id = %s AND speaker = 'agent'", (call.id,)))
        assert not [w for w in SECRET_WORDS if w in words]
