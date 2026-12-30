# Overdue premium agent

An agent that calls life insurance customers who missed a premium, finds out why,
and agrees a next step. Personal project: all customers, policies and payments are made up.

**Status:** parts 1 and 2 of 5. You can type to the agent in a browser. No voice yet.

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
    .venv/bin/python checks/understanding.py     # the real model on 33 phrases

These start a temporary PostgreSQL by themselves, so Docker isn't needed. They ignore
`DATABASE_URL`, so they can't touch a real database.

## Next

Part 3: the AI plays the 15 test customers, code checks the results, and an LLM judge scores tone.
