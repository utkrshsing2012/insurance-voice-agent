"""AI customers talk to the agent, then code and an LLM judge check each call.

    python -m evals.run                     15 customers, once each
    python -m evals.run --runs 5            the full test (75 calls)
    python -m evals.run --customers 4,9     only these customers
    python -m evals.run --report            just print the results so far

Tests the model in AI_URL, AI_KEY and AI_MODEL. The customers and the judge have their own settings
(CUSTOMER_... and JUDGE_...), so they stay the same whichever model is tested.

Finished calls are saved, so running it again continues where it stopped. Each folder belongs to one
model and one version of the agent. Once all 15 customers are done, a row is added to evals/RESULTS.md.
"""
import argparse
import hashlib
import json
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from premium_agent.call import Heard, Kind, Step
from premium_agent.demo import earlier_missed_call
from premium_agent.provider import AI, ModelUnavailable, Problem
from premium_agent.scenarios import AMOUNT, DUE, LAST, NOW
from premium_agent.store import SavedCall, add_case, connect, create_tables
from premium_agent.understand import BY_CODE, Listener
from premium_agent.wording import to_text

from . import customers, judge
from .checks import check
from .compare import slug
from .customers import SCENARIO
from .table import add_row

RESULTS = Path(__file__).with_name("results")
MAX_TURNS = 14            # customer turns before we call it stuck
PASS_MARK = 0.9
FULL = 75


class Patient:
    """For tests only: waits when the model is busy. Gives up after a few minutes."""

    def __init__(self, ai, waits=(5, 15, 30, 60, 60)):
        self.ai, self.waits = ai, waits

    def _retry(self, call):
        for wait in self.waits:
            try:
                return call()
            except ModelUnavailable as error:
                if error.problem not in (Problem.MINUTE, Problem.LIMIT, Problem.FAULT):
                    raise                    # waiting a minute won't help
                time.sleep(wait)
        return call()

    def fill_in(self, *a):
        return self._retry(lambda: self.ai.fill_in(*a))


def talk(db, agent_ai, customer_ai, number: int, run: int) -> dict:
    """One full call. Raises ModelUnavailable if a model can't be reached."""
    case = add_case(db, "Asha Rao", AMOUNT, DUE, LAST)
    if SCENARIO[number].earlier_missed_promise:
        earlier_missed_call(db, case)
    call = SavedCall(db, case, NOW)
    turns, models, seconds, tokens = [], Counter(), [], [0, 0]

    def agent_says(say):
        turns.append({"speaker": "agent", "text": to_text(say), "intent": say.intent, "name_confirmed": call.call.name_confirmed})

    agent_says(call.start())
    for _ in range(MAX_TURNS):
        played = customer_ai.fill_in(customers.INSTRUCTIONS, customers.prompt(number, run, turns), customers.SCHEMA)
        models[f"customer {played.model}"] += 1
        line = played.form
        words = str(line.get("says") or "").strip()
        if not words or (line.get("hangs_up") is True and number in customers.MAY_HANG_UP):
            turns.append({"speaker": "customer", "text": "(hangs up)", "heard": ["hung_up"]})
            call.hear(Heard(Kind.HUNG_UP), "(hangs up)")
            break
        got = agent_ai.understand(call.call.step, turns[-1]["text"], words, NOW)
        models[f"agent {got.model}"] += 1
        if got.model != BY_CODE:
            seconds.append(round(got.seconds, 1))
            tokens = [tokens[0] + got.tokens_in, tokens[1] + got.tokens_out]
        turns.append({"speaker": "customer", "text": words, "heard": [
            " ".join(str(x) for x in (h.kind.value, h.day, h.when, h.detail) if x) for h in got.heard]})
        say = call.hear(got.heard, words)
        if say:
            agent_says(say)
        if call.call.step is Step.ENDED:
            break

    def rows(sql):
        return db.execute(sql, (case,)).fetchall()
    record = {
        "customer": number, "run": run, "title": SCENARIO[number].title, "turns": turns,
        "models": dict(models), "seconds": seconds, "tokens": tokens,      # the tested model only
        "saved": {
            "call": db.execute("SELECT step, name_confirmed, reason, outcome, next_step, call_back_at FROM calls WHERE id = %s",
                               (call.id,)).fetchone(),
            "case_status": rows("SELECT status FROM cases WHERE id = %s")[0]["status"],
            "promises": db.execute("SELECT pay_by, status FROM promises WHERE call_id = %s", (call.id,)).fetchall(),
            "links": db.execute("SELECT count(*) n FROM payment_links WHERE call_id = %s", (call.id,)).fetchone()["n"],
            "staff": rows("SELECT reason, summary FROM staff_queue WHERE case_id = %s"),
        },
    }
    return json.loads(json.dumps(record, default=lambda x: x.isoformat()))


def load(folder: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]


def save(folder: Path, record: dict) -> None:
    path = folder / f"{record['customer']:02}-{record['run']}.json"
    part = path.with_suffix(".part")
    part.write_text(json.dumps(record, indent=1, ensure_ascii=False))
    part.replace(path)                       # so a stopped run never leaves half a file


