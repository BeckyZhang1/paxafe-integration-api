# Design

- Acknowledge a new report only after PostgreSQL saves it.
- Give the sender one event ID it can reuse when delivery is uncertain.
- Publish a validated sensor and location pair together.
- Keep ownership, processing errors and corrections visible to the right account.

## Technology stack

| Component | Technology | Why we use it |
|---|---|---|
| API and worker | Python 3.12, uv, python-dotenv | Share one mapping module across processes, lock dependencies and load local settings. |
| HTTP | FastAPI, Pydantic, Uvicorn, OpenAPI and Swagger UI | Validate response models, publish OpenAPI and serve the local API over ASGI. |
| Payloads | jsonschema with format checks, simplejson, Decimal | Check the supplied schemas and preserve decimal precision through parsing and rounding. |
| Persistence | PostgreSQL 18 on Neon, SQLAlchemy Core, psycopg 3 | Store reports and jobs together. Explicit SQL handles row locks, leases and atomic writes. |
| Schema changes | Alembic | Apply versioned database migrations locally and in production. |
| API tests | pytest, HTTPX, Ruff | Exercise ASGI requests against PostgreSQL and check Python style in CI. |
| Mock sender | React 19, TypeScript, CSS, Fetch and AbortController | Keep the editor, receipt and polling state together. Cancel stale requests when credentials change. |
| Sender build and tests | Node.js 24, npm, Vite, Vitest, ESLint | Run a local dev server, build static assets and test request handling and polling. |
| Local deployment | Docker, Compose, Nginx | Start the API, database and worker together. Nginx serves the built sender image. |
| Hosting | Vercel Functions, Daemons and static hosting | Run short API requests, scale the background worker independently and publish the sender with its own origin. |
| Delivery | GitHub Actions, Vercel CLI | Check both repositories on push and deploy each project independently. |

## Data flow

```mermaid
sequenceDiagram
    participant T as Tracker
    participant A as FastAPI
    participant P as PostgreSQL
    participant W as Worker
    T->>A: POST original JSON with key
    A->>A: Check account and validate input
    A->>P: Insert pending event or find duplicate
    P-->>A: Commit and return event ID
    A-->>T: Receipt with status URL
    W->>P: Claim one eligible event and commit its lease
    W->>W: Transform and validate both outputs
    W->>P: Check claim and device history
    W->>P: Commit both readings and completed state
    T->>A: GET status URL
    A->>P: Fetch event and readings in one query
    A-->>T: Status, warnings and both readings
```

## Key decisions

