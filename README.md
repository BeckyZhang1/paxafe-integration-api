# PAXAFE Integration API
Tive trackers report temperature and location during pharmaceutical shipments, and this API converts each report into PAXAFE sensor and location readings.
The mock sender generates test reports and displays the saved readings.
| Live service | Source |
|---|---|
| [Mock sender](https://mock-tive-sender-becky.vercel.app) | [Sender repository](https://github.com/BeckyZhang1/mock-tive-sender) |
| [API docs](https://paxafe-integration-api-becky.vercel.app/docs) · [Health](https://paxafe-integration-api-becky.vercel.app/health) | [API repository](https://github.com/BeckyZhang1/paxafe-integration-api) |
The test key is shared separately. [Start the worker](DEPLOYMENT.md#start-and-stop) before trying the hosted workflow.
## Try it
1. Open the sender, enter the test key and click **Generate valid payload** with **Account ID** blank.
2. Click **Send payload**. Save the event ID. When processing reaches `completed`, compare temperature and coordinates in the two results.
3. Click **Resend exact payload**. Expect HTTP 200, `duplicate: true` and the original ID.
4. Set `Temperature.Celsius` to a different number. Click **Send payload**. The new ID should complete with `CONFLICTING_READING` because device and time stayed the same.
## Run locally
Install Git and Docker with Compose v2. Run these commands with Docker running and port 8000 free.
```sh
git clone https://github.com/BeckyZhang1/paxafe-integration-api.git
cd paxafe-integration-api
docker compose up --build -d
docker compose run --rm smoke
```
Compose starts PostgreSQL, applies migrations and starts the API and worker. Expect eight PASS lines and exit code 0.
Open [local docs](http://localhost:8000/docs) or [run the sender](https://github.com/BeckyZhang1/mock-tive-sender#run-locally) with `local-dev-api-key-0001`.
Stop with `docker compose down`. The named database volume survives. Keep its original password for subsequent starts.
## How it works
```mermaid
flowchart LR
    S[Sender] -->|POST| A[FastAPI]
    A -->|Validate and commit| D[(PostgreSQL)]
    A -->|Event ID| S
    D -->|Claim one report| W[Python worker]
    W -->|Validate and commit both readings together| D
    S -->|GET by ID| A
    A -->|Read status and results| D
```

## API
| Method | Path | Authentication | Purpose |
|---|---|---|---|
| POST | /api/webhook/tive | X-API-Key | Store one original event and return its receipt |
| GET | /api/events/{event_id} | X-API-Key | Read status, warnings, errors and the completed pair |
| GET | /api/queue | X-API-Key | Inspect queued and dead-letter counts and oldest ready age for this account |
| GET | /health | Public | Check database connectivity and inbox availability |
Send the inner `payload` from a sample. This local example requires curl and jq. Run it in the repository root.
```sh
API_BASE_URL=http://localhost:8000
API_KEY=local-dev-api-key-0001
SECONDARY_API_KEY=local-dev-api-key-0002  # Local sample 10
receipt=$(jq -c '.payloads[0].payload' app/schemas/sample-tive-payloads.json | curl -fsS \
  "$API_BASE_URL/api/webhook/tive" -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' --data-binary @-)
printf '%s\n' "$receipt"
```

A fresh submission returns HTTP 202. The UUID varies.
```json
{"event_id":"2a689023-f4f7-4df8-94b8-6db088238583","account_id":478,"status":"pending","duplicate":false,"status_url":"/api/events/2a689023-f4f7-4df8-94b8-6db088238583"}
```
Run this in the same shell. Repeat until `completed` or `dead_letter`. Only completed events expose both readings.
```sh
status_url=$(printf '%s' "$receipt" | jq -er '.status_url')
curl -fsS "$API_BASE_URL$status_url" -H "X-API-Key: $API_KEY" | jq '{status,warnings,data}'
```
| HTTP | Meaning |
|---|---|
| 200 / 202 | A read or terminal duplicate returns 200. New and active duplicate reports return 202. |
| 400 / 413 / 415 / 422 | Check JSON syntax, the 256 KiB limit, content type and field errors respectively. |
| 401 / 403 / 404 | Check the key, explicit account and event ownership respectively. |
| 429 / 503 | Wait for `Retry-After` and resend unchanged if the receipt is uncertain. Keep `X-Request-ID`. |

## Data model
| Table | Purpose | Key constraints |
|---|---|---|
| raw_events | Original JSONB, source epoch, status, retry state and replay history | UUID primary key, unique account/provider/fingerprint, bounded states and lease checks |
| sensor_readings | Queryable measurements plus complete validated sensor JSONB | One row per event, composite event/account/IMEI foreign key, range checks |
| location_readings | Coordinates, accuracy, battery and complete location JSONB | Same composite ownership check, one row per event, bounded coordinates and battery |
| rejected_events | Bounded request bytes and safe diagnostics | Unique request UUID, authenticated account, 400/403/422 status and 256 KiB maximum |

## Configuration
Compose supplies local defaults. Keep the bundled development keys local. Use independent production secrets. See [runtime settings](DEPLOYMENT.md#accounts-and-variables) and [.env.example](.env.example).
| Variable | Used by | Meaning |
|---|---|---|
| DATABASE_URL | API, worker, operator, migration | Direct PostgreSQL URI. Use a URL-encoded password. Compose supplies the value internally. |
| POSTGRES_PASSWORD | Compose | Local database password. Use hex for overrides. |
| API_KEYS | Web | Comma-separated `account:key` pairs. Use unique keys. For sample 10, use the second local key.
| CORS_ALLOWED_ORIGINS | Web | Comma-separated exact browser origins. Defaults to http://localhost:5173. |
| DB_POOL_SIZE | Web and worker | 5 connections per process, 1 for the Compose worker. Wait up to three seconds for a connection. |
| INGEST_RATE_LIMIT_PER_MINUTE | API | 1200 intake requests per account per process. |
| READ_RATE_LIMIT_PER_MINUTE | API | 300 status and queue requests per account per process. |
| MAX_PLAUSIBLE_SPEED_KMH | Worker | 1000 by default. Applied to earlier completed readings. |
| MIN_EVENT_TIMESTAMP_MS, MAX_EVENT_TIMESTAMP_MS | Web and worker | Inclusive lower and exclusive upper epoch bounds. Defaults 946684800000 and 4102444800000. |
| PORT | Web | Container port 8000 unless overridden. |
| MIN_PLAUSIBLE_TEMP_C, MAX_PLAUSIBLE_TEMP_C | Worker | Inclusive warning bounds, −90 and 100 °C. |
| REJECTED_EVENT_RETENTION_DAYS | Worker | 30 days. Purged only while running. |
| API_KEY, API_BASE_URL | Tools | First local key and http://web:8000 in Compose. |
| SENDER_ORIGIN | Smoke | Browser origin for preflight, http://localhost:5173 by default. |

## Tests
Run the smoke check above for HTTP, browser permissions, validation, worker output and duplicate handling.
With uv, Python 3.12 and PostgreSQL, run the full suite against a fresh database. **Tests truncate tables in databases ending in `_test`.**
```sh
createdb -h localhost paxafe_test
export DATABASE_URL=postgresql://localhost/paxafe_test
uv sync --locked
uv run alembic upgrade head
uv run pytest -q
```
Expect all tests to pass, including the [fixture matrix](tests/test_integration.py) and competing workers.
## Sample outcomes
Use a fresh database, one worker and the first local key. Wait for each accepted sample to finish. Numbers follow [file order](app/schemas/sample-tive-payloads.json).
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

## Performance
Local Docker runs on an Intel Core i5 Mac with 32 GB RAM, a 4-vCPU, 4 GiB Linux VM and PostgreSQL 18. Each run submitted 2,000 reports from 100 devices with 20 concurrent clients.
Intake measures accepted POSTs per second. Elapsed time includes polling every ID to a terminal state. Storage is the change in `pg_database_size` divided by accepted events.
| Workers | Accepted / failed | POST/s | POST p50 / p95 / p99 (ms) | Elapsed | Completed | Bytes/event |
|---|---|---|---|---|---|---|
| 1 | 2,000 / 0 | 98.95 | 194.28 / 258.46 / 451.28 | 57.20 s | 2,000 | 4,903 |
| 3 | 2,000 / 0 | 107.53 | 173.65 / 268.89 / 522.45 | 29.35 s | 2,000 | 4,669 |
Run from a local clone with a fresh Compose project for each run. Repeat with `WORKERS=3`. The load command refuses external API origins.
```sh
(
set -e
export WORKERS=1
export COMPOSE_PROJECT_NAME=localbench$WORKERS
export INGEST_RATE_LIMIT_PER_MINUTE=1000000 READ_RATE_LIMIT_PER_MINUTE=1000000
docker compose up --build -d --scale worker=$WORKERS
docker compose run --rm smoke
docker compose ps worker
db_size() {
  docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "select pg_database_size(current_database())"'
}
before=$(db_size)
docker compose run --rm load --events 2000 --concurrency 20
after=$(db_size)
printf "Bytes/event %s\n" "$(((after-before)/2000))"
docker compose down
)
```
## Project layout
- [app](app/) contains FastAPI, schemas and the worker.
- [alembic](alembic/) holds migrations.
- [ops](ops/) contains operational checks.
- [tests](tests/) verifies mappings and transactions.
- [.github](.github/workflows/) runs CI.
[Design](DESIGN.md) · [Mapping assumptions](ASSUMPTIONS.md) · [Deployment and operations](DEPLOYMENT.md)
