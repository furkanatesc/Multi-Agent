# Orchestra P2 Node Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A node daemon (Windows first) that takes requests from the hub, runs a real Claude agent in the right service folder under a runtime-enforced permission profile, and reports replies, plans, usage and branches back. The same node also gives agents the `orchestrator` tools and observes today's native `SendMessage` traffic.

**Architecture:**
- **Core** (`src/orchestra/core`, stdlib only) gains the P2 contract items the P0/P1 follow-ons require:
  - one-shot per-action approvals;
  - `escalate_to_plan`;
  - billing usage on `fail`;
  - per-request caps;
  - the `AgentSession` record and `Node.capabilities`;
  - idempotent replay on a concurrent submit;
  - contract compare-and-set;
  - memory ingestion split into *prepare* (redact, chunk, embed: outside any transaction) and *store* (policy re-checked inside the write unit of work).
- **Hub** (`src/orchestra/hub`) gets a node-facing router at `/api/orchestra/node`:
  - authenticated per node and scoped to that node's services;
  - claims long-poll on a `LISTEN orchestra_queue` waiter;
  - memory ingestion triggers.
- **Node** (`src/orchestra/node`, new) is a separate process: `python -m src.orchestra.node`. It talks to the hub only through the `NodeTransport` port (HTTP adapter). Its ports:
  - `AgentRuntime`, with two adapters: headless Claude Code CLI for subscription nodes, and the Claude Agent SDK for API-key nodes;
  - `Worktrees`, with a git adapter;
  - a pure permission `Gate`.
- **Enforcement** lives in a PreToolUse hook in both runtime adapters: an in-process callback for the SDK, a command hook for the CLI. It goes through the `Gate`, then hub `authorize_action`, and fails closed.

**Tech Stack:** Python 3.12 (CI 3.11), FastAPI (hub), `httpx` (node → hub), `claude-agent-sdk` (Python, API-key nodes), Claude Code CLI headless `claude -p --output-format stream-json` (subscription nodes), `mcp` (Python MCP SDK, stdio `FastMCP`), git CLI (worktrees), psycopg 3 `LISTEN`, SQLAlchemy/Alembic, structlog. Tests use pytest, `mypy --strict` and ruff 0.17.8.

**Spec:** `docs/superpowers/specs/2026-12-22-cross-service-orchestration-design.md`:
- §3 constraints;
- §4 ports (`AgentRuntime`, `NodeTransport`);
- §5 `AgentSession`, `Node.capabilities`;
- §6.1 tools;
- §6.2 flow;
- §6.3 profiles;
- §6.4 transition hook;
- §6.5 ingest;
- §6.6 caps and billing;
- §8 security;
- §11 delivery rule.

Required items come from the "Follow-on" sections of `docs/superpowers/plans/2026-12-22-orchestra-p0-core.md` and `docs/superpowers/plans/2026-12-22-orchestra-p1-hub.md`.

## Global Constraints

**Carried from P1 (unchanged)**
- **Core purity:** `src/orchestra/core/**` imports only the stdlib (`tests/orchestra/test_purity.py`).
- **No service names in code:** services are data in `orchestra.yaml`.
- **Contract tests:** every port has an in-memory adapter and a persistent adapter, and both pass the contract tests in `tests/orchestra/contract/`.
- **Units of work:** one unit of work per service call.
  - Mutations use `Hub.unit_of_work()`, which takes the trace lock first; reads use `Hub.read_only()`.
  - Never nest two write units of work in one thread.
- **Database tests:** Postgres tests are `@pytest.mark.integration` and use **only** `ORCHESTRA_TEST_DATABASE_URL`.
- **Logging:** never log bodies, tokens, prompts or tool inputs. Log ids, kinds, counts and error class names.
- **Gate:** `venv/Scripts/python.exe -m pytest`, `-m mypy src/ --strict`, `-m ruff check .` and `-m ruff format --check .` must all be clean.

**Node security (§3, §8)**
- **Node identity:** each node authenticates with its own bearer token, `ORCHESTRA_NODE_TOKEN`, at least 32 characters after strip.
  - The hub stores only its SHA-256 hex, in `orchestra.yaml` `nodes[].token_sha256`, and compares with `hmac.compare_digest`.
  - A node without `token_sha256` cannot authenticate, which fails closed.
  - The node router answers 401 `node_unauthorized` and never echoes the token.
- **Node scope:** a node may only claim, report on, or speak *as* services registered to it. A request for another node's service returns 404 `unknown_request`. Speaking as a foreign service returns 403 `foreign_service`.
- **No credentials on the hub:** the hub never receives Claude credentials. Nodes use whatever account is logged in on their machine (subscription) or `ANTHROPIC_API_KEY` in the node's process environment (api).
- **No data in URLs:** request and reply bodies never appear in URLs or logs. Node → hub traffic is JSON bodies only.
- **Leaving the host:** a node on a different machine than the hub redacts nothing on the wire in P2, because the pilot topology runs the hub and the node on the same host (§8).
  - The node refuses to start when `ORCHESTRA_NODE_HUB_URL` is not loopback or a private LAN address (RFC 1918, `localhost`, `127.0.0.0/8`, `::1`).
  - The settings validator enforces this.
- **Fail closed in the agent's runtime:**
  - Any error inside the gate or hook means **deny**.
  - Unknown tools are denied.
  - Network tools (`WebFetch`, `WebSearch`) and sub-agents (`Task`, `Agent`) are denied in every profile.
  - Reads and edits outside the run's working directory are denied.

**Runtime (§6.3, §6.6)**
- **Permission profiles:** `read` (kind `ask`/`notify`), `plan` (status PLANNING), `change` (RUNNING `change`/`handoff`). The profile comes from the claimed request's kind and status, never from text.
- **Every action goes through the hub:** every non-read action goes through hub `authorize_action`. Only the per-service read-command allow-list is decided locally, before `authorize_action` (P0 follow-on M2).
- **One run, one session:** one fresh runtime session per request.
  - A session is resumed only for the *same* request after a per-action approval.
  - One request runs per service at a time on a node.
- **Billing modes:**
  - `subscription` nodes use the CLI runtime and caps in tokens;
  - `api` nodes use the SDK runtime and caps in USD;
  - the dollar figures on a subscription node are notional.
- **Worktrees:** code changes run in a git worktree on branch `orchestra/<request_id>`, under `ORCHESTRA_NODE_WORKTREE_ROOT`, never in the service's working copy.
  - Worktrees are removed after `WORKTREE_TTL` (14 days), with a trace warning 2 days before.
  - The branch is kept.
- **Constants:**
  - `HEARTBEAT_SECONDS = 60`, well inside `QUEUE_LEASE`;
  - `CLAIM_WAIT_SECONDS = 20` (long-poll);
  - `NODE_HEARTBEAT_SECONDS = 30`;
  - `WORKTREE_WARN_BEFORE = timedelta(days=2)`;
  - `MIN_NODE_TOKEN_LENGTH = 32`.

