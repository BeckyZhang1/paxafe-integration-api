import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
import simplejson as json
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError

from app import db as database
from app import inbox, tive, worker
from app.config import MAX_ATTEMPTS
from app.main import app

key = {"X-API-Key": "local-test-key-478"}
other = {"X-API-Key": "local-test-key-999"}
route = "/api/webhook/tive"


@pytest.fixture
async def client(db):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=key
    ) as c:
        yield c


@pytest.fixture
def anyio_backend():
    return "asyncio"


def counts(db):
    with db.connect() as connection:
        return tuple(
            connection.scalar(text(f"SELECT count(*) FROM {table}"))
            for table in ("raw_events", "sensor_readings", "location_readings")
        )


@pytest.mark.anyio
async def test_fixture_matrix(db, client, cases):
    accepted = 0
    for i, p in enumerate(cases, 1):
        r = await client.post(
            route, content=json.dumps(p), headers={"Content-Type": "application/json"}
        )
        if i in (2, 5, 8, 9, 13):
            assert r.status_code == 422
            assert r.json()["path"] in [
                "DeviceId",
                "Location.Latitude",
                "Location.Longitude",
                "Cellular.Dbm",
                "Temperature.Celsius",
            ]
            continue
        headers = key
        if i == 10:
            assert r.status_code == 403
            headers = other
            r = await client.post(
                route, headers={**other, "Content-Type": "application/json"}, content=json.dumps(p)
            )
        accepted += 1
        assert r.status_code == 202 and not r.json()["duplicate"]
        url = r.headers["Location"]
        first = (await client.get(url, headers=headers)).json()
        assert first["status"] == "pending" and first["data"] is None and first["attempts"] == 0
        assert worker.run_once()
        result = (await client.get(url, headers=headers)).json()
        assert result["status"] == "completed" and result["attempts"] == 1
        sensor = result["data"]["sensor"]
        location = result["data"]["location"]
        tive.sensor_schema.validate(sensor)
        tive.location_schema.validate(location)
        assert (
            sensor["temperature"]
            == {1: 10.08, 3: 4.5, 4: 4.63, 6: 5.25, 7: -18.5, 10: 6.13, 11: 22, 12: 4.75}[i]
        )
        assert result["warnings"] == {
            1: ["SHIPMENT_DEVICE_MISMATCH"],
            4: ["SUSPICIOUS_PROBE"],
            6: ["SECONDS_TO_MS"],
            7: ["SUSPICIOUS_PROBE"],
            12: ["UTC_MISMATCH"],
        }.get(i, [])
        assert (
            sensor["timestamp"]
            == location["timestamp"]
            == (1739561246000 if i == 6 else p["EntryTimeEpoch"])
        )
        if i == 1:
            assert sensor == tive.sensor_schema.schema["examples"][0]
            assert location == tive.location_schema.schema["examples"][0]
        if i == 3:
            assert (
                location["location_source"],
                location["location_accuracy"],
                location["location_accuracy_category"],
            ) == ("GPS", 5, "High")
        if i == 7:
            assert (
                location["location_source"],
                location["location_accuracy"],
                location["location_accuracy_category"],
            ) == ("Cellular", 500, "Low")
        if i == 11:
            assert (
                location["address"] is location["location_accuracy"] is sensor["humidity"] is None
            )
        assert counts(db) == (accepted, accepted, accepted)
    assert accepted == 8 and counts(db) == (8, 8, 8)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body,expected",
    [
        (b"{", 400),
        (b'{"a":1,"a":2}', 400),
        (b'{"a":NaN}', 400),
        (b'{"b":1e99999}', 400),
        (b'{"a":Infinity}', 400),
        (b'{"a":"\\u0000"}', 400),
        (b'{"a":"\\ud800"}', 400),
        (b"[" * 100 + b"]" * 100, 400),
        (b"[]", 422),
        (b"x" * 262145, 413),
    ],
)
async def test_untrusted(client, db, body, expected):
    r = await client.post(route, content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == expected and r.headers["X-Request-ID"] == r.json()["request_id"]
    assert counts(db) == (0, 0, 0)


@pytest.mark.anyio
async def test_errors_and_isolation(client, cases, db):
    p = json.loads(json.dumps(cases[10]))
    assert (await client.post(route, content="{}")).status_code == 415
    assert (await client.post(route, headers={"X-API-Key": "bad"}, json=p)).status_code == 401
    assert (await client.post(route, json=dict(p, AccountId="999"))).status_code == 422
    assert (await client.post(route, json=dict(p, DeviceName=" "))).status_code == 422
    assert (await client.post(route, json=dict(p, Battery={"Percentage": 101}))).status_code == 422
    assert (await client.post(route, json=dict(p, EntryTimeUtc="invalid"))).status_code == 422
    assert counts(db) == (0, 0, 0)
    r = await client.post(route, json=p)
    url = r.headers["Location"]
    assert (await client.get(url, headers=other)).status_code == 404
    assert (await client.get(url, headers={"X-API-Key": ""})).status_code == 401
    assert (await client.get("/api/events/bad")).status_code == 422
    assert (await client.post(route, json=p, headers=other)).json()["event_id"] != r.json()[
        "event_id"
    ]
    assert (await client.post(route, json=dict(p, AccountId=478))).status_code == 202
    assert counts(db) == (3, 0, 0)


@pytest.mark.anyio
async def test_completed_duplicates_are_scoped_to_the_authenticated_account(db, client, cases):
    explicit = cases[0]
    body = json.dumps(explicit)
    first = await client.post(route, content=body, headers={"Content-Type": "application/json"})
    assert first.status_code == 202 and first.json()["account_id"] == 478
    assert worker.run_once()
    forbidden = await client.post(
        route, content=body, headers={**other, "Content-Type": "application/json"}
    )
    assert forbidden.status_code == 403 and forbidden.json()["code"] == "ACCOUNT_MISMATCH"
    assert "event_id" not in forbidden.json() and "Location" not in forbidden.headers
    duplicate = await client.post(route, content=body, headers={"Content-Type": "application/json"})
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"]
    assert duplicate.json()["event_id"] == first.json()["event_id"]
    assert (await client.get(first.headers["Location"], headers=other)).status_code == 404
    assert counts(db) == (1, 1, 1)


@pytest.mark.anyio
async def test_omitted_account_is_inherited_even_after_completion(db, client, cases):
    payload = json.loads(json.dumps(cases[10]))
    assert "AccountId" not in payload
    ids = set()
    for headers, account in [(key, 478), (other, 999)]:
        receipt = await client.post(route, headers=headers, json=payload)
        assert receipt.status_code == 202 and receipt.json()["account_id"] == account
        ids.add(receipt.json()["event_id"])
        assert worker.run_once()
        duplicate = await client.post(route, headers=headers, json=payload)
        assert duplicate.status_code == 200 and duplicate.json()["duplicate"]
        assert duplicate.json()["event_id"] == receipt.json()["event_id"]
        foreign = other if headers == key else key
        assert (await client.get(receipt.headers["Location"], headers=foreign)).status_code == 404
    assert len(ids) == 2 and counts(db) == (2, 2, 2)


@pytest.mark.anyio
async def test_race_and_corrections(db, cases, client):
    import asyncio

    p = json.loads(json.dumps(cases[10]))
    results = await asyncio.gather(*(client.post(route, json=p) for _ in range(12)))
    assert {r.status_code for r in results} == {202}
    assert len({r.json()["event_id"] for r in results}) == 1
    assert len({r.headers["X-Request-ID"] for r in results}) == 12
    assert sum(not r.json()["duplicate"] for r in results) == 1
    reverse = dict(reversed(list(p.items())))
    assert (await client.post(route, json=reverse)).json()["duplicate"]
    assert counts(db) == (1, 0, 0)
    assert worker.run_once()
    duplicate = await client.post(route, json=p)
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "completed"
    assert (await client.post(route, json=dict(p, Temperature={"Celsius": 0}))).status_code == 202
    assert worker.run_once()
    assert counts(db) == (2, 2, 2)


@pytest.mark.anyio
async def test_outage_and_uncertain_acceptance(db, client, cases, monkeypatch):
    p = json.loads(json.dumps(cases[0]))
    offline = create_engine(
        "postgresql+psycopg://localhost:1/offline", connect_args={"connect_timeout": 2}
    )
    with monkeypatch.context() as patch:
        patch.setattr(database, "engine", offline)
        patch.setattr(inbox, "engine", offline)
        patch.setattr("app.main.engine", offline)
        for result in (await client.post(route, json=p), await client.get("/health")):
            assert result.status_code == 503 and result.json()["code"] == "DATABASE"
    assert counts(db) == (0, 0, 0)
    real = inbox.accept

    def lost_ack(*args):
        real(*args)
        raise OperationalError(None, None, None)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "accept", lost_ack)
        assert (await client.post(route, json=p)).status_code == 503
    assert (await client.post(route, json=p)).json()["duplicate"]
    assert counts(db) == (1, 0, 0)


