# Free interview deployment

Use two private personal GitHub repositories and two production Vercel projects. This is a proposal for a **time-limited, $0 review environment**. Plan for seven consecutive days and check remaining quotas before going live. The API and sender each have one public URL. The worker has no public port. PostgreSQL requires private credentials over TLS.

| Project | Component | Configuration |
|---|---|---|
| Sender | React and Vite | Vercel Hobby static files from dist. Only VITE_API_BASE_URL is needed. |
| Integration | FastAPI | Vercel Hobby Python function via app/main.py. It commits intake before sending the receipt. |
| Integration | Async worker | Vercel Daemon, one 1 GiB instance in iad1 running `python -m app.worker` from the same commit. |
| Database | Neon Free | PostgreSQL 17 in the nearby US East region. Use a dedicated project with a single primary branch. |

### Why this layout

Vercel hosts the two HTTP origins and supports FastAPI entry points. A daemon runs independently of HTTP. It can claim a retry after every browser has closed. The existing SQL, claim tokens, error budget and transaction boundaries still apply. A new queue or request-time transform would complicate the demo.

Render can also host a static sender. A dedicated Render web process and worker fit Docker well, but the independent worker requires paid compute. The free web service can sleep after 15 idle minutes. Co-locating a polling worker with that sleeping service would make recovery depend on an external visit. Render's free database expires after 30 days. The historic Render examples are archived as render.reference.yaml and require a separate plan review. Skip them for this release.

### Free-tier budget

