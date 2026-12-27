"""One entry point per transaction. Only the token holder may publish a result."""

from hashlib import sha256
from uuid import uuid4

import simplejson as json
from sqlalchemy import text

from app import quality
from app.config import LEASE_SECONDS, MAX_ATTEMPTS
from app.db import engine


class StaleClaim(Exception):
    pass


def purge_rejected(days, batch_size=500):
    """Keep one cleanup pass short, even if multiple workers start together."""
    with engine.begin() as db:
        return db.execute(
            text("""
            WITH old AS (
                SELECT id FROM rejected_events
                WHERE received_at < now() - make_interval(days => :days)
                ORDER BY received_at, id LIMIT :batch_size FOR UPDATE SKIP LOCKED
            )
            DELETE FROM rejected_events r USING old WHERE r.id=old.id
        """),
            {"days": days, "batch_size": batch_size},
        ).rowcount


def reject(account, request_id, issue, body):
    with engine.begin() as db:
        db.execute(
            text("""
            INSERT INTO rejected_events(id,account_id,request_id,http_status,code,path,body)
            VALUES (:id,:account,:request,:status,:code,:path,:body)
        """),
            {
                "id": uuid4(),
                "account": account,
                "request": request_id,
                "status": issue.status,
                "code": issue.code,
                "path": issue.path,
                "body": body,
            },
        )


def queue(account):
    with engine.connect() as db:
        return (
            db.execute(
                text("""
            SELECT count(*) FILTER (WHERE status='dead_letter') AS dead_letters,
              count(*) FILTER (WHERE status IN ('pending','retry')) AS queued,
              extract(epoch FROM now()-min(available_at) FILTER
                (WHERE status IN ('pending','retry') AND available_at<=now()))::float AS oldest_ready_seconds
            FROM raw_events WHERE account_id=:account
        """),
                {"account": account},
            )
            .mappings()
            .one()
        )


def accept(payload, account, request_id):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    identity = {
        "account": account,
        "provider": "Tive",
        "fingerprint": sha256(canonical.encode()).hexdigest(),
    }
    with engine.begin() as db:
        row = (
            db.execute(
                text("""
                    INSERT INTO raw_events(id, account_id, provider, fingerprint, raw_payload,
                                           first_request_id, device_imei, source_epoch)
                    VALUES (:id, :account, :provider, :fingerprint, CAST(:payload AS jsonb),
                            :request, :imei, :epoch)
                    ON CONFLICT(account_id, provider, fingerprint) DO NOTHING
                    RETURNING id, status, false AS duplicate
                """),
                dict(
                    **identity,
                    id=uuid4(),
                    payload=canonical,
                    request=request_id,
                    imei=payload["DeviceId"],
                    epoch=payload["EntryTimeEpoch"],
                ),
            )
            .mappings()
            .first()
        )
        if row is None:
            # READ COMMITTED gives this statement a new snapshot after a competing insert.
            row = (
                db.execute(
                    text("""
                        SELECT id, status, true AS duplicate FROM raw_events
                        WHERE account_id=:account AND provider=:provider AND fingerprint=:fingerprint
                    """),
                    identity,
                )
                .mappings()
                .one()
            )
        return row


def lookup(event_id, account):
    with engine.connect() as db:
        return (
            db.execute(
                text("""
                    SELECT e.id AS event_id, e.provider, e.status, e.attempts, e.received_at, e.updated_at,
                           e.completed_at, e.warnings, e.transformation_version, e.replay_count,
                           e.last_error_code, e.last_error,
                           CASE WHEN e.status='retry' THEN e.available_at END AS next_retry_at,
                           s.normalized_payload AS sensor, l.normalized_payload AS location
                    FROM raw_events e
                    LEFT JOIN sensor_readings s ON s.event_id=e.id
                    LEFT JOIN location_readings l ON l.event_id=e.id
                    WHERE e.id=:id AND e.account_id=:account
                """),
                {"id": event_id, "account": account},
            )
            .mappings()
            .first()
        )