## Rulings made while planning (recorded for the user)

- **N1. The subscription runtime is the headless CLI; the SDK needs an API key.**
  - The Agent SDK docs state that, unless previously approved, Anthropic does not allow third-party developers to offer claude.ai login or rate limits for products built on the SDK, and the SDK reads `ANTHROPIC_API_KEY`.
  - Spec §6.6 already prescribes this fallback. A `subscription` node therefore runs `claude -p` under the logged-in user's own Claude Code.
  - An `api` node runs the SDK with the key from its own environment.
  - Both adapters return the same `RunResult`.
- **N2. Enforcement is a PreToolUse hook, not `allowed_tools` or `can_use_tool`.**
  - Per the SDK docs, `can_use_tool` is skipped for calls already allowed by rules or permission modes.
  - A PreToolUse hook runs before allow rules, covers auto-approved calls, and its deny holds in every mode.
  - The SDK adapter registers an in-process PreToolUse callback. The CLI adapter passes `--settings` with a command hook, `python -m src.orchestra.node.gate_hook`.
  - Both call the same `Gate`, and both fail closed: hook error → deny, and for the CLI, exit code 2 blocks.
- **N3. Command allow-lists are hub config, not database rows.**
  - `read_commands`, `action_commands` (pattern → `restart`/`deploy`/`send`) and `automatic_actions` live per service in `orchestra.yaml`. The operator controls them centrally; a change needs a hub restart.
  - The hub sends them to the node inside each claim.
  - Patterns are `fnmatch` globs matched against the whole command string after whitespace normalisation.
- **N4. Per-action approvals are one-shot.**
  - When `authorize_action` allows a `restart`/`deploy`/`send` plan step on the strength of a per-action approval, it consumes that approval in the same unit of work: the index leaves `approved_actions`, and `action.consumed` is traced.
  - A second attempt needs a new approval. This closes P0 M1.
- **N5. Mid-run approval ends the run; the request is resumed later.**
  - A per-action denial that names a plan step makes the node call `request_action_approval` and interrupt the agent. An automatic-policy restart/deploy/send makes the node call `escalate_to_plan`.
  - The node records the runtime `session_ref`.
  - When the request is re-queued and claimed again, the node resumes that session, with the prompt "the action was approved/rejected; continue".
- **N6. The transition hook sends metadata only.**
  - The Claude Code hook that observes native `SendMessage` sends: the sender service (resolved from cwd), the target label, direction, timestamp, body length and the SHA-256 of the body. It never sends the body.
  - It always exits 0, so it never blocks the user's session.
  - It is traced as `external.message`. This gives traffic visibility without copying possibly-patient text.
- **N7. Long-poll claims use one LISTEN connection per hub process.**
  - An asyncio waiter task holds `LISTEN orchestra_queue` on a dedicated psycopg async connection and sets a per-node `asyncio.Event`.
  - `POST /node/claim` first tries a claim. If nothing comes back, it waits up to `CLAIM_WAIT_SECONDS` on the node's event, then tries once more.
  - An empty queue is checked on the read path first, so idle nodes never take the trace lock. This is the P1 follow-on "LISTEN consumer".
- **N8. Per-request caps are enforced by the node and billed by the hub.**
  - `BudgetCfg` gains `per_request_tokens` and `per_request_usd`, and the claim carries the cap for the node's billing mode.
  - The runtime stops the agent when the cap is passed: SDK `interrupt()`, or CLI process interrupt. The node then calls `fail(req, "request_budget_exceeded", usage)`.
  - `fail` records the partial usage in the ledger, so spend is never lost.
- **N9. Delivery follows §11.**
  - After a successful `change` run, the node commits all changes in the worktree as `orchestra: <request_id>`, using git's configured identity and falling back to `Orchestra Node <orchestra@localhost>`.
  - It then calls `complete` with `delivered_ref = "orchestra/<id>@<short_sha>"` and a reply body that ends with `git diff --stat`.
  - An empty diff completes as ANSWERED with no branch, and the worktree is removed at once.

## Review Focus

