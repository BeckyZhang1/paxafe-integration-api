# Deployment and operations

[API](https://paxafe-integration-api-becky.vercel.app) · [Sender](https://mock-tive-sender-becky.vercel.app) · [Health](https://paxafe-integration-api-becky.vercel.app/health)

## Topology

| Component | Platform | Region | Process |
|---|---|---|---|
| API | Vercel Hobby | pdx1, Portland | Python function, app.main:app |
| Worker | Vercel Hobby Daemon | pdx1 when scaled to one | Dockerfile with command override `python -m app.worker` |
| Storage | Neon Free | AWS us-west-2 | PostgreSQL 18, direct TLS |
| Sender | Vercel Hobby | Global CDN | Vite build served from dist |

The API and worker share one production project. The sender uses its own project.
Both execution processes are near the database to reduce network time during multi-statement transactions.

## Prerequisites and secrets

Use GitHub read access, Vercel CLI, uv with Python 3.12, Node 24, npm and Neon console access.
Run CLI commands in the relevant linked repository. Check the active Vercel scope before scaling.

| Setting | Where to set it | Purpose |
|---|---|---|
| DATABASE_URL | Migration shell | Direct TLS owner connection for Alembic only |
| DATABASE_URL | API project, sensitive production variable | Direct TLS application connection shared with the worker |
| API_KEYS | API project, sensitive production variable | Account to key assignments for webhook and status |
| DB_POOL_SIZE | API project | Set 1 per process for the small hosted environment |
| CORS_ALLOWED_ORIGINS | API production | https://mock-tive-sender-becky.vercel.app |
| VITE_API_BASE_URL | Sender production build | https://paxafe-integration-api-becky.vercel.app |

Generate independent keys for 478 and 999. Follow [configuration](README.md#configuration) for format and limits.
Keep credentials out of command arguments, build logs, browser bundles and repository history.
The operator owns migrations. The application role needs schema usage, inbox SELECT/INSERT/UPDATE, both reading tables SELECT/INSERT and rejected_events SELECT/INSERT/DELETE.
The role must exist before migration 003 for its conditional grant. Provision equivalent grants explicitly when creating the role later.

## First deployment

1. Create the Neon database, confirm the project and branch and set compute to 0.25 CU. Keep migrations and runtime roles separate.
2. From the API root run `uv sync --locked`, `uv run alembic upgrade head` and `uv run alembic current`. Expect 003.
3. Create the FastAPI project. Set production variables and deploy with `vercel deploy --prod`. Inspect the production origin and check /health.
4. Start a single worker as described below. Check its process status and logs. The image's web command is overridden by vercel.json.
5. Create the Vite project. Set its production API origin before building. Run `vercel deploy --prod` from the sender directory.
6. Confirm the exact sender origin in CORS_ALLOWED_ORIGINS and the API host in the sender's connect-src policy. Redeploy affected projects if either value changes.

### Changing a domain

1. Assign each production domain directly to its matching project. Clear forwarding on the new domains first.
2. Update both production variables in the table above. Keep the origin strings free of paths and trailing slashes.
3. Change the sender CSP, both READMEs, this runbook and any local API client configuration. Rebuild the sender and deploy both apps.
4. Check production aliases and environment overrides. Old aliases can redirect GET traffic, but the sender deliberately rejects fetch redirects. Clients must send authenticated traffic directly to the current origin.

## Verify

- [ ] GET / returns 307 to /docs. GET /docs and /health return 200.
- [ ] In a signed-out browser, use the production sender and a runtime test key.
- [ ] Generate a new payload and send it. Expect 202, then completed with a sensor and location for the same device and time.
- [ ] Resend exactly. Expect 200 with the same event ID and duplicate=true.
- [ ] Send #2 for 422 and use an invalid key for 401. Confirm the other account cannot retrieve the original ID.
- [ ] Inspect the OPTIONS response for the exact sender origin. A foreign browser origin must receive no access grant.
- [ ] Run ops/queue.sql with operator access. Expect zero missing pairs and no overdue work after draining.

For a black-box test use `uv run python ops/smoke.py` with API_BASE_URL set to the public API origin and API_KEYS provided privately.
This writes synthetic data. Keep personal information out of test payloads.

## Start and stop

The deployed instance map defaults to zero. A production scaling override persists across releases.
The web service can commit new snapshots while the worker is stopped. They remain pending until the worker starts.

1. Resume the API project under Settings → General if paused. Open /health to wake PostgreSQL.
2. In Daemons → worker → Production → Scale, set pdx1 to one and confirm Scale Daemon.
3. Check one live instance. Resume the sender if paused and send a fresh snapshot.
4. To shut down, stop intake, wait for the outstanding count to reach zero, then set the worker to zero in every region.
5. Confirm zero instances. Close SQL consoles and disable polling. Neon Free suspends idle compute after five minutes.

From the linked API directory, choose the single command that matches the desired action.

| Action | Command |
|---|---|
| Start | `vercel daemons scale worker pdx1=1` |
| Stop | `vercel daemons scale worker pdx1=0` |
| Confirm | `vercel daemons instances list worker` |

Pause the sender and API separately under Settings → General to make both production pages unavailable. Paused pages return 503.
Scaling the worker alone preserves HTTP access. The [daemon management guide](https://vercel.com/docs/daemons/managing-daemons) explains override persistence.

## Release and rollback

1. Check GitHub Actions and release the tested commit. A CLI deployment uses the local checkout.
2. Apply additive migrations before changing the API or daemon. Revision 003 adds a time index and privileges. Its downgrade leaves all rejected data intact. Downgrading 002 drops rejection evidence.
3. Back up a PostgreSQL 17 installation before upgrading to 18. Restore a logical dump into a clean 18 database. Compose now uses inbox18 at /var/lib/postgresql. Reusing the old data directory across major versions is unsafe.
4. Roll back to a compatible Vercel deployment if needed. Inspect the daemon override and submit a new payload. A previous web release alone cannot reverse a database change.

## Monitoring and troubleshooting

| Signal | Diagnosis | Action |
|---|---|---|
| /health returns 503 | Database unavailable, migration or lock problem | Check Neon compute, credentials and migration revision. |
| GET /api/queue reports rising oldest_ready_seconds | Processing capacity or a stopped daemon | Check instance count and worker logs. Compare queue_ms with processing_ms. |
| Dead letters | Mapping or database invariant failed, or retries exhausted | Locate the event by ID and error code. Fix the cause before replay. |
| Duplicate receipt | Parsed snapshot already recorded | Use a newly generated payload to test processing. |
| Browser connection error | Mismatched build URL, origin or CSP | Check the browser network panel and exact production origins. |

Run `docker compose exec -T db psql -U paxafe -d paxafe < ops/queue.sql` locally.
For hosted PostgreSQL use the same SQL in Neon as the operator. Watch dead letters, expired claims and missing pairs.
Check the Vercel web and daemon logs for request ID, event ID, attempts, queue age, duplicate count and latency.
Use `uv run python -m app.replay EVENT_UUID --reason "Fixed mapping"` with a database operator session.
Only dead letters can be requeued. Replay retains the previous error, attempts, reason, time and database operator.
A stopped worker defers both replay and the hourly rejection purge.

## Free-tier limits

| Service | Included allowance | Operational effect |
|---|---|---|
| [Vercel Hobby workers](https://vercel.com/docs/daemons/limits) | 420 GB-hours and 5 active CPU-hours per team per month | Idle provisioned memory counts. Either limit stops the team's daemons. |
| [Vercel Hobby web](https://vercel.com/docs/plans/hobby) | 1 million function invocations and 4 active CPU-hours over 30 days | Status polling adds invocations. Check team Usage. |
| [Neon Free](https://neon.com/docs/introduction/plans) | 100 CU-hours per project and month, 1 GB storage, 5 GB transfer | At 0.25 CU the compute allowance covers about 400 active hours. |

A worker polls even without events. Budget for continuous compute while it runs.
At 0.25 CU, a 168-hour week consumes about 42 CU-hours. A full month of continuous polling exceeds the free allowances.
Monitor Vercel Usage and Neon Overview → Usage. Recheck plan limits and remaining balances before extending a service window.