| Decision | Why | Cost |
|---|---|---|
| [Validate at intake](app/main.py) and [map asynchronously](app/worker.py) | A device can correct a bad field immediately and disconnect before processing. | Clients must save the UUID and poll. A valid receipt can lead to a mapping failure. |
| [Use an inbox in PostgreSQL](app/inbox.py) | The same commit records the report and makes it eligible for processing. | Worker polls use connections and keep compute awake. |
| [Keep the source JSON](alembic/versions/001_inbox.py) | Operators can explain the output and investigate a failed transformation. | Large reports, addresses and coordinates accumulate. |
| [Deduplicate by payload](app/inbox.py) | Lost responses can be retried safely. | Corrected fields create a separate report. See [identity and evidence](ASSUMPTIONS.md#storage). |
| [Scope access to the authenticated account](app/main.py) | Two customers can use the same provider and devices independently. | Every lookup and constraint must maintain that boundary. |

## Behavior under load and failure

### Concurrent requests

**Today.** The unique account, provider and fingerprint constraint resolves simultaneous resends. Workers skip locked rows and can claim different reports. A transaction advisory lock serializes comparisons for the same account and IMEI, followed by a fresh database read. [Inbox](app/inbox.py) · [Device checks](app/quality.py) · [Race tests](tests/test_integration.py)

**Limit.** A busy device can hold up other reports for that device.

**Production change.** Measure lock waits and route each account and IMEI to one ordered partition when contention affects latency.

### Out-of-order data

**Today.** The [movement check](app/quality.py) uses the latest committed fix with a strictly earlier device timestamp for that account and IMEI. Use `timestamp_ms` for device history and `received_at` for intake order. A late arrival leaves existing warnings intact.

**Limit.** Two processing orders can produce different warnings.

**Production change.** Agree on maximum lateness and recompute affected intervals when the allowed delay expires.

### Bursts

**Today.** [Pending reports](app/inbox.py) absorb spikes after commit. The [firewall rule](DEPLOYMENT.md#rate-limits) limits requests per IP. The [application](app/main.py) counts authenticated calls per account, method and process. The [connection pool](app/db.py) has a fixed size per process. Check `/api/queue` for ready age and depth.

**Limit.** Application counters reset on restart and multiply with replicas. Pool exhaustion can fail intake. [Local figures](README.md#performance) show the effect of competing for the same database.

**Production change.** Track connection waits, enforce shared account budgets and reserve capacity for intake before adding workers.

### Consistency

**Today.** Processing can run more than once. [Publication](app/inbox.py) locks the event, checks its claim token and lease, inserts both readings and completes the event in one transaction. A failed insert rolls back both. One account-scoped query returns the pair only after commit. [Rollback and stale claim tests](tests/test_integration.py)

**Limit.** A subscriber writing to another system would need its own duplicate checks.

**Production change.** For external subscribers, store an outgoing message in the same transaction and require consumers to deduplicate by event ID.

### Reliability

**Today.** An intake database error returns HTTP 503. The API sets `Retry-After` to two seconds. If the connection fails during commit, retry the unchanged payload. A stopped worker leaves accepted work in PostgreSQL. Another worker can reclaim a crashed process’s work after a 60-second lease. [Worker](app/worker.py) · [Recovery tests](tests/test_integration.py)

Contract and integrity failures go straight to `dead_letter`. Other failures retry with jittered exponential delays, up to five attempts total. A final expired lease also becomes a dead letter. [Operator replay](DEPLOYMENT.md#troubleshooting) records the reason and resets the attempt budget.

**Limit.** Recovery requires a running worker.

**Production change.** Monitor worker heartbeats and periodically test recovery after terminating an active process.

### Observability

**Today.** [HTTP logs](app/main.py) write one JSON record to standard output per request. For HTTP 422 INVALID_INPUT errors, search by `request_id` to find the first failing `path` and `rule`. Schema bounds include the failed `limit`. Type errors include `expected` and `received` JSON types. The validator builds messages from schema constraints and type names to keep keys and submitted readings out of logs. [Validation tests](tests/test_validation.py)

[Worker logs](app/worker.py) include event ID, attempts, queue and processing times and error codes. [Queue SQL](ops/queue.sql) checks unfinished work and missing pairs. The [health check](app/main.py) verifies database access even with the worker off.

**Limit.** Automatic paging and device silence detection are not handled.

**Production change.** Export metrics to a monitoring system, join traces by request and event ID, and alert on the proposed targets below.

### Security

**Today.** [Key configuration](app/config.py) supports rotation by assigning two keys to the same account. Add the replacement, deploy, switch clients and revoke the old key. [Parsing](app/body.py) limits body size, nesting and numbers. [Hosting configuration](DEPLOYMENT.md#accounts-and-variables) keeps secrets on the server.

**Limit.** A copied `X-API-Key` value allows submission. Webhook signatures and provider IP allowlists are not handled. Browser origin checks apply only to browsers.

**Production change.** Confirm provider support for signed bodies, timestamps, replay windows and stable egress addresses. Restrict raw-location access and audit operator queries.

### Provider contract

**Provider assumption.** We assume Tive retries 5xx and 429 and treats other 4xx responses as final. Actual retry intervals, timeouts and handling of 202 are unconfirmed.

**Today.** [Intake](app/main.py) retains authenticated 400, 403 and 422 failures when the evidence write succeeds. Unknown fields that pass validation stay in [the original JSON](app/inbox.py).

**Limit.** Rejected requests have no automatic resubmission tool.

**Production change.** Agree on timeouts and retry windows with Tive, then add a controlled correction and resubmission workflow with an audit record.

### Changing the mapping

**Today.** [The worker](app/worker.py) selects the provider mapping. [The event](app/inbox.py) records its version for the pair. [Mapping policies](ASSUMPTIONS.md) explain the current outputs. Only events in `dead_letter` can be replayed.

**Limit.** Completed events keep their original outputs after a release.

**Production change.** Apply additive migrations first, compare old and new versions on representative input and publish any backfill under a new version with explicit lineage.

### Data lifecycle

**Today.** The [inbox](app/inbox.py) retains accepted reports and their fingerprints indefinitely. The worker removes old authenticated rejections in batches. The [measured local growth](README.md#performance) suggests a 1 GB database can hold roughly 200,000 similar events before accounting for the existing database, bloat and other data.

**Limit.** At the [free storage cap](DEPLOYMENT.md#free-tier-limits), writes that require growth can fail. Intake can return 503 and workers can lose the ability to record progress. Check the [backup window](DEPLOYMENT.md#free-tier-limits) before relying on restore history.

**Production change.** Define access and deletion deadlines for addresses, coordinates and rejected bodies. Archive or remove reports on schedule and retain a separate duplicate index for the agreed retry window. Test restoring encrypted backups.

### Service targets

These are proposed thresholds. The [current signals](ops/queue.sql) need aggregation and an alert destination.

| Signal | Proposed target | Alert |
|---|---|---|
| POST latency | 95% within 500 ms | p95 above 500 ms for 5 minutes |
| Receipt to visible readings | 99% within 30 s | p99 above 30 s for 10 minutes |
| Oldest ready event | Under 30 s | Above 30 s for 5 minutes |
| Dead letters | Zero new failures | First new dead letter |
| Rejections | Under 1% of authenticated intake | Above 1% for 10 minutes with at least 100 reports |
| Device silence | One report per agreed interval | Two missed intervals on an active shipment |

### Out of scope

[Temperature warnings](app/tive.py) describe input quality. Temperature excursion alerts are not handled. A shipment-specific range, duration and escalation policy would be required.
Regulatory requirements for pharmaceutical audit trails, retention and access still need confirmation with the responsible data owner.

## Path to production scale

1. Before the first real shipment, verify webhook authentication and retention requirements. Require zero unverified sources and an approved data policy.
2. When continuous coverage is required, provision always-on workers and alert on every missed service target. Extend backup history when the recovery window exceeds the hosted allowance.
3. When ready age rises for five minutes under steady intake, add workers until connection waits or database CPU become the constraint. Autoscale on ready age with a connection budget.
4. When database size reaches 70% of the allowance, validate the archive, enforce expiry and partition readings by time. Confirm duplicate protection after archival.
5. If queue locking remains a bottleneck after tuning, or multiple independent consumers need replay, publish committed changes through a transactional outbox to Kafka keyed by account and IMEI. Preserve idempotent writes and measure consumer lag.

## Deliberate exclusions

A separate broker would introduce a second delivery path for the same pair. The local benchmark exercises one transactional store.

An administrative console would need a separate authorization model. Operators can inspect the queue and replay a specific dead letter today.

A rules engine and shipment alerts need product-specific policies that the input schemas cannot supply.