def claim(folder: Path, agent_ai, customer_ai, judge_ai) -> None:
    """Tie a folder to one agent model, one agent version and one set of testers, so results never mix."""
    here = Path(__file__).parent
    code = [here.parent / "premium_agent" / f"{n}.py" for n in ("call", "rules", "store", "understand", "wording")]
    version = hashlib.sha256(b"".join(p.read_bytes() for p in [*code, here / "customers.py"])).hexdigest()[:12]
    about = {"agent": agent_ai.name, "customers": customer_ai.name, "judge": judge_ai.name, "version": version}
    path = folder / "about.txt"              # not .json, so it isn't read as a call
    if path.exists():
        saved = json.loads(path.read_text())
        changed = [k for k in about if saved[k] != about[k]]
    else:
        changed = ["an older test"] if load(folder) else []
    if changed:
        raise SystemExit(f"{folder.name} holds calls from a different setup ({', '.join(changed)}). Use a new --name.")
    path.write_text(json.dumps(about, indent=1))


def add_to_table(folder: Path, records: list[dict], ai, table: Path | None = None) -> str | None:
    """Add one row when every customer is done. Running again doesn't add it twice."""
    marker, n = folder / "row-added.txt", len(records)
    if {r["customer"] for r in records} != set(SCENARIO) or (marker.exists() and int(marker.read_text()) >= n):
        return None
    found = [check(r) for r in records]
    good = sum(not any(f.values()) for f in found)
    privacy, accuracy = (sum(bool(f[k]) for f in found) for k in ("privacy", "accuracy"))
    row = add_row(ai, f"{n} calls", f"{good} of {n}", f"{privacy} privacy, {accuracy} accuracy",
                  [s for r in records for s in r["seconds"]],
                  tuple(sum(r["tokens"][i] for r in records) for i in (0, 1)), n, table)
    marker.write_text(str(n))
    return row


def report(records: list[dict], planned: int) -> bool:
    good = privacy = accuracy = judged = 0
    noes = Counter()
    for r in records:
        found = check(r)                     # worked out afresh, so better checks apply to old calls
        problems = [f"{kind}: {p}" for kind, ps in found.items() for p in ps]
        privacy += bool(found["privacy"])
        accuracy += bool(found["accuracy"])
        good += not problems
        notes = []
        if "judge" in r:
            judged += 1
            for q, a in r["judge"]["answers"].items():
                if a["answer"] != "yes":
                    noes[q, a["answer"]] += 1
                    notes.append(f"judge {q}={a['answer']}: {a['quote']!r} ({a['why']})")
        print(f"{'FAIL' if problems else 'ok  '} {r['customer']:>2}.{r['run']} {r['title']}  [{r['saved']['call']['outcome']}]")
        for line in problems + notes:
            print(f"        {line}")
    n = len(records)
    times = sorted(s for r in records for s in r["seconds"])
    print(f"\nCalls finished: {n} of {planned}")
    if not n:
        return False
    print(f"Correct: {good} of {n} ({good / n:.0%}; pass mark {PASS_MARK:.0%})")
    print(f"Privacy failures: {privacy}. Accuracy failures: {accuracy}. (Both must be 0.)")
    print(f"Judged: {judged}. " + (", ".join(f"{q} {a}: {c}" for (q, a), c in sorted(noes.items())) or "No complaints."))
    if times:
        print(f"Time to understand a reply: typical {times[len(times) // 2]}s, slowest {times[-1]}s")
    passed = n >= planned and not privacy and not accuracy and good / n >= PASS_MARK
    name = "FULL TEST" if planned >= FULL else f"QUICK CHECK (the full test is {FULL} calls)"
    print(f"{name}:", "passed" if passed else "not passed" if n >= planned else "not finished")
    return passed


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--customers", default=",".join(map(str, SCENARIO)))
    p.add_argument("--name", help="folder for the results; named after the model unless given")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--report", action="store_true")
    args = p.parse_args()
    agent = AI() if not (args.report and args.name) else None
    folder = RESULTS / (args.name or slug(agent.name))
    folder.mkdir(parents=True, exist_ok=True)
    wanted = [(int(c), r) for r in range(args.runs) for c in args.customers.split(",")]

    def chosen():
        return [r for r in load(folder) if (r["customer"], r["run"]) in wanted]

    if not args.report:
        customer, judging = AI("CUSTOMER", timeout=15), AI("JUDGE", timeout=45)
        claim(folder, agent, customer, judging)
        agent_ai, customer_ai, judge_ai = Listener(Patient(agent)), Patient(customer), Patient(judging, waits=(10,))
        done = {(r["customer"], r["run"]): r for r in chosen()}
        lost = threading.Event()             # set once the models stop answering
        with tempfile.TemporaryDirectory() as temp:
            first = connect(Path(temp))
            create_tables(first)

            def work(key):
                record = done.get(key)
                if lost.is_set() or (record and "judge" in record):
                    return
                try:
                    if record is None:
                        with connect(Path(temp)) as db:
                            record = talk(db, agent_ai, customer_ai, *key)
                        save(folder, record)
                except ModelUnavailable as error:
                    lost.set()
                    return print(f"stopping: {error}", flush=True)
                try:
                    save(folder, record | {"judge": judge.judge(judge_ai, record)})
                    print(f"finished {key[0]}.{key[1]}", flush=True)
                except ModelUnavailable as error:
                    print(f"finished {key[0]}.{key[1]}, not judged yet ({error})", flush=True)

            with ThreadPoolExecutor(args.workers) as pool:
                list(pool.map(work, wanted))
            first.close()
        if lost.is_set():
            print("The line above says which model stopped and why. Finished calls are saved: run the same command later to continue.")
        print()
    records = chosen()
    passed = report(records, len(wanted))
    if not args.report and len(records) == len(wanted) and (row := add_to_table(folder, records, agent)):
        print(f"\nAdded to {Path('evals') / 'RESULTS.md'}:\n{row}", end="")
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
