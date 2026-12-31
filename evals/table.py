"""The results table. Each finished test adds one row; nothing is ever removed."""
from datetime import date
from pathlib import Path

from .prices import cost

TABLE = Path(__file__).with_name("RESULTS.md")
HEAD = """# Model comparison

One row per finished test. A gap of one or two phrases or calls doesn't prove that one model is better.
Speed and cost cover only the model being tested. Cost uses paid prices, per 100 replies or per 100 calls.

| Date | Provider | Model | Test | Correct | Serious mistakes | Typical speed | Cost per 100 | Price checked |
|---|---|---|---|---|---|---|---|---|
"""


def typical(seconds: list[float]) -> str:
    return f"{sorted(seconds)[len(seconds) // 2]:.1f} s" if seconds else "not known"


def add_row(ai, test: str, correct: str, mistakes: str, seconds: list[float], tokens: tuple[int, int], done: int,
            table: Path | None = None) -> str:
    price, checked = cost(ai.provider, ai.model, *tokens, done)
    cells = (date.today(), ai.provider, ai.model, test, correct, mistakes, typical(seconds), price, checked)
    row = "| " + " | ".join(map(str, cells)) + " |\n"
    table = table or TABLE
    table.write_text((table.read_text() if table.exists() else HEAD) + row)
    return row
