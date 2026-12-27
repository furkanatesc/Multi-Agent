# Multi-Agent Mobile App Development System

Build, test and style commands are in `CLAUDE.md`; the roadmap is
`docs/03_roadmap.md` and the change history is `CHANGELOG.md`.

## Orchestra hub

The cross-service orchestration hub (`src/orchestra/`) runs inside the API
process. It is off unless `ORCHESTRA_ENABLED=true`.

1. Start Postgres (`pgvector/pgvector:pg16`): `docker compose up -d postgres`.
   If host port 5432 is taken, set `POSTGRES_PORT` (for example `5433`) and
   point `DATABASE_URL` at that port.
2. Copy `orchestra.example.yaml` to `orchestra.yaml` and describe your nodes
   and services.
3. Set `ORCHESTRA_ENABLED=true`, `ORCHESTRA_OPERATOR_NAME` (recorded on every
   approval) and `ORCHESTRA_OPERATOR_TOKEN` (the dashboard's bearer token, at
   least 16 characters; an empty or whitespace-only token makes every hub
   route answer 503).
4. `pip install -e .[embed]` (local multilingual embedder) and
   `alembic upgrade head`.
5. `uvicorn src.api.main:app` — the operator and dashboard API is under
   `/api/orchestra`, the trace stream at `/api/orchestra/stream`.

Startup fails closed: a malformed `ORCHESTRA_*` variable (for example
`ORCHESTRA_ENABLED=maybe`) stops the API process even with the hub off, and an
enabled hub refuses to start with a blank `ORCHESTRA_OPERATOR_NAME` or an
invalid `orchestra.yaml`. The error names the variable or field.

Tests: the Orchestra Postgres tests run only when `ORCHESTRA_TEST_DATABASE_URL`
points at a **disposable** database — the test harness truncates its
`orchestra_*` tables and downgrades its migrations. Without it they skip.

## Orchestra node

The node daemon (`python -m src.orchestra.node`, `pip install -e .[node]`) runs
agents in a machine's service folders on the hub's behalf, behind a fail-closed
permission gate. It also ships the doc watcher and the observe hook for the
user's own Claude Code sessions. Setup, environment variables, token, runtime
choice, hooks, Windows service and security notes (Turkish):
[`docs/orchestra-node-setup.md`](docs/orchestra-node-setup.md).
