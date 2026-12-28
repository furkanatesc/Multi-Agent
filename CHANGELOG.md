# Changelog

All notable changes to the **Multi-Agent Mobile App Development System** are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
This file is updated at every **sprint & PR closure**.

---

## [Unreleased]

#### Added (Orchestra P2 node)

- Core contract for P2: one-shot per-action approvals, `escalate_to_plan`, per-request token/USD caps (R2 of the P1 plan), agent sessions and `prepare`/`store` memory ingest; contract updates use optimistic concurrency (`row_version`); `PgRequests.add` maps the idempotency unique index to `DuplicateIdempotencyKey` and `add_reply` tells duplicate (23505) from unknown request (23503). Migration `004_orchestra_node` (agent sessions, node capabilities, contract `row_version`).
- Config: `NodeCfg.token_sha256` (the hub stores only the token's SHA-256), per-service `read_commands`, `action_commands` (restart/deploy/send) and `automatic_actions`, per-request caps in `BudgetCfg`.
- Node-facing hub API under `/api/orchestra/node` (bearer token per node, scoped to the node's own services): heartbeat, long-poll `claim` (LISTEN `orchestra_queue` through `QueueWaiter`, polling fallback), lease, plan, authorize, action-approval, escalate, complete, fail, submit, request/service/memory reads, decisions, contracts, `/docs`, `/external` and `/worktree-notice`. `GET /services` also returns the `docs` globs for the node's own services (never for foreign ones). Memory ingest runs outside the write unit of work and a failed ingest never fails the node's call.
- Node daemon `python -m src.orchestra.node` (`ORCHESTRA_NODE_*`, extra `[node]`): settings that fail closed (private-LAN hub URL, token length), `HttpNodeTransport` (only a 409 `{"error": "retry"}` is retried, up to twice; `authorize` has a 4 s total budget below the 5 s hook budget and discards a late verdict), a worker (heartbeat, `MAX_PARALLEL` claim loops, per-service lock, lease keeper, backoff), and a runner that plans, escalates, requests one-shot action approval and reports usage.
- Permission gate (PreToolUse, fail-closed): per-service `read_commands` / `action_commands` globs, no unsafe shell characters, glob braces and UNC paths refused; the loopback gate server and the MCP tool relay run per run.
- Git worktrees for `change` runs with a trust model: trusted git dir, tamper checks, gitlinks and any link/junction in the tree refuse delivery, `find`/`discard`, a stamped lifecycle and an hourly sweep that warns and removes stale worktrees (`post_worktree_notice`).
- `orchestrator` MCP tools (`ask`, `notify`, `request_change`, `handoff`, `search_memory`, `record_decision`, `propose_contract`, `submit_plan`) in stdio and in-process form; in a node run they are relayed to the node's gate server, so the node token is never in the agent's environment.
- Agent runtimes: headless Claude Code CLI (subscription; Windows Job Object, bounded drain, hook preflight, required flags `--setting-sources` / `--strict-mcp-config` checked at startup) and Agent SDK (API key). The node scrubs `ORCHESTRA_NODE_TOKEN` (and for `cli` the Anthropic keys) from its own environment after loading settings.
- Observe hook (`observe_hook.py`, user scope, N6): reports `SendMessage` and `<cross-session-message>` traffic as metadata only (service, target label, direction, time, length, SHA-256), never the body; always exits 0, silent, 3 s budget.
- Doc watcher: posts changed docs of the node's own services (globs under the service path, no links, no `.git`, at most 1 MB, UTF-8, every 300 s) to the hub memory; runs in the worker next to the worktree sweep.
- Docs: `docs/orchestra-node-setup.md` (Turkish): install, env vars, token and its SHA-256, `cli` vs `sdk`, MCP and hook registration, Windows service, and the security notes (separate OS user on critical hosts, exact `read_commands`, `automatic` policy and worktree link limitations).

#### Fixed (Orchestra P2 node — final whole-branch review)

- Approved plans no longer deny every planned edit: `submit_plan` (gate server `/plan`, SDK sink, runner backstop; one shared `gate.normalize_plan`) turns EDIT targets into POSIX paths relative to the planning cwd with the gate's own containment rules and normalises command targets; a target outside the service, a UNC/device path or unsafe characters rejects the plan (`error: target_outside_service: <i>`). The prompt and tool descriptions ask for repo-relative paths and commands exactly as run. End-to-end test: real hub router → `HttpNodeTransport` → `Runner` → `make_gate`.
- A second pending action approval on the same service now resumes too: agent sessions are keyed by `(service, request_id)` (migration `004` edited in place; it was unreleased). A fresh change claim that finds a kept worktree for its request reuses it with a fresh prompt.
- `GitWorktrees.create` refuses a service that is not its repository's root (`git rev-parse --show-prefix` non-empty → `service_not_repo_root`), before creating anything.
- Default `ORCHESTRA_NODE_MAX_PARALLEL` is 2, so a same-node `ask` can be answered mid-run.
- Token caps (per request and daily) count input + output tokens only (`Usage.capped_tokens`); cache tokens are still recorded and shown. USD caps unchanged.
- `read_commands` must be exact strings (the hub refuses `*`, `?`, `[`): they bypass path containment. The example lists exact commands. Two nodes sharing a `token_sha256` are a `ConfigError`.
- Lease renewal treats a 409 `retry` as transient; ask/notify idempotency keys include the full body (context too) and, without a parent, a per-process nonce; the worktree sweep never follows links planted in the root and re-checks the path before removal; `orchestra.job_unavailable` is logged when the Job Object cannot be used; the observe hook silences logging/stdout before its lazy imports, and the hook/MCP entry points are tested not to import the app's logging under `python -I`.
- Setup doc: dashboard references marked as P3, only the absolute `mcp_entry.py` MCP registration, the NSSM example no longer puts the token on the command line, plan runs see the uncommitted working copy while change runs start from `HEAD`, `MAX_PARALLEL` rationale, token-cap semantics, exact `read_commands`.

#### Fixed (Orchestra P2 node — CI on Linux / Python 3.11)

- Security: on POSIX the group SIGINT of an interrupt killed the `/bin/sh` that wrapped the PreToolUse hook (dash forks rather than execs), so the hook command exited -2, which Claude Code treats as non-blocking: the tool call in flight would have run ungated. The POSIX hook command is now `trap '' INT; exec "<python>" -I "<gate_hook.py>"` (no shell left to kill; the interpreter starts with SIGINT ignored, which CPython keeps), `gate_hook.py` ignores SIGINT/SIGBREAK as its first statements, and the runtime seals the gate server before it interrupts: from then on every `/check`, and an allow still being decided, is denied `run_interrupted` (listed as `<tool>:run_interrupted` in the failure reason), such a run is never `done`, and a successful tool result after the stop for a call the gate never allowed ends the run `error: gate_bypassed`. The Windows hook command is unchanged.
- Gate: a backslash is a path separator on every OS (on POSIX it was a filename character, so `..\a.py` named a file inside cwd); Edit/Read/Glob/Grep/LS containment and `normalize_plan` share the one rule.
- Tests: OS-neutral service paths in the runner tests; the hub/node end-to-end test runs the hub in a real uvicorn server on loopback and gives `HttpNodeTransport` a plain `httpx.Client` (newer Starlette builds `TestClient` on `httpx2`).

#### Known limitations (Orchestra P2 node)

- Under the `automatic` policy a reworded restart/deploy/send command that matches no `action_commands` glob runs as a plain command (P0 design); use `approved` where that matters.
- A worktree containing links/junctions (e.g. pnpm/npm `node_modules`) refuses delivery.
- The user-scope MCP server and observe hook need the node token in the interactive user's environment: any session of that user can act as the node. Do not set this up on the hospital PC; a scoped observer token (no claim rights) is planned for P3.
- Verified 2026-12-28 with the `[node]` extra installed (mcp 2.4.1, claude-agent-sdk 0.2.205): a real stdio MCP client lists the right tools per profile, and one live `claude -p` read-only run passed on Windows (hook fired, edit denied, file unchanged). Not yet exercised live: the Agent SDK runtime (needs an API key), CTRL_BREAK interrupt + `--resume` against the real CLI.
- `mcp` 2.x renamed `FastMCP` to `MCPServer`; the node supports both.
- Rejecting an action approval (R2) rejects the whole request.
- Change runs need the service `path` to be a git repository root: a service in a subfolder of a repository is refused at worktree creation (`service_not_repo_root`), because the worktree's cwd is the repository root while planning ran in the subfolder. Subfolder services are a P3 follow-on.
- A hub allow that arrives after the node's 4 s `authorize` budget is discarded (the agent is denied), but it may already have consumed a one-shot action approval; the operator then re-approves.
- Migration `004_orchestra_node` was edited in place before release: a database already at 004 needs `alembic downgrade 003_orchestra` and then `alembic upgrade head`.
- NSSM: a later `nssm set … AppEnvironmentExtra` replaces the whole environment list, including the token.
- POSIX: a SIGINT that reaches the hook's `/bin/sh` in the instant before it runs `trap` still kills that shell (exit -2, non-blocking). The gate server is already sealed by then, so the gate never allows that call; if the tool still runs, its successful result ends the run `gate_bypassed`, but the tool will already have run once. The POSIX path has been exercised on Linux CI only, not against a live `claude` on Linux.

#### Added (Orchestra P1 hub)

- Core contract changes: every approval records its `operator`; a separate `ApprovalStore` port; idempotency keys scoped per sender; `ConcurrentUpdate` (`concurrent_update`); queue leases (`QUEUE_LEASE = 10 min`) with `heartbeat`, and a lease that runs out fails the request with `lease_expired` instead of re-running it.
- Shared memory: `MemoryService` (redact, chunk 1000/150, embed, store, search with `k = 5` by default), a rule-based Turkish PII `RuleRedactor` (TCKN, phone, e-mail, IBAN and configured names) that always runs before a memory write, `memory: exclude` services are never stored, and `forget_service` purges a service.
- Postgres schema: migration `003_orchestra` (`orchestra_*` tables, `CREATE EXTENSION vector`, `vector(384)`); the compose image is now `pgvector/pgvector:pg16` and the host port can move with `POSTGRES_PORT`.
- Postgres adapters for every port, passing the same contract tests as the in-memory ones: requests with optimistic concurrency (`version` column), a `FOR UPDATE SKIP LOCKED` queue with exact FIFO and leases, a pgvector memory store, the trace (`NOTIFY orchestra_trace`) and the usage ledger.
- Hub composition root: `orchestra.yaml` (nodes, services, budgets, prices, redaction; see `orchestra.example.yaml`) validated at startup (`ConfigError` names the bad field), `HubSettings` (`ORCHESTRA_*`), seeding that never overwrites dashboard toggles, one unit of work per call, a sweeper (expire overdue, fail stalled) and a local multilingual embedder (`fastembed`, extra `[embed]`).
- Operator and dashboard API at `/api/orchestra`, mounted only when `ORCHESTRA_ENABLED=true`: services (PATCH policy/memory, traced as `service.updated`; switching memory to `exclude` purges it), nodes, requests (filters, detail with plan, reply, approvals and trace), request decision and cancel, contracts and their decision, decisions, usage per service/day and per pair, memory search (`POST /memory/search` with a JSON body `{q, service?, kind?, k}`, so the raw query never appears in a URL or access log; the echoed query is redacted) and an overview (tiles, 24 h edges, services by node, including services on an unregistered node as `status: unknown`). The sweeper runs every `ORCHESTRA_SWEEP_SECONDS` for the app's lifetime.
- Security: every route needs `Authorization: Bearer <ORCHESTRA_OPERATOR_TOKEN>` (constant-time compare); an empty token fails closed with 503 `operator_token_not_configured`. The operator on approvals is always `ORCHESTRA_OPERATOR_NAME`; request bodies forbid unknown fields, so a body `operator` is a 422. Unknown request/contract/service → 404; invalid transitions and lost updates → 409. Startup fails closed with `ConfigError` on a blank `ORCHESTRA_OPERATOR_NAME` (when enabled) and on any malformed `ORCHESTRA_*` variable, even with the hub off; the message names the variable.
- `WS /api/orchestra/stream`: first frame `{"type":"auth","token":…}` within 5 s (else close 4401, before any event; 4503 with no token configured), then `{"type":"subscribe","after_seq":…}` and trace events in `seq` order, polled every `ORCHESTRA_WS_POLL_SECONDS` (binary, non-JSON or wrongly shaped frames close with 4401 before auth and 4400 after it). Trace writers take a transaction-scoped advisory lock, so commit order equals `seq` order: reconnecting with the last seen `seq` misses nothing and repeats nothing, even with concurrent writers.
- Final review fixes (hub hardening):
  - One lock order for writers: `Hub.unit_of_work()` is the write path and takes the trace advisory lock before any row lock, so a sweep and an operator decision can no longer deadlock (previously a 500). The new `Hub.read_only()` (`SET TRANSACTION READ ONLY`, no lock) serves every GET, memory search and the WebSocket poll, so they never queue behind writers. Hub transactions set `lock_timeout = 5s`; a deadlock, serialization failure or lock timeout in a route answers 409 `{"error": "retry"}` after the rollback, and the sweeper logs it as `orchestra.sweep_db_error` with the error class only.
  - No request bodies in logs: the hub has its own engine with `hide_parameters=True` (the app's default engine is unchanged), `update` never re-sends `body`, and a database error in the sweep is a warning without the exception text.
  - `PATCH /services/{name}` reads the row `FOR UPDATE` and updates only the given toggle, so concurrent policy and memory changes both hold.
  - `decide`/`cancel` expire only their own request when it is overdue; the global pass is the sweeper's.
  - `ORCHESTRA_OPERATOR_TOKEN` is stripped (whitespace-only counts as not configured: 503/4503); an enabled hub refuses to start with a set token shorter than 16 characters.
  - Memory: a contract is stored for no party if any party is `memory: exclude` (the same rule as replies). The redactor also catches an IBAN glued to a word or digit, `TR 33 …` with a space and `0090` phone prefixes.
  - `orchestra.yaml` rejects anchors, aliases and merge keys with a `ConfigError` naming the line; a deeply nested WebSocket frame is a bad frame (4401/4400) instead of a server error.
- Orchestra integration tests use only `ORCHESTRA_TEST_DATABASE_URL` (a disposable database: the harness truncates and downgrades it) and skip without it.

#### Added (Orchestra P0 — cross-service orchestration core)

- New `src/orchestra/` package: a pure, stdlib-only core (enforced by a purity test) for orchestrating agents across services, with in-memory adapters for tests. No hub, node or UI yet (those are P1–P3).
- Domain and lifecycle: frozen domain types, the request state machine (`lifecycle.transition`), idempotent submission, chain-depth limit and approval deadlines with expiry.
- Plan-scoped approvals: policy (`automatic` / `approved`), plan approval, and per-action approval for restart/deploy/send steps. `check_action` fails closed.
- Budgets: price table, per-service daily budget check by billing mode, and a usage ledger.
- Operator and runtime hooks: `OrchestrationService.cancel` (operator cancels a queued, planning or awaiting request; recorded and traced) and `authorize_action` (checks an action against the stored request and traces `action.allowed` / `action.denied`). Enum inputs fail closed (`unknown_policy`, `unknown_verdict`), a reused idempotency key with different content raises `idempotency_conflict`, budget days are UTC, and planning pick-up is traced (`request.planning`).
- Contracts and decisions: `KnowledgeService` (delegated from `OrchestrationService`) with versioned contracts. Party endorsement never makes a contract binding; only operator approval does, and it supersedes earlier agreed versions. A decision log and a trace event for every change.
- In-memory adapters: registry, requests, queue, trace, knowledge, usage ledger, approval channel, fixed clock and sequential ids.

#### Changed (Sprint 9 — PR-B — dashboard migrated to React 19 + EVA-UI)

- `frontend/` moved from Vue 3 + Pinia + Tailwind 3 to React 19 + Zustand + the EVA-UI kit (shadcn registry `@eva`, theme `modern`), installed under `frontend/src/components/evangelion/` with `components.json` and an `@/` path alias. Behaviour is unchanged: same REST calls, same run-stream events, both HITL gates (approve/reject), keyless demo mode. No backend change.
- Build is now `tsc -b && vite build` (Vite 8 + `@vitejs/plugin-react`); Vue toolchain and Tailwind/PostCSS removed. CI comment updated.
- `stores/projects.ts` is a Zustand store; `composables/useWebSocket.ts` became `hooks/useRunStream.ts` (same reconnect/replay logic, now driven by a `useRunStream` hook).
- Agent graph uses EVA Logic Flow plus per-node Status Plates; HITL uses the EVA alert, Alert Dialog confirm and Alert Flash on a new gate; metrics use Stat Tile and Meter (d3 kept only for the cost sparkline).
- The kit's `next/font` module was replaced by a Google Fonts link plus CSS variables (`fonts.css`); the WebGPU post-processing (`eva-post`) is intentionally not installed.

#### Added (Sprint 9 — PR-B — dashboard profile picker)

- Profile-first project form: an EVA Segmented Control built from `GET /api/profiles` (no hard-coded list), then a platform Select filtered to that profile with `Let Architect choose` as the default (sent as `platform: null`; resets when the profile changes), then prompt, demo toggle and Build. `POST /api/projects` now sends `{prompt, profile, platform}`.
- The run list shows a profile tag per run (`RunSummary.profile`).
- Page background no longer uses the system `Canvas` colour; the EVA shell paints `--eu-bg`.

#### Added (Sprint 9 — PR-A — TargetProfile core)

- `src/profiles/` package with 4 profiles (mobile / web / desktop / cli) plus a registry.
- `docker/Dockerfile.python` (`mobile-agent-python` image).
- `GET /api/profiles`.
- `profile` on `POST /api/projects`, run summaries and snapshots, CLI `--profile`, and DB `projects.profile` (migration `002_project_profile`; column only, not yet written — no code persists Project rows yet).
- Profile-templated prompts (`{{placeholder}}`) and a profile-aware Architect (a foreign or unknown platform is coerced to the profile default with a logged warning, before the folder-structure backfill).
- Per-profile inner-loop and coverage toolchains (including a pytest-cov parser).
- Per-profile security catalogs (OWASP Mobile 2024 / OWASP Top 10 2021 / CWE Top 25 subset) with runtime-validated categories.
- Python dependency audit (`requirements*.txt`, `pyproject.toml`; a `pyproject.toml` without a `[project]` table is reported as not audited).
- Per-profile demo runs (`build_demo_graph(profile=...)`; `POST /api/projects?mode=demo` honours `profile`).

#### Changed

- `SecurityFinding.owasp_id` renamed to `category_id`. The input alias `owasp_id` is still accepted. The mobile security system prompt is unchanged and still names `owasp_id`, while the user-message JSON schema now shows `category_id` (enumerating the catalog's ids). Report findings gain a `catalog` field stamped by the agent; it is not part of the LLM-facing scan schema, and a stray `catalog` key from the model is ignored.
- `PlatformSpec.test_kinds` is typed against a single `TestKindId` literal that the Test Generator's `TestKind` aliases (drift-guarded in tests).
- The demo run's security message now names the catalog (e.g. "demo scan (OWASP Mobile 2024)"), including for mobile.
- Mobile Architect: the user-message ADR JSON schema now lists all 7 platforms in `tech_stack.platform` (the global `Platform` union) with the new description "Target platform (must be one of the selected profile's platforms)."
- Mobile Architect (accepted parity exception): a platform outside the profile or outside the `Platform` literal (e.g. `"react"`) used to fail the run with `AgentOutputError`; it is now coerced to `react-native` with a logged warning.
- Mobile behaviour is otherwise unchanged (byte-identical system prompts, same toolchains and scores).
- Tech-debt sweep: shared `JS_TOOLCHAIN` moved to `src/profiles/toolchains.py`; `docker/Dockerfile.python` tools pinned; `RunRecord.profile` typed `ProfileId`; per-profile prompt vars are immutable and the prompt cache key includes them; `{{test_kind_union}}` placeholder removes `widget` from non-mobile test-generator prompts; `select_tech_stack` coerces unknown platforms like the ADR path; `_layout_for` raises a clear `ValueError`; the Python dependency audit treats `==1.*` as unpinned.

#### Notes

- The alembic round trip was not run locally (Docker down); CI runs `alembic upgrade head`.
- The dashboard profile picker is PR-B (React 19 + EVA-UI migration).
- Test suite at PR-A completion: 390 passed, 1 skipped.

---

## [v0.6-beta] — 2026-10-19 — 🏷️ Milestone M3: Live Dashboard
Released via `develop → main`. Builds on M2 (Full Autonomous Pipeline) with Sprint 8: a real-time streaming backend (background `graph.stream()` → WebSocket with history replay, async-start run lifecycle, keyless **demo mode**) and a **Vue 3 live dashboard** (agent-graph hero, HITL approve/reject panel, live logs, metric cards). Also a repo-wide ruff cleanup with CI now gating on lint, and a fix for a HITL race that hung CI. **237 tests passing**, 1 skipped (Postgres integration, passes on CI); `mypy --strict` + `ruff` clean; CI green (backend + frontend jobs). (PRs #14–#16.)

#### Added (Sprint 8 — PR-A — Dashboard streaming backend, `feature/s8a-dashboard-backend`)
- Sprint 8 PR-A — dashboard streaming backend: in-memory `RunManager`/`RunRecord` (`src/api/run_manager.py`) with async event history; stream→asyncio bridge + background run drivers (`src/api/streaming.py`, a stream error resolves the run to `failed` instead of hanging); **WS `/api/projects/{id}/stream`** (history replay + live); async-start **`POST /api/projects?mode=real|demo`**; `GET /api/projects` (run list) + `GET /api/projects/{id}` (snapshot); keyless **demo graph** (`src/orchestrator/demo.py` — stub agents, real HITL gates) so the dashboard is demoable without API keys/Docker.
- `CORS_ORIGINS` setting + `CORSMiddleware`. Dev dep `pytest-asyncio` (`asyncio_mode=auto`).
- Tests: 236 passing, 1 skipped; `mypy --strict` clean; ruff clean on new/changed files.

#### Changed
- **`POST /api/projects` contract:** now returns `{project_id, mode}` immediately and runs the pipeline in the background (was: synchronous run returning the paused/final state). `POST /api/hitl/{id}/approve` returns `{project_id, accepted: true}` and resumes in the background; 404/409 semantics kept, now checked against the `RunManager` record.

#### Changed (chore — repo-wide ruff cleanup, `chore/ruff-cleanup`)
- Fixed all 57 pre-existing `ruff check .` errors (34 E501, 11 W293, 7 I001, 3 W291, 1 F401, 1 F541) — autofix + `ruff format` on affected files; no behavior change.
- CI now gates on **`ruff check .`** (new lint step before mypy) so lint debt can't silently accumulate again.
- `pyproject.toml`: moved `select`/`ignore` under `[tool.ruff.lint]` (top-level form deprecated); dev dep `ruff>=0.1.0`.

#### Added (Sprint 8 — PR-B — Vue 3 dashboard, `feature/s8b-dashboard-frontend`)
- Sprint 8 PR-B — Vue 3 dashboard (`frontend/`, Vue 3.5 + Vite 6 + Pinia + Tailwind 3, TS strict): start a run from a prompt (platform + **keyless demo mode**), run list with live status badges, hero **AgentGraph** (SVG constellation of the 10 pipeline nodes, GSAP pulse on the waiting gate), **HITL panel** (approve/reject + feedback at the security & deploy gates), streaming **logs**, **metric cards** (cost w/ d3 sparkline, iterations, security score, review verdict). Dev server proxies `/api` (incl. WS) → `:8000`.
- WebSocket client auto-reconnects; since the backend replays history on every connect, derived state is reset before replay (no double-counted cost/logs).
- CI: new **`frontend`** job (`npm ci && npm run build` = `vue-tsc -b` + `vite build`).
- Verified end-to-end in a browser: demo run → security gate approve → deploy gate approve → `completed`, all 10 nodes lit, no console errors.
- Plan deviations: dropped unused `three`/`lenis` deps; split tsconfig into app/node (`noEmit`) per current create-vite layout; added a `muted` text color (plan's `space-600` was unreadable on the dark background); SQLGen reference components were not present on disk, so the aesthetic uses the plan's tokens only.

#### Fixed (Sprint 8 — PR-B)
- **HITL race → CI hang:** `hitl_request` was published to WebSocket observers *before* the run was flagged `awaiting_hitl` (and while the stream thread was still running), so a client approving instantly got a `409` and the run hung forever — `test_ws_streams_full_demo_run_through_both_gates` stalled CI for 6 h on PR #16 and on `develop` after #15. `src/api/streaming.py` now defers the `hitl_request` event until the stream ends and `awaiting_hitl` is set. Regression test `test_hitl_request_is_only_visible_once_run_is_awaiting`; the WS API test now asserts the approve call returns 200 (fails fast instead of hanging). Suite 237 pass / 1 skip.


---

## [v0.5-beta] — 2026-06-21 — 🏷️ Milestone M2: Full Autonomous Pipeline
Released via `develop → main`. Builds on M1 (Core Engine) with Sprints 4–7: the Coder + Docker inner self-fix loop, the Security agent + Test generator, the Reviewer + GitHub integration, lean observability (Prometheus `/metrics` + LangSmith tracer + FastAPI), and the HITL gates + `GuardrailsEngine`. The full pipeline now runs end-to-end with human-in-the-loop approval — **Architect → Coder → InnerLoop → Security → TestGen → Reviewer → HITL(security) → Reviewer → HITL(deploy) → Deploy**. **223 tests passing**, 1 skipped (Postgres integration, passes on CI); `mypy --strict` clean; CI green. (PRs #4–#13; non-sprint tooling PRs #6/#9/#10.)

#### Added (tooling — `feature/integrate-superpowers`, 2026-06-19)
- **Vendored [superpowers](https://github.com/obra/superpowers) agent skills** (MIT, commit `896224c`) into `.claude/skills/` — 14 dev-workflow skills (TDD, systematic-debugging, brainstorming, writing/executing-plans, subagent-driven-development, code-review flows, git-worktrees, verification-before-completion). Auto-discovered by Claude Code; not a plugin install. Origin/license/update notes in `.claude/skills/VENDORED.md`; session-start hooks copied to `.claude/superpowers-hooks/` (not wired into settings — optional).
- `docs/06_gortex_vendoring_plan.md`: integration/vendor **plan** for [gortex](https://github.com/zzet/gortex) (Apache-2.0). Source NOT moved in yet — deferred to brownfield **Milestone B** (post-S5) per `docs/05_expansion_vision.md`; documents subtree-vs-fork options and the Python↔gortex MCP/HTTP bridge.

#### Added (Sprint 5 — PR #7 — Security Agent, 2026-06-20)
- `agents/security/owasp_rules.py`: OWASP Mobile Top 10 (2024) catalog + **deterministic scoring** — `compute_score()` (severity penalties critical −40 / high −25 / medium −10 / low −3 / info 0, clamped 0–100) and `has_critical()` (only `critical` → HITL gate). Score math lives here, not in the prompt, so the `security_gate` decision is reproducible. A single HIGH finding lands at 75 (below the 80 gate) → forces a Coder fix.
- `agents/security/schemas.py`: two-layer Pydantic contract — `SecurityScan` (LLM-facing: summary + `SecurityFinding[]`) vs. `SecurityReport` (final: `score`/`has_critical` computed from findings, not LLM-emitted).
- `agents/security/tools.py`: `run_semgrep_tool` / `run_gitleaks_tool` (via `DockerRunner`, graceful degrade when Docker is down) + `check_dependencies_tool` (Docker-free OWASP M2 manifest audit for unpinned/risky version specs).
- `agents/security/agent.py`: **`SecurityAgent(BaseAgent)`** — `scan_code()` / `audit_dependencies()` / `detect_secrets()` + `run()`. Single-shot structured (decision #2, like Architect): gather scanner evidence → `complete_structured(SecurityScan)` → compute `SecurityReport`. Writes `security_score` + `security_critical` to state. Route `security-model` (GPT-4o).
- `config/prompts/security_system.md`: OWASP checklist, severity guidance, JSON-only output rule.
- `docker/Dockerfile.security`: scanner image (semgrep + gitleaks) for `DockerRunner`.
- `integrations/docker_runner.py`: added **`run_command()`** — general single-command exec (counterpart to `run_checks`) reused by the security scanners.
- `orchestrator/nodes.py`: `security_scan` stub → real `SecurityAgent().run()`. `tests/conftest.py`: added autouse offline `SecurityAgent` stub. `orchestrator/edges.py` `security_gate()` unchanged (already correct: critical→HITL, score<80→fix, else proceed).
- Tests: `test_security.py` (scoring, schemas, dependency audit, agent with mock LLM + fake Docker, graceful-degrade path) + `run_command` cases in `test_docker_runner.py`. **112 passing**, 1 skipped (Postgres); `mypy --strict` clean (44 files).

#### Added (Sprint 5 — PR #8 — Test Generator, 2026-06-20)
- `agents/test_generator/schemas.py`: `TestSuite` (LLM-facing: summary + `GeneratedTestFile[]`); each file carries `path`/`content`/`kind` (`unit`|`widget`|`integration`)/`target`.
- `agents/test_generator/tools.py`: `analyze_code_structure_tool` (Docker-free source-vs-test split) + `run_coverage_tool` (reuses the inner-loop Node/Flutter images via `DockerRunner`, best-effort `parse_coverage_percent`, graceful degrade) + `CoverageResult`.
- `agents/test_generator/agent.py`: **`TestGeneratorAgent(BaseAgent)`** — `generate_unit_tests()` / `generate_widget_tests()` / `generate_integration_tests()` + `run()`. Single-shot structured (decision #2): analyze → `complete_structured(TestSuite)` → merge tests into `source_code` → (if Docker up) coverage check vs the **≥70% target** sets `tests_passed`. Platform-aware kinds (Flutter adds widget tests). Route `test-generator-model` (Claude Sonnet).
- `config/prompts/test_generator_system.md`: framework conventions (Jest/RTL, flutter_test), coverage target, JSON-only output.
- `orchestrator/nodes.py`: `test_generator` stub → real agent. `tests/conftest.py`: added autouse offline `TestGeneratorAgent` stub. No `state.py`/`edges.py`/`graph.py` changes (`test_generator → reviewer` static edge unchanged).
- Tests: `test_test_generator.py` (structure analysis, coverage parsing, schemas, platform kind mapping, coverage tool with fake runner, agent generate/run incl. below-target + Docker-unavailable paths). **129 passing**, 1 skipped (Postgres); `mypy --strict` clean (49 files). **Sprint 5 complete.**

#### Added (Sprint 6 — PR #11 — Reviewer Agent & GitHub Integration, 2026-06-20)
- `agents/reviewer/review_rules.py`: **deterministic PASS/FAIL verdict** — `decide_verdict()` FAILs iff any comment is `blocker`/`major` (severity ladder blocker > major > minor > nit), mirroring the Security agent's deterministic gate (decision #6). The verdict logic lives here, not in the prompt, so the `review_decision` edge routes identically for identical findings.
- `agents/reviewer/schemas.py`: two-layer Pydantic contract — `CodeReview` (LLM-facing: summary + severity-tagged `ReviewComment[]`) vs. `ReviewReport` (final: `verdict` computed from comments, not LLM-emitted) + `CILogAnalysis` (structured CI-log root-cause/fix).
- `agents/reviewer/agent.py`: **`ReviewerAgent(BaseAgent)`** — `review_code()` / `analyze_ci_logs()` / `create_pr_review()` + `run()`. Single-shot structured (decision #2, like Architect/Security): `complete_structured(CodeReview)` → compute `ReviewReport`. `run()` writes `review_decision` + `review_notes` and increments `outer_loop_count`. GitHub I/O is a *separate* explicit capability so the graph node stays offline-testable (as Security's `run` doesn't need Docker). Route `reviewer-model` (GPT-4o). `analyze_ci_logs()` short-circuits (zero cost) on empty logs.
- `integrations/github_client.py`: **`GitHubClient`** (PyGithub facade) — `create_branch()` / `commit_files()` / `create_pull_request()` / `get_ci_logs()` / `submit_review()` / `auto_merge()`. Lazy handle (injectable for tests), every PyGithub failure funneled through `GitHubError`; `create_pr_review` maps verdict→event (PASS→APPROVE, FAIL→REQUEST_CHANGES) and line-anchored comments→inline comments.
- `config/prompts/reviewer_system.md`: SOLID/Clean-Code review checklist, severity guidance, JSON-only output rule.
- `orchestrator/nodes.py`: `reviewer` stub → real `ReviewerAgent().run()`. `tests/conftest.py`: added autouse offline `ReviewerAgent` stub. `orchestrator/edges.py` `review_decision()` + `should_escalate()` unchanged (already correct: PASS→deploy, FAIL+cap→escalate, FAIL→coder).
- Tests: `test_reviewer.py` (verdict rules, schemas, agent review/run/analyze_ci_logs/create_pr_review with mock LLM + mock GitHub) + `test_github_client.py` (branch/commit create-vs-update/PR/CI-logs/review/merge + error wrapping, mock handle). **172 passing**, 1 skipped (Postgres); `mypy --strict` clean (58 files). **Sprint 6 in progress.**

#### Added (Sprint 7 — PR #12 — Observability (lean), 2026-06-21)
- `observability/metrics.py`: Prometheus collectors on a **dedicated `CollectorRegistry`** (isolated from the global default) — `agent_tokens_total{model,kind}`, `agent_cost_usd_total{model}`, `llm_requests_total{model,status}`, `agent_loop_count{loop}`, `review_rejections_total`, `ci_build_duration_seconds` — plus `record_*`/`observe_*` one-liner helpers and `render()` for the exposition. Instrumentation surface is decoupled from the Prometheus API.
- `observability/langsmith_tracer.py`: `configure_tracing()` bridges `settings.LANGSMITH_*` → standard `LANGCHAIN_TRACING_V2`/`_API_KEY`/`_PROJECT` env. **Opt-in & defensive**: disabled (flag cleared) when `LANGSMITH_TRACING` is false or no API key — avoids the keyless-exporter 403 noise.
- `api/main.py` + `api/__init__.py`: **FastAPI app skeleton** (`create_app()` + module-level `app`) with `GET /health` (reports tracing status) and `GET /metrics` (Prometheus exposition). Tracing configured at app construction. This is the API foundation the HITL PR builds on.
- `integrations/litellm_client.py`: wired metrics at the `completion()` chokepoint — records token/cost per model + request success/error outcomes (defensive: metric failures never break a call). `orchestrator/nodes.py`: `inner_loop_check` records inner-loop iterations; `reviewer` records the outer loop + FAIL rejections.
- Scope decision (lean): Grafana dashboards + Prometheus/Grafana docker-compose services **deferred** (to S8/follow-up); this PR ships the `/metrics` exposition + tracer those tools consume.
- Tests: `test_metrics.py` (counter/histogram recording via registry samples), `test_api.py` (FastAPI `/health` + `/metrics` via `TestClient`), `test_langsmith_tracer.py` (enable/disable/no-key paths). **186 passing**, 1 skipped (Postgres); `mypy --strict` clean (66 files); `ruff` clean.

#### Added (Sprint 7 — PR #13 — HITL Gates & Guardrails, 2026-06-21)
- `orchestrator/guardrails.py`: **`GuardrailsEngine`** — single source of truth for run-safety caps (project budget, inner/outer loop iteration limits, per-agent token limits, HITL timeout). Reads `config/guardrails.yaml` (injectable for tests). `orchestrator/edges.py` (`cost_check`/`should_continue_inner_loop`/`should_escalate`) now delegate to it — no more magic numbers in the routers (behavior unchanged).
- `orchestrator/hitl.py`: **`HITLGate(gate_type)`** — two real gates (`security`, `deploy`) built on LangGraph's dynamic `interrupt()`. `request()` persists a **pending row, resumes via `Command(resume=...)`, then records the resolution**; `interpret()` parses dict/str/bool resume values (defaults to **reject** on ambiguous input — a gate never auto-approves). Persistence to the `hitl_approvals` table is **idempotent (find-or-create)** and **degrades gracefully** when the DB is down (like the Docker tools); `expire_pending()`/`is_expired()` implement the timeout. Mirrors the deterministic-gate philosophy (decisions #6/#7).
- `orchestrator/nodes.py`: `hitl_gate` stub → **real security gate** (approve → test generation, reject → back to Coder); new **`deploy_gate`** node after the Reviewer (approve → Deployer, reject → abort/`failed`). `deployer` gains a best-effort **`auto_merge`** hook (only when `repo` + `pr_number` + `GITHUB_TOKEN` present; graceful on failure). HITL request/resolution counters recorded.
- `orchestrator/graph.py`: rewired — `hitl_gate -(hitl_route)-> test_generator | coder`; `reviewer -(review_decision)-> deploy_gate | coder | END`; `deploy_gate -(hitl_route)-> deployer | END`. The two gates pause via `interrupt`, so the graph **requires a checkpointer** (`InMemorySaver` for CLI/tests, `PostgresSaver` for prod). `orchestrator/edges.py`: added `hitl_route()`. `orchestrator/state.py`: added `hitl_decision`/`pr_number`/`repo` channels.
- `api/main.py`: **`POST /api/projects`** (start a run; returns the HITL-paused state with the gate payload) + **`POST /api/hitl/{project_id}/approve`** (resume with approve/reject via `Command(resume=...)`; 404 unknown project, 409 nothing pending). `create_app(checkpointer=...)` defaults to in-memory; prod injects `PostgresSaver`.
- `observability/metrics.py`: added `hitl_requests_total{gate}` + `hitl_resolutions_total{gate,decision}` collectors and `record_hitl_*` helpers.
- `src/__main__.py`: CLI runner now compiles with an in-memory checkpointer and **auto-approves** the HITL gates so `python -m src` still runs end-to-end (the interactive approve/reject flow lives in the API). `config/guardrails.yaml`: added `hitl_timeout_seconds`.
- Tests: `test_guardrails.py` (caps/thresholds/timeout), `test_hitl.py` (interpret/payload/request, idempotent persistence + resolution + timeout against in-memory SQLite ORM, graceful DB-down), plus HITL interrupt/resume flow, deploy/security routing, deployer auto-merge, and API lifecycle cases in `test_orchestrator.py`/`test_api.py`/`test_cli.py`/`test_metrics.py`. **223 passing**, 1 skipped (Postgres); `mypy --strict` clean (49 files); `ruff` clean (new code). **Sprint 7 complete.**

#### Fixed (2026-06-20)
- `config/litellm_config.yaml`: added the missing **`anthropic/`** provider prefix to `coder-model` and `test-generator-model` (`claude-3-5-sonnet-20241022`). Without it LiteLLM Router init raised "LLM Provider NOT provided" — surfaced by the first live `python -m src` run (the mocked unit tests never construct a real Router). Added a regression guard in `test_litellm_client.py` that asserts every `model_list` entry has a `provider/` prefix.

#### Added (tooling — minimal CLI runner, 2026-06-20)
- `src/__main__.py`: a minimal **`python -m src --prompt "..." [--platform ...]`** runner wrapping `build_graph()` so the pipeline can be invoked live before the Sprint 7 API. Includes an environment pre-flight (`check_environment` → LLM-key presence + Docker reachability): blocks with a clear error when no LLM key is set, warns when Docker is down (the inner loop hard-requires it). Reviewer/deployer/HITL are still stubs, so a run yields ADR + source + tests but auto-PASSes review. Tests: `test_cli.py` (arg parsing, env report, no-key guard). **138 passing**, 1 skipped; `mypy --strict` clean (51 files).

---

## [Sprint 4] — Coder Agent & Inner Loop (Faz 4) — 2026-06-18 — 🔴 highest-risk sprint (Docker self-fix)
Complete. Two PRs merged: **#4 Coder Agent**, **#5 Inner Loop**. The Coder now generates code via a tool-loop and self-fixes it against real Docker lint/test runs. **83 tests passing**, `mypy --strict` clean (38 files).

#### Added (PR #4 — Coder Agent)
- `integrations/litellm_chat_model.py`: **`LiteLLMChatModel`** — the deferred LiteLLM ↔ LangChain `BaseChatModel` bridge (**decision #4**). Routes every `create_react_agent` model call through `LiteLLMClient`, so Router fallback + token/cost tracking stay intact. Converts LangChain messages ↔ OpenAI dicts, parses `tool_calls` (valid → `ToolCall`, malformed → `invalid_tool_calls`), and exposes `bind_tools`.
- `agents/coder/tools.py`: in-memory `Workspace` (`{path: content}`) with path-safety (rejects absolute paths / `..` traversal) + `make_file_tools()` → `write_file` / `read_file` / `list_files` LangChain tools for the tool-loop.
- `agents/coder/schemas.py`: `GeneratedModule` / `SelfFixResult` structured summaries (Pydantic v2, `extra="ignore"`).
- `agents/coder/agent.py`: **`CoderAgent`** — `generate_module()` + `self_fix()` run a `create_react_agent` tool-loop over the bridge (writing into the workspace), then request a structured summary; `run()` returns the `source_code` map and inner-loop routing. Primary `coder-model` (Claude Sonnet), fallback Gemini.
- `config/prompts/coder_system.md`: Coder system prompt (file tools, complete-files rule, self-fix mode).
- Tests: `test_litellm_chat_model.py` (bridge: generation, tool-call parsing, `bind_tools`, routing) + `test_coder.py` (workspace/tools path-safety, generation, `run` state, self-fix). **65 tests passing**; `mypy --strict` clean across `src/` + `tests/`.

#### Changed (PR #4)
- `orchestrator/nodes.py`: `coder` stub → real `CoderAgent` integration.
- `tests/conftest.py`: added autouse offline `CoderAgent` stub so graph tests stay deterministic (mirrors the architect stub).

#### Added (PR #5 — Inner Loop)
- `integrations/docker_runner.py`: **`DockerRunner`** — sandboxed lint/test in disposable containers. Files injected via in-memory **`put_archive` tar** (not bind-mounts → Windows-safe); commands wrapped in coreutils `timeout`; container always removed. `ensure_image()` builds a tagged image from its Dockerfile on first use. Result models `CommandResult` / `RunResult`.
- `agents/coder/inner_loop.py`: **`InnerLoopRunner`** — encapsulates the lint→test→`self_fix` cycle (bounded by `max_inner_loop_iterations`), returning the fixed files + final verdicts + cost (`InnerLoopResult`). Platform→toolchain mapping (`_PROFILES`: Node / Flutter).
- `docker/Dockerfile.node` (node:20-slim) + `docker/Dockerfile.dart` (Cirrus Flutter): generic runtime images; project files + commands arrive at runtime.
- Tests: `test_docker_runner.py` (mocked client: lifecycle, tar upload, timeout wrap, install short-circuit, cleanup-on-error) + `test_inner_loop.py` (mocked Docker+Coder: pass-first-try, fix-then-pass, iteration cap, profile selection).

#### Changed (PR #5)
- `orchestrator/nodes.py`: `inner_loop_check` stub → real `InnerLoopRunner` integration.
- `tests/conftest.py`: added autouse offline `InnerLoopRunner` stub for graph tests.
- `orchestrator/edges.py`: **unchanged** — `should_continue_inner_loop` logic was already correct; the inner loop being encapsulated in the runner means the graph back-edge stays dormant (cap reached → proceed).

#### Notes
- **Decision #4 (2026-06-17):** the Coder uses the `BaseChatModel` bridge + `create_react_agent` tool-loop (not single-shot structured output), because it needs to write/read/revise files iteratively. This realizes the bridge deferred in Sprint 3.
- **Decision #5 (2026-06-18):** the inner self-fix loop is encapsulated **inside `InnerLoopRunner`** (one `inner_loop_check` node call runs the whole lint→test→fix cycle), not realized via the graph's `coder↔inner_loop_check` back-edge — keeps the Coder's error-context out of graph state. Docker file injection uses `put_archive` (tar) to avoid Windows bind-mount issues.

---

## [v0.1-alpha] — 2026-06-17 — 🏷️ Milestone M1: Core Engine
Released via `develop → main`. Aggregates Sprints 1–3: LiteLLM Router fallback, LangGraph `StateGraph` + PostgreSQL checkpointing, and the Architect Agent (ADR generation). Core engine runs end-to-end; 42 tests + `mypy --strict` green; CI active.

---

## [Sprint 3] — Architect Agent (Faz 3) — 2026-06-17
### Added
- **PR #3**: First real LLM-backed agent — the Architect, producing a structured ADR.
  - `agents/base.py`: abstract `BaseAgent` built on `LiteLLMClient` (preserves Router fallback + token/cost tracking); `complete_structured()` JSON→Pydantic helper; `AgentError` / `AgentOutputError`.
  - `agents/architect/schemas.py`: `ADRDocument`, `TechStack`, `FolderStructure`, `ArchitectureDecision` (Pydantic v2, `extra="ignore"`).
  - `agents/architect/tools.py`: `analyze_requirements` (keyword platform heuristic) + `default_folder_structure` (per-framework fallback layout).
  - `agents/architect/agent.py`: `ArchitectAgent` — `analyze_requirements()`, `select_tech_stack()`, `generate_adr()`, `run()`.
  - `config/prompts/architect_system.md`: platform-selection logic, Clean Architecture rules, JSON-only ADR output contract.
  - Tests: `test_architect.py` (mock-LLM ADR generation, schema validation, tool heuristics) + shared `conftest.py` offline architect stub for graph tests. 42 tests passing; `mypy --strict` clean across `src/` and `tests/`.
### Changed
- `orchestrator/nodes.py`: `architect` stub → real `ArchitectAgent` integration (the other 8 nodes remain stubs until their sprints).
### Notes
- LLM access uses `LiteLLMClient` + structured output (**decision #2**), not `create_react_agent`, to keep the Sprint 1 Router fallback/cost infrastructure intact. The `make_handoff_tool` react-supervisor and a LangChain `BaseChatModel` bridge are **deferred to Sprint 4 (Coder)**, where a genuine tool-loop is required; the existing edge-based routing already realizes the supervisor→architect handoff.

---

## [Sprint 2] — Orchestration & State (Faz 2) — 2026-06-17
### Added
- **PR #2**: LangGraph `StateGraph` orchestration skeleton, state reducers & PostgreSQL checkpointing.
  - `orchestrator/state.py`: `AgentState` (TypedDict) with reducer channels — `add_messages`, `operator.add` (cost/iteration), custom `merge_source_code`; boundary Pydantic models `UserRequest` / `AgentResponse` + `create_initial_state` / `build_response` helpers.
  - `orchestrator/nodes.py`: 9 stub agent nodes (`supervisor` → `deployer`) returning partial-dict updates.
  - `orchestrator/edges.py`: conditional routers — `cost_check`, `should_continue_inner_loop`, `should_escalate`, `security_gate`, `review_decision` (thresholds from `guardrails.yaml`).
  - `orchestrator/graph.py`: full pipeline topology compiled with a pluggable checkpointer.
  - `db/models.py`: SQLAlchemy 2.0 models — `Project`, `AgentRun`, `HITLApproval`, `CostLog` (JSONB on Postgres).
  - `db/session.py`: lazy engine/session + `PostgresSaver` connection pool; psycopg-v3 URL normalization.
  - `alembic/` + `alembic.ini`: `001_initial` migration for the four tables.
  - `docker-compose.yml`: `postgres:16` + `redis:7` dev services (matching config defaults).
  - `.github/workflows/ci.yml`: CI pipeline — `mypy --strict` + `alembic upgrade head` + `pytest` against a live Postgres service.
  - Tests: `test_state.py`, `test_orchestrator.py`, `test_checkpoint_postgres.py` (live-Postgres integration, auto-skips when unavailable). 33 tests passing.
### Changed
- `pyproject.toml`: added `sqlalchemy>=2.0`, `alembic>=1.13`; registered `integration` pytest marker.
- `core/logging.py`, `integrations/litellm_client.py`: minor typing fixes to keep `mypy --strict` green.

---

## [Sprint 1] — Infrastructure & LiteLLM (Faz 1) — 2026-06-17
### Added
- **PR #1**: Project skeleton & LiteLLM Router foundation.
  - `pyproject.toml`: Python 3.11+ project + pinned core stack (`langgraph>=1.0.10`, `litellm>=1.50`, `pydantic>=2`, FastAPI, structlog, psycopg).
  - `config/litellm_config.yaml`: model definitions (Gemini 2.5 Pro, Claude Sonnet 4, GPT-4o) + fallback chains.
  - `config/guardrails.yaml`: inner/outer loop caps, max cost, per-agent token limits, timeout.
  - `core/config.py`: Pydantic `Settings` (`.env` + YAML config merge).
  - `core/logging.py`: structlog setup — JSON in non-TTY, colorized console in TTY.
  - `integrations/litellm_client.py`: `LiteLLMClient` — `Router` wrapper with fallback, token tracking & cost calculation.
  - Tests: `test_litellm_client.py` (init, completion/cost tracking, fallback failure).