* Confirm the personal, non-commercial demo qualifies for [Vercel Hobby](https://vercel.com/legal/terms). Use private **personal** repositories, since private organization repos have [Hobby restrictions](https://vercel.com/docs/git). Only the reviewer needs repository read access. No public source, paid add-on, card upgrade or trial is required by this plan.
* [Vercel Daemons](https://vercel.com/docs/daemons) are in beta. Confirm production access on the selected Hobby account. [Daemon quotas](https://vercel.com/docs/daemons/limits) are shared across the team. At 1 GiB, budget roughly 180 GB-hours for seven days against the current monthly allowance of 420 GB-hours. The second limit is 5 active CPU-hours. Idle time counts toward memory. The platform stops daemons at either limit. Check actual burn after the first hour and daily. Record the remaining budget before sharing links.
* The worker continuously polls, so budget for active database compute even at zero traffic. At 0.25 CU, a week uses about 42 CU-hours of the [100 CU-hours per month](https://neon.com/docs/introduction/plans). Check the actual compute setting, autoscaling and previous use. Keep a safety margin for rollout, tests and spikes. Under ideal conditions the database gives about 400 hours per monthly allocation. This plan cannot guarantee continuous operation for a full month. Stop and review if the evaluator needs a longer window or if the provider requests billing.
* Demo traffic should involve synthetic data only. Recheck the current platform dashboards and free plan terms before launch. The authenticated per-process throttle is best effort on a serverless function. Check request volume, database usage, backlog and dead letters daily.

## Launch sequence

1. Confirm the GitHub owner and reviewer. Create two private repositories, push main, confirm CI and authorize Vercel to read only these two repositories. Reserve two stable project names. Leave deployment protection on previews and allow unauthenticated access to production pages and API ingress. The application still requires the API key for POST and event GET.
2. Create a Neon Free project. Use its direct TLS URL for Alembic in an operator session. Set DATABASE_URL privately, run `uv sync --locked`, `uv run alembic upgrade head`, then `uv run alembic current`. Use a restricted application role for normal processing with access to the inbox and both reading tables. For a small review load use the direct connection URL, POOL_SIZE=1 and the same region as Vercel. The current engine passes session startup options. Check pooled endpoint compatibility before switching to a transaction pooler.
3. Create two independent keys with `openssl rand -hex 32`. Configure the **integration project's production secrets** DATABASE_URL and API_KEYS using the format `478:<first>,999:<second>`. Set SENDER_ORIGINS to the exact static sender origin including https:// and excluding any trailing slash. Use a reserved placeholder origin until the sender alias is known. Assign the API secrets exclusively to the integration project. Keep the Vercel image build free of credential arguments and logging. Apply the migration before the first production push.
4. Verify the API project's FastAPI preset and the daemon settings in vercel.json. The daemon command overrides the Dockerfile web command. The committed instances map starts at zero. After the migration, use the production daemon scaling control below to run one worker. Confirm the instance, check its logs and GET /health, and verify that the posted reading finishes without a continuous browser poll. Hosted health only covers PostgreSQL and the web process.
5. Set VITE_API_BASE_URL to the HTTPS **API origin** in the sender project before building. Publish the sender via its Vite preset. If the assigned sender origin differs, update SENDER_ORIGINS and redeploy the integration project. Inspect browser CORS preflight from the final domain. Confirm both production origins work in a signed-out browser.
6. Run `uv run python ops/smoke.py` from a trusted machine with BASE_URL pointing at the public API and API_KEYS set privately. Send sample 1 with 478, check the two committed readings and resend for the same ID. Switch to 999, expect POST 403 and GET 404 for that ID. Submit #11 under each key and confirm distinct IDs. Verify wrong key 401, invalid latitude 422, generated snapshot completion and mobile access. Confirm no private configuration in static assets.
7. Submit a new event, close the browser and confirm the worker completes it through its logs. Restart the daemon and verify another fresh event. Confirm one pair per completed event via ops/queue.sql. Record both production URLs, commit IDs and the tested review window. Share the 478 key privately and keep 999 for the isolation demo.

## Test now, pause and resume before the interview

The project aliases stay assigned. A paused link will not serve a working demo. Keep both projects available from the moment the evaluator gets the links until the end of their review window. Use private pre-submission rehearsals to conserve quota.

**Turn on.** Resume the integration project in Vercel → Settings → General. Open /health to wake Neon, then set production Daemons → worker → Scale → iad1 to 1. Confirm one ready instance and verify the logs. Resume the sender project. Generate a **fresh** snapshot and wait for both readings. Resend and verify the ID remains stable. A completed duplicate alone cannot prove worker health. Allow 15–30 minutes for these checks before a live session.

**Turn off.** Pause the sender first. Finish pending tests and pause the API project to stop further intake. Check ops/queue.sql from an operator session. Let the worker drain eligible rows before setting Daemons → worker → Scale to zero in every region. Confirm zero running instances. Close SQL consoles and health monitors. Neon Free suspends compute after five idle minutes and retains data. A manual pause preserves remaining quota. It does not replenish exhausted quota.

The scale override persists across deployments. The committed empty instances map gives a safe starting point when overrides are cleared. For CLI use from the linked API directory with a current Vercel CLI, set one of these values, then verify the result in the dashboard.

```sh
vercel daemons scale worker iad1=1
vercel daemons scale worker iad1=0
```

**Prove the switch works before submission.** Record the stable URL pair. Confirm a completed ID survives a full off/on cycle. Confirm both production pages stop serving while paused and a fresh snapshot completes after restart. For a worker-only drill, keep HTTP up briefly, stop the daemon, send one fresh event, then restart the daemon. Check the worker logs for completion before issuing another GET. Keep the daemon continuously available while accepting evaluation traffic.

[Pause or resume a project](https://vercel.com/docs/projects/managing-projects) · [Scale or stop a daemon](https://vercel.com/docs/daemons/managing-daemons) · [Neon scale to zero](https://neon.com/docs/introduction/scale-to-zero)

## Updates and shutdown

Run both GitHub Actions workflows on every change. Only release verified commits. Apply backward-compatible database changes before deploying matching HTTP and daemon versions. For a failed release restore the last compatible build, preserve PostgreSQL rows and investigate outstanding leases and dead letters. Follow the [operations guide](README.md#tests-and-operations) for replay. Rotate keys after review. Stop the daemon and retire the demo projects at the agreed end date.

### Platform references

[FastAPI deployment](https://vercel.com/docs/frameworks/backend/fastapi) · [Daemon lifecycle](https://vercel.com/docs/daemons) · [Hobby limits](https://vercel.com/docs/daemons/limits) · [Neon plans](https://neon.com/docs/introduction/plans) · [Render Free](https://render.com/docs/free)