def expire(db, event_id, attempts=1):
    with db.begin() as conn:
        conn.execute(
            text(
                "UPDATE raw_events SET attempts=:n,lease_expires_at=now()-interval '1 second' WHERE id=:id"
            ),
            {"n": attempts, "id": event_id},
        )


def test_replacement_process_finishes_without_http_or_resubmission(db, cases):
    receipt = inbox.accept(cases[0], 478, uuid4())
    # Exit the first process after the claim commits, before either output is written.
    subprocess.run(
        [sys.executable, "-c", "from app.inbox import claim; assert claim()[0] is not None"],
        check=True,
        timeout=20,
    )
    assert inbox.lookup(receipt["id"], 478)["status"] == "processing"
    assert counts(db) == (1, 0, 0)
    expire(db, receipt["id"])
    replacement = subprocess.Popen([sys.executable, "-m", "app.worker"])
    try:
        deadline = monotonic() + 20
        while monotonic() < deadline:
            assert replacement.poll() is None
            state = inbox.lookup(receipt["id"], 478)
            if state["status"] == "completed":
                break
            sleep(0.1)
        assert state["status"] == "completed" and state["attempts"] == 2
        assert counts(db) == (1, 1, 1)
    finally:
        replacement.terminate()
        try:
            replacement.wait(timeout=10)
        except subprocess.TimeoutExpired:
            replacement.kill()
            replacement.wait()
            pytest.fail("Worker did not stop on SIGTERM")
    assert replacement.returncode == 0


