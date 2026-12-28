from uuid import uuid4

import pytest
import simplejson as json
from conftest import ACCOUNT_ID, API_KEY, OTHER_ACCOUNT_ID, OTHER_API_KEY
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app import inbox, main, tive, worker
from app.body import Rejection, parse


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_limits_auth_and_docs(db, cases, monkeypatch):
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        assert (await client.post("/api/webhook/tive")).status_code == 401
        assert (await client.get("/health")).status_code == 200
        spec = (await client.get("/openapi.json")).json()
        endpoint = spec["paths"]["/api/webhook/tive"]["post"]
        assert (
            "DeviceName"
            in endpoint["requestBody"]["content"]["application/json"]["schema"]["required"]
        )
        assert endpoint["security"]
        for origin, expected in [("http://localhost:5173", 200), ("https://example.invalid", 400)]:
            r = await client.options(
                "/api/webhook/tive",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Headers": "X-API-Key,Content-Type",
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert r.status_code == expected
        monkeypatch.setattr(main, "per_minute", 1)
        monkeypatch.setattr(main, "windows", {})
        event = "/api/events/" + str(uuid4())
        headers = {"X-API-Key": API_KEY}
        assert (await client.get(event, headers=headers)).status_code == 404
        limited = await client.get(event, headers=headers)
        assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"


def test_preserve_raw_precision_and_milliseconds(db, cases):
    p = cases[5]
    p["extra"] = {"opaque": [False, None, 0, {}]}
    p["Location"]["Latitude"] = parse(b"38.9716123456789012345")
    row = inbox.accept(p, ACCOUNT_ID, uuid4())
    worker.run_once()
    stored = inbox.lookup(row["id"], ACCOUNT_ID)
    assert stored["location"]["latitude"] == p["Location"]["Latitude"]
    assert stored["sensor"]["timestamp"] == p["EntryTimeEpoch"] * 1000
    with db.connect() as conn:
        raw = conn.execute(text("SELECT raw_payload,source_epoch FROM raw_events")).one()
        assert raw.raw_payload == p and raw.source_epoch == 1739561246


def test_zero_exponent_rejected():
    with pytest.raises(Rejection):
        parse(b"0e-10000000")


def test_old_and_new_account_keys_overlap(db, monkeypatch):
    from app.config import api_keys

    monkeypatch.setenv("API_KEYS", f"{ACCOUNT_ID}:{API_KEY},{ACCOUNT_ID}:{OTHER_API_KEY}")
    assert list(api_keys().values()) == [ACCOUNT_ID, ACCOUNT_ID]
    monkeypatch.setenv("API_KEYS", f"{ACCOUNT_ID}:{API_KEY},{OTHER_ACCOUNT_ID}:{API_KEY}")
    with pytest.raises(ValueError):
        api_keys()


def test_nested_error_and_unknowns(cases):
    p = cases[10]
    p["Location"]["LocationMethod"] = "satellite"
    tive.validate(p)
    assert "INVALID_OPTIONAL:Location.LocationMethod" in tive.transform(p).warnings
    p["Location"]["LocationMethod"] = "gps"
    p["Location"]["Latitude"] = -90
    p["Location"]["Longitude"] = 180
    p["Temperature"]["Celsius"] = 0
    tive.validate(p)
    assert tive.transform(p).sensor["temperature"] == 0


def test_trailing_newline_is_not_a_digit(cases):
    p = cases[10]
    assert "AccountId" not in p
    copy = json.loads(json.dumps(p))
    copy["DeviceId"] += "\n"
    with pytest.raises(tive.InvalidInput):
        tive.validate(copy)
