-- The constraints here are the last line of defence: even if the code has a
-- bug or a step is retried, the database refuses a duplicate.

CREATE TABLE customers (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    date_of_birth DATE NOT NULL,
    phone         TEXT NOT NULL,
    do_not_call   BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE policies (
    id           SERIAL PRIMARY KEY,
    customer_id  INT NOT NULL REFERENCES customers,
    amount_rupees INT NOT NULL CHECK (amount_rupees > 0),
    due_date     DATE NOT NULL,
    last_date    DATE NOT NULL CHECK (last_date >= due_date),
    paid         BOOLEAN NOT NULL DEFAULT FALSE
);

-- One case per missed premium.
CREATE TABLE cases (
    id        SERIAL PRIMARY KEY,
    policy_id INT NOT NULL UNIQUE REFERENCES policies,
    status    TEXT NOT NULL DEFAULT 'open'
              CHECK (status IN ('open', 'with_staff', 'stopped', 'paid'))
);

CREATE TABLE calls (
    id           SERIAL PRIMARY KEY,
    case_id      INT NOT NULL REFERENCES cases,
    call_date    DATE NOT NULL,
    started_at   TIMESTAMPTZ NOT NULL,
    ended_at     TIMESTAMPTZ,
    step         TEXT NOT NULL DEFAULT 'introduce',
    verified     BOOLEAN NOT NULL DEFAULT FALSE,
    reason       TEXT,
    outcome      TEXT,
    next_step    TEXT,
    call_back_at TIMESTAMPTZ,
    UNIQUE (case_id, call_date)              -- at most one call a day
);

CREATE TABLE turns (
    call_id INT NOT NULL REFERENCES calls,
    n       INT NOT NULL,
    speaker TEXT NOT NULL CHECK (speaker IN ('agent', 'customer')),
    text    TEXT NOT NULL,
    PRIMARY KEY (call_id, n)
);

-- A payment link counts as a promise to pay today.
CREATE TABLE promises (
    id      SERIAL PRIMARY KEY,
    case_id INT NOT NULL REFERENCES cases,
    call_id INT NOT NULL UNIQUE REFERENCES calls,   -- a retry can't add another
    pay_by  DATE NOT NULL,
    status  TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'kept', 'missed'))
);

CREATE TABLE payment_links (
    id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    case_id INT NOT NULL REFERENCES cases,
    call_id INT NOT NULL UNIQUE REFERENCES calls,
    status  TEXT NOT NULL DEFAULT 'sent' CHECK (status IN ('sent', 'failed', 'paid'))
);

CREATE TABLE staff_queue (
    id      SERIAL PRIMARY KEY,
    case_id INT NOT NULL UNIQUE REFERENCES cases,   -- one entry per case
    call_id INT REFERENCES calls,
    reason  TEXT NOT NULL,
    summary TEXT NOT NULL,
    done    BOOLEAN NOT NULL DEFAULT FALSE
);
