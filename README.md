# PAXAFE Integration API

Tive trackers report temperature and location during pharmaceutical shipments. The API turns each report into PAXAFE sensor and location readings. The mock sender generates reports and displays the saved results.

| Live service | Source |
|---|---|
| [Mock sender](https://mock-tive-sender-becky.vercel.app) | [Sender repository](https://github.com/BeckyZhang1/mock-tive-sender) |
| [API root](https://paxafe-integration-api-becky.vercel.app/) · [Swagger UI](https://paxafe-integration-api-becky.vercel.app/docs) · [Health](https://paxafe-integration-api-becky.vercel.app/health) | [API repository](https://github.com/BeckyZhang1/paxafe-integration-api) |

**Hosted demo.** The submission includes separate keys for accounts 478 and 999. Use 478 for the walkthrough and 999 for sample 10.

## Try it
1. Open the sender, enter the test API key and click **Generate valid payload** with **Account ID** blank.
2. Click **Send payload**. Save the event ID and wait for `completed`. Check the sensor temperature and the location coordinates.
3. Click **Resend exact payload**. Expect HTTP 200, `duplicate: true` and the original event ID.
4. Change only `Temperature.Celsius` and click **Send payload**. A new event ID and `CONFLICTING_READING` show that the device reported different values at the same time.

## Run locally
Install Git and Docker Compose v2. Start Docker and free port 8000. A clean checkout uses the local defaults from [compose.yaml](compose.yaml).

```sh
git clone https://github.com/BeckyZhang1/paxafe-integration-api.git
cd paxafe-integration-api
docker compose up --build -d
docker compose run --rm smoke
```

Compose starts PostgreSQL, applies migrations and starts the API and worker. Expect eight PASS lines and exit code 0. Open [local docs](http://localhost:8000/docs) or [run the sender](https://github.com/BeckyZhang1/mock-tive-sender#run-locally) with `local-dev-api-key-0001`. Run `docker compose down` to stop. PostgreSQL keeps its data in the named volume.

## How it works
```mermaid
flowchart LR
  S[Sender] -->|POST report| A[FastAPI] -->|Commit report| DB[(PostgreSQL)]
  DB -->|Return ID| A -->|Receipt| S
  DB -->|Claim work| W[Python worker] -->|Save both readings| DB
  S -->|Poll status| A
```
See detailed design decisions in [Design](DESIGN.md).

## API

| Method | Path | Authentication | Purpose |
|---|---|---|---|
| POST | `/api/webhook/tive` | `X-API-Key` | Submit a single report. A receipt confirms the database commit. |
| GET | `/api/events/{event_id}` | `X-API-Key` | Read status, warnings and errors. A completed event includes `data.sensor` and `data.location`. |
| GET | `/api/queue` | `X-API-Key` | Count `pending` and `retry` events together, count dead letters separately and show the age of the oldest ready item. Exclude `processing`. |
| GET | `/health` | Public | Check that the API can query `raw_events`. Check worker status separately. |
| GET | `/` | Public | Return JSON with the service name and documentation path. |
| GET | `/docs` | Public | Open Swagger UI. |

Run this example with curl and jq from the API root. POST one inner `payload` and save the receipt. An unchanged sample can already exist if you have run it before.

```sh
API_BASE_URL=http://localhost:8000
API_KEY=local-dev-api-key-0001
receipt=$(jq -c '.payloads[0].payload' app/schemas/sample-tive-payloads.json | curl -fsS \
  "$API_BASE_URL/api/webhook/tive" -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' --data-binary @-)
printf '%s\n' "$receipt"
```

A new event returns HTTP 202. The `Location` header matches `status_url`.

```json
{"event_id":"2a689023-f4f7-4df8-94b8-6db088238583","account_id":478,"status":"pending","duplicate":false,"status_url":"/api/events/2a689023-f4f7-4df8-94b8-6db088238583"}
```
In the same shell, repeat the lookup until `completed` or `dead_letter`. The response contains `data: null` until both readings are ready.

```sh
status_url=$(printf '%s' "$receipt" | jq -er '.status_url')
curl -fsS "$API_BASE_URL$status_url" -H "X-API-Key: $API_KEY" | jq '{status,warnings,data}'
```

| HTTP | Meaning |
|---|---|
| 200 | Successful read or duplicate of a `completed` or `dead_letter` event. On a duplicate, check the event status. |
| 202 | New report or duplicate in `pending`, `processing` or `retry`. Follow `status_url` with the same key. |
| 400 | Fix malformed UTF-8 JSON, repeated keys, excessive nesting or unsupported numbers. |
| 401 | Supply exactly one valid `X-API-Key` header. |
| 403 | The explicit `AccountId` differs from the key’s account. |
| 404 | No event with that UUID is visible to the authenticated account. |
| 405 | Use the HTTP method in the endpoint table. |
| 413 | The request body exceeds 256 KiB. |
| 415 | Use `Content-Type: application/json`. |
| 422 | Use `path` and `message` to fix the first invalid field, then send the corrected report. Malformed event IDs also return 422. |
| 429 | Wait before retrying. The API sets `Retry-After: 60`. The [firewall](DEPLOYMENT.md#rate-limits) can also return 429. |
| 500 | Unexpected failure. Save `X-Request-ID` if present and check the logs. |
| 503 | Storage is unavailable. For an API-generated 503, wait two seconds and retry the same request. |

Sample 2 returns `422 INVALID_INPUT` at `Location.Latitude` with the message “Location.Latitude must be between -90 and 90, inclusive.” A string such as `"north"` yields “Expected number, received string.” Use `request_id` to find the [failed rule in the API log](DESIGN.md#observability).

## Data model

[Column types, nullability, defaults, keys and indexes](DESIGN.md#database-design)

| Table | Purpose | Key constraints |
|---|---|---|
| `raw_events` | Original JSONB, source epoch, status, retry state and replay history | UUID primary key, unique account/provider/fingerprint, bounded states and lease checks |
| `sensor_readings` | Queryable measurements plus complete validated sensor JSONB | One row per event, composite event/account/IMEI foreign key, range checks |
| `location_readings` | Coordinates, accuracy, battery and complete location JSONB | Same composite ownership check, one row per event, bounded coordinates and battery |
| `rejected_events` | Bounded request bytes and safe diagnostics | Unique request UUID, authenticated account, bounded error status and 256 KiB maximum |

## Configuration
Compose supplies local defaults. Keep the bundled development keys local. Use independent production secrets. See [runtime settings](DEPLOYMENT.md#accounts-and-variables) and [.env.example](.env.example).

| Variable | Used by | Meaning |
|---|---|---|
| `DATABASE_URL` | API, worker, operator, migration | Direct PostgreSQL URI. Use a URL-encoded password. Compose supplies the value internally. |
| `POSTGRES_PASSWORD` | Compose | Initial password `local-only-password`. Use hex when overriding it. |
| `API_KEYS` | Web | Comma-separated `account:key` pairs. Use 16–256 printable ASCII characters per key. Each key must be unique, with no commas or surrounding spaces. |
| `CORS_ALLOWED_ORIGINS` | Web | Comma-separated exact browser origins. Defaults to `http://localhost:5173`. |
| `DB_POOL_SIZE` | Web and worker | Default 5 connections per process, 1 for the Compose worker. No overflow. Wait up to 3 seconds. |
| `INGEST_RATE_LIMIT_PER_MINUTE` | API | 1200 intake requests per account per process. |
| `READ_RATE_LIMIT_PER_MINUTE` | API | 300 GET requests per account per process, shared by event status and queue reads. |
| `MAX_PLAUSIBLE_SPEED_KMH` | Worker | Default 1,000 km/h. [Movement checks](ASSUMPTIONS.md#data-quality). |
| `MIN_EVENT_TIMESTAMP_MS`, `MAX_EVENT_TIMESTAMP_MS` | Web and worker | Inclusive lower and exclusive upper epoch bounds. Defaults 946684800000 and 4102444800000. |
| `PORT` | Web | Image default 8000. Compose maps `127.0.0.1:8000` to port 8000. |
| `MIN_PLAUSIBLE_TEMP_C`, `MAX_PLAUSIBLE_TEMP_C` | Worker | Warn below −90 °C or above 100 °C. See [temperature mapping](ASSUMPTIONS.md#measurements). |
| `REJECTED_EVENT_RETENTION_DAYS` | Worker | 30 days. Purged only while running. |
| `API_KEY`, `API_BASE_URL` | Compose tools | `http://web:8000` and the first local test key. Set `API_KEY` separately if `API_KEYS` changes. |
| `SENDER_ORIGIN` | Smoke | Defaults to `http://localhost:5173` for the CORS preflight test. |

## Tests
[Run the full suite](ops/README.md#local-tests) with a disposable PostgreSQL database. [CI](.github/workflows/ci.yml) checks mappings, worker races, migrations and the Compose smoke workflow.

## Sample outcomes
Try each [sample](app/schemas/sample-tive-payloads.json) once in file order on an empty database with one worker and the account 478 key. Wait for completion between accepted reports. For sample 10, switch to `local-dev-api-key-0002` to test account 999 locally. Expect HTTP 202 and 6.13 °C.

| Sample | HTTP | Expected result |
|---|---|---|
| 1 | 202 | Matches both output examples. `SHIPMENT_DEVICE_MISMATCH`. |
| 2 | 422 | Latitude 95 |
| 3 | 202 | GPS, 5 m, High |
| 4 | 202 | 4.63 °C. `SUSPICIOUS_PROBE`. `IMPOSSIBLE_MOVEMENT` when sample 3 has already completed. |
| 5 | 422 | Missing DeviceId |
| 6 | 202 | Normalizes to 1739561246000 ms with `SECONDS_TO_MS`. |
| 7 | 202 | Null shipment, `SUSPICIOUS_PROBE`, −18.5 °C, Cellular, 500 m Low |
| 8 | 202 | `COERCED_STRING` and `SHIPMENT_DEVICE_MISMATCH`. |
| 9 | 422 | Longitude −200 |
| 10 | 403 | The report specifies account 999. The first key belongs to account 478. |
| 11 | 202 | Missing account inherited, absent optional values null |
| 12 | 202 | Keeps 1739647646000 ms and adds `UTC_MISMATCH`. |
| 13 | 422 | Names alone cannot identify the device. |

## Performance
[Reproduce both local runs](ops/README.md#local-benchmark). Local Docker runs on an Intel Core i5 Mac with 32 GB RAM, a 4-vCPU, 4 GiB Linux VM and PostgreSQL 18. Each run submitted 2,000 reports from 100 devices with 20 concurrent clients. POST/s counts accepted requests during intake. Elapsed time includes polling every ID to a terminal state. Storage is the change in `pg_database_size` divided by accepted events.

| Workers | Accepted | Failed | POST/s | Time to verify all | Bytes per event |
|---|---|---|---|---|---|
| 1 | 2,000 | 0 | 98.95 | 57.20 s | 4,903 |
| 3 | 2,000 | 0 | 107.53 | 29.35 s | 4,669 |

| Workers | POST p50 (ms) | POST p95 (ms) | POST p99 (ms) |
|---|---|---|---|
| 1 | 194.28 | 258.46 | 451.28 |
| 3 | 173.65 | 268.89 | 522.45 |

## Project layout
- [app](app/) contains the API, mapper, schemas and worker.
- [alembic](alembic/) manages schema migrations.
- [ops](ops/) contains [test commands](ops/README.md) and queue diagnostics.
- [tests](tests/) exercises the three contracts and worker behavior.
- [.github](.github/workflows/) runs CI.

[Design](DESIGN.md) · [Mapping assumptions](ASSUMPTIONS.md) · [Deployment](DEPLOYMENT.md)
