# PAXAFE integration API

**[Sender](https://mock-tive-sender-gules.vercel.app) · [API docs](https://paxafe-integration-api-eight.vercel.app/docs) · [Database status](https://paxafe-integration-api-eight.vercel.app/health)**

The review environment uses a separate worker. Start the worker before submitting new data. A 202 receipt stays pending while the worker is off. Use synthetic samples and enter the test key in the sender at runtime.


Receives a Tive snapshot and returns a durable event ID. A separate Python worker produces two PAXAFE readings. A completed event always exposes both readings in one account-scoped response.

## Run the demo

Use Docker Compose v2 with a running engine, plus the sibling `mock-tive-sender` project. These commands create a **new** local configuration. Keep the generated keys private.

```sh
umask 077
if [ ! -e .env ]; then
  printf 'POSTGRES_PASSWORD=%s\nAPI_KEYS=478:%s,999:%s\n' \
    "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" > .env
fi
docker compose up --build -d
docker compose ps -a
curl -fsS --retry 12 --retry-connrefused http://localhost:8000/health
export KEY478=$(sed -n 's/^API_KEYS=478:\([^,]*\).*/\1/p' .env)
export API=http://localhost:8000
```

Compose loads .env on startup. On subsequent starts use the same password for the existing volume. Shell variables override .env, so clear any conflicting values first.

Open [Swagger](http://localhost:8000/docs) or start the sender on [localhost:5173](http://localhost:5173). Copy the key portion for account 478 from the local .env into the sender. The database stays on the Compose network. The migration exits successfully before either process starts. Stop with `docker compose down` to keep the volume.

### Native setup

Use Python 3.12, uv and PostgreSQL 17. Provide a database owned by a development role. Keep one .env for the API, migration and worker. Set DATABASE_URL for a host process and API_KEYS in the format below.

```sh
uv sync --locked
createdb paxafe
export DATABASE_URL=postgresql://localhost/paxafe
export KEY478=$(openssl rand -hex 32)
export API_KEYS="478:$KEY478,999:$(openssl rand -hex 32)"
uv run alembic upgrade head
uv run uvicorn app.main:app --no-access-log
```

In another shell with the same DATABASE_URL run `uv run python -m app.worker`. Only the web process needs API_KEYS. One worker handles one event at a time. Start additional processes for concurrency.

### Send, inspect and retry

The JSON fixture wraps each snapshot in a named scenario. Send only the inner object. This example needs jq and curl.

```sh
jq '.payloads[0].payload' app/schemas/sample-tive-payloads.json > /tmp/tive-demo.json
curl -i "$API/api/webhook/tive" -H "X-API-Key: $KEY478" \
  -H 'Content-Type: application/json' --data-binary @/tmp/tive-demo.json
# Set EVENT_ID from the response, then repeat until completed or dead_letter.
curl -sS "$API/api/events/$EVENT_ID" -H "X-API-Key: $KEY478" | jq .
```

A first POST commits before **202**. Example receipt (illustrative ID):

```json
{"event_id":"2a689023-f4f7-4df8-94b8-6db088238583","account_id":478,"status":"pending","duplicate":false,"status_url":"/api/events/2a689023-f4f7-4df8-94b8-6db088238583"}
```

The Location header matches status_url. GET requires the same account, returns 404 for foreign or missing IDs, and exposes attempts, received/updated/completed times, warnings, replay count, mapping version, safe failure details and retry time. On completion, read `data.sensor` and `data.location`. Until then data is null. GET always returns 200 for a found event, including a dead letter. A repeat POST returns the same ID with duplicate=true and 202 while active or 200 when terminal. Inspect status to distinguish outcomes.

### Checking two accounts

Use **sample 1** and wait for completion under the 478 key. Resending the same JSON with that key returns HTTP 200, duplicate=true and the same UUID. The receipt's account_id comes from the authenticated key. A key for 999 posting that unmodified body gets 403 because AccountId is explicitly 478. The account check runs before any duplicate lookup. A GET with the 999 key for the 478 UUID gets 404 to conceal ownership.

**Sample 11** omits AccountId. Each account can accept this synthetic body independently. The first submission per account returns 202 with a different UUID. A later repeat under either account returns that account's own receipt. A service mapping both keys to the same account also permits repeats during key rotation.

| HTTP | Caller action |
|---|---|
| 400 / 413 / 415 | Correct encoding, duplicate fields, size or media type. |
| 401 / 403 | Use the assigned key and its account. |
| 422 | Inspect path and message. Correct the source field. |
| 429 / 503 | Respect Retry-After. Retry the exact same body after an ambiguous acknowledgment. |
| 500 | Report the request ID. If acceptance is uncertain, retry the exact body. |

Error bodies contain request_id, code, path and message. Every application response carries X-Request-ID. API access logs omit bodies, keys and query strings. The browser can read the request ID and Location from allowed origins. See [the interface](http://localhost:8000/docs) for a sample request.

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

* `app/main.py` authenticates, streams a bounded body and validates a sanitized copy against Draft 7, including date-time formats. A synchronous SQLAlchemy transaction runs in the thread pool. The database row is also the work item. A database outage blocks acceptance. A stopped worker leaves accepted rows durable.
* `app/inbox.py` contains transaction boundaries and SQL. Uniqueness covers account, provider and SHA-256 of sorted, compact, UTF-8 JSON. The digest covers the entire parsed object including unknowns. simplejson preserves decimals, emits integers as integers and renders decimals with their parsed scale and exponent. Key order and whitespace disappear. Omitted versus explicit account, metadata edits and some numeric spelling changes (10 vs 10.0) can produce distinct events. Identical independent snapshots collapse while retained. Prefer a stable upstream event ID if available.
* PostgreSQL handles competing inserts with ON CONFLICT DO NOTHING. The next SELECT gets a fresh READ COMMITTED snapshot. A correction at the same IMEI and time has its own event and pair. Device/time is a nonunique search index. The raw JSONB preserves parsed content, including source units. Source epoch and canonical milliseconds are separate columns.
* A short claim transaction uses SKIP LOCKED, a fresh UUID token per attempt and a 60-second lease measured by the database. It also closes up to 50 expired final claims per pass. Mapping and schema checks run after claim commit. A worker entering its publication transaction locks the row, checks status, token and unexpired lease, inserts both projections and repeats the ownership check at the final UPDATE. A failed guard rolls back both. A stale owner cannot apply failure either. Primary keys and composite foreign keys protect event and account integrity.
* Claims may repeat after a crash. Publication is atomic per event. Five claims total, exponential retry starting around two seconds with jitter. Retry time lives in PostgreSQL. A database outage leaves lease recovery to another poll. Constraint or contract failures go straight to dead_letter. Unexpected failures have a bounded retry budget. The worker backs off when idle and stops claiming on SIGTERM. Short local transforms need no lease renewal. Introduce fenced renewal before adding slow external work.
* `app/tive.py` owns field meanings. The worker registry selects a versioned mapping. It validates the sensor and location separately using the unmodified output schemas before starting publication. Searchable values and complete JSONB derive from the same pair. The status query reads both with a single join, omitting raw payloads.

## Validation and operations

Read [assumptions and tradeoffs](ASSUMPTIONS.md) for the decision behind each mapping. Version 2 accepts bounded numeric strings in measurements, including the sample 8 temperatures and signal strength. It keeps the original JSON and digest. A malformed required value fails validation. Invalid optional fields become null with a field-specific warning. Sentinel primary temperatures become null with SUSPICIOUS_TEMPERATURE. A probe never replaces the primary measurement.

An authenticated **GET /api/queue** shows only the current account's pending/retry total, oldest ready age in seconds (null when none) and dead-letter count. GET /health checks database readiness. Authenticated 400, 403 and 422 intake responses require a committed rejected_events row containing the bounded body and safe diagnostic. A failed audit insert produces 503. Never include credentials inside submitted JSON.

For an existing install at 001, run `uv run alembic upgrade head` before restarting web and worker. Verify revision 002. Downgrading this migration removes rejection evidence.

## Mapping decisions

The three supplied schemas in `app/schemas` define the structural contracts. The following policies resolve gaps in the examples.

| Area | Policy |
|---|---|
| Access | API_KEYS maps test keys to accounts. Missing AccountId inherits the authenticated account for storage. An explicit value must be a signed 64-bit integer matching the key. Missing DeviceId fails even when names exist. DeviceName must contain text. EntityName may be customized. |
| Identity | DeviceId is a 15-digit IMEI. DeviceName becomes device_id. The top-level IMEI wins over Shipment.DeviceId with a warning on mismatch. Both outputs use Tive and Active. |
| Time | Default window is [2000-01-01, 2100-01-01) UTC. Accept milliseconds in this range regardless of delivery order. For seconds require the offset-aware UTC field to agree at millisecond precision. Convert and warn. A conflicting UTC string on plausible milliseconds generates a warning and the epoch wins. Keep this configuration consistent across processes and queued versions. |
| Measurements | Preserve zero. Missing or null optional readings become null. Required Temperature.Celsius can be null. ProbeTemperature never fills in for it. Flag 327.67 and −32768 as suspicious probe values and keep the originals. |
| Rounding | Decimal half away from zero, including negative ties. Celsius and cellular dBm use 2 places, humidity and light 1, X/Y/Z/G → x/y/z/magnitude 3. Coordinates retain their original precision. Numbers travel as JSON numbers. Trailing zeros have no display guarantee. |
| Location | gps, wifi, cell map to GPS, WiFi, Cellular. Round meters to an integer. Classify from original meters, High up to 50 inclusive, Medium through 200, Low above. Warn and omit negative accuracy. Battery percentage and used WiFi count pass through. |
| Address | Keep full_address. Extract a recognizable US city, state, ZIP and country or an unambiguous UK locality and country. Street stays null as in the example. Preserve unfamiliar formats with unknown components null. No inference of altitude, network, operator, tilt or box opening. |
| Input limits | 256 KiB of UTF-8 application/json. Reject repeated keys, invalid Unicode, NUL, nonfinite numbers and excessive nesting (>64). Bound integers to 333 bits and decimal precision to 100 significant digits, absolute adjusted exponent 100 and absolute exponent 200. Schema integers use JSON integer tokens. Preserve allowed extensions. |

### Sample outcomes

Use a fresh database and key 478. Numbers are one-based in file order. All accepted snapshots should complete while the worker runs. The 478 key admits eight scenarios and rejects five. Switching to 999 for #10 gives nine completed pairs total.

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

## Runtime configuration

| Variable | Used by | Meaning |
|---|---|---|
| DATABASE_URL | API, worker, operator, migration | Direct PostgreSQL URI. Use a URL-encoded password. Compose supplies the value internally. |
| POSTGRES_PASSWORD | Compose | Hex value for initial database creation. |
| API_KEYS | Web and smoke test | Comma-separated account:key pairs. Choose 32 random bytes encoded as hex. Each key is unique. Multiple keys can refer to one account for rotation. |
| SENDER_ORIGINS | Web | Comma-separated exact browser origins. Defaults to http://localhost:5173. |
| POOL_SIZE | Web and worker | Five connections per process by default, one for the worker in Compose and the optional Render configuration. No overflow, three-second pool timeout. |
| POST_REQUESTS_PER_MINUTE | API | 1200 intake requests per account per process. |
| GET_REQUESTS_PER_MINUTE | API | 300 status and queue requests per account per process. |
| MAX_SPEED_KMH | Worker | 1000 by default. Applied to earlier completed readings. |
| MIN_MS, MAX_MS | Web and worker | Inclusive lower and exclusive upper epoch bounds. Defaults 946684800000 and 4102444800000. |
| PORT | Container web command | 8000 unless provided by the host. |

## Tests and operations

```sh
uv sync --locked
uv run ruff check app alembic tests ops
uv run ruff format --check app alembic tests ops
createdb paxafe_test
export DATABASE_URL=postgresql://localhost/paxafe_test
uv run alembic upgrade head
uv run pytest -q
```

**Use a disposable database.** Integration fixtures truncate the four application tables and guard the database name with a _test suffix. Keep the live worker off that database. Tests use independent PostgreSQL connections for racing HTTP requests, locked rows, reclaim, stale completion/failure, final crash, rollback mid-publication, retry budgets and uncertain commits. Unit tests exercise the schemas and pure mapper. The fixture matrix also inspects committed pairs and row counts. GitHub Actions runs these checks on PostgreSQL 17, reverses the disposable migration and starts a second clean Compose stack for a black-box check.

Run `uv run python ops/smoke.py` from a host with API_KEYS and optional BASE_URL configured for an isolated demo. It posts supplied samples and checks completion, duplicates and errors. Use the account 478 key first. To scale locally use `docker compose up -d --scale worker=2`. Each worker claims one row at a time.

* GET /health confirms database connectivity and the migration. If status stays pending, inspect `docker compose logs worker` and run `docker compose exec -T db psql -U paxafe -d paxafe < ops/queue.sql`. Alert on new dead letters, nonzero missing pairs, persistent expired leases and increasing oldest-ready age. Measure duplicate rate and database latency from web logs. Queue age includes retry time and begins at receipt, independent of tracker age.
* With the processing fault fixed, an operator with database access can use `docker compose exec worker python -m app.replay EVENT_UUID --reason "Fixed mapping"`. This resets attempts only on a dead letter. It preserves the ID, body and digest, and records previous attempts, failure, database operator, reason and time. Avoid sensitive details in the reason. Completed results require a separate versioned backfill design.
* Production configuration and release sequencing are in [DEPLOYMENT.md](DEPLOYMENT.md). For a 401 inspect key/account assignment. For a browser network error check the exact allowed origin and the sender's build-time API URL. For persistent 503s verify migration state, connection budget and lock waits.

## Storage and scaling

PostgreSQL gives one durable intake write and one consistency boundary. The trade-off is shared storage, polling, index churn and no strict FIFO ordering across workers. Track queue age, database latency, per-account load and vacuum pressure before adding capacity. Define retention with the dedupe horizon because purging an event reopens its fingerprint. Keep active rows until terminal and protect raw telemetry with restricted database access, encrypted backups and tested restore procedures. If fan-out or isolation later warrants a broker, publish via an outbox or change stream and retain idempotent consumers.

If measured volume exceeds this design, partition a Kafka stream by IMEI for per-device ordering, put historical readings in time-series storage and archive raw inputs under a retention policy. The current app uses PostgreSQL alone.
