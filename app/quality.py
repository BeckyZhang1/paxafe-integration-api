"""Diagnostics on the committed account/device timeline. Preserve every reading."""

import math
import os
from datetime import timedelta

from sqlalchemy import text

speed_limit = float(os.getenv("MAX_PLAUSIBLE_SPEED_KMH", "1000"))
if not math.isfinite(speed_limit) or speed_limit <= 0:
    raise ValueError("MAX_PLAUSIBLE_SPEED_KMH must be positive and finite")


def distance_km(previous, current):
    lat1, lon1 = map(math.radians, previous)
    lat2, lon2 = map(math.radians, (current["latitude"], current["longitude"]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(min(1, h)))


def check(db, event, location):
    params = {
        "account": event["account_id"],
        "imei": event["device_imei"],
        "ts": location["timestamp"],
    }
    # A second statement after locking gets a new READ COMMITTED snapshot.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:device,0))"),
        {"device": f"{event['account_id']}:{event['device_imei']}"},
    )
    warnings = []
    if params["ts"] > (event["received_at"] + timedelta(days=1)).timestamp() * 1000:
        warnings.append("FUTURE_TIMESTAMP")
    conflict = db.scalar(
        text("""
      SELECT 1 FROM sensor_readings s JOIN raw_events e ON e.id=s.event_id
      WHERE s.account_id=:account AND s.device_imei=:imei AND s.timestamp_ms=:ts
        AND e.fingerprint<>:fingerprint LIMIT 1
    """),
        {**params, "fingerprint": event["fingerprint"]},
    )
    if conflict:
        warnings.append("CONFLICTING_READING")
    previous = db.execute(
        text("""
      SELECT latitude, longitude, timestamp_ms, accuracy FROM location_readings
      WHERE account_id=:account AND device_imei=:imei AND timestamp_ms<:ts
      ORDER BY timestamp_ms DESC,event_id LIMIT 1
    """),
        params,
    ).first()
    if previous:
        hours = (params["ts"] - previous.timestamp_ms) / 3600000
        radii_km = (
            float(previous.accuracy or 0) + float(location.get("location_accuracy") or 0)
        ) / 1000
        minimum_km = max(0, distance_km(previous[:2], location) - radii_km)
        if minimum_km > speed_limit * hours:
            warnings.append("IMPOSSIBLE_MOVEMENT")
    return warnings