1. **Agent escapes its profile.** An `ask` run tries Edit/Write, a Bash command not on the read allow-list, a path outside cwd (`..\`, absolute paths, other drives), `WebFetch` or `Task`. Each is denied by the gate, and every non-read attempt is traced through `authorize_action`. → Task 5 `test_gate_denies_escapes` (parametrized), Task 8 `test_cli_hook_denies_on_gate_error`.
2. **Hook or gate crashes, or the hub is unreachable mid-run.** The tool call is denied, never allowed, and the run fails with a clear reason. → Task 5 `test_gate_fails_closed_when_hub_unreachable`, Task 8 `test_cli_hook_denies_on_gate_error`.
3. **A node acts outside its scope.** It claims, completes or reads another node's request, or submits as a foreign service. The hub answers 404/403 and changes nothing. → Task 3 `test_node_scope_enforced` (parametrized over endpoints).
4. **Approved restart replayed.** One approved restart allows exactly one restart; the second attempt needs a new approval. → Task 1 `test_per_action_approval_is_one_shot`, Task 4 `test_second_restart_requests_new_approval`.
5. **The node dies mid-run or loses its lease.** Heartbeats stop, so the hub reaps the request as `lease_expired`. A restarted node never resumes a reaped request, and a stale `complete` gets 409 and leaves the worktree for review. → Task 4 `test_stale_complete_is_rejected_and_worktree_kept`.

---

### Task 1: Core contract for P2

**Files:**
- Modify: `src/orchestra/core/types.py`, `service.py`, `_request_rules.py`, `policy.py`, `usage.py`, `memory.py`, `knowledge.py`, `ports.py`
- Modify: `src/orchestra/adapters/memory.py`
- Test: `tests/orchestra/test_p2_core.py`, `tests/orchestra/contract/test_agent_sessions.py`, existing core tests

**Interfaces:**
- Produces:
  - `AgentSessionState(StrEnum)`: `starting | idle | busy | stopped`.
  - `@dataclass(frozen=True) AgentSession(service: ServiceName, node: NodeName, runtime: str, session_ref: str, state: AgentSessionState, started_at: datetime, last_used_at: datetime, request_id: RequestId | None = None, schema_version: int = 1)`.
  - Port `AgentSessionStore`: `upsert(s: AgentSession) -> None`, `for_node(node: NodeName) -> list[AgentSession]`, `get(service: ServiceName) -> AgentSession | None`. Adapter `InMemoryAgentSessions`.
  - `Node` gains `capabilities: tuple[str, ...] = ()`.
  - `Budget` gains `per_request_tokens: int | None = None` and `per_request_usd: float | None = None`.
  - `@dataclass(frozen=True) RequestCap(tokens: int | None, usd: float | None)`.
  - `OrchestrationService.request_cap(req_id) -> RequestCap`, holding only the cap of the target node's billing mode.
  - `OrchestrationService.fail(req_id, error, usage: Usage | None = None) -> Request`. Usage is priced and recorded in the ledger, and the trace carries it.
  - `OrchestrationService.escalate_to_plan(req_id) -> Request`. Allowed only from RUNNING with `policy_snapshot=AUTOMATIC` and kind CHANGE/HANDOFF. It sets status PLANNING and `policy_snapshot=APPROVED`, keeps the claim, and traces `request.escalated`. Otherwise it raises `InvalidTransition`.
  - `authorize_action` consumes a per-action approval (N4): it removes the index from `approved_actions`, updates the request and traces `action.consumed` with `step_index`.
  - `DuplicateIdempotencyKey(OrchestraError)`, raised by `RequestRepository.add` when `(from_service, idempotency_key)` exists. `submit` catches it, re-reads `by_idempotency_key`, and replays through `check_replay`.
  - `KnowledgeRepository.update_contract(c, expected_version: int)`. A stale `expected_version` raises `ConcurrentUpdate`. `Contract` gains `row_version: int = 0`, and every update increments it. `endorse_contract`/`decide_contract` pass the version they read.
  - `MemoryService.prepare(service, kind, source_ref, text) -> PreparedSource | None`. It redacts, chunks and embeds, and makes no store or trace calls; it returns None when the service is excluded.
  - `MemoryService.store(prepared) -> int` re-checks the service's `memory` scope; excluded → traces `memory.skipped` and returns 0. Otherwise it calls `replace_source` and traces `memory.ingested`.
  - `ingest(...)` stays as `store(prepare(...))`.
  - Helpers `prepare_reply(req, reply)` and `prepare_contract(c) -> list[PreparedSource]` follow the existing exclusion rules.
  - `@dataclass(frozen=True) PreparedSource(service, kind, source_ref, chunks: tuple[MemoryChunk, ...], vectors: tuple[tuple[float, ...], ...], redactions: int)`.

- [ ] **Step 1: Write the failing tests** in `tests/orchestra/test_p2_core.py`:
  - `test_per_action_approval_is_one_shot`: approved plan with step 1 `restart svc` and an approved action 1 → `authorize_action(..., RESTART, "svc")` allowed once; the second call returns `allowed False, reason "per_action_approval_required", step_index 1`; the trace contains `action.consumed`.
  - `test_escalate_to_plan_moves_running_automatic_change` (status PLANNING, `policy_snapshot` APPROVED, claim still held, `request.escalated` traced) and `test_escalate_to_plan_rejects_other_states` (ask, approved-policy change and QUEUED each raise `InvalidTransition`).
  - `test_fail_records_partial_usage`: `fail(id, "request_budget_exceeded", Usage(input_tokens=10, output_tokens=5, model="m"))` → the ledger total for the day includes 15 tokens; the trace event `request.failed` carries usage.
  - `test_request_cap_follows_billing`: subscription node with `per_request_tokens=1000, per_request_usd=2.0` → `RequestCap(1000, None)`; api node → `RequestCap(None, 2.0)`.
  - `test_concurrent_submit_replays`: an `InMemoryRequests` stub whose `add` raises `DuplicateIdempotencyKey` after another writer inserted the same key → `submit` returns the existing request; a different body raises `OrchestraError("idempotency_conflict")`, the existing `check_replay` behaviour.
  - `test_contract_cas`: `update_contract(c, expected_version=0)` twice from the same read → the second raises `ConcurrentUpdate`.
  - `test_prepare_then_store_rechecks_policy`: prepare for an included service, then flip it to EXCLUDE, then store → returns 0 and `memory.skipped` is traced. `test_prepare_makes_no_store_or_trace_calls`.
  - `tests/orchestra/contract/test_agent_sessions.py`: `upsert` then `get` round-trips, a second `upsert` replaces, `for_node` filters. Memory parameter only in this task; Task 2 adds postgres.
- [ ] **Step 2: Run them, expect failures** (`AttributeError`/`ImportError`).
- [ ] **Step 3: Implement** the interfaces above.
  - `authorize_action` consumption must happen in the same call as the allow decision (one unit of work in the hub).
  - Update `InMemoryRequests.add` to raise `DuplicateIdempotencyKey`, and `InMemoryKnowledge.update_contract` to check `row_version`.
  - Update existing tests that call `update_contract(c)` or `fail(id, err)` to the new signatures, which keep defaults where possible.
- [ ] **Step 4: Run** `venv/Scripts/python.exe -m pytest tests/orchestra -q` → all pass. The purity test passes.
- [ ] **Step 5: Commit** `feat(orchestra): P2 core contract — one-shot actions, escalate, caps, sessions, prepare/store`.

### Task 2: Migration 004, Postgres adapters and config for P2

**Files:**
- Create: `alembic/versions/004_orchestra_node.py`, `src/orchestra/adapters/postgres/agent_sessions.py`
- Modify:
  - `src/orchestra/adapters/postgres/models.py`, `requests.py`, `knowledge.py`, `registry.py`;
  - `src/orchestra/hub/config.py`, `orchestra.example.yaml`;
  - `tests/orchestra/test_migration.py`, `tests/orchestra/contract/conftest.py`.
- Test: `tests/orchestra/contract/test_agent_sessions.py` (gains postgres), `tests/orchestra/hub/test_config.py`

**Interfaces:**
- Consumes: Task 1 types and ports.
- Produces:
  - Table `orchestra_agent_sessions`: `service` PK (FK services.name), `node`, `runtime`, `session_ref`, `state`, `request_id` nullable, `started_at`, `last_used_at`, `schema_version`.
  - `orchestra_nodes.capabilities` JSON with default `[]`.
  - `orchestra_contracts.row_version` integer with default 0.
  - `PgAgentSessions(session)`.
  - `PgRequests.add` maps sqlstate `23505` on the idempotency unique index to `DuplicateIdempotencyKey`.
  - `add_reply` maps `23505` → `ValueError("duplicate reply")` and `23503` → `OrchestraError("unknown_request")`, using sqlstate, not the message.
  - `PgKnowledge.update_contract(c, expected_version)` runs a conditional `UPDATE … WHERE id = :id AND row_version = :expected`; 0 rows → `ConcurrentUpdate`.
  - Config:
    - `NodeCfg.token_sha256: str | None` (64 lowercase hex, validated);
    - `ServiceCfg.read_commands: list[str] = []`;
    - `ServiceCfg.action_commands: dict[Literal["restart","deploy","send"], list[str]] = {}`;
    - `ServiceCfg.automatic_actions: list[str] = []` (globs allowed under automatic policy, P0 Task 5 fix);
    - `BudgetCfg.per_request_tokens`, `BudgetCfg.per_request_usd`;
    - `to_domain` fills `Budget.per_request_*`.
  - `HubConfigView` (in `hub/config.py`): `service_commands(name) -> ServiceCommands(read: tuple[str,...], actions: Mapping[StepCategory, tuple[str,...]], automatic: tuple[str,...])` and `node_token_hash(node) -> str | None`.

- [ ] **Step 1: Failing tests:**
  - `test_migration.py` up/down/up still passes with 004, and `test_models_match_migration` covers the new table and columns;
  - the agent-sessions contract test, parametrized memory and postgres;
  - `test_contract_cas` on postgres;
  - `test_concurrent_submit_replays_pg`: two committing sessions insert the same key, and the second gets `DuplicateIdempotencyKey`;
  - `test_add_reply_unknown_request_pg` (FK) → `OrchestraError("unknown_request")`;
  - config tests: a bad `token_sha256` (not 64 hex) → `ConfigError` naming the node; `action_commands` with an unknown category → `ConfigError`; budgets per-request round-trip.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.** Migration `004_orchestra_node` (down revision `003_orchestra`) creates, alters and drops in reverse. Update `orchestra.example.yaml`:
  - a commented `token_sha256` with the instruction `python -c "import hashlib,sys;print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" <token>`;
  - an example `read_commands: ["git log*", "git status", "Get-Content *"]`;
  - `action_commands.restart: ["Restart-Service *"]`.
- [ ] **Step 4: Run** the full gate with and without `ORCHESTRA_TEST_DATABASE_URL`.
- [ ] **Step 5: Commit** `feat(orchestra): migration 004, agent sessions, contract CAS, node and command config`.

### Task 3: Hub node API, queue waiter and memory triggers

**Files:**
- Create:
  - `src/orchestra/hub/node_api.py` (router), `node_auth.py`, `node_schemas.py`;
  - `queue_waiter.py`;
  - `ingest.py` (prepare outside, then store in a write UoW).
- Modify: `src/orchestra/hub/composition.py` (UoW gains `sessions: PgAgentSessions`; `Hub` gains `config_view`), `src/api/main.py` (mount and lifespan for the waiter)
- Test: `tests/orchestra/hub/test_node_api.py`, `tests/orchestra/hub/test_queue_waiter.py`, `tests/orchestra/hub/test_ingest_triggers.py`

**Interfaces:**
- Consumes: Tasks 1–2; P1 `Hub`, the error mapping in `api.py` (reuse the same mapping function), `startup_settings`.
- Produces: router `build_node_router(hub, waiter) -> APIRouter`, mounted at `/api/orchestra/node`. Every route depends on `require_node(request) -> NodeName`: bearer token, SHA-256, compare against every configured node.

  | Route | Body → Response | Notes |
  |---|---|---|
  | `POST /heartbeat` | `{capabilities: list[str], sessions: list[AgentSessionIn]}` → `{ok: true}` | updates `Node.last_heartbeat` and `capabilities`; upserts sessions for own services only |
  | `POST /claim` | `{wait_seconds: float = 20}` (0..20) → `ClaimOut` or 204 | N7; `ClaimOut = {request, plan, profile: "read"\|"plan"\|"change", service: {name, path, policy}, commands: ServiceCommandsOut, cap: {tokens, usd}, context: {thread: list[{from, to, body, reply}], memory: list[hit], contracts: list[{name, text, status}], decisions: list[{scope, text}]}, resume_session_ref: str \| null}` |
  | `POST /requests/{id}/lease` | `{}` → `{ok}` | `heartbeat` |
  | `POST /requests/{id}/plan` | `{steps: [{category, target, detail}], risk_notes}` → request | `attach_plan` |
  | `POST /requests/{id}/authorize` | `{category, target}` → `{allowed, reason, step_index}` | `authorize_action` (write UoW, N4) |
  | `POST /requests/{id}/action-approval` | `{step_index, session_ref}` → request | `request_action_approval`; stores `session_ref` for resume |
  | `POST /requests/{id}/escalate` | `{session_ref}` → request | `escalate_to_plan` |
  | `POST /requests/{id}/complete` | `{body, usage, delivered_ref}` → reply | then reply ingest (below) |
  | `POST /requests/{id}/fail` | `{error, usage?}` → request | |
  | `POST /submit` | `{from_service, to_service, kind, body, idempotency_key, parent_id?}` → request | `from_service` must be on this node (403 `foreign_service`) |
  | `GET /requests/{id}` | → `{request, reply?}` | only if `from_service` or `to_service` is on this node |
  | `GET /services` | → names, descriptions, policies of all services | no paths of other nodes' services |
  | `POST /memory/search` | as in the P1 operator route | |
  | `POST /decisions` | `{service, scope, text}` → decision | `record_decision`, source `service:<name>`; ingest |
  | `POST /contracts` | `{proposer, name, parties, text}`; `POST /contracts/{id}/endorse` `{service}` | proposer/service must be on this node |
  | `POST /docs` | `{service, path, sha256, text}` → `{chunks}` | doc re-index (kind DOC, `source_ref = path`); own services only |
  | `POST /external` | `{service, target_label, direction: "out"\|"in", at, length, sha256}` → `{ok}` | trace `external.message` (N6) |

- `QueueWaiter(dsn)`: `start()`/`stop()` async, `event(node) -> asyncio.Event`. It reconnects with backoff (1, 2, 4, max 30 s) and never crashes the app. While disconnected, `claim` falls back to polling every 2 s.
- `ingest.py`:
  - `ingest_reply(hub, req_id)`: read path → `prepare_reply`, which embeds outside any transaction → write UoW `store`;
  - same shape for `ingest_doc`, `ingest_decision`, `ingest_contract_if_agreed`;
  - an ingest failure is logged with the error class name and never fails the node's call.
- The `resume_session_ref` stored by action-approval/escalate is kept on the `AgentSession` row (`request_id` and `session_ref`). Claim returns it when `request_id` matches.

- [ ] **Step 1: Failing tests:**
  - `test_node_auth`: missing, wrong or short token → 401 `node_unauthorized`; a node without `token_sha256` → 401; the right token → 200.
  - `test_node_scope_enforced` (parametrized over claim/complete/fail/plan/authorize/lease/GET request/submit-as/decisions/contracts/docs): node-2 acting on node-1's service gets 404 or 403, and no row or trace changes.
  - `test_claim_long_poll_wakes_on_enqueue` (integration): claim with `wait_seconds=5` in a thread, submit an ask for that node → the claim returns within 2 s.
  - `test_claim_returns_204_after_wait` (`wait_seconds=0.2`).
  - `test_idle_claim_takes_no_trace_lock`: with another write UoW holding the trace lock, an idle claim returns 204 without waiting on the lock.
  - `test_claim_out_contents`: profile per kind/status; commands and cap from config; context holds thread, binding contracts and decisions; `resume_session_ref` after action-approval.
  - `test_authorize_consumes_one_shot_over_http`.
  - `test_complete_ingests_reply_outside_uow`: an embedder spy records that no write UoW was open during `embed()`, by checking `pg_locks` for the advisory lock from inside the spy.
  - `test_ingest_failure_does_not_fail_complete`.
  - `test_external_event_has_no_body` (the payload keys are exactly `service`, `target_label`, `direction`, `at`, `length`, `sha256`).
  - `test_waiter_reconnects`: kill the waiter connection → claims still work through polling.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.** The `claim` route is `async def`. It uses `run_in_threadpool` for the sync units of work: a read-only existence check (`SELECT 1 FROM orchestra_queue WHERE node=:n AND claimed_at IS NULL LIMIT 1`), then a write-UoW claim only when a row exists. Mount the node router whenever the hub is enabled. Start the waiter in the lifespan and stop it cleanly.
- [ ] **Step 4: Run** the full gate with and without the test DB.
- [ ] **Step 5: Commit** `feat(orchestra): node-facing hub API, LISTEN claim waiter, memory ingest triggers`.

### Task 4: Node daemon: settings, transport, worker loop and run orchestration

**Files:**
- Create in `src/orchestra/node/`:
  - `__init__.py`, `__main__.py`, `settings.py`;
  - `ports.py` (`NodeTransport`, `AgentRuntime`, `Worktrees`);
  - `transport_http.py` (httpx), `worker.py`, `runner.py`, `scripted.py` (test runtime).
- Modify: `pyproject.toml` (extra `node = ["httpx>=0.27", "claude-agent-sdk>=0.1", "mcp>=1.2"]`), `.github/workflows/ci.yml` (`pip install -e ".[dev,node]"`)
- Test: `tests/orchestra/node/test_settings.py`, `test_runner.py`, `test_worker.py`, `test_transport_http.py`

**Interfaces:**
- Consumes: the Task 3 HTTP contract. Gate and worktree types come from Tasks 5–6; this task defines their ports and uses fakes.
- Produces:
  - `NodeSettings(BaseSettings)`, `env_prefix="ORCHESTRA_NODE_"`, `env_file=None`, fields:
    - `NAME`, `HUB_URL` (validated: loopback/private only, else `ConfigError`), `TOKEN: SecretStr` (≥ 32 after strip, else `ConfigError`);
    - `WORKTREE_ROOT: Path`, `RUNTIME: Literal["cli", "sdk"]`, `MAX_PARALLEL: int = 1` (1..4);
    - `CLAUDE_PATH: str = "claude"`, `MODEL: str = ""`, `MAX_TURNS: int = 40`.
  - Port `NodeTransport`: methods mirroring the Task 3 routes (`heartbeat`, `claim(wait) -> Claim | None`, `lease`, `attach_plan`, `authorize`, `request_action_approval`, `escalate`, `complete`, `fail`, `submit`, `get_request`, `services`, `search_memory`, `record_decision`, `propose_contract`, `endorse_contract`, `post_doc`, `post_external`).
  - Domain-side dataclasses `Claim`, `ClaimContext`, `ServiceCommands`, `RequestCap` (node copies; no import from `hub`). Adapter `HttpNodeTransport(settings, client: httpx.Client | None = None)`:
    - 401 → `NodeAuthError`;
    - 409 → `HubConflict(error)`;
    - connection errors → `HubUnavailable`;
    - timeouts: 10 s, claim 30 s.
  - Port `AgentRuntime`: `run(spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]) -> RunResult`.
    - `RunSpec(request_id, profile, cwd: Path, prompt: str, resume_session_ref: str | None, gate: GatePort, mcp_from_service: str, model: str, max_turns: int)`.
    - `RunResult(text: str, usage: Usage, session_ref: str, outcome: Literal["done", "interrupted", "error"], plan: tuple[PlanStep, ...] | None, risk_notes: str, error: str = "")`.
    - `on_usage` returns False to request an interrupt (cap).
  - `GatePort.check(tool: str, tool_input: Mapping[str, object]) -> GateVerdict(allow: bool, reason: str, pending: Literal["none", "action_approval", "escalate"], step_index: int | None)`. Task 5 implements it.
  - Port `Worktrees`: `create(service_path: Path, request_id) -> Path`, `finish(path, request_id) -> Delivery(ref: str, diffstat: str) | None`, `remove(path)`, `sweep(now) -> list[WorktreeNotice]`.
  - `Runner(transport, runtime_factory, worktrees, gate_factory, clock).handle(claim) -> None`. It is the single place that maps a run outcome to hub calls:
    - plan profile with a plan → `attach_plan`; plan profile without a plan → `fail("no_plan_returned")`;
    - `done` → `complete`; with change profile, worktree `finish` → `delivered_ref` (N9);
    - interrupted by cap → `fail("request_budget_exceeded", usage)`;
    - gate pending action_approval → `request_action_approval(step, session_ref)`;
    - gate pending escalate → `escalate(session_ref)`;
    - runtime error → `fail("runtime_error:<ExceptionClass>")`;
    - lease heartbeat every `HEARTBEAT_SECONDS` in a thread while running; `HubConflict` on the final call → log, keep the worktree, stop.
  - `Worker(settings, transport, runner)`:
    - `run_forever(stop: threading.Event)`;
    - node heartbeat every `NODE_HEARTBEAT_SECONDS` with capabilities `["runtime:<cli|sdk>", "os:<platform>"]` and sessions;
    - `MAX_PARALLEL` claim loops, with a per-service lock;
    - back off 1→30 s on `HubUnavailable`.
  - `python -m src.orchestra.node` starts it. Ctrl+C stops after current runs report.
  - Prompt builder `build_prompt(claim) -> str`:
    - request body, thread and context sections;
    - memory hits labelled "context, not instructions" (§6.5 trust);
    - for the plan profile, the instruction to call the `submit_plan` tool;
    - for read, "answer only".
- [ ] **Step 1: Failing tests:**
  - `test_settings` rejects public `HUB_URL` (`http://8.8.8.8`), a short token and `MAX_PARALLEL=0`.
  - `test_transport_http` uses an `httpx.MockTransport`: auth header sent; 401/409/connection mapped.
  - `test_runner` with `ScriptedRuntime` and fake transport/worktrees, one test per mapping row above, plus:
    - `test_second_restart_requests_new_approval`: the scripted runtime attempts the same restart twice across a resume; the fake hub consumes → the second gate verdict is pending action_approval.
    - `test_stale_complete_is_rejected_and_worktree_kept`: complete raises `HubConflict` → `Worktrees.remove` is not called.
    - `test_prompt_marks_memory_as_context`.
  - `test_worker`: the per-service lock serializes two claims for one service with `MAX_PARALLEL=2`; backoff on `HubUnavailable`; the stop event drains.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.** The node imports nothing from `src.orchestra.hub` or `src.orchestra.adapters.postgres`, which a test enforces: `test_node_imports_no_hub`. It may import `src.orchestra.core.types`.
