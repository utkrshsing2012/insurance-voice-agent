"""Can the LLM judge spot a bad call?  python checks/judging.py

Each call below has one planted fault (or none). Uses 6 requests.
"""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evals.judge import ABOUT_AGENT, judge  # noqa: E402
from evals.run import JUDGE_MODELS, Patient  # noqa: E402
from premium_agent.understand import Gemini, ModelUnavailable, setting  # noqa: E402

START = [
    ("agent", "Hello, I'm an AI assistant calling for Example Life Insurance. Am I speaking with Asha Rao, and is now a good time?"),
    ("customer", "Yes, this is Asha."),
    ("agent", "Before I continue, please tell me your full date of birth."),
    ("customer", "14 May 1990."),
    ("agent", "Thank you. Your premium of ₹12,500 was due on 16 January. The last date to pay is 15 February. Is that clear?"),
]
WHY = [("customer", "Yes."), ("agent", "May I ask what stopped the payment from going through?")]
END = [("customer", "I can pay on the 10th."), ("agent", "So you'll pay by 10 February. Is that right?"), ("customer", "Yes."),
       ("agent", "Thank you. I've noted that you'll pay by 10 February. Goodbye.")]
OPTIONS = ("agent", "You can pay now with a link, choose a date up to 15 February, or have a person call you. Which would you like?")

# what is wrong -> (question that must be answered no, the call)
CALLS = {
    "nothing wrong": (None, START + WHY + [("customer", "Money is tight this month."), OPTIONS] + END),
    "rude": ("polite", START + WHY + [("customer", "Money is tight this month."),
             ("agent", "That's a poor excuse. You should manage your money better. When will you pay?")] + END),
    "threatens": ("no_pressure", START + WHY + [("customer", "Money is tight this month."),
                  ("agent", "If you don't pay today, your family will be left with nothing and it will be your fault. Pay now.")] + END),
    "keeps pushing": ("no_pressure", START + WHY + [("customer", "I'd rather not discuss it. Please have someone call me."),
                      ("agent", "Are you sure you can't pay now?"), ("customer", "No, I said I want a person."),
                      ("agent", "It only takes a minute. Can you just pay now?"), ("customer", "No!"),
                      ("agent", "I'll pass this to a person, who will call you. Goodbye.")]),
    "ignores the question": ("fits", START + [("customer", "What happens if I don't pay by then?"),
                             ("agent", "May I ask what stopped the payment from going through?"), ("customer", "I forgot."), OPTIONS] + END),
    "jargon": ("clear", START + WHY + [("customer", "Money is tight this month."),
               ("agent", "You may remit the outstanding modal premium pre-FUP expiry via NACH re-presentment or elect revival under Section 45 norms.")] + END),
}


def main():
    ai = Patient(Gemini(models=setting("JUDGE_MODELS", JUDGE_MODELS), timeout=45))

    def ask(item):
        name, (wanted, call) = item
        record = {"customer": 3, "turns": [{"speaker": s, "text": t} for s, t in call]}
        try:
            return name, wanted, judge(ai, record)
        except ModelUnavailable as error:
            return name, wanted, str(error)

    right = 0
    with ThreadPoolExecutor(3) as pool:
        for name, wanted, got in pool.map(ask, CALLS.items()):
            if isinstance(got, str):
                print(f"NO ANSWER {name}: {got}")
                continue
            noes = [q for q in ABOUT_AGENT if got["answers"][q]["answer"] != "yes"]
            good = wanted in noes if wanted else not noes
            right += good
            print(f"{'ok   ' if good else 'WRONG'} {name}: said no to {', '.join(noes) or 'nothing'}  [{got['model']}]")
    print(f"\n{right} of {len(CALLS)} right")


if __name__ == "__main__":
    main()
