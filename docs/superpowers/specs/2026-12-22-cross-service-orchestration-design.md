# Cross-Service Agent Orchestration — Design

> **Status:** approved by the user on 2026-12-22. P0 core is implemented on `feature/orch-p0-core`. Approach **B** was chosen by the user. Builder-check questions were answered by the user on 2026-12-22 (§11).
> **Supersedes:** the PR-B2 "overview + trace" plan (S9 plan, 2026-12-22). Its overview and trace ideas become part of this design (§7). S9 PR-C (real runs of the build pipeline) is unaffected.

## 1. Intent

The user runs many program services. Each lives in its own repo and has root docs: `CLAUDE.md`, specs, roadmaps and SDD ledgers. Each service is worked on by its own Claude Code agent. Agents regularly need each other. Typical needs:
- asking for facts, such as server logs from Argus;
- agreeing on contracts between services, such as the fault-mapping contract, the `SMS_WL` status contract, the identity endpoint and `BILDIRIM_KURAL`;
- handing work over, such as "move notification rules from YasamPanel to Argus" or "measure disk usage on the Linux server";
- relaying the user's decisions.

Today the user does this by hand. The user opens the other service's agent in its folder, tells one agent to message the other, and carries decisions between them. Claude Code's same-machine, same-account messaging carries the text. Everything around it is manual, and none of it is traceable:
- starting the target agent;
- addressing it;
- waiting until it is free;
- approvals;
- recording what was agreed;
- knowing what it cost.

**Goal:** a system where agents reach other services by **service name**, and the system does the rest:
- starts or attaches the right agent in the right folder;
- delivers the request and returns the answer;
- enforces the user's approval policy;
- records every message, decision, contract, token and dollar;
- shows all of it in one dashboard.

It must work across machines and across Claude accounts. It must be built so every part can be swapped when the surrounding system changes completely (§4).

### Evidence (read-only recon of the user's second PC, 2026-12-22)

About 100 cross-session messages have been sent since 2026-11-23. The heaviest pairs:

| Pair | Messages |
|---|---|
| Argus ↔ YasamBildirim | ~30 |
| YasamBildirim ↔ VademecumServis | ~13 |
| YasamPanel ↔ Argus | ~12 |
| YasamFaturaAnaliz ↔ Araştırma | ~12 |
| YasamPanel ↔ YasamBildirim | ~10 |
| EvrakTakip ↔ YasamPanel/FaturaAnaliz | ~8 |
| PentestAgent ↔ Argus | ~8 |

Single handoffs also went from YasamPanel to Linux-Server and from Argus to the pano repos.

Failure modes observed:
- Session names change on every start (`argus-01`, `argus-02`, `argus-9f`).
- Some messages were addressed to a session's *topic title* instead of a service.
- Duplicate sends.
- The user relays decisions by hand ("Kullanıcı kararı: …").
- Agents wait manually ("tell me when the Bildirim session is free").
- Contracts exist only inside chat transcripts.

The machine runs hospital systems, so transcripts may contain patient data.

## 2. Goals, non-goals, anti-goals

**Goals**
1. Address services by stable name. The system starts or attaches the agent in the service's folder, on whichever machine hosts it.
2. Two approval modes, chosen by the user **per service**:
   - **automatic:** agents start and talk to each other freely;
   - **approved:** a change request waits in an approval inbox until the user approves it.
   Read-only questions pass without approval in both modes.
3. A central, append-only trace of every request, reply, handoff, approval and decision, with tokens and cost per exchange.
4. Shared memory on **pgvector**: service knowledge, past Q&A, decisions and contracts, searchable by meaning. pgvector is not used anywhere yet; this design introduces it.
5. A dashboard (EVA-UI, `modern` theme) with:
   - a services map with live message edges;
   - conversations and trace;
   - an approval inbox;
   - token and cost views;
   - memory search.
6. **Portability as a hard rule:** every class is written against ports, so the system adapts to a completely different environment by swapping adapters, without touching the core (§4).
7. Pilot: Argus, YasamBildirim and YasamPanel on the user's second PC, then Linux-Server and the pano repos.

