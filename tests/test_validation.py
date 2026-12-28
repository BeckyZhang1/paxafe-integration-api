import logging

import pytest
import simplejson as json
from conftest import API_KEY

from app import tive


@pytest.mark.parametrize(
    "field,value,rule,hint",
    [
        ("Location.Latitude", -91, "minimum", "between -90 and 90, inclusive"),
        ("Location.Longitude", 181, "maximum", "between -180 and 180, inclusive"),
        ("EntryTimeEpoch", -1, "minimum", "at least 0"),
        ("EntryTimeEpoch", 0, "epoch_window", "matching EntryTimeUtc"),
        ("EntryTimeUtc", "private-date", "format", "UTC offset"),
        ("DeviceId", "private-id", "pattern", "exactly 15 digits"),
        ("DeviceName", "  ", "nonblank", "non-whitespace"),
        ("AccountId", 2**63, "int64", "signed 64-bit"),
        ("Temperature.Celsius", False, "type", "number or null, received boolean"),
        ("Location", [], "type", "object, received array"),
        ("Location", {}, "required", "Location.Latitude is required"),
    ],
)
def test_validation_hints(cases, field, value, rule, hint):
    report = cases[0]
    parent, _, name = field.rpartition(".")
    target = report[parent] if parent else report
    target[name] = value
    with pytest.raises(tive.InvalidInput) as caught:
        tive.validate(report)
    assert caught.value.rule == rule
    assert hint in str(caught.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "value,message,details",
    [
        (
            95,
            "Location.Latitude must be between -90 and 90, inclusive.",
            {"rule": "maximum", "limit": 90},
        ),
        (
            "private-coordinate",
            "Expected number, received string.",
            {"rule": "type", "expected": "number", "received": "string"},
        ),
    ],
)
async def test_safe_validation_diagnostics(client, cases, caplog, value, message, details):
    report = cases[0]
    report["Location"]["Latitude"] = value
    report["DeviceName"] = "private-tracker"
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        response = await client.post(
            "/api/webhook/tive",
            content=json.dumps(report),
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 422
    request_id = response.headers["X-Request-ID"]
    assert response.json() == {
        "request_id": request_id,
        "code": "INVALID_INPUT",
        "path": "Location.Latitude",
        "message": message,
    }
    audit = next(json.loads(line) for line in caplog.messages if request_id in line)
    assert audit["http_status"] == 422
    assert audit["code"] == "INVALID_INPUT"
    assert audit["path"] == "Location.Latitude"
    assert details.items() <= audit.items()
    for secret in (API_KEY, "private-coordinate", "private-tracker", report["DeviceId"]):
        assert secret not in caplog.text
        assert secret not in response.text
