# Overdue premium agent

An agent that calls life insurance customers who missed a premium, finds out why,
and agrees a next step. Personal project: all customers, policies and payments are made up.

**Status:** parts 1 to 3 of 5. You can type to the agent in a browser, and AI customers test it. No voice yet.

## Main idea

The AI can suggest, but only code can decide or act. It is never given the amount
or dates until the customer's date of birth has matched.

| File | Job |
|---|---|
| `rules.py` | When to call, wait or pass to staff |
| `call.py` | The 7 call steps and the allowed moves |
| `store.py` | Saves to PostgreSQL and carries out actions |
| `schema.sql` | Tables, and limits such as one call a day |
| `scenarios.py` | The 15 test customers |
| `wording.py` | Everything the agent can say, as fixed sentences |
| `understand.py` | The AI layer: customer's words to meanings |
| `web.py`, `page.html` | The browser chat |
| `evals/` | AI customers, code checks, LLM judge and hand grading |

## Run it

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python -m premium_agent.web        # then open http://localhost:8321

The chat needs a free Gemini key in a file called `.env`: `GEMINI_API_KEY=...`
Never commit that file, and never enter real customer details: Google uses free-tier data.
To change models, add `MODELS=first-model,backup-model` to `.env`.

## Check it

    .venv/bin/python -m pytest -q                # rules and safety; no AI, no key
    .venv/bin/python -m premium_agent.demo 4     # a scripted call
    .venv/bin/python checks/understanding.py     # the real model on 36 phrases
    .venv/bin/python checks/judging.py           # can the judge spot planted faults?

These start a temporary PostgreSQL by themselves, so Docker isn't needed. They ignore
`DATABASE_URL`, so they can't touch a real database.

## Test it with AI customers

    .venv/bin/python -m evals.run --name try1            # 15 customers, once each
    .venv/bin/python -m evals.run --name try1 --runs 5   # the full test, 75 calls
    .venv/bin/python -m evals.label --name try1          # grade calls yourself, compare with the judge

An AI acts out each customer from a brief. Code then checks privacy, amounts, dates and saved results.
A separate LLM judge gives yes/no opinions on tone and clarity, and must quote the call to say no.
Its opinions are shown but don't decide the pass mark until they've been compared with a person's.

To pass: 75 calls, no privacy or accuracy failures, and at least 90% correct. If the free daily limit
runs out, run the same command the next day and it continues. Use a new name after changing the agent.

## Next

Part 4: voice, first in the browser and then by phone. Understanding a reply takes about 1.5 seconds on
the free models, which is too slow for a natural call, so that comes first.
