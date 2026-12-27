from decimal import Decimal

import pytest
import simplejson as json
from jsonschema import ValidationError

from app import tive
from app.body import parse


def test_examples(cases):
    tive.validate(cases[0])
    pair = tive.transform(cases[0])
    for actual, schema in [
        (pair.sensor, tive.sensor_schema),
        (pair.location, tive.location_schema),
    ]:
        assert json.loads(json.dumps(actual)) == schema.schema["examples"][0]
    assert pair.warnings == ["SHIPMENT_DEVICE_MISMATCH"]


def test_null_primary_and_zero(cases):
    p = cases[0]
    p.update(
        EntityName="custom",
        Temperature={"Celsius": None},
        Humidity=None,
        Battery={"Percentage": 0},
        Accelerometer=None,
    )
    p["Location"].update(Latitude=0, Longitude=0, Accuracy={"Meters": 0})
    tive.validate(p)
    sensor, location, _ = tive.transform(p)
    assert sensor["device_id"] == p["DeviceName"]
    assert sensor["device_imei"] == p["DeviceId"]
    assert sensor["temperature"] is sensor["humidity"] is sensor["accelerometer"] is None
    assert location["latitude"] == location["longitude"] == location["battery_level"] == 0
    assert location["location_accuracy"] == 0 and location["location_accuracy_category"] == "High"
    del p["Temperature"]["Celsius"]
    with pytest.raises(tive.InvalidInput, match="required"):
        tive.validate(p)


@pytest.mark.parametrize(
    "meters,accuracy,category",
    [
        (-1, None, None),
        (50, 50, "High"),
        (50.1, 50, "Medium"),
        (200, 200, "Medium"),
        (200.5, 201, "Low"),
    ],
)
def test_accuracy(cases, meters, accuracy, category):
    p = cases[10]
    p["Location"]["Accuracy"] = {"Meters": meters}
    _, loc, warnings = tive.transform(p)
    assert loc["location_accuracy"] == accuracy and loc["location_accuracy_category"] == category
    assert ("NEGATIVE_ACCURACY" in warnings) == (meters < 0)


def test_precision_and_unknown_address(cases):
    p = cases[10]
    lat = Decimal("12.1234567890123456789")
    p["Location"].update(Latitude=lat, FormattedAddress="free-form")
    p["Temperature"]["Celsius"] = Decimal("-1.005")
    p["Humidity"] = {"Percentage": Decimal("45.05")}
    p["Cellular"] = {"Dbm": Decimal("-80.145")}
    p["Light"] = {"Lux": Decimal("10.15")}
    pair = tive.transform(p)
    assert pair.sensor["temperature"] == Decimal("-1.01")
    assert pair.sensor["humidity"] == Decimal("45.1")
    assert pair.sensor["light_level"] == Decimal("10.2")
    assert pair.location["cellular_dbm"] == Decimal("-80.15")
    assert pair.location["latitude"] == lat
    assert pair.location["address"]["full_address"] == "free-form"
    assert pair.location["address"]["locality"] is None


@pytest.mark.parametrize("value", [0, 1739561246, 173956124600, 17395612460000])
def test_ambiguous(cases, value):
    with pytest.raises(tive.InvalidInput):
        tive.validate(dict(cases[10], EntryTimeEpoch=value))


def test_offset_and_conflict(cases):
    p = dict(cases[5], EntryTimeUtc="2025-02-14T14:27:26-05:00")
    tive.validate(p)
    assert tive.transform(p).sensor["timestamp"] == 1739561246000
    with pytest.raises(tive.InvalidInput):
        tive.validate(dict(p, EntryTimeEpoch=p["EntryTimeEpoch"] + 1))
    assert tive.transform(cases[11]).warnings == ["UTC_MISMATCH"]


def test_bad_output(monkeypatch, cases):
    monkeypatch.setattr(tive, "address", lambda _: {"street": False})
    with pytest.raises(ValidationError):
        tive.transform(cases[0])


def test_materialized_json():
    assert parse(b'{"a":1.005}')["a"] == Decimal("1.005")
