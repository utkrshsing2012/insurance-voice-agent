"""Saves everything to PostgreSQL and carries out the call's actions."""
import copy
import os
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .call import Call, Heard, Say, Step
from .rules import CaseView, Next, india_date, next_action

# On entering these steps the customer must hear the agent before answering.
MUST_HEAR_FIRST = {Step.EXPLAIN, Step.CONFIRM, Step.CLOSE}
# The same goes for these questions: the next meaning must be a real answer to them.
NEEDS_ANSWER = {"ask_better_time", "ask_better_time_for_customer", "ask_payment_details", "offer_person", "date_too_late"}

ROOT = Path(__file__).resolve().parent.parent


def connect(local_dir: Path | None = None) -> psycopg.Connection:
    """Use DATABASE_URL if set, otherwise a private database in the project.

    Passing local_dir always uses that folder, so tests can't touch a real database.
    """
    url = None if local_dir else os.environ.get("DATABASE_URL")
    if not url:
        import pixeltable_pgserver
        url = pixeltable_pgserver.get_server(local_dir or ROOT / ".localdb").get_uri()
    return psycopg.connect(url, autocommit=True, row_factory=dict_row)


def create_tables(db: psycopg.Connection) -> None:
    db.execute((Path(__file__).parent / "schema.sql").read_text())


def add_case(db, name, born, amount, due, last, phone="+91 00000 00000") -> int:
    with db.transaction():
        customer = db.execute(
            "INSERT INTO customers (name, date_of_birth, phone) VALUES (%s,%s,%s) RETURNING id",
            (name, born, phone)).fetchone()["id"]
        policy = db.execute(
            "INSERT INTO policies (customer_id, amount_rupees, due_date, last_date) "
            "VALUES (%s,%s,%s,%s) RETURNING id", (customer, amount, due, last)).fetchone()["id"]
        return db.execute("INSERT INTO cases (policy_id) VALUES (%s) RETURNING id",
                          (policy,)).fetchone()["id"]


def view_case(db, case_id: int) -> CaseView:
    row = db.execute("""
        SELECT c.status, cu.do_not_call, p.last_date,
               (SELECT count(*) FROM calls WHERE case_id = c.id) AS tries,
               (SELECT max(call_date) FROM calls WHERE case_id = c.id) AS last_call_date,
               (SELECT call_back_at FROM calls WHERE case_id = c.id
                 ORDER BY call_date DESC LIMIT 1) AS call_back_at,
               (SELECT max(pay_by) FROM promises
                 WHERE case_id = c.id AND status = 'open') AS open_promise,
               (SELECT count(*) FROM promises
                 WHERE case_id = c.id AND status = 'missed') AS missed_promises,
               (SELECT max(pay_by) FROM promises
                 WHERE case_id = c.id AND status = 'missed') AS last_missed
        FROM cases c JOIN policies p ON p.id = c.policy_id
                     JOIN customers cu ON cu.id = p.customer_id
        WHERE c.id = %s""", (case_id,)).fetchone()
    if row is None:
        raise LookupError(f"no case {case_id}")
    return CaseView(**row)


def _send_to_staff(db, case_id, call_id, reason, summary) -> None:
    db.execute("INSERT INTO staff_queue (case_id, call_id, reason, summary) VALUES (%s,%s,%s,%s) "
               "ON CONFLICT (case_id) DO NOTHING", (case_id, call_id, reason, summary))
    db.execute("UPDATE cases SET status = 'with_staff' WHERE id = %s AND status = 'open'", (case_id,))


def daily_check(db, now: datetime) -> list[int]:
    """Mark missed promises, pass stuck cases to staff, return the cases to call."""
    to_call = []
    with db.transaction():
        db.execute("UPDATE promises SET status = 'missed' WHERE status = 'open' AND pay_by < %s",
                   (india_date(now),))
        rows = db.execute("SELECT id FROM cases WHERE status = 'open' ORDER BY id FOR UPDATE").fetchall()
        for case_id in (r["id"] for r in rows):
            action, why = next_action(view_case(db, case_id), now)
            if action is Next.STAFF:
                _send_to_staff(db, case_id, None, why, why)
            elif action is Next.CALL:
                to_call.append(case_id)
    return to_call


def record_payment(db, link_id, paid: bool) -> None:
    """The fake payment page reports back here. Safe to receive twice."""
    with db.transaction():
        link = db.execute("SELECT * FROM payment_links WHERE id = %s FOR UPDATE", (link_id,)).fetchone()
        if link is None:
            raise LookupError("unknown payment link")
        if link["status"] == "paid":
            return                           # a late "failed" can't undo a payment
        db.execute("UPDATE payment_links SET status = %s WHERE id = %s",
                   ("paid" if paid else "failed", link_id))
        if paid:
            case = link["case_id"]
            db.execute("UPDATE policies SET paid = TRUE WHERE id = "
                       "(SELECT policy_id FROM cases WHERE id = %s)", (case,))
            db.execute("UPDATE cases SET status = 'paid' WHERE id = %s", (case,))
            db.execute("UPDATE promises SET status = 'kept' WHERE case_id = %s AND status = 'open'", (case,))
            db.execute("UPDATE staff_queue SET done = TRUE WHERE case_id = %s", (case,))


