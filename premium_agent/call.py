"""Call control: which step we are in and which moves are allowed.

Later, the AI turns the customer's words into a `Heard` and turns each `Say`
into a natural sentence. It never picks the step, and it never receives policy
facts until this file puts them in a `Say`.
"""
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import Enum
from typing import Protocol

from .rules import check_promise


class Step(str, Enum):
    INTRODUCE = "introduce"
    EXPLAIN = "explain"
    ASK_WHY = "ask_why"
    AGREE = "agree"
    CONFIRM = "confirm"
    CLOSE = "close"
    ENDED = "ended"


class Kind(str, Enum):
    """Every meaning the AI is allowed to report."""
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"
    BAD_TIME = "bad_time"            # when: a better time, if given
    WRONG_PERSON = "wrong_person"    # when: a better time, if given
    REASON = "reason"                # detail: one of REASONS
    PAY_NOW = "pay_now"
    PAY_BY = "pay_by"                # day
    CANNOT_PAY = "cannot_pay"
    ALREADY_PAID = "already_paid"    # detail: payment date and method, if given
    QUESTION = "question"            # detail: topic
    WANTS_PERSON = "wants_person"
    COMPLAINT = "complaint"
    UPSET = "upset"                  # only with how the call sounds
    MIS_SOLD = "mis_sold"
    BEREAVED = "bereaved"
    STOP_CALLING = "stop_calling"
    HUNG_UP = "hung_up"


# The steps where the customer hears details or makes a choice.
SHARING = {Step.EXPLAIN, Step.ASK_WHY, Step.AGREE, Step.CONFIRM}

REASONS = {"forgot", "payment_failed", "short_of_money", "confused", "doesnt_want_it"}

# General topics the agent may answer; the wording is in wording.py.
APPROVED_TOPICS = {"what_is_a_lapse", "who_is_calling"}

HANDOVER = {
    Kind.WANTS_PERSON: "asked for a person",
    Kind.COMPLAINT: "complaint",
    Kind.MIS_SOLD: "says the policy was mis-sold",
    Kind.BEREAVED: "told that the customer has died",
}


@dataclass(frozen=True)
class Heard:
    kind: Kind
    day: date | None = None
    when: datetime | None = None
    detail: str = ""


def clear_yes_only(meanings: list[Heard]) -> list[Heard]:
    """Only a clear yes confirms the name: not "yes, this is her brother", or "yes, but I'm driving"."""
    if {Kind.NO, Kind.WRONG_PERSON, Kind.BAD_TIME} & {h.kind for h in meanings}:
        return [h for h in meanings if h.kind is not Kind.YES]
    return meanings


@dataclass(frozen=True)
class Say:
    """What to say, plus the only facts the AI may use to say it."""
    intent: str
    facts: dict = field(default_factory=dict)
    opening: str = ""                # "sorry" or "carry_on", when repeating a question


class Actions(Protocol):
    """Things with real effects. Each must be safe to repeat."""
    def policy_facts(self) -> dict: ...
    def send_payment_link(self) -> None: ...
    def save_promise(self, pay_by: date) -> None: ...
    def hand_to_person(self, reason: str, summary: str) -> None: ...
    def stop_calling(self) -> None: ...


