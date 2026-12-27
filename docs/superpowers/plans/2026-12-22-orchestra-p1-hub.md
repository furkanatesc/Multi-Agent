# Orchestra P1 Hub Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the P0 core into a running hub. It needs Postgres and pgvector adapters, Alembic migrations, a redactor, local embeddings, a composition root with one transaction per call, and a FastAPI and WebSocket API for the dashboard and operator.

**Architecture:**
- The core (`src/orchestra/core`) stays pure, but gains a few contract changes that P0 deferred to P1:
  - operator on approvals;
  - the `ApprovalStore` port;
  - idempotency keys scoped per sender;
  - queue leases;
  - optimistic concurrency;
  - the memory domain.
- Adapters live in `src/orchestra/adapters/` (`postgres/`, `redaction.py`, `embed.py`).
- `src/orchestra/hub/` is the composition root and the API. It builds one `OrchestrationService` per unit of work over one SQLAlchemy `Session`, then commits or rolls back as a whole.
- Every port has an in-memory and a Postgres adapter. One shared contract test suite runs against both.

**Tech Stack:** Python 3.12 (CI 3.11), SQLAlchemy 2 (sync, psycopg 3), Alembic, Postgres 16 with pgvector (`pgvector/pgvector:pg16`), `pgvector` (Python), FastAPI and WebSocket, Pydantic v2 / pydantic-settings, PyYAML, structlog, and the optional `fastembed` (ONNX, CPU) for embeddings. Tests use pytest, `mypy --strict` and ruff 0.17.8.

**Spec:** `docs/superpowers/specs/2026-12-22-cross-service-orchestration-design.md` (§4 ports, §5 domain, §6.2, §6.5, §6.6, §7 data needs, §8 security, §9 P1). Required P1 items come from `docs/superpowers/plans/2026-12-22-orchestra-p0-core.md`, "Follow-on".

## Global Constraints

**Core purity and portability**
- `src/orchestra/core/**` imports only the stdlib and `src.orchestra.core`. The existing `tests/orchestra/test_purity.py` must keep passing and covers new core files automatically.
- No service names in code. Services, nodes, budgets, prices and redaction patterns are data in `orchestra.yaml` (§4).
- Every port has an in-memory adapter and a Postgres adapter, and both pass the same contract tests in `tests/orchestra/contract/`.

