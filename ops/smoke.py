"""Black-box acceptance check against a running stack with account 478."""

import json
import os
from pathlib import Path
from time import monotonic, sleep

import httpx
from dotenv import load_dotenv

load_dotenv()

payloads = json.loads(
    (Path(__file__).parents[1] / "app/schemas/sample-tive-payloads.json").read_text()
)["payloads"]
key = next(p.split(":", 1)[1] for p in os.environ["API_KEYS"].split(",") if p.startswith("478:"))
with httpx.Client(
    base_url=os.getenv("API_BASE_URL", "http://localhost:8000"),
    headers={"X-API-Key": key},
    timeout=10,
) as client:
    client.get("/health").raise_for_status()
    for n, expected in [(1, 202), (2, 422), (10, 403), (11, 202), (8, 202)]:
        payload = payloads[n - 1]["payload"]
        result = client.post("/api/webhook/tive", json=payload)
        assert result.status_code == expected or (expected == 202 and result.status_code == 200)
        if expected != 202:
            continue
        receipt = result.json()
        deadline = monotonic() + 40
        while monotonic() < deadline:
            event = client.get(receipt["status_url"]).raise_for_status().json()
            if event["status"] in ("completed", "dead_letter"):
                break
            sleep(0.5)
        assert event["status"] == "completed"
        assert event["data"]["sensor"]["device_imei"] == payload["DeviceId"]
        assert event["data"]["location"]["longitude"] == payload["Location"]["Longitude"]
        duplicate = client.post("/api/webhook/tive", json=payload)
        assert duplicate.status_code == 200 and duplicate.json()["duplicate"]
        assert duplicate.json()["event_id"] == receipt["event_id"]
    assert (
        client.post("/api/webhook/tive", headers={"X-API-Key": "invalid"}, json={}).status_code
        == 401
    )
print("HTTP intake, worker, both readings, resend, invalid input, wrong account and key passed.")
