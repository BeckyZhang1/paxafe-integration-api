import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
import simplejson as json
from conftest import ACCOUNT_ID
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_integration import counts, other, route

from app import inbox, main, tive, worker


@pytest.mark.anyio
async def test_rejections(db, client, cases, monkeypatch):
    for content, status in [(b"{", 400), (b'{"AccountId":3}', 422)]:
        result = await client.post(
            route, content=content, headers={"Content-Type": "application/json"}
        )
        assert result.status_code == status
        with db.connect() as conn:
            saved = (
                conn.execute(
                    text("SELECT * FROM rejected_events WHERE request_id=:id"),
                    {"id": result.json()["request_id"]},
                )
                .mappings()
                .one()
            )
            assert (
                saved["body"] == content
                and saved["account_id"] == ACCOUNT_ID
                and saved["http_status"] == status
            )
    assert (
        await client.post(route, json=json.loads(json.dumps(cases[0])), headers=other)
    ).status_code == 403
    assert (await client.post(route, json={}, headers={"X-API-Key": "invalid"})).status_code == 401
    assert counts(db) == (0, 0, 0)
    with db.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM rejected_events")) == 3

    def offline(*args):
        raise OperationalError(None, None, None)

    monkeypatch.setattr(inbox, "reject", offline)
    assert (await client.post(route, json={})).status_code == 503


@pytest.mark.parametrize("value", [327.67, -32768])
def test_optional(cases, value):
    p = cases[0]
    p["Temperature"]["Celsius"] = value
    p["Humidity"]["Percentage"] = 100.1
    p["Cellular"]["Dbm"] = -45
    p["Location"]["LocationMethod"] = "cellular"
    p["Battery"]["Percentage"] = 101
    tive.validate(p)
    sensor, loc, warnings = tive.transform(p)
    assert (
        sensor["temperature"]
        is sensor["humidity"]
        is loc["battery_level"]
        is loc["location_source"]
        is loc["cellular_dbm"]
        is None
    )
    assert (
        "SUSPICIOUS_TEMPERATURE" in warnings and "INVALID_OPTIONAL:Humidity.Percentage" in warnings
    )
    assert p["Humidity"]["Percentage"] == 100.1 and p["Temperature"]["Celsius"] == value


@pytest.mark.anyio
async def test_quotas_and_queue(db, client, cases, monkeypatch):
    monkeypatch.setattr(main, "post_limit", 1)
    monkeypatch.setattr(main, "windows", {})
    assert (await client.post(route, json=json.loads(json.dumps(cases[10])))).status_code == 202
    assert (await client.post(route, json=json.loads(json.dumps(cases[10])))).status_code == 429
    data = (await client.get("/api/queue")).json()
    assert data["oldest_ready_seconds"] >= 0 and data["dead_letters"] == 0
    assert (await client.get("/api/queue", headers=other)).json()["oldest_ready_seconds"] is None
    assert (await client.get("/api/queue", headers={"X-API-Key": "bad"})).status_code == 401


def test_conflict_future_and_replay(db, cases):
    p = cases[10]
    p["EntryTimeEpoch"] = 4000000000000
    rows = [inbox.accept(dict(p, EntityName=v), ACCOUNT_ID, uuid4()) for v in ("A", "B")]
    with ThreadPoolExecutor(2) as pool:
        assert all(pool.map(lambda _: worker.run_once(), rows))
    flags = [inbox.lookup(r["id"], ACCOUNT_ID)["warnings"] for r in rows]
    assert all("FUTURE_TIMESTAMP" in f for f in flags)
    assert sum("CONFLICTING_READING" in f for f in flags) == 1
    row = inbox.accept(cases[2], ACCOUNT_ID, uuid4())
    inbox.fail(inbox.claim()[0], "CONTRACT", "Failure")
    subprocess.run(
        [sys.executable, "-m", "app.replay", str(row["id"]), "--reason", "Reviewed"], check=True
    )
    assert inbox.lookup(row["id"], ACCOUNT_ID)["replay_count"] == 1
