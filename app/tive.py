"""Tive-specific interpretation. No database, HTTP or wall-clock dependencies."""

import json
import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
from typing import NamedTuple

from jsonschema import Draft7Validator, FormatChecker

from app.config import MAX_MS, MIN_MS


def validator(filename):
    schema = json.loads((Path(__file__).parent / "schemas" / filename).read_text())
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema, format_checker=FormatChecker())


incoming = validator("tive-incoming-schema.json")
sensor_schema = validator("px-sensor-schema.json")
location_schema = validator("px-location-schema.json")


class InvalidInput(ValueError):
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path


class ReadingPair(NamedTuple):
    sensor: dict
    location: dict
    warnings: list[str]


def timestamp(payload, warnings):
    epoch = payload["EntryTimeEpoch"]
    utc = payload.get("EntryTimeUtc")
    utc_ms = None
    if utc:
        try:
            instant = datetime.fromisoformat(utc.upper())
            delta = instant - datetime(1970, 1, 1, tzinfo=UTC)
            utc_ms = (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000
        except (ValueError, OverflowError, TypeError) as err:
            raise InvalidInput("EntryTimeUtc", "Expected an ISO date-time with offset") from err
    if MIN_MS <= epoch < MAX_MS:
        if utc_ms is not None and epoch != utc_ms:
            warnings.append("UTC_MISMATCH")
        return epoch
    if MIN_MS <= epoch * 1000 < MAX_MS and utc_ms == epoch * 1000:
        warnings.append("SECONDS_TO_MS")
        return epoch * 1000
    raise InvalidInput("EntryTimeEpoch", "Expected modern milliseconds or UTC-confirmed seconds")


def validate(payload):
    error = next(incoming.iter_errors(payload), None)
    if error:
        path = list(error.path)
        if error.validator == "required":
            path.append(next(k for k in error.validator_value if k not in error.instance))
        raise InvalidInput(".".join(map(str, path)) or "$", f"Failed {error.validator} validation")
    if "AccountId" in payload and not -(2**63) <= payload["AccountId"] < 2**63:
        raise InvalidInput("AccountId", "Expected signed 64-bit integer")
    if not payload["DeviceName"].strip():
        raise InvalidInput("DeviceName", "Device name must contain text")
    if len(payload["DeviceId"]) != 15:
        raise InvalidInput("DeviceId", "Expected 15 digits")
    timestamp(payload, [])


def rounded(value, places):
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 110
        return Decimal(str(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def address(full):
    if full is None:
        return None
    result = {
        "full_address": full,
        "street": None,
        "locality": None,
        "state": None,
        "postal_code": None,
        "country": None,
    }
    parts = [part.strip() for part in full.split(",")]
    if len(parts) in (3, 4) and parts[-1] == "USA" and parts[-3]:
        match = re.fullmatch(r"([A-Z]{2}) (\d{5}(?:-\d{4})?)", parts[-2])
        if match:
            result.update(locality=parts[-3], state=match[1], postal_code=match[2], country="USA")
    elif len(parts) == 2 and parts[0] and parts[1] == "UK":
        result.update(locality=parts[0], country="UK")
    return result


def transform(payload: dict) -> ReadingPair:
    warnings = []
    common = {
        "device_id": payload["DeviceName"],
        "device_imei": payload["DeviceId"],
        "timestamp": timestamp(payload, warnings),
        "provider": "Tive",
        "type": "Active",
    }
    shipment_device = (payload.get("Shipment") or {}).get("DeviceId")
    if shipment_device is not None and shipment_device != common["device_imei"]:
        warnings.append("SHIPMENT_DEVICE_MISMATCH")
    probe = (payload.get("ProbeTemperature") or {}).get("Celsius")
    if probe is not None and Decimal(str(probe)) in (Decimal("327.67"), -32768):
        warnings.append("SUSPICIOUS_PROBE")
    accel = payload.get("Accelerometer")
    sensor = dict(
        **common,
        temperature=rounded(payload["Temperature"]["Celsius"], 2),
        humidity=rounded((payload.get("Humidity") or {}).get("Percentage"), 1),
        light_level=rounded((payload.get("Light") or {}).get("Lux"), 1),
        accelerometer=None
        if accel is None
        else {
            "x": rounded(accel.get("X"), 3),
            "y": rounded(accel.get("Y"), 3),
            "z": rounded(accel.get("Z"), 3),
            "magnitude": rounded(accel.get("G"), 3),
        },
        tilt=None,
        box_open=None,
    )
    source = payload["Location"]
    meters = (source.get("Accuracy") or {}).get("Meters")
    category = None
    if meters is not None:
        if meters < 0:
            warnings.append("NEGATIVE_ACCURACY")
            meters = None
        else:
            category = "High" if meters <= 50 else "Medium" if meters <= 200 else "Low"
    location = dict(
        **common,
        latitude=source["Latitude"],
        longitude=source["Longitude"],
        altitude=None,
        location_accuracy=None if meters is None else int(rounded(meters, 0)),
        location_accuracy_category=category,
        location_source={"gps": "GPS", "wifi": "WiFi", "cell": "Cellular"}.get(
            source.get("LocationMethod")
        ),
        address=address(source.get("FormattedAddress")),
        battery_level=(payload.get("Battery") or {}).get("Percentage"),
        cellular_dbm=rounded((payload.get("Cellular") or {}).get("Dbm"), 2),
        cellular_network_type=None,
        cellular_operator=None,
        wifi_access_points=source.get("WifiAccessPointUsedCount"),
    )
    sensor_schema.validate(sensor)
    location_schema.validate(location)
    return ReadingPair(sensor, location, warnings)
