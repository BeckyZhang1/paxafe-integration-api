# Deployment and operations

## What runs where

| Component | Platform | Region | Process |
|---|---|---|---|
| API | Vercel Hobby | pdx1, Portland | Python function, app.main:app |
| Worker | Vercel Hobby Daemon | pdx1 when scaled to one | Dockerfile with command override `python -m app.worker` |
| Storage | Neon Free | AWS us-west-2 | PostgreSQL 18, direct TLS |
| Sender | Vercel Hobby | Global CDN | Vite build served from dist |

The API and worker share a Vercel project. The [sender](https://mock-tive-sender-becky.vercel.app) has its own. Check the [API root](https://paxafe-integration-api-becky.vercel.app/) for JSON with `service` and `docs`. Check [Swagger UI](https://paxafe-integration-api-becky.vercel.app/docs) and [health](https://paxafe-integration-api-becky.vercel.app/health).

## Accounts and variables

Use access to both GitHub projects, the Vercel team and the Neon project, the Vercel CLI, Docker Compose v2, Python 3.12 with uv and Node 24 with npm. Confirm the account with `vercel whoami` and use `vercel link` to select each project.

| Name | Where | Example format |
|---|---|---|
| `DATABASE_URL` | Migration shell only | `postgresql://owner:PASSWORD@DIRECT_HOST/DB?sslmode=require` |
| `DATABASE_URL` | API Production, sensitive | `postgresql://paxafe_app:PASSWORD@DIRECT_HOST/DB?sslmode=require` |
| `API_KEYS` | API Production, sensitive | `478:EXAMPLE_KEY_ONE_HERE,999:EXAMPLE_KEY_TWO_HERE`. Generate private values. |
| `DB_POOL_SIZE` | API Production | `1` per process |
| `CORS_ALLOWED_ORIGINS` | API Production | `https://mock-tive-sender-becky.vercel.app` |
| `VITE_API_BASE_URL` | Sender Production build | `https://paxafe-integration-api-becky.vercel.app` |
| `API_KEY` | Smoke test shell | Secret for account 478, supplied privately |

Generate a separate key per account with `openssl rand -hex 32`. Use percent-encoded database passwords. See [settings](README.md#configuration).

## First deployment

1. Create the Neon database and the `paxafe_app` login. Keep distinct owner and runtime TLS connection strings. At 0.25 CU, check the remaining [compute quota](#free-tier-limits) before extended runs.
2. From the API root, set the owner `DATABASE_URL` in a private shell. Run `uv sync --locked`, `uv run alembic upgrade head` and `uv run alembic current`. Expect `003 (head)`.
3. Grant the runtime role `USAGE` on schema `public`. Grant `SELECT`, `INSERT` and `UPDATE` on `raw_events`. Allow `SELECT` and `INSERT` on each reading table. Allow `SELECT`, `INSERT` and `DELETE` on `rejected_events`.
4. Link both repos to their Vercel projects. Set each Production variable above and run `vercel deploy --prod` in the API repo, then in the sender repo. Use the exact sender origin in the API CORS list and the exact API origin in the sender build and [content security policy](https://github.com/BeckyZhang1/mock-tive-sender/blob/main/vercel.json).
5. Under **Firewall → Rules**, check the [live rule](#rate-limits). On a new project, create one rate-limit rule with **OR** between the two path conditions. Review, publish and confirm that the rule is enabled.
6. Confirm [API health](https://paxafe-integration-api-becky.vercel.app/health) returns 200. [Start one worker](#start-and-stop) and [verify both apps](#verify-the-hosted-apps).

## Rate limits

| Layer | Scope | Settings |
|---|---|---|
| Vercel firewall | Per IP. Matches paths starting with `/api/` or exactly `/health`. | Fixed window, 300 requests per 60 s. Additional calls receive HTTP 429 at the edge. |
| Application | Authenticated calls per account and process. POST and GET use separate counters. | 1,200 POSTs/minute and 300 GETs/minute by default. GET includes both event and queue reads. HTTP 429 has `Retry-After: 60`. |

A firewall 429 can arrive before authentication and use its own error format. An API 429 carries `RATE_LIMIT`. Inspect Firewall activity before changing thresholds for a provider that shares outgoing IP addresses.

## Verify the hosted apps

In the API root, use Bash and the private key for account 478. This sends synthetic data to production. Compose mounts the [sample file](app/schemas/sample-tive-payloads.json) from this checkout.

```bash
(
  set -e
  docker compose build web
  read -rsp 'Test API key: ' API_KEY
  echo
  export API_KEY
  docker compose run --rm --no-deps -e API_KEY \
    -e API_BASE_URL=https://paxafe-integration-api-becky.vercel.app \
    -e SENDER_ORIGIN=https://mock-tive-sender-becky.vercel.app smoke
)
```

Expect eight PASS lines. Check that `/` redirects to `/docs`. In a private window, [send, poll and resend](README.md#try-it). Expect 202 and both readings, then 200 with the original ID.

## Start and stop

The committed [worker settings](vercel.json) default to zero. Scaling to zero leaves both URLs available. A new accepted report waits in `pending` until the worker restarts. Poll its original ID without resubmitting.

While the worker is off, the API can still save valid reports as `pending`. A restart resumes work from PostgreSQL without resubmission.

1. In the Vercel API project, open **Daemons → worker → Production → Scale**. Start one instance in `pdx1` and keep every other region at zero. If a project was paused, resume it first under **Settings → General**.
2. Wait for one ready instance. The health endpoint checks the database. To verify processing, generate a new report and confirm both readings.
3. Stop sending and run [ops/queue.sql](ops/queue.sql). Wait for `unfinished` to reach zero. Set every region to zero and verify there are zero desired and running instances.

| Action | Command |
|---|---|
| Start | `vercel daemons scale worker pdx1=1` |
| Stop | `vercel daemons scale worker pdx1=0` |
| Remove all scaling overrides | `vercel daemons scale worker --reset` |
| Inspect the active counts | `vercel daemons ls` and `vercel daemons instances list worker` |

[vercel.json](vercel.json) configures zero workers. [Overrides can survive deployments](https://vercel.com/docs/daemons/managing-daemons). To let [Neon suspend after five idle minutes](https://neon.com/docs/introduction/scale-to-zero), close database sessions and stop checks that query the database. Pause each Vercel project separately to take both URLs offline.

## Release and rollback

1. Check CI, record the current deployment IDs and back up the database before schema changes. Apply and verify backward-compatible migrations before deploying the API, then rebuild the sender if needed.
2. For an environment variable rename, add the replacement first. Verify production before removing the old value and redeploying. Use **Promote** on a compatible deployment for rollback. Check runtime variables, worker counts and migration compatibility, then smoke test.
3. Downgrading past migration 002 drops the rejection table. To move a PostgreSQL 17 volume to 18, dump and restore into a fresh PostgreSQL 18 volume and verify the rows before switching.

## Troubleshooting

| Symptom | How to verify and recover |
|---|---|
| 503 | Check `/health`, Neon compute, TLS, runtime grants and schema version. Retry the same body if intake was uncertain. |
| Event stays pending | Check the worker instance count and logs. The queue endpoint excludes `processing`. Use [queue.sql](ops/queue.sql) to see in-flight rows. |
| 429 | Check the [rate limits](#rate-limits). Wait for the window to reset, then reduce polling. |
| Browser cannot read the response | Inspect the API URL, browser origin and OPTIONS response. Compare the CORS list with the sender’s connection policy. |
| Dead letter | Inspect the event’s last error. After correcting the cause, run `uv run python -m app.replay EVENT_UUID --reason "Fixed mapping"` with database operator access. Only `dead_letter` can be replayed. Expect the same UUID with attempts reset to zero. |
| Rejections keep growing | The worker purges at startup and hourly. Check worker uptime, the configured cutoff and purge errors. |

## Free-tier limits

Checked 2026-12-28 UTC. Check Vercel **Usage** and Neon **Usage** before extended runs.

| Plan | Allowance |
|---|---|
| [Vercel Hobby functions](https://vercel.com/docs/plans/hobby) | 1 million invocations and 4 active CPU-hours per 30 days. Each status poll uses a request. |
| [Vercel Hobby daemons](https://vercel.com/docs/daemons/limits) | 420 GB-hours of provisioned memory and 5 active CPU-hours monthly per team. Idle instances count toward memory. Reaching either limit stops the team’s daemons. |
| [Vercel Firewall](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting) | One rate limit rule per Hobby project. Both conditions use the same rule. |
| [Neon Free](https://neon.com/docs/introduction/plans) | 100 CU-hours and 5 GB public transfer per project each month. Storage is capped at 1 GB per project. At 0.25 CU, 100 CU-hours cover 400 active hours. [Restore history](https://neon.com/docs/postgres/backup-restore/history-window) covers up to six hours or 1 GB of changes, whichever comes first. |