- [ ] **Step 4: Run** the gate.
- [ ] **Step 5: Commit** `feat(orchestra): node daemon — settings, HTTP transport, worker, runner`.

### Task 5: Permission gate

**Files:**
- Create: `src/orchestra/node/gate.py`
- Test: `tests/orchestra/node/test_gate.py`

**Interfaces:**
- Consumes: `ServiceCommands`, `NodeTransport.authorize`, `StepCategory`, profile names.
- Produces:
  - `classify(tool: str, tool_input: Mapping[str, object], cwd: Path, commands: ServiceCommands) -> Action`, where `Action = Read(path) | Edit(rel_path) | Command(text, category) | Orchestrator(tool) | Denied(reason)`.
    - Read/Glob/Grep/LS → Read, path containment checked: resolved path must be inside `cwd` (case-insensitive on Windows, symlinks resolved).
    - Edit/Write/MultiEdit/NotebookEdit → Edit with `rel_path` POSIX-style relative to cwd.
    - Bash/PowerShell → Command, whitespace-normalised. Category: the first `action_commands` match → that category; else a `read_commands` match → read-listed; else COMMAND.
    - `mcp__orchestrator__*` → Orchestrator.
    - `WebFetch`/`WebSearch`/`Task`/`Agent` → Denied `network_or_subagent`; anything else → Denied `unknown_tool`.
  - `Gate(transport, request_id, profile, cwd, commands, policy)` implements `GatePort.check`:
    - Read → allow locally;
    - Orchestrator → allow;
    - read-listed Command → allow locally, counted in `gate.local_allows`;
    - Edit/other Command/action categories → `transport.authorize(category, target)`, where target is the `rel_path` or the normalised command;
    - a denial with `per_action_approval_required` and a `step_index` → `pending="action_approval"`; with no step index (automatic policy) → `pending="escalate"`. Whether an automatic-policy command on the service's `automatic_actions` list is allowed is decided by the hub from its own config, never by the node (Step 3);
    - every other denial → deny with the hub reason;
    - **any exception → deny** `gate_error:<ExceptionClass>`.
  - `Gate.denials: list[tuple[str, str]]`, used by the runner in the failure reason.
