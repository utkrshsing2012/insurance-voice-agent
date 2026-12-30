"""Business rules. Pure functions: no database, no AI, no hidden clock."""
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from zoneinfo import ZoneInfo

INDIA = ZoneInfo("Asia/Kolkata")
MAX_TRIES = 3
MAX_MISSED_PROMISES = 2
OPENS, CLOSES = 10, 19  # 10 am to 7 pm, India time


class Next(Enum):
    CALL = "call"
    WAIT = "wait"
    STAFF = "staff"
    NOTHING = "nothing"


@dataclass(frozen=True)
class CaseView:
    """Everything needed to decide what happens next to a case."""
    status: str
    do_not_call: bool
    last_date: date
    tries: int = 0
    last_call_date: date | None = None
    call_back_at: datetime | None = None
    open_promise: date | None = None
    missed_promises: int = 0
    last_missed: date | None = None


def india_date(now: datetime) -> date:
    if now.tzinfo is None:
        raise ValueError("time must include a time zone")
    return now.astimezone(INDIA).date()


def next_action(case: CaseView, now: datetime) -> tuple[Next, str]:
    """Return what to do next and why."""
    today = india_date(now)

    if case.status != "open":
        return Next.NOTHING, f"case is {case.status}"
    if case.do_not_call:
        return Next.NOTHING, "customer asked us to stop calling"
    if today > case.last_date:
        return Next.STAFF, "last date to pay has passed"

    missed, last_missed = case.missed_promises, case.last_missed
    if case.open_promise is not None:
        if today <= case.open_promise:
            return Next.WAIT, "waiting for the promised payment"
        missed, last_missed = missed + 1, case.open_promise

    if missed >= MAX_MISSED_PROMISES:
        return Next.STAFF, "missed two promises"
    if missed == 1:
        # Exactly one follow-up call. If it brought no new promise, staff take over.
        if case.last_call_date and case.last_call_date > last_missed:
            return Next.STAFF, "follow-up call did not get a new promise"
    elif case.tries >= MAX_TRIES:
        return Next.STAFF, "three tries without a result"

    if case.last_call_date == today:
        return Next.WAIT, "already called today"
    if case.call_back_at and now < case.call_back_at:
        return Next.WAIT, "customer asked for a later time"
    if not OPENS <= now.astimezone(INDIA).hour < CLOSES:
        return Next.WAIT, "outside calling hours"
    return Next.CALL, "follow-up after a missed promise" if missed else "premium still unpaid"


def check_promise(pay_by: date, today: date, last_date: date) -> str:
    """Return 'ok', 'past' or 'too_late'."""
    if pay_by < today:
        return "past"
    return "ok" if pay_by <= last_date else "too_late"
