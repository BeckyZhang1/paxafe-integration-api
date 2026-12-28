# Deployment and operations

## What runs where

| Component | Platform | Region | Process |
|---|---|---|---|
| API | Vercel Hobby | pdx1, Portland | Python function, app.main:app |
| Worker | Vercel Hobby Daemon | pdx1 when scaled to one | Dockerfile with command override `python -m app.worker` |
| Storage | Neon Free | AWS us-west-2 | PostgreSQL 18, direct TLS |
| Sender | Vercel Hobby | Global CDN | Vite build served from dist |

The API and worker share a Vercel project. The [sender](https://mock-tive-sender-becky.vercel.app) has its own project. Use [the API docs](https://paxafe-integration-api-becky.vercel.app/docs) to inspect the deployed contract.

## Accounts and variables

Use GitHub access to both repositories, Vercel project access, a Neon database owner, Python 3.12 with uv, Node 24, npm, Docker Compose v2 and the Vercel CLI.
Run `vercel whoami` and `vercel project inspect` from each linked directory to confirm the team and project.

| Name | Where | Example format |
|---|---|---|
| `DATABASE_URL` | Migration shell only | `postgresql://owner:PASSWORD@DIRECT_HOST/DB?sslmode=require` |
| `DATABASE_URL` | API Production, sensitive | `postgresql://paxafe_app:PASSWORD@DIRECT_HOST/DB?sslmode=require` |
| `API_KEYS` | API Production, sensitive | `478:PRIMARY_SECRET_HERE,999:SECONDARY_SECRET_HERE` |
| `DB_POOL_SIZE` | API Production | `1` per process |
| `CORS_ALLOWED_ORIGINS` | API Production | `https://mock-tive-sender-becky.vercel.app` |
| `VITE_API_BASE_URL` | Sender Production build | `https://paxafe-integration-api-becky.vercel.app` |
| `API_KEY` | Operator shell | First test key only, supplied privately |

Use separate random keys for each account. URL-encode database passwords. Keep secrets out of Git and browser builds. See [all settings](README.md#configuration).

## First deployment

1. Create a Neon project and database. Set minimum compute to 0.25 CU. Create a login named `paxafe_app` before migration 003. Save separate direct TLS URLs for the owner and app.
2. Set the owner `DATABASE_URL` in a private shell in the API root. Run `uv sync --locked`, `uv run alembic upgrade head` and `uv run alembic current`. Expect revision 003.
3. Grant the app schema usage, SELECT/INSERT/UPDATE on `raw_events`, SELECT/INSERT on both reading tables and SELECT/INSERT/DELETE on `rejected_events`. Verify grants as the owner. The runtime role needs no schema ownership.
4. In each repository run `vercel link`. Select the intended team and separate FastAPI and Vite projects. Enter production settings above under **Settings → Environment Variables**. Confirm the API has both worker and function settings.
5. In the API directory run `vercel deploy --prod`. Check the production alias and `/health` for HTTP 200. Confirm the daemon’s command matches [vercel.json](vercel.json).
6. In the API project open **Firewall → Rules → New Rule**. Match request path starting with `/api/` **OR** path equal to `/health`. Choose **Rate Limit**, per IP, 300 requests in 60 seconds, HTTP 429. Review the draft and publish. Confirm the active rule covers both paths. Providers sharing a few outgoing IPs may need a higher threshold.
7. In the sender directory run `vercel deploy --prod`. Check the final page origin against `CORS_ALLOWED_ORIGINS` and the API against `connect-src` in [the sender policy](https://github.com/BeckyZhang1/mock-tive-sender/blob/main/vercel.json). Use the final HTTPS host directly. Update both sides and rebuild when changing domains.
8. Start one worker and follow [verification](#verify). The default instance count in Git is zero.

## Verify

From the API root in Bash, load the test key without echoing it. The smoke test writes synthetic records.

```bash
read -rsp 'Test API key? ' API_KEY
echo
export API_KEY
docker compose run --rm --no-deps -e API_KEY \
  -e API_BASE_URL=https://paxafe-integration-api-becky.vercel.app \
  -e SENDER_ORIGIN=https://mock-tive-sender-becky.vercel.app smoke
unset API_KEY
```

Expect eight PASS lines. Run `uv run python ops/smoke.py` with the same three variables for a host process.
Open a private browser window and visit the [sender](https://mock-tive-sender-becky.vercel.app). Enter the key and generate a report. Send it and confirm 202, `completed` and both outputs. Resend and verify 200 with the same UUID. Correct the temperature and verify a new UUID and a conflict warning.
Run [ops/queue.sql](ops/queue.sql) as an operator in Neon. Expect no missing pairs or expired leases after the queue drains.

## Start and stop

1. Resume paused projects under **Settings → General**. Request `/health` to wake PostgreSQL. A stopped worker leaves new reports pending.
2. In **Daemons → worker → Production → Scale**, select one instance in `pdx1` and zero elsewhere. Confirm one ready instance before sending.
3. Stop sending and inspect [the queue](ops/queue.sql). Once unfinished work reaches zero, scale to zero in all regions. Confirm zero desired and running instances.
4. Close database consoles and polling tabs. [Neon suspends compute](https://neon.com/docs/introduction/scale-to-zero) after five idle minutes. Pause both Vercel projects separately to take the URLs offline.

From the linked API directory, use the command for the desired action. [Scaling overrides](https://vercel.com/docs/daemons/managing-daemons) can survive a release.

| Action | Command |
|---|---|
| Start | `vercel daemons scale worker pdx1=1` |
| Stop | `vercel daemons scale worker pdx1=0` |
| Confirm | `vercel daemons ls` and `vercel daemons instances list worker` |

## Release and rollback

1. Require green GitHub Actions for both commits. Record deployment IDs, worker counts and `uv run alembic current`. Back up the database before schema changes.
2. Use the owner shell to apply backward-compatible migrations first. Verify the revision. Deploy the API, verify it and then deploy the sender. Redeploy after changing runtime variables or Vite build settings.
3. For a rename, add the replacement settings before deploying. Keep the old settings through the first smoke test. Remove superseded values and redeploy after the new values pass.
4. Roll back to a compatible deployment under **Deployments → Promote**. Check the worker override and run smoke again. Restore matching variables before rebuilding an older version. Reversing migration 002 destroys rejected bodies.
5. For an existing PostgreSQL 17 volume, export a logical backup and restore into a fresh PostgreSQL 18 volume. Verify row counts before switching over.

## Troubleshooting

| Symptom | Confirm | Action |
|---|---|---|
| API returns 503 | Check `/health`, Neon compute and function logs. | Check TLS credentials, grants and migration head. Resend unchanged after recovery. |
| Pending reports | Inspect `GET /api/queue` and the worker logs. | Start the worker, then poll the original ID. |
| 429 | Compare firewall activity with application JSON and `Retry-After`. | Wait one window. Reduce polling or adjust the limit for known provider egress. |
| Browser request fails | Inspect OPTIONS, final URL and browser console. | Match the exact sender origin, build URL and connection policy. |
| Dead letter | Look up the event ID and last error. | Correct the cause. With operator access run `uv run python -m app.replay EVENT_UUID --reason "Fixed mapping"`. Expect the same ID to requeue. |
| Rejections keep growing | Check worker uptime and retention. | Allow the hourly cleanup to run and inspect purge errors. |

## Free-tier limits

Checked 2026-12-28 UTC. Check the team usage page and Neon project usage before extended runs.

| Plan | Included usage | Operational consequence |
|---|---|---|
| [Vercel Hobby functions](https://vercel.com/docs/plans/hobby) | 1 million invocations and 4 active CPU-hours per 30 days | Each status poll uses a request. |
| [Vercel Hobby daemons](https://vercel.com/docs/daemons/limits) | 420 GB-hours and 5 active CPU-hours monthly | Provisioned memory counts while idle. Reaching either quota stops the team’s daemons. |
| [Vercel Firewall](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting) | One rate-limit rule per Hobby project | Use one rule with both conditions. |
| [Neon Free](https://neon.com/docs/introduction/plans) | 100 CU-hours and 5 GB transfer monthly per project, 1 GB database storage | 0.25 compute units use 100 CU-hours in 400 active hours. [Restore history](https://neon.com/docs/introduction/restore-window) spans up to six hours or 1 GB of changes. |