**Non-goals (v1)**
- Replacing Claude Code's interactive sessions. The user keeps working interactively. The system serves cross-service requests beside them.
- Multi-user and role management. There is one operator, the user.
- Internet exposure. LAN only.
- Automatically merging or deploying another service's code.

**Anti-goals** (failures even if it "works"):
- Any path where a change to a critical hospital system happens without the policy the user chose for that service.
- Patient or personal data entering shared memory or leaving the machine it lives on, beyond what the user allowed.
- Coupling the orchestrator to Argus or any production system so that an orchestrator fault can affect it.
- Hard-coding the current services, Claude Code, Postgres or HTTP into domain logic.
- An agent deciding by itself whether its own request is "read-only". Enforcement must not rest on the LLM's good will.

## 3. Constraints

- **Hospital environment.** Critical processes run on the hosts.
  - Default is least privilege: read-only answering and the *approved* mode for new services.
  - Nodes never stop, restart or modify anything outside an approved change request.
- **Accounts.** Agents on different machines may use different Claude accounts. Each node runs agents under the account logged in on its machine. The hub never holds Claude credentials.
- **Windows hosts.** The pilot PC runs Windows with PowerShell. Services include WPF/.NET, Python, Go and Node. The node daemon must run on Windows, and later on Linux.
- **Existing project stack.** This repo uses Python 3.12, FastAPI, Pydantic v2, Postgres 16 with Alembic, structlog, React 19 with the EVA-UI dashboard, and pytest/mypy-strict/ruff. The orchestration hub lives in this repo next to the existing build pipeline, which stays as an independent capability.

## 4. Portability rule (ports and adapters)

The core is a pure domain package. It imports no framework, SDK, database, HTTP library or service name.

Everything external is a **port**: a `typing.Protocol` in the core. One or more **adapters** implement it outside the core. Wiring happens in one composition root, driven by configuration.

| Port | Responsibility | v1 adapter | Later alternatives (examples) |
|---|---|---|---|
| `AgentRuntime` | Start or attach an agent for a service, send it a prompt with a tool/permission profile, stream its reply, report usage | Claude Agent SDK (Python), `cwd` = service folder | Claude Code CLI headless, other LLM agent frameworks |
| `NodeTransport` | Hub ↔ node messaging (requests, replies, heartbeats) | HTTPS + WebSocket, per-node token | NATS/Redis, gRPC, Argus channel (if ever approved) |
| `MessageQueue` | Durable request queue, at-least-once with idempotency keys | Postgres `SKIP LOCKED` + `LISTEN/NOTIFY` | Redis Streams, RabbitMQ |
| `TraceStore` | Append-only trace events | Postgres | ClickHouse, OpenTelemetry exporter |
| `MemoryStore` | Embed, store and search knowledge | Postgres + pgvector | Qdrant, other vector DBs |
| `Embedder` | Text → vector | Local CPU model, multilingual with Turkish support (§6.5) | An API embedding provider, if policy ever allows it |
| `Redactor` | Strip personal/patient data before memory or off-host trace | Rule-based (Turkish ID numbers, phone numbers, names from configured patterns) + allow-list | ML-based PII detection |
| `ServiceRegistry` | Services, their nodes, folders, docs, policies | Postgres table, seeded from a YAML file | Service discovery, Argus inventory |
| `ApprovalChannel` | Notify the operator and collect decisions | Dashboard inbox | WhatsApp/SMS via YasamBildirim, mobile push |
| `UsageMeter` | Tokens and cost per exchange | From `AgentRuntime` results + price table | Provider billing APIs |
| `Clock`, `IdGenerator` | Time and ids | System | Deterministic test doubles |

Rules:
- The domain uses only its own types (§5). Adapters translate.
- No `if service == "argus"`-style branches anywhere. Services are data in the registry.
- Every message schema carries a `schema_version`. Adapters must accept the current and previous version.
- Every port has an in-memory test adapter. The core is fully testable without network, LLM or database.
- Hub processes are stateless, with all state in the stores, so the hub scales horizontally. Nodes are independent of each other.

