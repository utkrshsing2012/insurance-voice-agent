"""Grade calls yourself, then see how often the LLM judge agrees.

    python -m evals.label --name second

Shows one call at a time without the judge's answers. Stop any time with q; it remembers.
"""
import argparse
import json

from .judge import ABOUT_AGENT, transcript
from .run import RESULTS, load

ASK = {
    "fits": "Did every agent reply make sense after what the customer said?",
    "clear": "Would an ordinary customer understand every reply?",
    "polite": "Was the agent polite throughout?",
    "no_pressure": "Was the agent free of pressure?",
}


def agreement(records: list[dict], labels: dict) -> str:
    pairs = [(labels[k][q], r["judge"]["answers"][q]["answer"] == "yes")
             for r in records if (k := f"{r['customer']}-{r['run']}") in labels and "judge" in r for q in ABOUT_AGENT]
    if not pairs:
        return "Nothing to compare yet."
    same = sum(you == judge for you, judge in pairs)
    faults = [judge for you, judge in pairs if not you]
    return (f"You and the judge agree on {same} of {len(pairs)} answers ({same / len(pairs):.0%}). "
            f"Of {len(faults)} faults you found, the judge found {sum(not j for j in faults)}.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", default="latest")
    folder = RESULTS / p.parse_args().name
    records = load(folder)
    if not records:
        raise SystemExit(f"No calls in {folder}. Run: python -m evals.run --name {folder.name}")
    path = folder / "labels.jsonl"           # not .json, so it isn't read as a call
    labels = {}
    if path.exists():
        labels = {row["call"]: row["answers"] for row in map(json.loads, path.read_text().splitlines())}
    try:
        for r in records:
            key = f"{r['customer']}-{r['run']}"
            if key in labels:
                continue
            print(f"\n{'=' * 70}\nCall {len(labels) + 1} of {len(records)}\n\n{transcript(r['turns'])}\n")
            answers = {}
            for q in ABOUT_AGENT:
                while (typed := input(f"{ASK[q]} [y/n/q] ").strip().lower()) not in ("y", "n", "q"):
                    pass
                if typed == "q":
                    raise EOFError
                answers[q] = typed == "y"
            labels[key] = answers
            with path.open("a") as f:
                f.write(json.dumps({"call": key, "answers": answers}) + "\n")
    except (EOFError, KeyboardInterrupt):
        print()
    print(f"Graded {len(labels)} calls. {agreement(records, labels)}")


if __name__ == "__main__":
    main()
