import os
from pathlib import Path

import pytest
import simplejson as json

os.environ["REQUESTS_PER_MINUTE"] = "5000"
os.environ["API_KEYS"] = "478:local-test-key-478,999:local-test-key-999"
from app.db import engine

samples = Path(__file__).parents[1] / "app/schemas/sample-tive-payloads.json"


@pytest.fixture
def cases():
    return [
        case["payload"] for case in json.loads(samples.read_text(), use_decimal=True)["payloads"]
    ]


@pytest.fixture
def db():
    if not engine.url.database.endswith("_test"):
        pytest.fail("Use a disposable DATABASE_URL ending in _test")
    with engine.begin() as connection:
        connection.exec_driver_sql("TRUNCATE raw_events CASCADE")
    return engine
