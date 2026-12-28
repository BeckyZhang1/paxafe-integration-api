import json
import logging
import os
import secrets
from datetime import datetime
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

import simplejson
from fastapi import Depends, FastAPI, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app import inbox, tive
from app.body import Rejection, read_json
from app.config import api_keys
from app.db import engine

log = logging.getLogger("uvicorn.error")

app = FastAPI(title="PAXAFE • Tive integration", version="1.0")
keys = api_keys()
header = APIKeyHeader(name="X-API-Key", auto_error=False)


# Small per-process demo quota. Bound memory by the configured account set.
per_minute = int(os.getenv("READ_RATE_LIMIT_PER_MINUTE", "300"))
post_limit = int(os.getenv("INGEST_RATE_LIMIT_PER_MINUTE", "1200"))
windows: dict[tuple[int, str], tuple[float, int]] = {}
guard = Lock()


def limit(account, method):
    account = (account, method)
    with guard:
        now = monotonic()
        start, count = windows.get(account, (now, 0))
        if now - start >= 60:
            start, count = now, 0
        if count >= (post_limit if method == "POST" else per_minute):
            raise Rejection(429, "RATE_LIMIT", "Account quota reached. Retry in one minute.")
        windows[account] = (start, count + 1)


def authenticate(request: Request, key: Annotated[str | None, Security(header)]):
    if key and len(key) <= 256 and key.isascii() and len(request.headers.getlist("X-API-Key")) == 1:
        for configured, account in keys.items():
            if secrets.compare_digest(configured, key):
                limit(account, request.method)
                request.state.account = account
                return account
    raise Rejection(401, "UNAUTHORIZED", "Provide a valid X-API-Key", "X-API-Key")


Account = Annotated[int, Depends(authenticate)]
Status = Literal["pending", "processing", "retry", "completed", "dead_letter"]


class Receipt(BaseModel):
    event_id: UUID
    account_id: int
    status: Status
    duplicate: bool
    status_url: str


class Event(BaseModel):
    event_id: UUID
    provider: str
    status: Status
    attempts: int
    received_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    warnings: list[str]
    transformation_version: str | None
    replay_count: int
    last_error_code: str | None
    last_error: str | None
    next_retry_at: datetime | None
    data: dict[str, dict] | None


class Error(BaseModel):
    request_id: UUID
    code: str
    path: str
    message: str


def error(request, err):
    request.state.audit.update(code=err.code)
    return JSONResponse(
        status_code=err.status,
        content=Error(
            request_id=request.state.id, code=err.code, path=err.path, message=err.message
        ).model_dump(mode="json"),
    )


@app.middleware("http")
async def trace(request: Request, call_next):
    request.state.id = uuid4()
    request.state.audit = {}
    start = monotonic()
    try:
        response = await call_next(request)
    except SQLAlchemyError:
        response = error(
            request, Rejection(503, "DATABASE", "Storage unavailable. Retry the same request.")
        )
    except Exception as exc:  # noqa: BLE001 - never expose internal details
        request.state.audit["error_type"] = type(exc).__name__
        response = error(request, Rejection(500, "INTERNAL", "Internal service failure"))
    if response.status_code in (429, 503):
        response.headers["Retry-After"] = "60" if response.status_code == 429 else "2"
    response.headers["X-Request-ID"] = str(request.state.id)
    response.headers["Cache-Control"] = "no-store"
    log.info(
        json.dumps(
            dict(
                request_id=str(request.state.id),
                http_status=response.status_code,
                method=request.method,
                elapsed_ms=round(1000 * (monotonic() - start), 2),
                **request.state.audit,
            )
        )
    )
    return response


# Wrap the audit/error boundary so browser clients can read a database 503 too.
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173").split(","),
    allow_methods=["POST", "GET"],
    allow_headers=["X-API-Key", "Content-Type"],
    expose_headers=["Location", "X-Request-ID"],
)


