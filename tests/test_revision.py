import sys
from copy import deepcopy
from uuid import uuid4

import pytest
from conftest import ACCOUNT_ID
from sqlalchemy import text

from app import inbox, replay, tive, worker


@pytest.mark.anyio
async def test_root_and_docs_are_separate(client):
    root = await client.get("/", follow_redirects=False)
    assert root.status_code == 200
    assert "location" not in root.headers
    assert root.json() == {"service": "PAXAFE • Tive integration", "docs": "/docs"}
    docs = await client.get("/docs", follow_redirects=False)
    assert docs.status_code == 200
    assert "text/html" in docs.headers["content-type"]
    assert "/" not in (await client.get("/openapi.json")).json()["paths"]


@pytest.mark.parametrize("reading,warn", [(-91, True), (-90, False), (100, False), (101, True)])
def test_primary_bounds(cases, reading, warn):
    p = cases[10]
    p["Temperature"]["Celsius"] = str(reading)
    before = deepcopy(p)
    result = tive.transform(p)
    assert result.sensor["temperature"] == reading
    assert ("IMPLAUSIBLE_TEMPERATURE" in result.warnings) == warn
    assert "COERCED_STRING" in result.warnings and p == before


def test_accuracy_overlap(db, cases):
    p = cases[10]
    p["Location"].update(Latitude=0, Longitude=0, Accuracy={"Meters": 100})
    for i, lon in enumerate([0, 0.004, 0.008, 0.012]):
        p["Location"]["Longitude"] = lon
        if i >= 2:
            p["Location"]["Accuracy"] = None
        p["EntryTimeEpoch"] += 1000
        row = inbox.accept(p, ACCOUNT_ID, uuid4())
        assert worker.run_once()
        flags = inbox.lookup(row["id"], ACCOUNT_ID)["warnings"]
        assert ("IMPOSSIBLE_MOVEMENT" in flags) == (i >= 2)


def test_retention(db):
    with db.begin() as conn:
        for days in [31, 32, 33, 29, 0]:
            conn.execute(
                text("""INSERT INTO rejected_events(id,account_id,request_id,received_at,http_status,code,path,body)
                VALUES(:id,:account,:r,now()-make_interval(days=>:n),400,'BAD','$',:body)"""),
                {"account": ACCOUNT_ID, "id": uuid4(), "r": uuid4(), "n": days, "body": b"{"},
            )
    assert inbox.purge_rejected(30, 2) == 2
    assert inbox.purge_rejected(30, 2) == 1
    with db.connect() as conn:
        assert conn.scalar(text("select count(*) from rejected_events")) == 2
        assert conn.scalar(
            text("select min(received_at)>now()-interval '30 days' from rejected_events")
        )


def test_cleanup_clock(monkeypatch):
    from threading import Event

    ticks = iter([0, 1, 3600])
    done = Event()
    calls = []
    monkeypatch.setattr(worker, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(inbox, "purge_rejected", lambda *_: calls.append(1))

    def once():
        if len(calls) == 2:
            done.set()
        return True

    monkeypatch.setattr(worker, "run_once", once)
    worker.run(done)
    assert calls == [1, 1]


def test_replay_cli(db, cases, monkeypatch, capsys):
    row = inbox.accept(cases[0], ACCOUNT_ID, uuid4())
    monkeypatch.setattr(sys, "argv", ["replay", str(row["id"]), "--reason", "Corrected contract"])

    def refused():
        with pytest.raises(SystemExit) as ex:
            replay.main()
        assert ex.value.code == 2

    refused()
    event = inbox.claim()[0]
    refused()
    inbox.fail(event, "CONTRACT", "Mismatch")
    replay.main()
    assert str(row["id"]) in capsys.readouterr().out
    with db.connect() as conn:
        status, attempts, history = conn.execute(
            text("SELECT status, attempts, replay_history FROM raw_events")
        ).one()
    assert (status, attempts) == ("pending", 0)
    assert (
        history[0]["previous_code"] == "CONTRACT" and history[0]["reason"] == "Corrected contract"
    )
    assert worker.run_once()
    refused()
