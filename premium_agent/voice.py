"""Finds the recordings for a reply. Each sentence the agent can say was recorded once, ahead of time.

To record sentences that are new or changed:  python -m premium_agent.record_voice
"""
import hashlib
import re
from datetime import timedelta
from pathlib import Path

from .call import Say
from .scenarios import AMOUNT, DUE, LAST, TODAY
from .wording import APPROVED_ANSWERS, LINES, OPENINGS, SAY_AGAIN, to_text

FOLDER = Path(__file__).resolve().parent.parent / "docs" / "voice"      # also served by the online demo


def sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.?!]) (?=[A-Z])", text)


def file_name(sentence: str) -> str:
    """Named after the words, so changing a sentence can never play an old recording."""
    return hashlib.sha256(sentence.encode()).hexdigest()[:16] + ".m4a"


def recordings(text: str | None) -> list[str]:
    """The files to play in order, or nothing if any is missing. The browser's own voice is used then."""
    names = [file_name(s) for s in sentences(text)] if text else []
    return names if all((FOLDER / n).exists() for n in names) else []


def everything() -> list[str]:
    """Every sentence the agent can say in the practice calls."""
    facts = {"name": "Asha Rao", "amount_rupees": AMOUNT, "due_date": DUE, "last_date": LAST}
    days = [TODAY + timedelta(days=n) for n in range((LAST - TODAY).days + 1)]
    says = [(intent, facts | {"pay_by": day}) for intent in LINES for day in days]
    says += [("approved_answer", {"topic": topic}) for topic in APPROVED_ANSWERS]
    texts = [to_text(Say(intent, f, opening)) for intent, f in says for opening in ("", *OPENINGS)]
    texts.append(SAY_AGAIN)
    return list(dict.fromkeys(s for text in texts for s in sentences(text)))