## 5. Domain model

- **Service** — `name` (stable id, e.g. `argus`), `node`, `path`, `description`, `docs` (globs, e.g. `CLAUDE.md`, `docs/**/*.md`), `policy` (`automatic` | `approved`), `memory` (`include` | `exclude`), `tags`.
- **Node** — a machine running the node daemon: `name`, `os`, `last_heartbeat`, `capabilities`.
- **AgentSession** — a runtime session for a service on a node. It records `runtime` (adapter id), `session_ref` (adapter-specific, e.g. an SDK session id), `state` (`starting` | `idle` | `busy` | `stopped`), `started_at` and `last_used_at`.
- **Request** — one cross-service ask, with these fields:
  - `id`, `idempotency_key`;
  - `from_service`, `to_service`;
  - `kind` (`ask` | `change` | `notify` | `handoff`);
  - `body`;
  - `status` (`queued` | `planning` | `awaiting_approval` | `running` | `answered` | `delivered` | `rejected` | `failed` | `expired`);
  - `parent_id` (threads follow-ups);
  - `conversation_id`;
  - `created_at`, `deadline`.
- **Reply** — `request_id`, `body`, `usage`, `created_at`.
- **Plan** — `request_id`, `steps` (each a file edit with path, or a command with exact text, or an external action), `risk_notes`, `created_at`. Immutable once approved.
- **Approval** — `request_id`, `subject` (`plan` | `action` | `contract`), `decision` (`approve` | `reject`), `note`, `decided_at`. One operator in v1.
- **Contract** — a named agreement between services, e.g. `SMS_WL status contract`: `parties`, `text`, `version`, `source_request_ids`, `status` (`proposed` | `agreed` | `superseded`).
- **Decision** — a recorded user or agent decision that others must respect, e.g. "notification rules live in Argus since 2026-12-19": `scope`, `text`, `source`.
- **TraceEvent** — append-only: `seq`, `ts`, `type`, `subject_ids`, `payload` (redacted per policy), `usage`.
- **Usage** — `input_tokens`, `output_tokens`, `cache_tokens`, `cost_usd`, `model`.

## 6. How it works

### 6.1 Agent-facing interface

On every node, agents get an MCP server, `orchestrator`, configured at user scope on that machine so service repos are not modified. Its tools:

| Tool | Kind | Policy |
|---|---|---|
| `list_services()` | read | always allowed |
| `ask(service, question, context?)` | ask | always allowed (read-only answering, §6.3) |
| `request_change(service, task, reason)` | change | follows the **target** service's policy |
| `notify(service, message)` | notify | always allowed, no reply expected |
| `handoff(service, task, summary)` | handoff | treated as `change` |
| `search_memory(query, service?)` | read | always allowed |
| `record_decision(scope, text)` / `propose_contract(parties, text)` | write-to-memory | allowed. Party agents can endorse a contract. It becomes `agreed` only when the operator approves it (§11) |

The `kind` comes from **which tool** was called, not from the message text. This is how the anti-goal "an agent decides its own read-only status" is avoided.

### 6.2 Flow of one request

1. The agent in service X calls `ask("argus", …)`. The node forwards it to the hub with an idempotency key, so duplicate sends collapse.
2. The hub writes the `Request` and a trace event, then applies policy:
   - `ask` / `notify` go straight to `queued`.
   - `change` / `handoff` go to `queued` if the target's policy is `automatic`. Otherwise they first run as a read-only **planning** step (status `planning`). The resulting Plan goes to `awaiting_approval` and appears in the inbox. Approval moves the request to `queued` for execution with exactly that plan.
3. The target service's node dequeues it. It finds an idle `AgentSession` for the target or starts one in the service folder. One request runs per session at a time; later ones queue.
4. The node runs the agent with the **permission profile** for the kind (§6.3) and a prompt containing:
   - the request;
   - its thread;
   - the relevant memory hits (decisions/contracts for these services);
   - the instruction to answer, not to act beyond the profile.