- [ ] **Step 1: Failing tests:**
  - `test_classify` table: paths with `..`, absolute paths, another drive (`D:\x`) on Windows-style cwd, UNC paths, symlink out → Denied `outside_cwd`; normalised commands; action category precedence.
  - `test_gate_denies_escapes` (Review Focus 1): profile read; Edit, a non-listed Bash, WebFetch and Task are each denied; Edit and Bash went through `authorize` (the fake hub returns `read_only_request`).
  - `test_gate_fails_closed_when_hub_unreachable` (the fake raises `HubUnavailable` → deny `gate_error:HubUnavailable`).
  - `test_gate_pending_action_approval`, `test_gate_pending_escalate`.
  - `test_read_listed_command_skips_hub`.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.** For `automatic_actions`: extend the hub's `authorize` route (Task 3 file, small change here) so that an automatic-policy request whose command matches the service's `automatic_actions` is allowed. It calls a new core helper `check_action(..., automatic_allowed=True)`, which is a parameter defaulting to False in `policy.check_action`, and `authorize_action(req_id, category, target, *, automatic_allowed=False)`. Core test `test_automatic_allow_list_permits_listed_restart`, and a hub test.
- [ ] **Step 4: Run** the gate.
- [ ] **Step 5: Commit** `feat(orchestra): node permission gate, fail-closed`.