def claim():
    with engine.begin() as db:
        exhausted = (
            db.execute(
                text("""
                    WITH expired AS (
                        SELECT id FROM raw_events WHERE status='processing'
                        AND attempts >= :limit AND lease_expires_at <= now()
                        ORDER BY lease_expires_at, id LIMIT 50 FOR UPDATE SKIP LOCKED
                    )
                    UPDATE raw_events e SET status='dead_letter', updated_at=clock_timestamp(),
                      claim_token=NULL, lease_expires_at=NULL, last_error_code='LEASE_EXHAUSTED',
                      last_error='Final processing lease expired'
                    FROM expired WHERE e.id=expired.id RETURNING e.id
                """),
                {"limit": MAX_ATTEMPTS},
            )
            .scalars()
            .all()
        )
        event = (
            db.execute(
                text("""
                    WITH candidate AS (
                        SELECT id FROM raw_events
                        WHERE attempts < :limit AND (
                            (status IN ('pending','retry') AND available_at <= now())
                            OR (status='processing' AND lease_expires_at <= now())
                        )
                        ORDER BY CASE WHEN status='processing' THEN lease_expires_at ELSE available_at END,
                                 received_at, id
                        LIMIT 1 FOR UPDATE SKIP LOCKED
                    )
                    UPDATE raw_events e SET status='processing', attempts=attempts+1,
                      claim_token=:token, lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),
                      updated_at=clock_timestamp()
                    FROM candidate WHERE e.id=candidate.id
                    RETURNING e.id, account_id, provider, raw_payload, attempts, claim_token, first_request_id,
                              device_imei, fingerprint, received_at,
                      extract(epoch FROM updated_at - received_at)*1000 AS queue_ms
                """),
                {"limit": MAX_ATTEMPTS, "token": uuid4(), "seconds": LEASE_SECONDS},
            )
            .mappings()
            .first()
        )
    return event, exhausted


OWNED = """
    id=:id AND status='processing' AND claim_token=:token
    AND lease_expires_at > clock_timestamp()
"""


def lock_owned(db, event):
    owner = {"id": event["id"], "token": event["claim_token"]}
    db.execute(text("SELECT id FROM raw_events WHERE id=:id FOR UPDATE"), owner)
    if not db.scalar(text(f"SELECT 1 FROM raw_events WHERE {OWNED}"), owner):
        raise StaleClaim
    return owner


def complete(event, pair, version):
    sensor, location, warnings = pair
    with engine.begin() as db:
        owner = lock_owned(db, event)
        warnings = [*warnings, *quality.check(db, event, location)]
        common = {
            "id": event["id"],
            "account": event["account_id"],
            "imei": sensor["device_imei"],
            "ts": sensor["timestamp"],
        }
        db.execute(
            text("""
                INSERT INTO sensor_readings(event_id,account_id,device_imei,timestamp_ms,
                            normalized_payload,temperature,humidity,light_level)
                VALUES (:id,:account,:imei,:ts,CAST(:body AS jsonb),:temperature,:humidity,:light_level)
            """),
            {**common, **sensor, "body": json.dumps(sensor)},
        )
        db.execute(
            text("""
                INSERT INTO location_readings(event_id,account_id,device_imei,timestamp_ms,
                            normalized_payload,latitude,longitude,accuracy,battery_level)
                VALUES (:id,:account,:imei,:ts,CAST(:body AS jsonb),:latitude,:longitude,
                        :location_accuracy,:battery_level)
            """),
            {**common, **location, "body": json.dumps(location)},
        )
        result = db.execute(
            text(f"""
                UPDATE raw_events SET status='completed', completed_at=clock_timestamp(),
                  updated_at=clock_timestamp(), warnings=CAST(:warnings AS jsonb),
                  transformation_version=:version, claim_token=NULL, lease_expires_at=NULL,
                  last_error_code=NULL, last_error=NULL
                WHERE {OWNED}
            """),
            dict(**owner, warnings=json.dumps(warnings), version=version),
        )
        if result.rowcount != 1:
            raise StaleClaim


def fail(event, code, message, delay=None):
    state = "dead_letter" if delay is None or event["attempts"] >= MAX_ATTEMPTS else "retry"
    with engine.begin() as db:
        owner = lock_owned(db, event)
        result = db.execute(
            text(f"""
                UPDATE raw_events SET status=:state, last_error_code=:code, last_error=:message,
                    available_at=clock_timestamp()+make_interval(secs=>:delay),
                    updated_at=clock_timestamp(), claim_token=NULL, lease_expires_at=NULL
                WHERE {OWNED}
            """),
            dict(**owner, state=state, code=code, message=message, delay=delay or 0),
        )
        if result.rowcount != 1:
            raise StaleClaim
    return state


def replay(event_id, reason):
    if not reason.strip() or len(reason) > 250:
        raise ValueError("Provide a reason of 1–250 characters")
    with engine.begin() as db:
        result = db.execute(
            text("""
                UPDATE raw_events SET status='pending', attempts=0, available_at=now(),
                    replay_history=replay_history || jsonb_build_object(
                      'previous_code',last_error_code,'previous_error',last_error,'attempts',attempts,
                      'reason',CAST(:reason AS text),'at',clock_timestamp(),'operator',current_user),
                    replay_count=replay_count+1, last_replayed_at=clock_timestamp(),
                    last_error_code=NULL, last_error=NULL, updated_at=clock_timestamp()
                WHERE id=:id AND status='dead_letter'
            """),
            {"id": event_id, "reason": reason},
        )
        if result.rowcount != 1:
            raise ValueError("No dead letter found for that ID")
