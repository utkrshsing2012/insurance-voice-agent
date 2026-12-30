import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from premium_agent import store  # noqa: E402


@pytest.fixture(scope="session")
def database(tmp_path_factory):
    db = store.connect(tmp_path_factory.mktemp("pg"))   # always a throwaway database
    store.create_tables(db)
    yield db
    db.close()


@pytest.fixture
def db(database):
    database.execute("TRUNCATE customers, policies, cases, calls, turns, promises, "
                     "payment_links, staff_queue RESTART IDENTITY CASCADE")
    return database
