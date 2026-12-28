# PAXAFE integration API

This service accepts Tive tracking snapshots and returns a durable receipt.
A separate worker converts each accepted snapshot into a PAXAFE sensor reading and a location reading.

[Sender](https://mock-tive-sender-becky.vercel.app) · [API docs](https://paxafe-integration-api-becky.vercel.app/docs) · [Health](https://paxafe-integration-api-becky.vercel.app/health)

## Architecture

```mermaid
flowchart LR
  A[Mock sender] -->|POST + API key| B[FastAPI]
  B -->|commit pending| C[(PostgreSQL raw_events)]
  C -->|claim one row| D[Python worker]
  D --> E[Tive mapping and two output checks]
  E -->|one transaction| F[(sensor_readings + location_readings + completed)]
  E -->|failure| G[retry or dead_letter]
  G --> C
  A -->|GET by ID| B
  B -->|one scoped snapshot| F
```

- The PostgreSQL inbox holds both the original payload and the durable work item.
- A separate worker validates both output contracts before opening the publication transaction.
- Both readings and completion commit together. Polling returns a single consistent snapshot.
- Transient errors schedule retries. Deterministic failures or exhausted attempts go to a dead letter.
- Every lookup and duplicate check uses the account authenticated by the API key.

## Tech stack and design choices

| Layer | Choice | Reason |
|---|---|---|
| API | Python 3.12, FastAPI | Typed responses and generated documentation |
| Validation | JSON Schema Draft 7 | Apply the supplied contracts after documented measurement cleanup |
| Database | PostgreSQL 18, Neon when hosted | One transactional store for the inbox and readings |
| Data access | SQLAlchemy with explicit SQL, Alembic | Visible locking and versioned migrations |
| Queue | PostgreSQL inbox with SKIP LOCKED | Atomic intake without a second write to a queue |
| Tooling | uv, pytest, Ruff, GitHub Actions | Reproducible builds and checks |
| Hosting | Vercel function and daemon | Separate HTTP and processing lifecycles within free quotas |

## Quick start

1. Install Docker with Compose v2, curl, jq and OpenSSL. Clone the repository and open its root in a POSIX shell.
2. Create the local configuration once, then start PostgreSQL, the migration, web service and worker.

```sh
umask 077
if [ ! -e .env ]; then
  printf 'POSTGRES_PASSWORD=%s\nAPI_KEYS=478:%s,999:%s\n' \
    "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" > .env
fi
docker compose up --build -d
docker compose ps -a
curl -fsS --retry 12 --retry-connrefused http://localhost:8000/health
export API_KEY=$(sed -n 's/^API_KEYS=478:\([^,]*\).*/\1/p' .env)
export API_BASE_URL=http://localhost:8000
```

3. Check that the migration exited successfully and both processes are running.
4. Open [local docs](http://localhost:8000/docs) or follow the [sender setup](https://github.com/BeckyZhang1/mock-tive-sender#quick-start).
5. Use `docker compose down` to stop. Keep the original .env and database volume together.

The worker must run for new events to complete. The API can still accept them during a processing outage.
See [volume upgrades](DEPLOYMENT.md#release-and-rollback) before migrating an existing Compose database.

Alternatively, set DATABASE_URL and API_KEYS in .env for Python 3.12 and PostgreSQL 18. Run `uv sync --locked` then `uv run alembic upgrade head`.
Start `uv run uvicorn app.main:app --no-access-log` and `uv run python -m app.worker` separately.

## API reference

| Method | Path | Authentication | Purpose |
|---|---|---|---|
| POST | /api/webhook/tive | X-API-Key | Store one original event and return its receipt |
| GET | /api/events/{event_id} | X-API-Key | Read status, warnings, errors and the completed pair |
| GET | /api/queue | X-API-Key | Inspect queued and dead-letter counts and oldest ready age for this account |
| GET | /health | Public | Check database connectivity and inbox availability |

Opening [the API root](https://paxafe-integration-api-becky.vercel.app/) redirects to [Swagger UI](https://paxafe-integration-api-becky.vercel.app/docs).

Use the exported API_BASE_URL and API_KEY variables from Quick start.
For hosted calls set `API_BASE_URL=https://paxafe-integration-api-becky.vercel.app` and load the assigned key securely.
Send the inner payload, excluding the sample wrapper.

```sh
jq '.payloads[0].payload' app/schemas/sample-tive-payloads.json > /tmp/tive-demo.json
curl -i "$API_BASE_URL/api/webhook/tive" -H "X-API-Key: $API_KEY" \
  -H 'Content-Type: application/json' --data-binary @/tmp/tive-demo.json
# Set EVENT_ID from the response, then repeat until completed or dead_letter.
curl -sS "$API_BASE_URL/api/events/$EVENT_ID" -H "X-API-Key: $API_KEY" | jq .
```

Example receipt after commit (202):

```json
{"event_id":"2a689023-f4f7-4df8-94b8-6db088238583","account_id":478,"status":"pending","duplicate":false,"status_url":"/api/events/2a689023-f4f7-4df8-94b8-6db088238583"}
```

The Location header is the relative status path. Poll it with the same account until completed or dead_letter.
On completion, read `data.sensor` and `data.location`. Earlier states have null data.

| HTTP | Meaning and action |
|---|---|
| 200 | Found event, healthy database, queue snapshot or terminal duplicate. Inspect status. |
| 202 | New or active duplicate. Keep the ID and poll. |
| 400 | Correct malformed JSON, duplicate properties or unsupported numeric precision. |
| 401 | Supply one valid API key. |
| 403 | Explicit AccountId differs from the authenticated account. |
| 404 | The event is missing or belongs to another account. |
| 413 / 415 | Limit the body to 256 KiB and use application/json. |
| 422 | Check the reported path, required fields and coordinates. |
| 429 | Respect Retry-After. Intake and polling have separate quotas. |
| 500 / 503 | Retain X-Request-ID. Retry the unchanged body after an uncertain receipt. |

An exact resend preserves the event ID within one account.
A corrected measurement at the same device time receives a new ID.
Changing the sender generator account affects only the next generated payload.
Use the test key field to change the authenticated account.

## Data model

| Table | Purpose | Key constraints |
|---|---|---|
| raw_events | Original JSONB, source epoch, status, retry state and replay history | UUID primary key, unique account/provider/fingerprint, bounded states and lease checks |
| sensor_readings | Queryable measurements plus complete validated sensor JSONB | One row per event, composite event/account/IMEI foreign key, range checks |
| location_readings | Coordinates, accuracy, battery and complete location JSONB | Same composite ownership check, one row per event, bounded coordinates and battery |
| rejected_events | Bounded request bytes and safe diagnostics | Unique request UUID, authenticated account, 400/403/422 status and 256 KiB maximum |

Both reading tables index account, IMEI and timestamp in descending time order.

## Sample outcomes

The table assumes a fresh database, the account 478 key and one running worker.

| # | POST | Expected result |
|---|---|---|
| 1 | 202 | Both full output examples, shipment device mismatch |
| 2 | 422 | Latitude 95 |
| 3 | 202 | GPS, 5 m, High |
| 4 | 202 | Suspicious probe, primary 4.625 → 4.63 and speed warning if #3 completed first |
| 5 | 422 | Missing DeviceId |
| 6 | 202 | Confirmed seconds → 1739561246000, warning |
| 7 | 202 | Null shipment, suspicious probe, −18.5 °C, Cellular, 500 m Low |
| 8 | 202 | Numeric strings accepted with COERCED_STRING and shipment mismatch |
| 9 | 422 | Longitude −200 |
| 10 | 403 | With the account 999 key, 202 and 6.13 °C |
| 11 | 202 | Missing account inherited, absent optional values null |
| 12 | 202 | Keep 1739647646000, UTC differs by five hours |
| 13 | 422 | Names alone cannot identify the device |

## Configuration

| Variable | Used by | Meaning |
|---|---|---|
| DATABASE_URL | API, worker, operator, migration | Direct PostgreSQL URI. Use a URL-encoded password. Compose supplies the value internally. |
| POSTGRES_PASSWORD | Compose | Hex value for initial database creation. |
| API_KEYS | Web and smoke test | Comma-separated account:key pairs. Choose 32 random bytes encoded as hex. Each key is unique. Multiple keys can refer to one account for rotation. |
| CORS_ALLOWED_ORIGINS | Web | Comma-separated exact browser origins. Defaults to http://localhost:5173. |
| DB_POOL_SIZE | Web and worker | Five connections per process by default, one for the worker in Compose. No overflow, three-second pool timeout. |
| INGEST_RATE_LIMIT_PER_MINUTE | API | 1200 intake requests per account per process. |
| READ_RATE_LIMIT_PER_MINUTE | API | 300 status and queue requests per account per process. |
| MAX_PLAUSIBLE_SPEED_KMH | Worker | 1000 by default. Applied to earlier completed readings. |
| MIN_EVENT_TIMESTAMP_MS, MAX_EVENT_TIMESTAMP_MS | Web and worker | Inclusive lower and exclusive upper epoch bounds. Defaults 946684800000 and 4102444800000. |
| PORT | Web | Container port 8000 unless overridden. |
| MIN_PLAUSIBLE_TEMP_C, MAX_PLAUSIBLE_TEMP_C | Worker | Inclusive warning bounds, −90 and 100 °C. |
| REJECTED_EVENT_RETENTION_DAYS | Worker | 30 days. Purged only while running. |

## Testing

**Use a disposable database ending in _test.** Fixtures truncate application data.
Keep the worker stopped on this database. Set DATABASE_URL to that database in the current shell.

```sh
uv sync --locked
uv run alembic upgrade head
uv run ruff check app alembic tests ops
uv run ruff format --check app alembic tests ops
uv run pytest -q
```

Contract tests cover the fixture matrix, both example outputs, rounding and warnings.

PostgreSQL tests cover concurrent intake, publication rollback, stale leases, deduplication and replay.

CI checks fresh migrations, downgrade and upgrade, then verifies the Compose services using ops/smoke.py.

## Limitations and scaling

- Rate limits are local to each web process. Horizontal scaling increases the aggregate limit.
- Multiple workers give no global ordering guarantee. Older arrivals leave committed results intact.
- Raw events have no retention job. Their fingerprints define the deduplication window.
- Cold functions and suspended database compute can add latency to the first request.

If throughput or fan-out requires a broker, use a transactional outbox or CDC to publish to Kafka keyed by IMEI.
Keep account isolation and idempotent consumers, index readings in time-series storage and archive raw snapshots with an explicit retention policy.

## Further reading

- [Assumptions and data policies](ASSUMPTIONS.md)
- [Deployment and operations](DEPLOYMENT.md)
