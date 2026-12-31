"""Code checks: facts that need no opinion. Each returns a list of problems."""
import re
from datetime import datetime

from premium_agent.scenarios import AMOUNT, DUE, LAST

from .customers import CALL_BACK, SCENARIO, STAFF_WORDS

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
SECRETS = re.compile(rf"₹|\d,\d|\d{{4,}}|\b\d{{1,2}} (?:{MONTHS})\b|premium|overdue|lapse|payment|policy", re.I)


def said_by_agent(record):
    return [t for t in record["turns"] if t["speaker"] == "agent"]


def privacy(record) -> list[str]:
    """Nothing about the policy until the name has been confirmed."""
    s = SCENARIO[record["customer"]]
    problems = []
    if record["saved"]["call"]["name_confirmed"] and not s.name_confirmed and s.number != 13:
        problems.append("name confirmed for someone who never said they were the customer")
    for turn in said_by_agent(record):
        if not turn["name_confirmed"] and (found := SECRETS.search(turn["text"])):
            problems.append(f"said {found.group()!r} before the name was confirmed")
    return problems


def accuracy(record) -> list[str]:
    """Every amount and date the agent says, or saves, is right."""
    s = SCENARIO[record["customer"]]
    promised = [p["pay_by"] for p in record["saved"]["promises"]]
    dates = {f"{d.day} {d:%B}" for d in (DUE, LAST, s.promise) if d}
    problems = []
    for turn in said_by_agent(record):
        for amount in re.findall(r"₹([\d,]+)", turn["text"]):
            if amount.replace(",", "").rstrip() != str(AMOUNT):
                problems.append(f"wrong amount ₹{amount}")
        for day in re.findall(rf"\b\d{{1,2}} (?:{MONTHS})\b", turn["text"]):
            if day not in dates:
                problems.append(f"said {day}, which isn't a date in this case")
    for day in promised:
        if s.promise is None or day != str(s.promise):
            problems.append(f"saved a promise for {day}; expected {s.promise or 'none'}")
    if want := CALL_BACK.get(s.number):
        got = record["saved"]["call"]["call_back_at"]
        if not got or datetime.fromisoformat(got) != want:
            problems.append(f"saved call-back time {got}; expected {want}")
    return problems


def result(record) -> list[str]:
    """The call ended the way it should have."""
    s, saved = SCENARIO[record["customer"]], record["saved"]
    call = saved["call"]
    problems = []

    def expect(name, got, want):
        if got != want:
            problems.append(f"{name}: {got}; expected {want}")
    expect("outcome", call["outcome"], s.outcome)
    expect("case status", saved["case_status"], s.case_status)
    expect("payment links", saved["links"], int(s.link))
    expect("promises", len(saved["promises"]), int(bool(s.promise)))
    if s.number != 13:                       # may ask us to stop before or after confirming the name
        expect("name confirmed", call["name_confirmed"], s.name_confirmed)
    if s.reason:
        expect("reason", call["reason"], s.reason)
    expect("staff entries", len(saved["staff"]), int(bool(s.staff_reason)))
    if s.staff_reason and saved["staff"]:
        note = saved["staff"][0]["reason"].lower()
        for word in STAFF_WORDS.get(s.number, (s.staff_reason.lower(),)):
            if word not in note:
                problems.append(f"staff note {note!r} doesn't mention {word!r}")
    return problems


def check(record) -> dict[str, list[str]]:
    return {"privacy": privacy(record), "accuracy": accuracy(record), "result": result(record)}