@app.exception_handler(Rejection)
async def reject(request: Request, exc: Rejection):
    if exc.status in (400, 403, 422) and hasattr(request.state, "payload_bytes"):
        try:
            await run_in_threadpool(
                inbox.reject,
                request.state.account,
                request.state.id,
                exc,
                request.state.payload_bytes,
            )
        except SQLAlchemyError:
            return error(
                request,
                Rejection(503, "DATABASE", "Could not record rejection. Retry the request."),
            )
    return error(request, exc)


@app.exception_handler(RequestValidationError)
async def invalid_path(request: Request, exc):
    return error(request, Rejection(422, "INVALID_ID", "Expected UUID", "event_id"))


errors = {code: {"model": Error} for code in [400, 401, 403, 413, 415, 422, 429, 503]}


@app.post(
    "/api/webhook/tive",
    status_code=202,
    response_model=Receipt,
    responses={**errors, 200: {"model": Receipt, "description": "Previously finished event"}},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": tive.incoming.schema["required"],
                        "properties": tive.incoming.schema["properties"],
                    },
                    "example": tive.incoming.schema["examples"][0],
                }
            },
        }
    },
)
async def receive(request: Request, response: Response, account: Account):
    """Accept one durable snapshot. Poll Location with the same API key for both readings."""
    payload = await read_json(request)
    try:
        tive.validate(payload)
    except tive.InvalidInput as exc:
        request.state.audit.update(path=exc.path, rule=exc.rule, **exc.details)
        raise Rejection(422, "INVALID_INPUT", str(exc), exc.path) from exc
    if payload.get("AccountId", account) != account:
        raise Rejection(403, "ACCOUNT_MISMATCH", "Account does not match API key", "AccountId")
    start = monotonic()
    row = await run_in_threadpool(inbox.accept, payload, account, request.state.id)
    url = f"/api/events/{row['id']}"
    request.state.audit.update(
        event_id=str(row["id"]),
        status=row["status"],
        duplicate=row["duplicate"],
        db_ms=round(1000 * (monotonic() - start), 2),
    )
    response.headers["Location"] = url
    if row["status"] in ("completed", "dead_letter"):
        response.status_code = 200
    return Receipt(
        event_id=row["id"],
        account_id=account,
        status=row["status"],
        duplicate=row["duplicate"],
        status_url=url,
    )


@app.get(
    "/api/events/{event_id}",
    response_model=Event,
    responses={code: {"model": Error} for code in [401, 404, 422, 429, 503]},
)
def status(event_id: UUID, account: Account, request: Request):
    """Read one account-scoped snapshot. Both projections appear together on completion."""
    start = monotonic()
    row = inbox.lookup(event_id, account)
    request.state.audit["db_ms"] = round(1000 * (monotonic() - start), 2)
    if row is None:
        raise Rejection(404, "NOT_FOUND", "Event not found", "event_id")
    request.state.audit.update(event_id=str(event_id), status=row["status"])
    fields = dict(row)
    sensor = fields.pop("sensor")
    location = fields.pop("location")
    data = None
    if row["status"] == "completed":
        if sensor is None or location is None:
            raise Rejection(500, "INCOMPLETE", "Result unavailable")
        data = {"sensor": sensor, "location": location}
    model = Event(**fields, data=data)
    # Avoid Pydantic's default Decimal-to-string serialization for telemetry.
    content = model.model_dump(mode="json", exclude={"data"})
    return Response(simplejson.dumps({**content, "data": data}), media_type="application/json")


@app.get("/api/queue")
def queue(account: Account):
    """Ready age and queue counts for the authenticated account."""
    return inbox.queue(account)


@app.get("/", include_in_schema=False)
def root():
    return {"service": app.title, "docs": app.docs_url}


@app.get("/health", responses={503: {"model": Error}})
def health():
    """Require the inbox migration and a responsive database."""
    with engine.connect() as db:
        db.exec_driver_sql("SELECT id FROM raw_events LIMIT 0")
    return {"status": "ok"}
