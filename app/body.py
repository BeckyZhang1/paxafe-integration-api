"""Bounded parsing before schema validation or PostgreSQL JSONB encoding."""

from decimal import Decimal, InvalidOperation

import simplejson as json

LIMIT = 256 * 1024


class Rejection(Exception):
    def __init__(self, status, code, message, path="$"):
        self.status = status
        self.code = code
        self.message = message
        self.path = path


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate field")
        obj[key] = value
    return obj


def check(value, depth=0):
    if depth > 64:
        raise ValueError("Nesting limit")
    if isinstance(value, str):
        value.encode("utf-8")
        if "\0" in value:
            raise ValueError("NUL in string")
    elif isinstance(value, Decimal):
        if (
            not value.is_finite()
            or abs(value.adjusted()) > 100
            or abs(value.as_tuple().exponent) > 200
            or len(value.as_tuple().digits) > 100
        ):
            raise ValueError("Unsupported precision")
    elif type(value) is int and value.bit_length() > 333:
        raise ValueError("Large integer")
    elif isinstance(value, dict):
        for key, child in value.items():
            check(key, depth + 1)
            check(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            check(child, depth + 1)


def parse(body):
    try:
        obj = json.loads(
            body.decode("utf-8"), object_pairs_hook=unique_object, use_decimal=True, allow_nan=False
        )
        check(obj)
        return obj
    except (ValueError, RecursionError, InvalidOperation, OverflowError) as err:
        raise Rejection(
            400, "INVALID_JSON", "Use UTF-8 JSON with unique fields and finite supported numbers"
        ) from err


async def read_json(request):
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media != "application/json":
        raise Rejection(415, "CONTENT_TYPE", "Expected application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > LIMIT:
            raise Rejection(413, "BODY_LIMIT", "Maximum body is 256 KiB")
        body.extend(chunk)
    request.state.payload_bytes = bytes(body)
    return parse(body)