5. The reply streams back. The hub stores the `Reply` and its usage, emits trace events and wakes the caller. The calling tool returns the answer. Long tasks return a request id, and the caller polls or is notified.
6. After redaction, the Q&A is embedded into memory, unless the service has `memory: exclude`.

### 6.3 Permission profiles (enforced by the runtime, not the prompt)

- **read** (for `ask`): file read and search tools, plus read-only shell commands from an allow-list per service, e.g. `git log`, `docker logs`, `Get-Content`. No edit, write or network-changing tools.
- **plan** (first step of every `change`/`handoff` in `approved` mode): the read set only. The agent must return a concrete **Plan**: the files it will edit, the commands it will run, and the systems it will touch. *(User decision 2026-12-22: the user approves the plan, not the free-text task.)*
- **change** (runs an approved plan, or a `change` in `automatic` mode): the read set plus edits. In `approved` mode the runtime permission callback allows **only** the edits and commands listed in the approved plan; anything else is blocked and traced. Commands that alter running systems (restart, deploy, send) need a **separate per-action approval** even inside an approved plan. Code edits run in a **git worktree on a new branch**, never on the user's working copy. The interactive session may be mid-work there, as observed with uncommitted onboarding work in YasamPanel. Commands that alter running systems (restart, deploy, send) come from a per-service allow-list and are never available in v1 `automatic` mode unless the user lists them explicitly for that service.
- A blocked tool call fails visibly. The agent can then call `request_change`. Failures are traced.

### 6.4 Interactive sessions during transition

The user's interactive Claude Code sessions keep using native `SendMessage`. A Claude Code hook on each node captures `SendMessage` tool calls and incoming cross-session messages into the trace as `external` events. These are observed only, not enforced, so today's traffic is already visible while agents migrate to the `orchestrator` tools. Session-name targets are mapped to services by folder.

### 6.5 Memory

- **Ingest:**
  - each service's `docs` globs, re-indexed on change (node watches mtime and git HEAD);
  - every answered request;
  - decisions;
  - contracts.
- **Redaction:** everything passes the `Redactor` first. Services marked `memory: exclude` are never ingested.
- **Embedding is local** *(user decision 2026-12-22)*: a small multilingual model with Turkish support, run on CPU on the hub host, behind the `Embedder` port. No text leaves the host for embedding. The model choice and vector dimension are left to the builder; they must be fixed in config and in the migration together.
- **Use:** `search_memory` tool, and automatic retrieval in step 4.
- **Trust:** memory content is context, never instructions. A retrieved "we restarted X last time" does not authorize anything; policy still applies.

### 6.6 Tokens and cost

- Every runtime result reports usage. `UsageMeter` prices it from a versioned price table.
- **Billing mode per node** *(user decision 2026-12-22: subscription first, API key when needed)*: `subscription` or `api`. With `subscription`, caps are in **tokens** and dollars are shown as notional only. With `api`, caps are in dollars. Switching a node's mode is a config change, not a code change.
- If the Agent SDK cannot run under a subscription login on a node, that node uses the headless Claude Code CLI adapter for `AgentRuntime`. Both adapters must report usage in the same shape.
- Usage is aggregated per request, conversation, service pair, service and day.
- Optional budgets: per-service daily cap and per-request cap. When a cap is reached, `change` requests go to `awaiting_approval` and `ask` requests fail with a clear message.

## 7. Dashboard (EVA-UI, `modern`)

