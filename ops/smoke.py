"""Exercise the running API, database and worker from a clean Python image."""

import json
import os
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep, time_ns
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
KEY = os.environ["API_KEY"]
ORIGIN = os.getenv("SENDER_ORIGIN", "http://localhost:5173")
WEBHOOK = "/api/webhook/tive"
SAMPLES = Path(__file__).resolve().parents[1] / "app/schemas/sample-tive-payloads.json"


def request(path, body=None, *, key=KEY, method=None, headers=None):
    req = Request(BASE + path, method=method, headers=headers or {})
    if key:
        req.add_header("X-API-Key", key)
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(body).encode()
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        return (
            response.status,
            response.headers,
            None if method == "OPTIONS" else json.loads(response.read() or "null"),
        )


def fresh(payload, device, epoch):
    utc = datetime.fromtimestamp(epoch / 1000, UTC).isoformat(timespec="milliseconds")
    return dict(
        payload, DeviceId=device, EntryTimeEpoch=epoch, EntryTimeUtc=utc.replace("+00:00", "Z")
    )


def ready():
    deadline = monotonic() + 60
    while monotonic() < deadline:
        try:
            if request("/health", key=None)[0] == 200:
                return
        except (URLError, TimeoutError):
            pass
        sleep(1)
    raise TimeoutError("Health check failed after 60 seconds")


def preflight():
    status, headers, _ = request(
        WEBHOOK,
        method="OPTIONS",
        key=None,
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type,X-API-Key",
        },
    )
    assert status == 200 and headers.get("Access-Control-Allow-Origin") == ORIGIN, status
    allowed = headers.get("Access-Control-Allow-Headers", "").lower()
    assert "x-api-key" in allowed and "content-type" in allowed


def submit(payload, expected):
    status, _, result = request(WEBHOOK, payload)
    assert status == expected, (status, result.get("code"))
    if expected != 202:
        return
    assert not result["duplicate"]
    deadline = monotonic() + 60
    while monotonic() < deadline:
        status, _, event = request(result["status_url"])
        assert status == 200, status
        if event["status"] in ("completed", "dead_letter"):
            break
        sleep(0.5)
    assert event["status"] == "completed", event["status"]
    assert event["data"]["sensor"]["device_imei"] == payload["DeviceId"]
    assert event["data"]["location"]["longitude"] == payload["Location"]["Longitude"]
    status, _, again = request(WEBHOOK, payload)
    assert status == 200 and again["duplicate"] and again["event_id"] == result["event_id"]


def invalid_key():
    assert request(WEBHOOK, {}, key="invalid")[0] == 401


def main():
    samples = json.loads(SAMPLES.read_text())["payloads"]
    checks = [("health", ready), ("CORS preflight", preflight), ("invalid key", invalid_key)]
    for n, expected in [(1, 202), (2, 422), (10, 403), (11, 202), (8, 202)]:
        payload = samples[n - 1]["payload"]
        if expected == 202:
            payload = fresh(
                payload, str(10**14 + secrets.randbelow(9 * 10**14)), time_ns() // 1_000_000
            )
        label = "both readings and duplicate" if expected == 202 else f"HTTP {expected}"
        checks.append((f"sample {n} {label}", lambda p=payload, code=expected: submit(p, code)))
    failed = False
    for name, check in checks:
        try:
            check()
            print("PASS", name)
        except (AssertionError, OSError, ValueError, KeyError, TypeError) as error:
            print("FAIL", name, type(error).__name__, str(error))
            failed = True
            if check == ready:
                break
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