**Storage**
- Every stored record carries `schema_version`. Bodies and texts round-trip Turkish characters (`ğüşıöçĞÜŞİÖÇ`) unchanged.
- All timestamps are timezone-aware UTC. DB columns use `DateTime(timezone=True)`; JSON columns use the existing `JsonType` (JSONB on Postgres).
- Postgres image is `pgvector/pgvector:pg16`, in both `docker-compose.yml` and CI. Migration `003_orchestra` runs `CREATE EXTENSION IF NOT EXISTS vector`.
- Embedding dimension is **384**. It is fixed in `HubSettings.EMBED_DIM` and in migration `003_orchestra` (`vector(384)`), and the two must match. Default model: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` via `fastembed`, which is local CPU, multilingual and supports Turkish (§6.5). No text leaves the host for embedding.

**Concurrency and transactions**
- One unit of work equals one SQLAlchemy `Session` transaction per service call. Request rows use optimistic concurrency through a `version` column, and a lost update raises the core error `ConcurrentUpdate`, which the API returns as HTTP 409 `concurrent_update`.
- Queue claims use `FOR UPDATE SKIP LOCKED`. Enqueue issues `NOTIFY orchestra_queue, '<node>'` and trace append issues `NOTIFY orchestra_trace, '<seq>'`. The P2 node consumes these; P1 only emits them.

**API security (§8)**
- Every `/api/orchestra` endpoint and the WebSocket require the operator token: `Authorization: Bearer <ORCHESTRA_OPERATOR_TOKEN>` for HTTP, and a first frame `{"type":"auth","token":…}` for the WS.
- An empty token fails closed: every endpoint returns 503 `operator_token_not_configured`.
- The operator name recorded on approvals comes from `HubSettings.OPERATOR_NAME`, never from the request body.
- The hub stores no Claude credentials or service secrets.

**Testing and tooling**
- Postgres tests carry `@pytest.mark.integration`. They connect **only** to `ORCHESTRA_TEST_DATABASE_URL`, a disposable database that the harness downgrades and truncates, and skip immediately when it is unset or unreachable (3 s connect timeout). They never fall back to `DATABASE_URL`. CI sets it. *(Task 3 review ruling.)*
- Gate: `venv/Scripts/python.exe -m pytest`, `-m mypy src/ --strict`, `-m ruff check .` and `-m ruff format --check .` must all be clean.
- Logging uses structlog (`src.core.logging.logger`) and never logs bodies or tokens.
- Constants: `QUEUE_LEASE = timedelta(minutes=10)` and `SWEEP_INTERVAL_SECONDS = 30`, with existing `APPROVAL_TTL`, `MAX_CHAIN_DEPTH` and `WORKTREE_TTL` unchanged.
- Memory chunks are 1000 characters with a 150 overlap, split preferably at a blank line, then at a newline, then hard. The default search returns `k = 5`.

## Rulings made while planning (recorded for the user)

- **R1. Lease expiry fails the request; it is not re-run.** A PLANNING or RUNNING request whose lease expires is failed with `lease_expired`. It is never re-delivered automatically, because re-running a half-done change on a hospital host is unsafe; the operator or requester resubmits. The queue's role in this is the lease: an expired claim is reaped. Nodes keep long runs alive with `heartbeat`. This narrows "lease and re-delivery" in the P0 follow-on, which is updated in the same commit.
- **R2. The per-request token/USD cap moves to P2.** A cap can only be enforced while the agent runs, and that happens in the P2 runtime, not after the fact in the hub. The P0 follow-on and the roadmap are updated in the same commit.
- **R3. Config is one YAML file, `orchestra.yaml`.** It holds nodes, services, budgets, prices and redaction patterns. Seeding inserts missing nodes and services only and never overwrites existing rows, because the dashboard owns policy and memory toggles after the first seed. Differences are logged as warnings. Budgets, prices and redaction are read from YAML at startup (§6.6: config, not code).
- **R4. The WebSocket polls the trace by `seq`** (`WS_POLL_SECONDS = 1.0`) instead of LISTEN. This keeps hub processes stateless. LISTEN is used by the P2 node for the queue.
- **R5. Node-facing endpoints come in P2** (claim, heartbeat, complete, fail, plans, agent tools, over `NodeTransport`). P1 exposes the operator and dashboard API and the in-process application service that P2 will call.
- **R6. Memory ingestion entry points exist in P1** (`MemoryService.ingest`, and helpers for replies, decisions and contracts), but their triggers arrive with P2: node completion, doc watching and agent tools. The P1 API offers search only.

## Review Focus

1. **Two operators, or two tabs, approve the same request at once.** Exactly one succeeds; the other gets 409, either `concurrent_update` or an invalid transition. The request is enqueued exactly once and has one `approval.decided` event. Pinned in Task 4 (repository) and Task 7 (API).
2. **A failure mid-call leaves nothing half-written.** No request exists without its `request.submitted` event, no reply without its ledger row, and no approval without its status change. Pinned in Task 6 (unit-of-work rollback test).
3. **Patient data in a text bound for memory.** A Turkish ID number (TCKN), phone number, e-mail or IBAN never reaches the memory table, and a service with `memory: exclude` is never stored. Pinned in Task 2 (service) and Task 5 (Postgres row contents).
4. **A WebSocket client reconnects with `after_seq`.** It misses no event and gets no duplicate, and a bad token closes the socket with 4401 before any event is sent. Pinned in Task 7.
5. **Missing or invalid `orchestra.yaml`, or an empty operator token.** The hub fails at startup with a clear error naming the bad field, or returns 503, and never runs open. Pinned in Task 6 and Task 7.

---

### Task 1: Core contract changes deferred to P1

**Files:**
- Modify: `src/orchestra/core/types.py`, `ports.py`, `service.py`, `knowledge.py`, `_request_rules.py`, `__init__.py`
- Modify: `src/orchestra/adapters/memory.py`
- Test: `tests/orchestra/test_service.py`, `test_contracts.py`, `test_memory_adapters.py`, plus a new `tests/orchestra/test_queue_lease.py`

**Interfaces:**
- Produces, in `types.py`:
  - `Approval.operator: str`, a new required field placed after `decided_at`, with `step_index` staying last;
  - `class ConcurrentUpdate(OrchestraError)`, raised with the message `"concurrent_update"`;
  - the constant `QUEUE_LEASE = timedelta(minutes=10)`, next to `APPROVAL_TTL`.
- Produces, in `ports.py`:
  - `class ApprovalStore(Protocol)` with `add_approval(a: Approval) -> None` and `approvals_for(subject_id: str) -> list[Approval]`. These two methods are **removed** from `RequestRepository`.
  - `RequestRepository.by_idempotency_key(from_service: ServiceName, key: str) -> Request | None`.
  - `RequestRepository.update` may raise `ConcurrentUpdate`; document it in the docstring.
  - `MessageQueue.claim(node: NodeName, now: datetime) -> RequestId | None`. It sets a lease until `now + lease`.
  - `MessageQueue.extend(req_id: RequestId, now: datetime) -> None`. It renews the lease and raises `KeyError` if the id is not claimed.
  - `MessageQueue.reap(now: datetime) -> list[RequestId]`. It removes and returns the claimed ids whose lease ended at or before `now`.
- Produces, in `service.py` and `knowledge.py`:
  - Constructors take `approval_store: ApprovalStore`. `KnowledgeService` drops `requests`.
  - `decide(req_id, verdict, *, operator: str, note: str = "", step_index: int | None = None)`;
  - `cancel(req_id, *, operator: str, note: str = "")`;
  - `decide_contract(contract_id, verdict, *, operator: str, note: str = "")`;
  - an empty or whitespace `operator` raises `OrchestraError("operator_required")` before any write;
  - every `Approval` stores the operator.
- Produces, in `OrchestrationService`:
  - `heartbeat(req_id: RequestId) -> Request`. Only PLANNING or RUNNING are allowed; otherwise it raises `InvalidTransition`. It calls `queue.extend(id, now)` and turns a `KeyError` into `InvalidTransition("heartbeat_without_claim")`. It emits no trace event.
  - `reap_stalled() -> list[Request]`. For each id from `queue.reap(now)`, a PLANNING or RUNNING request moves to FAILED with reason `"lease_expired"` and traces `request.failed` `{"error": "lease_expired"}`. Other statuses are ignored. It returns the failed requests.
- Produces: `InMemoryQueue(lease: timedelta = QUEUE_LEASE)`, and `InMemoryApprovals` implementing `ApprovalStore`. `InMemoryRequests` keys idempotency by `(from_service, key)`.

- [ ] **Step 1: Write the failing tests**
  - `test_decide_records_operator`: `approvals_for(id)[0].operator == "furkan"`.
  - `test_decide_requires_operator`: `operator="  "` raises `OrchestraError("operator_required")`, and the status and approvals are unchanged.
  - The same two tests for `cancel` and for `decide_contract`.
  - `test_cancel_overdue_request_expires_instead`: an AWAITING_APPROVAL request past its deadline, cancelled, ends `EXPIRED` and no cancel Approval is recorded.
  - `test_idempotency_scoped_per_sender`: the same key from two different `from_service` creates two requests, and an identical replay from the same sender returns the first.
  - `test_knowledge_service_uses_approval_store`: the constructor takes no `requests`.
- [ ] **Step 2: Write the failing queue lease tests** in `test_queue_lease.py`. Each one runs against `InMemoryQueue`, and Task 5 re-runs it on Postgres through the contract suite.
  - Claim at `t0`: `reap(t0 + QUEUE_LEASE - 1s) == []` and `reap(t0 + QUEUE_LEASE) == [id]`.
  - `extend` at `t0 + 9min` moves the lease, so `reap(t0 + 10min) == []`.
  - `extend` or `ack` on an unclaimed id raises `KeyError`.
  - A reaped id is not claimable again.
  - At the service level:
    - `test_reap_stalled_fails_running_request` checks status `FAILED`, reason `lease_expired`, and the trace event.
    - `test_heartbeat_keeps_running_request_alive`.
    - `test_heartbeat_without_claim_raises`.
    - `test_reap_ignores_requests_already_terminal`: complete first, then reap returns `[]` from the service.
- [ ] **Step 3: Run them.** `venv/Scripts/python.exe -m pytest tests/orchestra -q` must FAIL on the new tests.
- [ ] **Step 4: Implement the changes.**
  - Move the approval calls in `service.py` and `knowledge.py` to `self._approval_store`.
  - `cancel` calls `self.expire_overdue()` first. If the request then is `EXPIRED`, return it without raising.
  - Update every existing test fixture that builds the services or calls `claim`, `decide`, `cancel` or `decide_contract`, adding `approval_store=InMemoryApprovals()`, `operator="op"` and `now`.
  - Re-export `ApprovalStore`, `ConcurrentUpdate` and `QUEUE_LEASE` from `core/__init__.py`, keeping `__all__` sorted.
- [ ] **Step 5: Run the full gate.** Every test passes, and mypy and ruff are clean.
- [ ] **Step 6: Commit** by path: `feat(orchestra): P1 core contract — operator approvals, ApprovalStore, scoped idempotency, queue leases`.

### Task 2: Memory domain, redactor and test embedder

**Files:**
- Create: `src/orchestra/core/memory.py` (types, ports and `MemoryService`), `src/orchestra/adapters/redaction.py`
- Modify: `src/orchestra/adapters/memory.py` (add `InMemoryMemoryStore` and `HashEmbedder`), `src/orchestra/core/__init__.py`
- Test: `tests/orchestra/test_memory_service.py`, `tests/orchestra/test_redaction.py`

**Interfaces:**
- Produces, in `core/memory.py`:
  - `class MemoryKind(StrEnum)`: `DOC="doc"`, `REPLY="reply"`, `DECISION="decision"`, `CONTRACT="contract"`.
  - `@dataclass(frozen=True) MemoryChunk(id: str, service: ServiceName, kind: MemoryKind, source_ref: str, chunk_index: int, text: str, created_at: datetime, schema_version: int = 1)`.
  - `MemoryHit(chunk: MemoryChunk, score: float)`.
  - `Redaction(text: str, counts: Mapping[str, int])`.
- Ports:
  - `Embedder`: `dim: int` (property) and `embed(texts: Sequence[str]) -> list[tuple[float, ...]]`.
  - `MemoryStore`:
    - `replace_source(service, kind, source_ref, chunks: Sequence[MemoryChunk], vectors: Sequence[tuple[float, ...]]) -> None`. It deletes the old chunks of that source, then inserts.
    - `search(vector, *, k: int, service: ServiceName | None) -> list[MemoryHit]`. Results are sorted by descending cosine score.
  - `Redactor`: `redact(text: str) -> Redaction`.
- `chunk_text(text: str, size: int = 1000, overlap: int = 150) -> list[str]`, following the Global Constraints rule.
- `MemoryService(*, registry, store, embedder, redactor, trace, clock, ids)` with:
  - `ingest(service: ServiceName, kind: MemoryKind, source_ref: str, text: str) -> int`. It returns the number of chunks stored. A service with `memory: exclude` stores 0 chunks and traces `memory.skipped` `{service, kind, source_ref}`. Otherwise it redacts first, chunks, embeds, calls `store.replace_source`, and traces `memory.ingested` `{service, kind, source_ref, chunks, redactions}`, where `redactions` is the total count. An unknown service raises `UnknownService`.
  - `ingest_reply(req: Request, reply: Reply) -> int`. Kind REPLY, `source_ref = req.id`, text `"Q: {req.body}\n\nA: {reply.body}"`. It is stored under `req.to_service`.
  - `ingest_decision(d: DecisionRecord, service: ServiceName) -> int`.
  - `ingest_contract(c: Contract) -> int`. It stores one copy per party.
  - `search(query: str, *, service: ServiceName | None = None, k: int = 5) -> list[MemoryHit]`. It redacts the query too before embedding.
- Adapters:
  - `HashEmbedder(dim: int = 384)`: a deterministic token-hash bag-of-words, L2-normalised. It is a **test double**; the docstring says it is not semantic.
  - `InMemoryMemoryStore`: brute-force cosine.
  - `RuleRedactor(name_patterns: Sequence[str] = (), allow_list: Sequence[str] = ())`, with these replacements:
    - Turkish ID (TCKN): 11 digits, first digit non-zero, valid checksum (`d10 = ((d1+d3+d5+d7+d9)*7 − (d2+d4+d6+d8)) mod 10`, `d11 = sum(d1..d10) mod 10`) becomes `[TCKN]`;
    - Turkish mobile `(?:\+90|0)?\s*5\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}` becomes `[TELEFON]`;
    - e-mail becomes `[EPOSTA]`;
    - `TR\d{2}(?:\s?\d{4}){5}\s?\d{2}` becomes `[IBAN]`;
    - each configured name pattern becomes `[AD]`, except words in `allow_list`, matched case-insensitively.
  - The `counts` keys are `tckn`, `telefon`, `eposta`, `iban` and `ad`.

- [ ] **Step 1: Write the failing redaction tests.**
  - The valid TCKN `10000000146` is replaced, and the checksum-invalid `12345678901` is kept.
  - `"0532 123 45 67"` and `"+905321234567"` are replaced.
  - An e-mail and an IBAN are replaced.
  - With the name pattern `r"\bAyşe\s+\w+"` and allow list `["Argus"]`: `"Ayşe Yılmaz aradı"` becomes `"[AD] aradı"`, and `"Argus"` is unchanged.
  - `counts == {"tckn": 1, ...}` for a mixed text.
  - Text with no PII is returned identical.
- [ ] **Step 2: Write the failing memory service tests.**
  - `test_ingest_redacts_before_store`: the stored chunk text contains `[TCKN]` and not the digits (Review Focus 3).
  - `test_excluded_service_never_stored`: 0 chunks are stored, a `memory.skipped` event is traced, and the store is empty.
  - `test_reingest_replaces_source`.
  - `test_search_filters_by_service_and_orders_by_score`.
  - `test_chunk_text_boundaries`: 2500 characters of paragraphs give 3 chunks, each ≤ 1000, with a 150 overlap.
  - `test_ingest_reply_stores_q_and_a_under_target`.
  - `test_ingest_contract_one_copy_per_party`.
  - `HashEmbedder(384).dim == 384`, the same input gives the same vector, and the norm is ≈ 1.
- [ ] **Step 3: Run them.** They must FAIL.
- [ ] **Step 4: Implement.** Use the stdlib `re` and `math` only. The redactor is an adapter outside core, but it is stdlib-only too.
- [ ] **Step 5: Run the full gate.** It must be green.
- [ ] **Step 6: Commit** `feat(orchestra): memory domain, rule-based redactor, test embedder`.

### Task 3: Schema, migration and Postgres test harness

**Files:**
- Create: `src/orchestra/adapters/postgres/__init__.py` and `models.py`, `alembic/versions/003_orchestra.py`, `tests/orchestra/conftest.py`, `tests/orchestra/test_migration.py`
- Modify:
  - `alembic/env.py`, so that importing `src.orchestra.adapters.postgres.models` registers the tables on `Base.metadata`;
  - `docker-compose.yml` and `.github/workflows/*.yml`, changing the Postgres image to `pgvector/pgvector:pg16`;
  - `pyproject.toml`: add `"pgvector>=0.3"` to the dependencies and a new extra `embed = ["fastembed>=0.4"]`.

**Interfaces:**
- Produces ORM models on the existing `src.db.models.Base`. All tables are prefixed `orchestra_`:
  - `orchestra_nodes`: `name` PK, `os`, `billing`, `last_heartbeat`, `schema_version`.
  - `orchestra_services`: `name` PK, `node` FK→nodes, `path`, `description`, `docs` JSON, `policy`, `memory`, `tags` JSON, `schema_version`.
  - `orchestra_requests`:
    - columns: `id` PK, `idempotency_key`, `from_service`, `to_service`, `kind`, `body` Text, `status`, `policy_snapshot`, `conversation_id`, `created_at`, `updated_at`, `parent_id`, `depth`, `deadline`, `plan` JSON nullable, `approved_actions` JSON list, `reason`, `version` int NOT NULL default 1, `schema_version`;
    - **unique `(from_service, idempotency_key)`**;
    - indexes on `status`, `conversation_id`, `to_service`, `created_at`.
  - `orchestra_replies`: `request_id` PK FK, `body`, `usage` JSON, `created_at`, `delivered_ref`, `schema_version`.
  - `orchestra_approvals`: `id` bigserial PK, `subject_id`, `subject`, `verdict`, `note`, `operator`, `decided_at`, `step_index`, `schema_version`. Indexed by `subject_id`.
  - `orchestra_queue`: `req_id` PK, `seq` identity, `node`, `enqueued_at`, `claimed_at` nullable, `lease_until` nullable. Index on `(node, seq)`.
  - `orchestra_trace`: `seq` BigInteger identity (`start=0, minvalue=0`) PK, `ts`, `type`, `subject_ids` JSON, `payload` JSON, `usage` JSON nullable, `schema_version`. A GIN index on `subject_ids`.
  - `orchestra_contracts`: `id` PK, `name`, `parties` JSON, `text`, `version`, `status`, `endorsed_by` JSON, `source_request_ids` JSON, `created_at`, `schema_version`.
  - `orchestra_decisions`: `id` PK, `scope`, `text`, `source`, `created_at`, `schema_version`.
  - `orchestra_usage`: `id` bigserial PK, `service`, `at`, `day` Date (the UTC day of `at`), `input_tokens`, `output_tokens`, `cache_tokens`, `cost_usd` Numeric(12,6), `model`. Index on `(service, day)`.
  - `orchestra_memory`:
    - columns: `id` PK, `service`, `kind`, `source_ref`, `chunk_index`, `text`, `embedding` `Vector(384)`, `created_at`, `schema_version`;
    - unique `(service, kind, source_ref, chunk_index)`;
    - an HNSW index with `vector_cosine_ops`.
- Fixtures in `tests/orchestra/conftest.py`:
  - `pg_engine` is session-scoped. It connects to `settings.DATABASE_URL` or calls `pytest.skip`, then runs `alembic upgrade head` once.
  - `pg_session` gives a connection, an outer transaction, and `Session(bind=conn, join_transaction_mode="create_savepoint")`, with a rollback on teardown.
  - `pg_committing_engine` is for concurrency and NOTIFY tests. It deletes `orchestra_*` rows on teardown.

- [ ] **Step 1: Write the failing test** `test_migration.py::test_upgrade_downgrade_upgrade` (integration). It runs head, `003_orchestra`'s down revision, then head again. It asserts that all 11 `orchestra_*` tables exist, that `vector` is in `pg_extension`, and that the `orchestra_memory.embedding` type is `vector(384)`.
- [ ] **Step 2: Write `models.py` and the migration.** The migration's `downgrade()` drops the tables in reverse FK order and does **not** drop the extension.
- [ ] **Step 3: Start Postgres locally** (`docker compose up -d postgres`, image changed) and run `venv/Scripts/python.exe -m pytest tests/orchestra/test_migration.py -v`. Expected: PASS. Without Docker it SKIPS; the implementer reports which.
- [ ] **Step 4: Run the full gate** and `alembic upgrade head` on the dev DB.
- [ ] **Step 5: Commit** `feat(orchestra): orchestra schema, migration 003 with pgvector, PG test harness`.

### Task 4: Postgres adapters for registry, requests, approvals, trace, knowledge and usage

**Files:**
- Create: `src/orchestra/adapters/postgres/{registry,requests,approvals,trace,knowledge,usage}.py` and `tests/orchestra/contract/{__init__,conftest,test_registry,test_requests,test_approvals,test_trace,test_knowledge,test_usage}.py`

**Interfaces:**
- Consumes: the ports from Task 1, the models from Task 3, and `pg_session`.
- Produces: `PgServiceRegistry(session)`, `PgRequests(session)`, `PgApprovals(session)`, `PgTrace(session)`, `PgKnowledge(session)` and `PgUsageLedger(session)`. Each satisfies its port: assert with `isinstance(x, Port)`, since the ports are `runtime_checkable`.
- `PgRequests` does optimistic concurrency:
  - `get`, `by_idempotency_key` and `list` remember each row's `version` in the adapter instance.
  - `update` runs `UPDATE … SET …, version = version + 1 WHERE id = :id AND version = :seen`.
  - If 0 rows change and the row exists, it raises `ConcurrentUpdate`. If the row is missing, it raises `KeyError`. An `update` on an id never read in this adapter instance raises `ConcurrentUpdate`.
  - `add` maps a unique violation to `ValueError`, using a savepoint so the session stays usable.
- `PgTrace.append` inserts, returns the stored `TraceEvent` with its DB `seq`, and runs `SELECT pg_notify('orchestra_trace', :seq)`. `list(subject_id)` filters with JSONB containment and orders by `seq`. It also offers `since(after_seq: int, limit: int = 500) -> list[TraceEvent]`, which the API uses; that method is not on the port.
- Mapping helpers in each module translate between domain dataclasses and rows, including plan steps and enums.
- The contract suite: `tests/orchestra/contract/conftest.py` defines a fixture `adapters` with `params=["memory", "postgres"]`. It yields a small namespace of adapters, and the postgres param is marked integration and uses `pg_session`. Each contract test is written once.

- [ ] **Step 1: Write the contract tests.** Port each existing in-memory behaviour test from `test_memory_adapters.py` into the contract suite, with the same assertions, plus:
  - `test_turkish_text_roundtrip`: a body with `ğüşıöçĞÜŞİÖÇ` comes back equal;
  - `test_plan_and_actions_roundtrip`: a `Request` with a `Plan`, two steps and `approved_actions={1}` comes back equal with `==`;
  - `test_trace_seq_monotonic_and_filter`;
  - `test_usage_total_for_day_uses_utc_day`;
  - `test_contract_update_missing_raises_keyerror`.
- [ ] **Step 2: Write the Postgres-only concurrency tests** (integration, `pg_committing_engine`):
  - `test_concurrent_update_raises`: two sessions read the same request, the first update commits, and the second update raises `ConcurrentUpdate`.
  - `test_double_approve_one_wins` (Review Focus 1): two units of work run `decide(APPROVE)` on the same AWAITING_APPROVAL request. Build each `OrchestrationService` by hand on its own session with Postgres adapters and the in-memory queue. Exactly one commits, the other raises `ConcurrentUpdate`, and there is exactly one `approval.decided` event.
  - `test_trace_append_notifies`: `LISTEN orchestra_trace` on a separate psycopg connection receives the seq after commit.
- [ ] **Step 3: Run them.** They FAIL with ImportError.
- [ ] **Step 4: Implement the six adapters.**
- [ ] **Step 5: Run** `pytest tests/orchestra -q` with Docker Postgres up. The memory and postgres params both pass. Then run the full gate.
- [ ] **Step 6: Commit** `feat(orchestra): Postgres adapters with optimistic concurrency and shared contract tests`.

### Task 5: Postgres queue and pgvector memory store

**Files:**
- Create: `src/orchestra/adapters/postgres/queue.py` and `memory_store.py`, `tests/orchestra/contract/test_queue.py` and `test_memory_store.py`, `tests/orchestra/test_pg_queue_concurrency.py`
- Move: the lease tests from `tests/orchestra/test_queue_lease.py` into `contract/test_queue.py` so they run on both adapters, and delete the old file.

**Interfaces:**
- Produces `PgQueue(session, lease: timedelta = QUEUE_LEASE)`:
  - `enqueue` inserts a row (`ON CONFLICT DO NOTHING`; an id already present raises `ValueError`) and issues `pg_notify('orchestra_queue', node)`. Claims are ordered by an identity `seq` column, which is exact FIFO even within one transaction *(Task 5 review)*.
  - `claim(node, now)` uses a CTE: `SELECT req_id … WHERE node = :node AND claimed_at IS NULL ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED`, then `UPDATE` to set `claimed_at = :now` and `lease_until = :now + lease`.
  - `extend` updates the lease where it is claimed; if 0 rows change it raises `KeyError`.
  - `ack` deletes where it is claimed; if 0 rows change it raises `KeyError`.
  - `reap(now)` runs `DELETE … WHERE claimed_at IS NOT NULL AND lease_until <= :now RETURNING req_id`.
- Produces `PgMemoryStore(session, dim: int = 384)`. It also implements `delete_service(service) -> int` (Task 2 review M8). `search` uses `embedding <=> :v` (cosine distance) and returns `score = 1 - distance`, with an optional `service` filter. A vector whose length differs from `dim` raises `ValueError` before any SQL runs.

- [ ] **Step 1: Write the contract tests** for both adapters:
  - the lease tests from Task 1;
  - FIFO per node;
  - nodes are isolated;
  - a claimed id is not returned twice;
  - memory `replace_source` and `search` ordering, plus the service filter;
  - a dim mismatch raises `ValueError`.
- [ ] **Step 2: Write the Postgres-only tests.**
  - `test_skip_locked_two_claimers`: two committing sessions claim at the same time from a queue of 2, and get different ids.
  - `test_enqueue_notifies_node`.
  - `test_memory_row_has_no_pii` (Review Focus 3): ingest through `MemoryService`, using `PgMemoryStore`, `HashEmbedder` and `RuleRedactor`, a text containing `10000000146` and `0532 123 45 67`. Then select `text` from `orchestra_memory` and assert neither value is present.
- [ ] **Step 3: Run them.** They FAIL.
- [ ] **Step 4: Implement both adapters.** Use the `pgvector.sqlalchemy.Vector` type.
- [ ] **Step 5: Run the full gate** with Postgres up.
- [ ] **Step 6: Commit** `feat(orchestra): Postgres SKIP LOCKED queue with leases and pgvector memory store`.

### Task 6: Composition root, configuration, unit of work and embedder

**Files:**
- Create: `src/orchestra/hub/__init__.py`, `settings.py`, `config.py`, `composition.py`, `src/orchestra/adapters/system.py` (`SystemClock`, `UuidIds`), `src/orchestra/adapters/embed.py` (`FastEmbedEmbedder`), `orchestra.example.yaml`
- Test: `tests/orchestra/hub/test_config.py`, `test_composition.py`, `test_embed.py`

**Interfaces:**
- `HubSettings(BaseSettings, env_prefix="ORCHESTRA_")`:
  - `ENABLED: bool = False`
  - `CONFIG_PATH: Path = Path("orchestra.yaml")`
  - `OPERATOR_NAME: str = ""`
  - `OPERATOR_TOKEN: str = ""` (SecretStr)
  - `EMBEDDER: Literal["fastembed", "hash"] = "fastembed"`
  - `EMBED_MODEL: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"`
  - `EMBED_DIM: int = 384`
  - `WS_POLL_SECONDS: float = 1.0`
  - `SWEEP_SECONDS: float = 30.0`
- `config.py` holds Pydantic v2 boundary models with `extra="forbid"`:
  - `OrchestraConfig(schema_version: Literal[1], nodes: list[NodeCfg], services: list[ServiceCfg], budgets: dict[str, BudgetCfg] = {}, prices: PricesCfg, redaction: RedactionCfg = RedactionCfg())`;
  - `load_config(path: Path) -> OrchestraConfig`. On a missing file, invalid YAML, an unknown key, a service on an undeclared node, or a budget for an unknown service, it raises `ConfigError` with a message naming the path and the field;
  - `to_domain(cfg) -> tuple[list[Node], list[Service], dict[ServiceName, Budget], PriceTable, RuleRedactor]`.
- `composition.py`:
  - `class Hub` holds the engine, settings, config, embedder, redactor, budgets and prices, built once.
  - `build_hub(settings: HubSettings, engine: Engine, *, clock: Clock | None = None) -> Hub` (`clock` is for tests; the default is `SystemClock`). It loads the config. It raises `ConfigError` if `EMBED_DIM` is not 384, the migration's dimension. It builds the embedder: `fastembed` raises `ConfigError("fastembed not installed: pip install -e .[embed]")` when the import fails.
  - `Hub.seed() -> SeedReport(inserted: list[str], drifted: list[str])` inserts the missing nodes and services (R3).
  - `Hub.unit_of_work() -> ContextManager[UnitOfWork]` opens one `Session`. `UnitOfWork` exposes `.orchestration: OrchestrationService`, `.memory: MemoryService` and `.trace: PgTrace`, all built on that session with the Postgres adapters, `SystemClock`, `UuidIds` and the `InboxApprovalChannel`. The context commits on a clean exit and rolls back on any exception.
  - `Hub.sweep() -> SweepReport(expired: int, failed: int)` runs `expire_overdue()` and `reap_stalled()` in its own unit of work and logs, rather than raises, a `ConcurrentUpdate`.
- Adapters:
  - `InboxApprovalChannel` lives in `adapters/system.py`. It logs `orchestra.pending` with ids only, never bodies, because the dashboard inbox reads pending items from the requests and trace tables.
  - `UuidIds.new_id(prefix)` returns `f"{prefix}_{uuid4().hex}"`.
  - `SystemClock.now()` returns `datetime.now(UTC)`.
  - `FastEmbedEmbedder(model: str, dim: int)`. Its `embed` returns tuples of floats and asserts the returned length equals `dim`.

- [ ] **Step 1: Write the failing config tests.**
  - The example file loads.
  - Each `ConfigError` case raises, and the message contains the bad field name (Review Focus 5).
  - `to_domain` maps the policy and memory enums and `budgets`.
  - Writing `policy: "Approved"` fails, because enum values are case-sensitive.
- [ ] **Step 2: Write the failing composition tests** (integration, `pg_committing_engine`, `EMBEDDER=hash`):
  - `test_seed_inserts_missing_only`: change a service's policy in the DB, re-seed, and the policy is kept and reported as drifted.
  - `test_uow_commits_submit_with_trace`.
  - `test_uow_rolls_back_everything_on_error` (Review Focus 2): inside the unit of work, submit, then raise a `RuntimeError`. Afterwards no request row and no trace row exist.
  - `test_complete_is_atomic`: monkeypatch `PgUsageLedger.record` to raise. The request is still RUNNING and no reply exists.
  - `test_sweep_fails_stalled_and_expires_overdue`, driving it with a controllable clock injected via `build_hub(..., clock=…)` for tests.
- [ ] **Step 2b: Write `test_embed_dim_matches_migration`.** `HubSettings().EMBED_DIM == 384`, and it equals the dimension of `orchestra_memory.embedding` in the migration (Task 3 review M5).
- [ ] **Step 3: Write `test_embed.py`.** Run it under `pytest.importorskip("fastembed")`. The `dim == 384` and Turkish text embeds. When fastembed is missing it skips, and the implementer reports that.
- [ ] **Step 4: Run them.** They FAIL.
- [ ] **Step 5: Implement.** Add `orchestra.yaml` to `.gitignore`, because it is real host config. Commit `orchestra.example.yaml` with two sample nodes and three services named `svc-a`, `svc-b` and `svc-c`: no real service names in the repo, since services are data.
- [ ] **Step 6: Run the full gate.**
- [ ] **Step 7: Commit** `feat(orchestra): hub composition root, YAML config, unit of work, sweeper, local embedder`.

### Task 7: Operator and dashboard API, WebSocket stream, docs

**Files:**
- Create: `src/orchestra/hub/api.py`, `schemas.py`, `auth.py`, `stream.py`, `tests/orchestra/hub/test_api.py`, `tests/orchestra/hub/test_stream.py`
- Modify:
  - `src/api/main.py`: when `HubSettings().ENABLED`, `create_app` calls `build_hub` and `seed`, mounts the router at `/api/orchestra`, and starts a lifespan task that calls `hub.sweep()` every `SWEEP_SECONDS`;
  - `CHANGELOG.md` (`[Unreleased]`), `docs/03_roadmap.md` (Orchestra P1), `README.md` (a short "Orchestra hub" run section).

**Interfaces:**
- `build_orchestra_router(hub: Hub) -> APIRouter`. Every route depends on `require_operator`. Pydantic response models live in `schemas.py`; never return dataclasses raw.
- Routes:

  | Route | Behaviour |
  |---|---|
  | `GET /services`, `GET /nodes` | List. |
  | `PATCH /services/{name}` | Body `{policy?, memory?}`. Upserts, then traces `service.updated` `{name, policy, memory, operator}`. Switching memory to `exclude` also calls `uow.memory.forget_service(name)` (Task 2 review M8). |
  | `GET /requests?status=&service=&conversation_id=&limit=100` | Newest first. `service` matches from or to. `conversation_id` gives one thread. |
  | `GET /requests/{id}` | Request with its plan, reply, approvals and the trace for it. |
  | `POST /requests/{id}/decision` | Body `{verdict: "approve"\|"reject", note: str = "", step_index: int \| None}`. Calls `decide(..., operator=OPERATOR_NAME)`. |
  | `POST /requests/{id}/cancel` | Body `{note}`. |
  | `GET /contracts?name=` | List. |
  | `POST /contracts/{id}/decision` | Body `{verdict, note}`. |
  | `GET /decisions?scope=` | List. |
  | `GET /usage?days=7` | Per service per UTC day: tokens and cost. Per pair for the same window, from replies joined to requests. |
  | `POST /memory/search` body `{q, service?, kind?, k=5}` | POST so the raw query never lands in access/proxy logs *(Task 7 review M1)*. `k` from 1 to 20. Returns hits with `service`, `kind`, `source_ref`, `text` and `score`. |
  | `GET /overview` | Tiles `{requests_today, awaiting_approval, cost_today_usd, failed_today}`; `edges` as `[{from, to, count_24h}]`; services grouped by node. |
  | `WS /stream` | First frame within 5 s must be `{"type":"auth","token":…}`, else close 4401. Then `{"type":"subscribe","after_seq": int}`; the server sends `{"type":"event", ...TraceEventOut}` in `seq` order, polling `PgTrace.since` every `WS_POLL_SECONDS`. |

- Error mapping in one exception handler:
  - `UnknownService` and `OrchestraError("unknown_request" | "unknown_contract")` → 404;
  - `InvalidTransition`, `ConcurrentUpdate` and other `OrchestraError` → 409 `{"error": str(exc)}`;
  - `ConfigError` → 500 at startup only.
- Auth:
  - A missing or wrong bearer → 401.
  - An empty configured token → 503 `operator_token_not_configured` (Review Focus 5).
  - Compare with `hmac.compare_digest`.

- [ ] **Step 1: Write the failing API tests** with FastAPI `TestClient`. Build the app from a `Hub` on `pg_committing_engine` (integration) with `EMBEDDER=hash`. Seed services from a test YAML, and drive requests in through `hub.unit_of_work()`.
  - `test_requires_token`: 401, then 503 with an empty token.
  - `test_decision_approves_and_records_operator`: the operator is `OPERATOR_NAME` even if the body contains `"operator": "x"`, which is rejected with 422 because `extra="forbid"`.
  - `test_double_decision_second_gets_409` (Review Focus 1).
  - `test_cancel`.
  - `test_contract_decision_requires_operator_token`.
  - `test_patch_policy_traced`.
  - `test_overview_counts`.
  - `test_usage_by_service_and_pair`.
  - `test_memory_search_redacts_query`.
  - `test_unknown_request_404`.
- [ ] **Step 2: Write the failing stream tests.**
  - `test_ws_bad_token_closes_4401_before_events`.
  - `test_ws_resume_after_seq_no_gap_no_dup` (Review Focus 4): append 3 events, subscribe with `after_seq` set to the first seq, and receive exactly seq 2 and 3 in order. Append 1 more and receive exactly it.
- [ ] **Step 3: Run them.** They FAIL.
- [ ] **Step 4: Implement.** Then check that `create_app()` with `ORCHESTRA_ENABLED` unset still builds and the existing API tests pass unchanged.
- [ ] **Step 5: Update the docs.**
  - CHANGELOG `[Unreleased]` → "Orchestra P1 hub".
  - Roadmap: P1 status "🔄 PR açık".
  - README: copy `orchestra.example.yaml` to `orchestra.yaml`, set `ORCHESTRA_ENABLED=true`, `ORCHESTRA_OPERATOR_NAME` and `ORCHESTRA_OPERATOR_TOKEN`, run `pip install -e .[embed]` and `alembic upgrade head`, then start uvicorn.
- [ ] **Step 6: Run the full gate** with Postgres up.
- [ ] **Step 7: Commit** `feat(orchestra): operator/dashboard API, WS trace stream, docs`.

## Follow-on (not in this plan)

- **P2 Node:** everything already listed in the P0 plan's follow-on, plus:
  - node-facing endpoints over `NodeTransport` (R5); (done in P2)
  - a LISTEN consumer for `orchestra_queue`; (done in P2)
  - memory ingestion triggers (R6); (done in P2)
  - rule: never nest two write units of work in one thread (the second waits on the trace lock until `lock_timeout` 5 s → LockNotAvailable → 409 retry) (final fix wave);
  - Postgres error DETAIL text can still carry values for unmapped DB errors (hide_parameters covers only bound parameters) — before any sensitive column becomes unique/castable, map those errors to a generic message (final re-review minor);
  - `Hub.seed()` runs without the trace lock — fine at startup (insert-missing only); take the write path if seeding ever runs while the hub serves traffic;
  - ingest vs `forget_service` race: an ingest that started before a memory=exclude purge can insert after it — ingest must re-check the service's memory policy inside the same write unit of work (final review M5); (done in P2)
  - embedding must run OUTSIDE the write unit of work (embed first, then open the UoW to store), so the global trace lock is never held during model inference (final review M5); (done in P2)
  - concurrent submit with the same idempotency key: the loser gets a unique violation → map it to the idempotent replay instead of ValueError (final review M5); (done in P2)
  - PG `add_reply`: tell unique (sqlstate 23505 → duplicate reply) from FK (23503) violations (Task 4 re-review minor; cannot fire today because `complete()` reads the request first); (done in P2)
  - P4 scale: replace the global trace advisory lock with an outbox — each trace row stores `pg_current_xact_id()` and the poller delivers only rows whose xid is below `pg_snapshot_xmin(pg_current_snapshot())` (final review I1);
  - TLS for the LAN dashboard, one sweeper per deployment (not per uvicorn worker) — decide with the P3 deployment (final review, declined items);
  - memory search uses an exact cosine scan in P1 (deterministic order; fine at pilot volume). Switch to the HNSW index (`ORDER BY embedding <=> :v LIMIT k` with `hnsw.ef_search`) when the memory table grows past ~50k chunks (P1 Task 5 review M3);
  - **Required (P1 Task 4 review M6):** contract updates get optimistic concurrency (`version` column and conditional update) before agents can endorse contracts concurrently through the `orchestrator` tools; (done in P2)
  - the per-request cap (R2). (done in P2)
- **P3 Dashboard:** consumes the P1 API (`/overview`, `/requests`, `/stream`, ...).