class CallNotAllowed(Exception):
    pass


class SavedCall:
    """One call whose progress is saved after every turn."""

    def __init__(self, db, case_id: int, now: datetime):
        self.db, self.case_id, self.now = db, case_id, now
        with db.transaction():
            db.execute("SELECT 1 FROM cases WHERE id = %s FOR UPDATE", (case_id,))
            action, why = next_action(view_case(db, case_id), now)
            if action is not Next.CALL:
                raise CallNotAllowed(why)
            self.id = db.execute(
                "INSERT INTO calls (case_id, call_date, started_at) VALUES (%s,%s,%s) RETURNING id",
                (case_id, india_date(now), now)).fetchone()["id"]
        name = self._customer("name")
        self.call = Call(name, india_date(now), self)
        self._n = 0

    def start(self) -> Say:
        say = self.call.start()
        self.call.spoken.add(say.intent)
        self._save_turn("agent", _text(say))
        return say

    def hear(self, heard: Heard | list[Heard], words: str = "") -> Say | None:
        """Handle one customer turn, which may carry several meanings.

        "I forgot, send me the link" is a reason and a choice. We stop as soon as
        the customer must hear something first, so one sentence can never both
        make a choice and confirm it.
        """
        meanings = heard if isinstance(heard, list) else [heard]
        # The action, the turn and the new step are saved together or not at all.
        before = copy.copy(self.call), self._n
        try:
            with self.db.transaction():
                self._save_turn("customer", words or meanings[0].kind.value)
                self.call.new_turn()
                for meaning in meanings:
                    before_step = self.call.step
                    say = self.call.hear(meaning)
                    step = self.call.step
                    if step is Step.ENDED or (say and say.intent in NEEDS_ANSWER) or (
                            step is not before_step and step in MUST_HEAR_FIRST):
                        break
                if say:
                    self._save_turn("agent", _text(say))
                    self.call.spoken = self.call.spoken | {say.intent}   # a new set, so undo works
                self._save_progress()
        except Exception:
            self.call, self._n = before      # so the same turn can be retried
            raise
        return say

    def no_answer(self) -> None:
        self.call._end("no_answer", "try again")
        self._save_progress()

    # ---- actions used by Call ----

    def birth_date_matches(self, given) -> bool:
        return given == self._customer("date_of_birth")

    def policy_facts(self) -> dict:
        return self.db.execute(
            "SELECT p.amount_rupees, p.due_date, p.last_date FROM policies p "
            "JOIN cases c ON c.policy_id = p.id WHERE c.id = %s", (self.case_id,)).fetchone()

    def send_payment_link(self) -> None:
        self.db.execute("INSERT INTO payment_links (case_id, call_id) VALUES (%s,%s) "
                        "ON CONFLICT (call_id) DO NOTHING", (self.case_id, self.id))
        self.save_promise(india_date(self.now))

    def save_promise(self, pay_by) -> None:
        self.db.execute("INSERT INTO promises (case_id, call_id, pay_by) VALUES (%s,%s,%s) "
                        "ON CONFLICT (call_id) DO NOTHING", (self.case_id, self.id, pay_by))

    def hand_to_person(self, reason, summary) -> None:
        _send_to_staff(self.db, self.case_id, self.id, reason, summary)

    def stop_calling(self) -> None:
        self.db.execute("UPDATE customers SET do_not_call = TRUE WHERE id = (SELECT p.customer_id "
                        "FROM policies p JOIN cases c ON c.policy_id = p.id WHERE c.id = %s)", (self.case_id,))
        self.db.execute("UPDATE cases SET status = 'stopped' WHERE id = %s AND status = 'open'", (self.case_id,))

    # ---- saving ----

    def _customer(self, column: str):
        return self.db.execute(
            "SELECT cu.name, cu.date_of_birth FROM customers cu JOIN policies p ON p.customer_id = cu.id "
            "JOIN cases c ON c.policy_id = p.id WHERE c.id = %s", (self.case_id,)).fetchone()[column]

    def _save_turn(self, speaker: str, text: str) -> None:
        self._n += 1
        self.db.execute("INSERT INTO turns VALUES (%s,%s,%s,%s)", (self.id, self._n, speaker, text))

    def _save_progress(self) -> None:
        c = self.call
        ended = c.step.value == "ended"
        self.db.execute(
            "UPDATE calls SET step=%s, verified=%s, reason=%s, outcome=%s, next_step=%s, "
            "call_back_at=%s, ended_at=%s WHERE id=%s",
            ((c.last_step if ended else c.step).value, c.verified, c.reason, c.outcome, c.next_step, c.call_back_at,
             self.now if ended else None, self.id))


def _text(say: Say) -> str:
    from .wording import to_text
    return to_text(say)