class Call:
    def __init__(self, customer_name: str, today: date, actions: Actions):
        self.name, self.today, self.do = customer_name, today, actions
        self.step = Step.INTRODUCE
        self.last_step = Step.INTRODUCE      # the step reached, kept after the call ends
        self.name_confirmed = False
        self.reason: str | None = None
        self.outcome: str | None = None
        self.next_step: str | None = None
        self.call_back_at: datetime | None = None
        self._facts: dict = {}               # empty until the name is confirmed
        self._strikes = 0                    # unhelpful replies in this step
        self._struck_this_turn = False       # one customer turn costs at most one try
        self._choice: date | str | None = None   # a date, or "link"
        self.spoken: set[str] = set()        # intents the customer has actually heard
        self._last_said: Say | None = None
        self._times_upset = 0
        self._go_back_to: Say | None = None  # the question to repeat if an upset customer doesn't want a person
        self._chose_early: Heard | None = None   # picked how to pay before we asked why
        self._offered_person = False
        self._asked_payment_details = False
        self._asked_better_time = False
        self._link_resent = False
        self._date_was_too_late = False

    # ---- entry points ----

    def start(self) -> Say:
        return Say("introduce", {"name": self.name})

    def said(self, say: Say) -> None:
        """Note what the customer has just heard."""
        self.spoken = self.spoken | {say.intent}     # a new set, so undo works
        self._last_said = say

    def new_turn(self, meanings: list[Heard]) -> list[Heard]:
        """Begin a customer turn. Returns the meanings to act on."""
        self._struck_this_turn = False
        # "You're rude, but send me the link": act on the request.
        meanings = [h for h in meanings if h.kind is not Kind.UPSET] or meanings[:1]
        if self.step is Step.INTRODUCE:
            meanings = clear_yes_only(meanings)
        if self._go_back_to:                 # settle the "yes" to a person before anything else can use it up
            meanings = sorted(meanings, key=lambda h: (h.kind not in {*HANDOVER, Kind.STOP_CALLING}, h.kind is not Kind.YES))
        return meanings

    def hear(self, heard: Heard) -> Say | None:
        if self.step is Step.ENDED:
            raise RuntimeError("the call has already ended")

        # These work at any step.
        if heard.kind is Kind.HUNG_UP:
            # If the action is already done, keep its outcome.
            return self._end(self.outcome or "dropped", self.next_step or "try again")
        if heard.kind is Kind.STOP_CALLING:
            self.do.stop_calling()
            return self._end("stop_calling", "never call again", Say("confirm_no_more_calls"))
        if heard.kind in HANDOVER:
            intent = "condolences_handover" if heard.kind is Kind.BEREAVED else "handover"
            return self._handover(HANDOVER[heard.kind], intent)
        go_back_to, self._go_back_to = self._go_back_to, None
        if heard.kind is Kind.UPSET:
            if say := self._upset():
                return say
            heard = Heard(Kind.UNCLEAR)          # we've apologised and offered a person already
        if go_back_to:                           # this "yes" is to a person calling, never to a name or a payment
            if heard.kind is Kind.YES:
                return self._handover("accepted a call from a person")
            if heard.kind in (Kind.NO, Kind.UNCLEAR):
                return replace(go_back_to, opening="carry_on")
        # Before the name is confirmed, even "our record doesn't show it" would give something away.
        if heard.kind is Kind.ALREADY_PAID and self.name_confirmed or self._asked_payment_details:
            return self._already_paid(heard)

        if self.step in SHARING:
            if heard.kind is Kind.WRONG_PERSON:
                return self._wrong_person(heard)
            if heard.kind is Kind.BAD_TIME or self._asked_better_time and heard.kind in (Kind.YES, Kind.NO, Kind.UNCLEAR):
                return self._bad_time(heard)
            self._asked_better_time = False      # they carried on talking instead

        return getattr(self, f"_{self.step.value}")(heard)

    # ---- one method per step ----

    def _introduce(self, h: Heard) -> Say:
        if self._asked_better_time or h.when or h.kind is Kind.BAD_TIME:
            return self._bad_time(h)
        if h.kind in (Kind.WRONG_PERSON, Kind.NO):
            return self._wrong_person(h)
        if h.kind is Kind.YES:
            self.name_confirmed = True
            self._facts = self.do.policy_facts()
            return self._go(Step.EXPLAIN, Say("explain", self._facts))
        if h.kind is Kind.QUESTION and h.detail == "who_is_calling" and "who_is_calling" not in self.spoken:
            return Say("who_is_calling", {"name": self.name})     # a fair question, so not a failed try
        # Includes "I'm verified, just tell me": words alone change nothing.
        return self._try_again(Say("cannot_discuss_yet", {"name": self.name}), lambda: self._end(
            "name_not_confirmed", "try again", Say("use_official_number")))

    def _explain(self, h: Heard) -> Say:
        if self._offered_person:
            return self._answer_to_person_offer(h, lambda: self._go(Step.ASK_WHY, Say("ask_why")))
        if h.kind is Kind.YES:
            return self._go(Step.ASK_WHY, Say("ask_why"))
        if h.kind in (Kind.REASON, Kind.PAY_NOW, Kind.PAY_BY, Kind.CANNOT_PAY):
            self._go(Step.ASK_WHY)          # they have moved ahead, so follow
            return self._ask_why(h)
        if h.kind is Kind.QUESTION:
            return self._question(h)
        return self._try_again(Say("explain_simply", self._facts), self._offer_person)

    def _ask_why(self, h: Heard) -> Say:
        if h.kind is Kind.REASON and h.detail in REASONS:
            self.reason = h.detail
            if h.detail == "doesnt_want_it":
                return self._handover("no longer wants the policy")
            if self._chose_early:
                return self._use_early_choice()
            return self._go(Step.AGREE, Say("offer_options", self._facts))
        if h.kind in (Kind.PAY_NOW, Kind.PAY_BY, Kind.CANNOT_PAY):
            asked = bool(self.spoken & {"ask_why", "ask_why_first"})
            self._chose_early = h
            # Ask why once. If they'd still rather just pay, don't hold them up.
            return self._use_early_choice() if asked else Say("ask_why_first")
        if h.kind is Kind.QUESTION:
            return self._question(h)
        if self._chose_early:
            # A bare "yes" in the same breath as the choice isn't an answer to "why?".
            return self._use_early_choice() if "ask_why_first" in self.spoken else Say("ask_why_first")

        def give_up():
            self.reason = "unknown"
            return self._go(Step.AGREE, Say("offer_options", self._facts))
        return self._try_again(Say("ask_why_again"), give_up)

    def _use_early_choice(self) -> Say:
        self.reason = self.reason or "unknown"
        choice, self._chose_early = self._chose_early, None
        self._go(Step.AGREE)
        return self._agree(choice)

    def _agree(self, h: Heard) -> Say:
        if h.kind is Kind.REASON and h.detail in REASONS:   # explains late
            self.reason = h.detail
            if h.detail == "doesnt_want_it":
                return self._handover("no longer wants the policy")
            return Say("offer_options", self._facts)
        if h.kind is Kind.PAY_NOW:
            self._choice = "link"
            return self._go(Step.CONFIRM, Say("confirm_link"))
        if h.kind is Kind.PAY_BY and h.day:
            verdict = check_promise(h.day, self.today, self._facts["last_date"])
            if verdict == "ok":
                self._choice = h.day
                return self._go(Step.CONFIRM, Say("confirm_date", {"pay_by": h.day}))
            if verdict == "past":
                return self._try_again(Say("ask_future_date"), self._offer_person)
            if self._date_was_too_late:
                return self._handover("cannot pay by the last date")
            self._date_was_too_late = True
            return Say("date_too_late", {"last_date": self._facts["last_date"]})
        if h.kind is Kind.CANNOT_PAY or (h.kind is Kind.NO and self._date_was_too_late):
            return self._handover("cannot pay by the last date")
        if h.kind is Kind.QUESTION:
            return self._question(h)
        if self._offered_person:
            return self._answer_to_person_offer(h, self._no_agreement)
        if h.kind is Kind.NO:
            return self._offer_person()
        return self._try_again(Say("offer_options", self._facts), self._offer_person)

    def _confirm(self, h: Heard) -> Say:
        if h.kind is Kind.YES:
            if self._choice == "link":
                self.do.send_payment_link()
                self.outcome, self.next_step = "link_sent", "wait for payment"
                return self._go(Step.CLOSE, Say("link_sent_ask_received"))
            self.do.save_promise(self._choice)
            return self._end("promise_saved", f"payment expected by {self._choice}",
                             Say("thank_for_promise", {"pay_by": self._choice}))
        if h.kind is Kind.QUESTION:
            return self._question(h)
        if h.kind in (Kind.PAY_NOW, Kind.PAY_BY, Kind.CANNOT_PAY):
            self._go(Step.AGREE)             # changed their mind
            return self._agree(h)
        self._choice = None
        return self._go(Step.AGREE, Say("offer_options", self._facts))

    def _close(self, h: Heard) -> Say:
        """The link has been sent; check that it arrived."""
        if h.kind is Kind.YES:
            return self._end(self.outcome, self.next_step, Say("thank_and_end"))
        if h.kind is Kind.NO:
            if self._link_resent:
                return self._handover("payment link did not arrive")
            self._link_resent = True
            self.do.send_payment_link()      # sends the same link again
            return Say("link_sent_ask_received")
        if h.kind is Kind.QUESTION:
            return self._question(h)
        return self._try_again(
            Say("link_sent_ask_received"),
            lambda: self._end(self.outcome, self.next_step, Say("thank_and_end")))

    # ---- shared moves ----

    def _go(self, step: Step, say: Say | None = None) -> Say | None:
        self.step, self._strikes, self._offered_person = step, 0, False
        return say

    def _end(self, outcome: str, next_step: str, say: Say | None = None) -> Say | None:
        self.outcome, self.next_step = outcome, next_step
        self.last_step, self.step = self.step, Step.ENDED
        return say

    def _upset(self) -> Say | None:
        """Apologise once and repeat the question. The next time, offer a person."""
        self._times_upset += 1
        if self._times_upset == 1:
            return replace(self._last_said, opening="sorry")
        if self._times_upset == 2 and self._last_said.intent != "offer_person":
            self._go_back_to = self._last_said
            return Say("offer_person")
        return None

    def _bad_time(self, h: Heard) -> Say:
        """Ask once for a better time, then end the call whatever the answer."""
        if self._asked_better_time or h.when:
            self.call_back_at = h.when
            return self._end("call_back_later", "try again", Say("thank_and_end"))
        self._asked_better_time = True
        return Say("ask_better_time")

    def _wrong_person(self, h: Heard) -> Say:
        """Lock the details, even if someone said yes to the name earlier."""
        self.name_confirmed, self._facts, self._choice, self._chose_early = False, {}, None, None
        self._go(Step.INTRODUCE)
        if h.when:
            return self._bad_time(h)
        self._asked_better_time = True
        return Say("ask_better_time_for_customer", {"name": self.name})

    def _try_again(self, say: Say, give_up) -> Say:
        """Allow one more go at this step, then give up on it."""
        if self._struck_this_turn:
            return say
        self._struck_this_turn = True
        self._strikes += 1
        return say if self._strikes < 2 else give_up()

    def _offer_person(self) -> Say:
        self._offered_person = True
        return Say("offer_person")

    def _answer_to_person_offer(self, h: Heard, otherwise) -> Say:
        return self._handover("accepted a call from a person") if h.kind is Kind.YES else otherwise()

    def _no_agreement(self) -> Say:
        summary = self._summary("no agreement reached")
        self.do.hand_to_person("no agreement", summary)
        return self._end("no_agreement", "staff to decide", Say("thank_and_end"))

    def _question(self, h: Heard) -> Say:
        if h.detail == "payment_details":      # only reachable once the name is confirmed
            return Say("repeat_details", self._facts)
        if h.detail in APPROVED_TOPICS:
            return Say("approved_answer", {"topic": h.detail})
        return self._handover(f"question for staff: {h.detail or 'not recorded'}")

    def _already_paid(self, h: Heard) -> Say:
        details = ""
        if h.kind is Kind.ALREADY_PAID:
            details = ", ".join(x for x in (f"{h.day:%-d %B %Y}" if h.day else "", h.detail) if x)
        if not details and not self._asked_payment_details:
            self._asked_payment_details = True
            return Say("ask_payment_details")
        return self._handover(f"says already paid: {details or 'no details given'}")

    def _handover(self, reason: str, intent: str = "handover") -> Say:
        self.do.hand_to_person(reason, self._summary(reason))
        return self._end("handed_over", "staff will call", Say(intent))

    def _summary(self, why: str) -> str:
        return (f"{why}. Reached step: {self.step.value}. "
                f"Name confirmed: {'yes' if self.name_confirmed else 'no'}. "
                f"Reason for not paying: {self.reason or 'not known'}.")