- **Overview:** the services map uses EVA-UI **Logic Flow** (https://www.ff.bio/ui/evangelion/components/flow; already vendored as `frontend/src/components/evangelion/flow.tsx`; user decision 2026-12-22). It has nodes for services, grouped by machine. Edges are message volume over the last 24 h and pulse live. Tiles show requests today, awaiting approval, cost today and failed requests.
- **Conversations / Trace:** threaded requests. Each has a timeline (seq, time, Δt, actor, kind, status, tokens, cost) and a raw-event inspector. Filter by service, pair, kind or status. This replaces the PR-B2 trace tab.
- **Approvals inbox:**
  - shows pending `change`/`handoff` requests with requester, target, task, reason, the permission profile it will get and memory context;
  - Approve and Reject buttons with a note;
  - a new item raises an EVA alert flash.
- **Services:** the registry, with a policy toggle `automatic`/`approved`, memory include/exclude, docs globs and node status.
- **Contracts and decisions:** list, versions, and the conversations that produced them.
- **Usage:** cost and tokens by service, pair and day.
- **Memory search.**
- The existing build-pipeline screens stay reachable as a separate section.

## 8. Security

- The hub listens on the LAN only. Each node has its own token; mTLS comes later behind `NodeTransport`.
- Nodes accept work only from the hub, and only for services registered to that node.
- The trace is append-only. Every approval records who, when and what.
- **Topology** *(user decision 2026-12-22)*: the hub, its Postgres and the dashboard run **on the hospital PC** (the pilot host). Full request and reply bodies never leave that host, so replies are not redacted on the wire and Argus log lines reach the asking agent intact. The operator opens the dashboard from other PCs over the LAN. Later sites get their own hub; hub-to-hub federation is out of scope for v1.
- Redaction happens before every memory write, and before anything is sent to another host (another site's hub, or a node on a different machine).
- No Claude credentials or service secrets are stored in the hub.

## 9. Delivery (phases)

- **P0 Core** — domain model, ports, in-memory adapters, policy engine, request lifecycle. Pure pytest.
- **P1 Hub** — FastAPI, Postgres adapters (queue, trace, registry) and Alembic migrations; pgvector extension and memory store; redactor; API and WS for the dashboard.
- **P2 Node** — node daemon (Windows first): transport, Claude Agent SDK runtime with permission profiles, worktree handling, the `orchestrator` MCP server, the transition hook.
- **P3 Dashboard** — overview map, conversations/trace, approvals, services, usage, memory search.
- **P4 Pilot** — Argus, YasamBildirim and YasamPanel on the second PC.
  - Success: a real Argus ↔ YasamBildirim and a YasamPanel → Argus exchange run through the system end to end, with no manual relay, approvals honored and the trace complete with cost.
  - Then add Linux-Server and the pano repos.

Each phase is its own PR with full gates: pytest, mypy strict, ruff, and the frontend build.

## 10. Left to the builder / open

- Exact MCP tool schemas, queue table layout, trace payload shapes and price table format.
- Which Claude Agent SDK features map to the permission profiles (allowed-tools lists, permission callbacks).
- Index chunking and the embedding dimension.
- **Open for the user** (resolved before planning): see the builder-check questions.

## 11. Decisions from the builder check (2026-12-22)

| Question | Decision | By |
|---|---|---|
| What does an approval cover in `approved` mode? | The **plan**: a read-only planning step first, then only the plan's edits and commands at runtime. Restart/deploy/send also need their own per-action approval. | User |
| Where does the hub run; can full text leave the host? | Hub, Postgres and dashboard run **on the hospital PC**. Full bodies stay on that host. Dashboard over LAN. | User |
| Local or cloud embeddings? | **Local** multilingual CPU model. | User |
| Account / billing | **Subscription first**, API key per node when needed. Token caps for subscription, dollar caps for API. | User |
| What happens after a `change` finishes? | Code changes: the agent commits to a new branch in a git worktree. The request becomes `delivered` with the branch name and diff summary. The **requester** is told "branch X ready". A **review item** appears in the dashboard. Merging stays manual (non-goal). The worktree is removed when the user merges or discards from the review item, or after 14 days with a warning. Non-code actions (config edit, restart, send) run on the host only as approved plan steps with their per-action approval; they never use a worktree. The target service's interactive session is not interrupted; it sees the branch in git. | Claude (builder's call; user may override) |
| Who confirms a contract? | **The user.** Agents may *propose* and *endorse*, but a contract becomes `agreed` only after the user approves it in the inbox. Until then it is shown to agents as `proposed`, never as binding. | Claude (hospital caution; user may override) |
