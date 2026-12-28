import json
import logging
import random
import signal
from decimal import DecimalException
from threading import Event
from time import monotonic

from jsonschema import ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import inbox, tive
from app.config import REJECTED_EVENT_RETENTION_DAYS
from app.db import engine

log = logging.getLogger("worker")
TRANSFORMS = {"Tive": ("3", tive.transform)}


def process(event):
    try:
        version, transform = TRANSFORMS[event["provider"]]
        pair = transform(event["raw_payload"])
        inbox.complete(event, pair, version)
        return "completed", None
    except inbox.StaleClaim:
        raise
    except (ValidationError, tive.InvalidInput, DecimalException, KeyError):
        return inbox.fail(event, "CONTRACT", "Mapping or output validation failed"), "CONTRACT"
    except IntegrityError:
        return inbox.fail(event, "INTEGRITY", "Reading constraint violation"), "INTEGRITY"
    except Exception as exc:  # noqa: BLE001 - bound unexpected mapping failures
        # complete() has left its transaction. An uncertain commit is fenced too.
        code = "DATABASE" if isinstance(exc, SQLAlchemyError) else "UNEXPECTED"
        delay = min(60, 2 ** event["attempts"] * random.uniform(0.9, 1.1))
        return inbox.fail(event, code, "Processing failed", delay), code


def run_once():
    event, exhausted = inbox.claim()
    for event_id in exhausted:
        log.error(
            json.dumps(
                {"event_id": str(event_id), "status": "dead_letter", "code": "LEASE_EXHAUSTED"}
            )
        )
    if event is None:
        return False
    start = monotonic()
    try:
        state, code = process(event)
    except inbox.StaleClaim:
        state, code = "discarded", "STALE_CLAIM"
    level = logging.ERROR if state == "dead_letter" else logging.INFO
    log.log(
        level,
        json.dumps(
            {
                "event_id": str(event["id"]),
                "request_id": str(event["first_request_id"]),
                "attempt": event["attempts"],
                "status": state,
                "code": code,
                "queue_ms": float(event["queue_ms"]),
                "processing_ms": round((monotonic() - start) * 1000, 2),
            }
        ),
    )
    return True


def run(stop):
    idle = 0.25
    next_purge = 0.0
    while not stop.is_set():
        now = monotonic()
        if now >= next_purge:
            next_purge = now + 3600
            try:
                deleted = inbox.purge_rejected(REJECTED_EVENT_RETENTION_DAYS)
                if deleted:
                    log.info(json.dumps({"rejected_purged": deleted}))
            except SQLAlchemyError as exc:
                log.error(json.dumps({"code": "PURGE_FAILED", "error_type": type(exc).__name__}))
        if stop.is_set():
            break
        try:
            if run_once():
                idle = 0.25
                continue
        except Exception as exc:  # noqa: BLE001 - keep polling through DB outages
            log.error(json.dumps({"code": "WORKER_LOOP", "error_type": type(exc).__name__}))
        stop.wait(random.uniform(idle * 0.8, idle))
        idle = min(2, idle * 2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    shutdown = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: shutdown.set())
    run(shutdown)
    engine.dispose()
