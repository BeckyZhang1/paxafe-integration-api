# Local checks

Run the commands in the [API root](../README.md). The [quick start](../README.md#run-locally) checks a running stack. The tests below use disposable data.

## Local tests

Run in the API root with uv, Python 3.12 and a local PostgreSQL login that can create databases. **Tests truncate tables. Use a fresh database ending in `_test`.**

```sh
(
  set -e
  createdb -h localhost -E UTF8 -T template0 paxafe_test
  export DATABASE_URL=postgresql://localhost/paxafe_test
  uv sync --locked
  uv run alembic upgrade head
  uv run pytest -q
)
```

## Local benchmark

Use a clean checkout with port 8000 free. The following command compares one and three workers in separate Compose projects. See [local results](../README.md#performance).

```sh
(
  set -e
  for WORKERS in 1 3; do
    export COMPOSE_PROJECT_NAME=localbench-$WORKERS-$$
    export INGEST_RATE_LIMIT_PER_MINUTE=1000000 READ_RATE_LIMIT_PER_MINUTE=1000000
    trap 'docker compose down' EXIT
    docker compose up --build -d --scale worker="$WORKERS"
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
    trap - EXIT
  done
)
```

The [load tool](load_test.py) accepts only `http://web:8000`. The environment exports raise the two local quotas before intake and polling. Do not set them in Vercel.

- Confirm the worker count in `docker compose ps worker` before comparing runs.
- Check that 2,000 submissions were accepted, zero failed and all 2,000 IDs reached `completed`. The test checks every ID because a worker can still be processing after the ready queue empties.
- The script measures database size before and after the load. At 2,000 events, divide the difference by 2,000. Page allocation can change the estimate between runs.
- `docker compose down` stops each project and keeps its volumes. The script assigns new project names to avoid reusing a previous database.

## Smoke and queue checks

| Tool | Scope | Expected result |
|---|---|---|
| [smoke.py](smoke.py) | Health, CORS, authentication, input rejection, stored readings and resends | With the worker running, `docker compose run --rm smoke` prints eight PASS lines. For production, use [the hosted procedure](../DEPLOYMENT.md#verify-the-hosted-apps). |
| [queue.sql](queue.sql) | All accounts, including events being processed | After draining, expect no unfinished work, expired leases or incomplete pairs. Inspect dead letters separately. |

To check the local database, run this command from the API root while the stack is running.

```sh
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' < ops/queue.sql
```