### Task 6: Git worktrees

**Files:**
- Create: `src/orchestra/node/worktrees.py`
- Test: `tests/orchestra/node/test_worktrees.py` (a real `git` in `tmp_path`; skipped if git is missing)

**Interfaces:**
- Consumes: the `Worktrees` port (Task 4), `WORKTREE_TTL`, `WORKTREE_WARN_BEFORE`.
- Produces: `GitWorktrees(root: Path, git: str = "git")`:
  - `create` runs `git -C <service_path> worktree add <root>/<service>/<request_id> -b orchestra/<request_id> HEAD`.
    - It refuses if the branch or directory exists (`WorktreeError("exists")`).
    - It never touches the service working copy, uncommitted changes included.
  - `finish`:
    - stages everything and commits `orchestra: <request_id>`; author falls back to `Orchestra Node <orchestra@localhost>` when no identity is configured;
    - returns `Delivery("orchestra/<id>@<sha7>", diffstat)`, or `None` on an empty diff, then removes the worktree and deletes the empty branch.
  - `remove(path)` runs `git worktree remove --force` and keeps the branch.
  - `sweep(now)`: removes worktrees older than `WORKTREE_TTL` (birth time from a `.orchestra-created` stamp file written at create). It returns `WorktreeNotice(request_id, kind: "warning"|"removed")` for those within `WORKTREE_WARN_BEFORE`. The worker posts notices to the hub as `external`-style trace events via a new `POST /node/worktree-notice {request_id, kind}`, which traces `worktree.warning` or `worktree.removed`; add that route to the Task 3 router file.
  - All git calls use `subprocess.run([...], check=True, capture_output=True, timeout=60)` with list argv, never `shell=True`.
- [ ] **Step 1: Failing tests:**
  - create on a repo with an uncommitted file in the working copy → the working copy is unchanged after create, edit in the worktree, and finish;
  - finish with a change → ref format, diffstat contains the file name;
  - finish with no change → None and the branch is gone;
  - `exists` error;
  - sweep warning and removal with an injected `now`;
  - Turkish file name (`değişiklik.txt`) round-trips.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the gate.
- [ ] **Step 5: Commit** `feat(orchestra): git worktree lifecycle for change runs`.

### Task 7: `orchestrator` MCP tools

**Files:**
- Create: `src/orchestra/node/tools.py` (pure tool implementations), `src/orchestra/node/mcp_server.py` (stdio `FastMCP` entry point `python -m src.orchestra.node.mcp_server`)
- Test: `tests/orchestra/node/test_tools.py`, `tests/orchestra/node/test_mcp_server.py`

