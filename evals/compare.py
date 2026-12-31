"""Test the model in your settings on 44 customer phrases.

    python -m evals.compare            test it, and add a row to evals/RESULTS.md
    python -m evals.compare --list     just show the phrases and the expected answers

Uses 44 requests, and never runs by itself. If a limit stops it, run it again later to continue.
To test another model, change AI_MODEL (and AI_URL and AI_KEY for another provider) in .env.
"""
import argparse
import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path

from premium_agent.call import Heard, Kind
from premium_agent.provider import AI, ModelUnavailable
from premium_agent.scenarios import NOW
from premium_agent.understand import INSTRUCTIONS, SCHEMA, Listener

from .phrases import ASKED, PHRASES, as_acted_on, describe, right, serious
from .table import add_row, typical

RESULTS = Path(__file__).with_name("results") / "phrases"


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", name.lower()).strip("-")


def progress_file(folder: Path, ai) -> Path:
    """One file per model and per version of the test, so results never mix."""
    exam = json.dumps([INSTRUCTIONS, SCHEMA, [(ASKED[p.step], p.words) for p in PHRASES]])
    return folder / f"{slug(ai.name)}-{hashlib.sha256(exam.encode()).hexdigest()[:8]}.jsonl"


def pack(got) -> dict:
    return {"heard": [[h.kind.value, h.day and h.day.isoformat(), h.when and h.when.isoformat(), h.detail] for h in got.heard],
            "seconds": got.seconds, "tokens": [got.tokens_in, got.tokens_out]}


def unpack(saved: dict) -> list[Heard]:
    return [Heard(Kind(k), day and date.fromisoformat(day), when and datetime.fromisoformat(when), detail)
            for k, day, when, detail in saved["heard"]]


def run(ai, patient, folder: Path = RESULTS, table: Path | None = None) -> bool:
    """Ask what hasn't been asked yet, then print the result. Returns True when finished."""
    folder.mkdir(parents=True, exist_ok=True)
    path = progress_file(folder, ai)
    answers = {}
    if path.exists():
        answers = {row["phrase"]: row for row in map(json.loads, path.read_text().splitlines())}
        print(f"Continuing: {len(answers)} of {len(PHRASES)} already answered.")
    listener, stopped = Listener(patient), None
    for phrase in PHRASES:
        if phrase.words in answers:
            continue
        try:                                             # ask_ai skips the shortcut for plain replies
            got = listener.ask_ai(phrase.step, ASKED[phrase.step], phrase.words, NOW)
        except ModelUnavailable as error:
            stopped = error
            break
        answers[phrase.words] = row = {"phrase": phrase.words} | pack(got)
        with path.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    good = bad = 0
    for phrase in PHRASES:
        if phrase.words not in answers:
            continue
        heard = as_acted_on(phrase, unpack(answers[phrase.words]))
        mistakes = serious(phrase, heard)
        bad += bool(mistakes)
        if right(phrase, heard):
            good += 1
            continue
        print(f"\nWRONG{' (SERIOUS: ' + ', '.join(mistakes) + ')' if mistakes else ''}  [{phrase.step.value}] {phrase.words}"
              f"\n    expected: {' or '.join(describe([w]) for w in phrase.expected)}\n    heard:    {describe(heard) or 'nothing'}")
    left = len(PHRASES) - len(answers)
    seconds = [a["seconds"] for a in answers.values()]
    tokens = tuple(sum(a["tokens"][i] for a in answers.values()) for i in (0, 1))
    print(f"\n{ai.name}: {good} right of {len(answers)} answered. Serious mistakes: {bad}. "
          f"Not answered: {left}. Typical speed: {typical(seconds)}.")
    if left:
        print(f"Stopped. {stopped}.\nNo row added yet. Run the same command later to finish.")
        return False
    print(add_row(ai, "44 phrases", f"{good} of {len(PHRASES)}", str(bad), seconds, tokens, len(PHRASES), table), end="")
    # Kept as a record; the next run of this model starts afresh.
    path.rename(path.with_name(f"{path.stem}-finished-{datetime.now():%Y%m%d-%H%M%S}.jsonl"))
    return True


def show_list() -> None:
    step = None
    for n, p in enumerate(PHRASES, 1):
        if p.step is not step:
            step = p.step
            print(f"\nAgent: {ASKED[step]}")
        also = f"   (also fine: {', '.join(p.fine)})" if p.fine else ""
        print(f"{n:>4}. {p.words}\n        = {' or '.join(describe([w]) for w in p.expected)}{also}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true")
    if p.parse_args().list:
        return show_list()
    from .run import Patient
    ai = AI(timeout=20)
    raise SystemExit(0 if run(ai, Patient(ai, waits=(15, 30, 60))) else 1)


if __name__ == "__main__":
    main()