def test_skip_locked_and_competing_workers(db, cases):
    first = inbox.accept(cases[0], 478, uuid4())
    second = inbox.accept(cases[2], 478, uuid4())
    with db.begin() as lock:
        lock.execute(text("SELECT id FROM raw_events WHERE id=:id FOR UPDATE"), first)
        assert inbox.claim()[0]["id"] == second["id"]
    inbox.accept(cases[3], 478, uuid4())
    barrier = Barrier(2)

    def race():
        barrier.wait(timeout=5)
        return inbox.claim()[0]["id"]

    with ThreadPoolExecutor(2) as pool:
        ids = [pool.submit(race) for _ in range(2)]
        assert len({future.result() for future in ids}) == 2


def test_fencing_recovery_and_final_crash(db, cases):
    row = inbox.accept(cases[0], 478, uuid4())
    old, _ = inbox.claim()
    expire(db, row["id"])
    with pytest.raises(inbox.StaleClaim):
        inbox.complete(old, tive.transform(cases[0]), "1")
    current, _ = inbox.claim()
    assert current["claim_token"] != old["claim_token"] and current["attempts"] == 2
    with pytest.raises(inbox.StaleClaim):
        inbox.fail(old, "X", "x", 2)
    with pytest.raises(inbox.StaleClaim):
        inbox.complete(old, tive.transform(cases[0]), "1")
    assert counts(db) == (1, 0, 0)
    assert inbox.lookup(row["id"], 478)["status"] == "processing"
    expire(db, row["id"], MAX_ATTEMPTS)
    assert inbox.claim() == (None, [row["id"]])
    assert inbox.lookup(row["id"], 478)["last_error_code"] == "LEASE_EXHAUSTED"