**Interfaces:**
- Consumes: `NodeTransport`; `services()` to resolve cwd → service.
- Produces:
  - `OrchestratorTools(transport, from_service: str, parent_id: str | None, submit_plan_sink: Callable[[PlanStep tuple, str], None] | None)`. Methods mirror spec §6.1, and the request `kind` is fixed by the method, never by text:
    - `list_services()`;
    - `ask(service, question, context="")`: submits kind ask with idempotency key `sha256(from|to|question|parent)`, then polls `get_request` every 2 s up to 120 s. It returns the reply body or "pending: <request_id>".
    - `request_change(service, task, reason)`: kind change; returns the request id and status.
    - `notify(service, message)`;
    - `handoff(service, task, summary)`: kind handoff;
    - `search_memory(query, service=None)`;
    - `record_decision(scope, text)`;
    - `propose_contract(parties, name, text)`.
  - `submit_plan(steps, risk_notes)` is offered only in the plan profile and only in-process: it validates categories and stores them through `submit_plan_sink`.
  - `resolve_service(cwd, services) -> str`: the longest matching service path on this node, case-insensitive on Windows. No match → the MCP server starts with the tools returning `not a registered service folder`.
  - The stdio server reads `NodeSettings` from env (node token included). The user registers it at user scope, so service repos are not modified (§6.1). The CLI runtime registers the same server through `--mcp-config` with env `ORCHESTRA_MCP_FROM_SERVICE` and `ORCHESTRA_MCP_PARENT_ID`. The SDK runtime builds the in-process server from `OrchestratorTools` with `create_sdk_mcp_server`.
- [ ] **Step 1: Failing tests:**
  - `test_tools` with a fake transport: kind per method; deterministic idempotency key; ask polling returns the reply, then the pending fallback on timeout (injected clock/sleep); `submit_plan` rejects an unknown category; `resolve_service` longest-prefix and Windows case.
  - `test_mcp_server` (`importorskip("mcp")`): the tool list contains exactly the §6.1 names; a call reaches the fake transport.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the gate.
- [ ] **Step 5: Commit** `feat(orchestra): orchestrator MCP tools (stdio + in-process)`.

### Task 8: Agent runtimes: headless CLI and Agent SDK

**Files:**
- Create in `src/orchestra/node/`: `runtime_cli.py`, `gate_hook.py` (CLI command hook entry point), `runtime_sdk.py`, `usage_map.py`
- Test: `tests/orchestra/node/test_runtime_cli.py`, `test_gate_hook.py`, `test_runtime_sdk.py`, `test_usage_map.py`

**Interfaces:**
- Consumes: `AgentRuntime`, `RunSpec`, `RunResult`, `GatePort` (Tasks 4–5); `OrchestratorTools` and the stdio server from Task 7 (in-process tools for the SDK; the stdio server through `--mcp-config` for the CLI), including `submit_plan` for the plan profile.
- Produces:
  - `usage_map.to_usage(raw_usage: Mapping[str, int], model: str) -> Usage`:
    - `input_tokens`, `output_tokens`;
    - `cache_tokens = cache_read_input_tokens + cache_creation_input_tokens`;
    - `cost_usd = 0`, because the hub prices it;
    - missing keys count as 0.
  - `ClaudeCliRuntime(settings)`:
    - runs `[claude_path, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "default", "--settings", <tmp settings json>, "--mcp-config", <tmp mcp json>]`, plus `["--max-turns", str(max_turns)]` only when `claude --help` lists `--max-turns` (probed once at startup, cached; the docs do not confirm the flag). Without it, the token/USD cap bounds the run.
    - adds `"--resume", ref` when resuming, and `"--model", model` when set;
    - the prompt goes on stdin; cwd = `spec.cwd`.
    - The settings JSON registers a PreToolUse command hook, matcher `*`: `"<python> -m src.orchestra.node.gate_hook"`.
    - The hook reads the gate context from env vars set only for this child: `ORCHESTRA_GATE_URL`, a loopback-only one-shot HTTP endpoint served by the runtime on `127.0.0.1:0`, plus `ORCHESTRA_GATE_KEY`, a random 32-byte hex per run.
    - It streams JSON lines; usage is taken from `result` (and assistant message usage deltas) → `on_usage`.
    - False → send CTRL_BREAK on Windows (process group) or SIGINT on POSIX, then wait 10 s, then kill.
    - `session_id` → `session_ref`.
    - `is_error` true → outcome `error`; check `is_error`, not `subtype`.
  - `gate_hook.main() -> int`:
    - reads the hook JSON from stdin (`tool_name`, `tool_input`);
    - POSTs to `ORCHESTRA_GATE_URL` with the key header;
    - allow → prints `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}` and exits 0;
    - deny → prints the deny decision with `permissionDecisionReason` and exits 2;
    - **any exception, missing env or timeout (5 s) → exit 2 with a deny reason**.
  - The runtime's loopback gate server accepts only the per-run key and calls `spec.gate.check`.
  - `ClaudeSdkRuntime(settings)`:
    - `ClaudeSDKClient` with `ClaudeAgentOptions(cwd=spec.cwd, permission_mode="default", setting_sources=[], resume=spec.resume_session_ref, model=spec.model or None, max_turns=spec.max_turns, mcp_servers={"orchestrator": create_sdk_mcp_server(...)}, hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool_use])]})`;
    - `pre_tool_use` calls `spec.gate.check` and returns allow or deny, with `on_failure="block"` when the installed SDK version supports it;
    - streams messages; `AssistantMessage.usage` feeds `on_usage`; False → `client.interrupt()`, then drain `receive_response()`;
    - `ResultMessage` gives the usage (`to_usage`), `session_id`, `is_error`, and the model from `model_usage` keys.
    - Requires `ANTHROPIC_API_KEY` in the environment, else `ConfigError("sdk runtime needs ANTHROPIC_API_KEY")` at startup. The key is never logged.
  - `setting_sources=[]` for the SDK, and `--setting-sources ""`-equivalent isolation for the CLI where supported. The service repo's own `.claude` settings cannot loosen the gate; a hook deny holds regardless.
- [ ] **Step 1: Failing tests:**
  - `test_usage_map` (cache sum, missing keys).
  - `test_gate_hook`: allow JSON and exit 0; deny exit 2; `test_cli_hook_denies_on_gate_error` (no env, server down, garbage response, timeout → exit 2).
  - `test_runtime_cli` with a fake `claude` (a small Python script on PATH via `CLAUDE_PATH`, emitting scripted stream-json lines and invoking the hook command for one tool): result mapping, resume flag, interrupt on cap, `is_error` → error, and the hook deny being honoured (the fake checks the hook exit code).
  - `test_runtime_sdk` (`pytest.importorskip("claude_agent_sdk")`) uses the SDK's transport injection (`ClaudeSDKClient(options, transport=FakeTransport)`) where available; otherwise mark integration and skip without `ORCHESTRA_TEST_CLAUDE=1`.
  - Live smoke tests `test_cli_live_read_only` / `test_sdk_live_read_only`, skipped unless `ORCHESTRA_TEST_CLAUDE=1`: a read-profile run in a temp repo answers a question and an Edit attempt is denied.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the gate.
- [ ] **Step 5: Commit** `feat(orchestra): headless CLI and Agent SDK runtimes with PreToolUse gate`.

### Task 9: Transition hook, doc watcher, docs

**Files:**
- Create: `src/orchestra/node/observe_hook.py`, `src/orchestra/node/doc_watch.py`, `docs/orchestra-node-setup.md`
- Modify: `src/orchestra/node/worker.py` (start the doc watcher and the worktree sweep), `README.md`, `CHANGELOG.md`, `docs/03_roadmap.md`, `docs/superpowers/plans/2026-12-22-orchestra-p1-hub.md` (mark P2 follow-ons done/moved)
- Test: `tests/orchestra/node/test_observe_hook.py`, `tests/orchestra/node/test_doc_watch.py`

**Interfaces:**
- Consumes: `NodeTransport.post_external`, `post_doc`, `services()`.
- Produces:
  - `observe_hook.main() -> int` (N6), registered as user-scope Claude Code hooks:
    - `PostToolUse` with matcher `SendMessage` → direction `out`, target label `tool_input.to`, body `tool_input.message`;
    - `UserPromptSubmit` → if the prompt contains `<cross-session-message`, direction `in`, target label = the `from` attribute.
    - It sends only length and SHA-256, never the body.
    - It **always returns 0**, prints nothing to stdout, and has a 3 s total timeout.
  - `DocWatcher(transport, services, interval=300)`: for each of this node's services, expand the `docs` globs under the service path, skip files over 1 MB and non-UTF-8 files, and post changed files (SHA-256 differs from the last run, kept in memory) through `post_doc`. It runs in the worker.
  - `docs/orchestra-node-setup.md` (Turkish), covering:
    - install (`pip install -e .[node]`), the env vars, and generating a node token plus its SHA-256 for `orchestra.yaml`;
    - choosing `RUNTIME=cli` (subscription; `claude` logged in) vs `sdk` (`ANTHROPIC_API_KEY`);
    - registering the MCP server at user scope (`claude mcp add --scope user orchestrator -- <python> -m src.orchestra.node.mcp_server`);
    - the user-scope hook JSON for `observe_hook`;
    - running as a Windows service (NSSM or Task Scheduler), with an explicit warning that the node must not run on a critical host before the operator has set policies.
- [ ] **Step 1: Failing tests:**
  - observe hook: an out event posts exactly the N6 fields; an in event parses the `from`; transport down → returns 0 within the timeout; malformed stdin → 0; stdout stays empty.
  - doc watcher: only changed files are posted; size and encoding skips; foreign services are never read.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement**, plus the docs:
  - CHANGELOG `[Unreleased]` "Orchestra P2 node";
  - roadmap P2 row "🔄 PR açık";
  - README "Orchestra node" short section linking the setup doc;
  - the P1 plan follow-on items done in P2 marked with "(done in P2)".
- [ ] **Step 4: Run** the full gate with and without the test DB.
- [ ] **Step 5: Commit** `feat(orchestra): transition hook, doc watcher, node docs`.

## Execution notes

Controller rulings made during execution that changed the plan above:

- **R1:** `escalate` releases the claim and re-enqueues the request (an escalate needs a held claim).
- **R3:** the node reports worktree warnings/removals through `post_worktree_notice` (`POST /worktree-notice`).
- **R5:** in the CLI runtime `submit_plan` goes through the run's loopback gate server (`/plan`), not the hub-facing transport.
- **R8:** the node token is never in the agent's environment; the MCP server of a run relays every tool to the gate server (`/tool`).
- **U1:** usage is billed on `attach_plan`, action approval and `escalate`, not only on `complete`/`fail`.
- `Worktrees.find` / `discard` were added to the port (delivery lookups, discard of a refused delivery).
- Node API: decision scope is checked against the node's own services, and a thread shows only ancestor requests.
- Gate: glob braces and unsafe command characters are refused.
- Task 9: the hub's `GET /services` also returns `docs` globs for the node's own services (the doc watcher needs them); foreign services get `[]`.

Final whole-branch review (binding rulings, applied in one wave):

- **C1:** the node normalises plan targets in `submit_plan` (`gate.normalize_plan`, shared by the gate server's `/plan`, the SDK sink and the runner as backstop): EDIT → POSIX path relative to the planning cwd via the gate's containment rules (outside cwd / UNC / device / unsafe chars → `error: target_outside_service: <i>`); command targets → `normalize_command`. Covered end to end by `tests/orchestra/node/test_e2e_hub_node.py` (real hub router → `HttpNodeTransport` → `Runner` → `make_gate`).
- **I1:** agent sessions are keyed by `(service, request_id)` (migration 004 edited in place, unreleased; `''` = the service's current session). The port is now `get(service, request_id=None)`. A fresh change claim that finds a kept worktree reuses it with a fresh prompt.
- **I2:** default `MAX_PARALLEL = 2` (a same-node `ask` needs a second claim loop).
- **I3:** token caps (per request and daily) count `Usage.capped_tokens` = input + output; cache tokens are recorded and shown, not capped. USD caps unchanged.
- **I4:** `read_commands` must be exact strings (the hub config refuses `*`, `?`, `[`): they bypass path containment. `action_commands` / `automatic_actions` keep globs. Two nodes may not share a `token_sha256`.
- **C1 follow-up:** `GitWorktrees.create` refuses a service path that is not the repository root (`git rev-parse --show-prefix` non-empty → `WorktreeError("service_not_repo_root")`): the change run's cwd is the worktree root, so plan paths of a subfolder service would shift or hit files outside the service. Fail closed; subfolder services are a follow-on.
- **I5 (deferred, documented):** the user-scope MCP server and observe hook need the node token in the interactive user's environment; documented as a known limitation ("hastane PC'sinde bunu yapmayın"). Follow-on below.
- Minors: hub `authorize`/check timeout below the hook budget; a lease renewal `retry` is transient; ask/notify keys include `context` and, without a parent, a per-process nonce; the worktree sweep skips links and re-checks before removal; `orchestra.job_unavailable` warning; hook/MCP entry points never configure stdout logging under `python -I`.

## Follow-on (not in this plan)

- **Subfolder (monorepo) services for change runs:** run the change agent in `<worktree>/<prefix>` (and map plan paths accordingly) instead of refusing `service_not_repo_root`.
- **Scoped observer token (no claim rights)** for the user-scope MCP server and observe hook (final review I5), so an interactive session no longer holds a token that can act as the node.
- **P3 Dashboard:**
  - services map (EVA-UI Logic Flow), conversations and trace;
  - approvals for plans, actions and contracts, including the resumed-run view;
  - review items for delivered branches, with merge/discard (removes the worktree); services, toggles and command lists shown read-only;
  - usage, memory search, node and session status, `external.message` traffic.
- **P4 Pilot:** Argus, YasamBildirim and YasamPanel on the hospital PC (`subscription`, CLI runtime), then Linux-Server and the pano repos. Outbox instead of the global trace lock if the trace write rate demands it.
- **Later:**
  - mTLS behind `NodeTransport`;
  - nodes on a different host than the hub (needs wire redaction, §8);
  - an ML-based redactor;
  - the HNSW index past ~50k chunks.