def test_rollback_and_redrive(db, cases):
    p = cases[0]
    row = inbox.accept(p, 478, uuid4())
    claim, _ = inbox.claim()
    pair = tive.transform(p)
    pair.location["latitude"] = 91
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        inbox.complete(claim, pair, "1")
    assert counts(db) == (1, 0, 0)
    assert inbox.fail(claim, "TEST", "Test failure") == "dead_letter"
    assert inbox.accept(p, 478, uuid4())["status"] == "dead_letter"
    inbox.replay(row["id"], "corrected mapper")
    with pytest.raises(ValueError):
        inbox.replay(row["id"], "again")
    assert worker.run_once()
    assert counts(db) == (1, 1, 1)
    with db.connect() as conn:
        saved = conn.execute(text("SELECT * FROM raw_events")).mappings().one()
        assert saved["raw_payload"] == p and saved["replay_count"] == 1
        assert saved["replay_history"][0]["previous_code"] == "TEST"
        assert saved["replay_history"][0]["attempts"] == 1
    with pytest.raises(ValueError):
        inbox.replay(row["id"], "already complete")


def test_expiry_during_publication(db, cases):
    inbox.accept(cases[0], 478, uuid4())
    claim, _ = inbox.claim()

    def revoke(conn, cursor, statement, *args):
        if "INSERT INTO location_readings" in statement:
            conn.exec_driver_sql("UPDATE raw_events SET lease_expires_at=clock_timestamp()")

    event.listen(db, "before_cursor_execute", revoke)
    try:
        with pytest.raises(inbox.StaleClaim):
            inbox.complete(claim, tive.transform(cases[0]), "1")
    finally:
        event.remove(db, "before_cursor_execute", revoke)
    assert counts(db) == (1, 0, 0)


def test_retry_budget_and_uncertain_completion(db, cases, monkeypatch):
    p = cases[0]
    row = inbox.accept(p, 478, uuid4())

    def transient(*args):
        raise OperationalError(None, None, None)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "complete", transient)
        for n in range(1, MAX_ATTEMPTS + 1):
            assert worker.run_once()
            state = inbox.lookup(row["id"], 478)
            assert state["attempts"] == n
            if n < MAX_ATTEMPTS:
                assert state["status"] == "retry" and state["next_retry_at"] > state["updated_at"]
                assert not worker.run_once()
                assert inbox.accept(p, 478, uuid4())["status"] == "retry"
                with db.begin() as conn:
                    conn.exec_driver_sql("UPDATE raw_events SET available_at=now()")
        assert state["status"] == "dead_letter" and state["next_retry_at"] is None
    inbox.replay(row["id"], "database available")
    real = inbox.complete

    def lost_commit(*args):
        real(*args)
        transient()

    monkeypatch.setattr(inbox, "complete", lost_commit)
    assert worker.run_once()
    assert inbox.lookup(row["id"], 478)["status"] == "completed"
    assert counts(db) == (1, 1, 1)


def test_invalid_output_is_terminal(db, cases, monkeypatch):
    row = inbox.accept(cases[0], 478, uuid4())
    monkeypatch.setattr(tive, "address", lambda _: False)
    worker.run_once()
    result = inbox.lookup(row["id"], 478)
    assert result["status"] == "dead_letter" and result["last_error_code"] == "CONTRACT"
    assert result["attempts"] == 1 and counts(db) == (1, 0, 0)
