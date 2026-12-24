# Orchestra P0 — Core Domain Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the pure core of the cross-service orchestration system. It covers the domain types, the request lifecycle, the approval policy with plan enforcement, usage pricing and budgets, contracts and decisions, and in-memory adapters for every port it uses. Everything is testable with no network, LLM or database.

**Architecture:** A new package `src/orchestra/` holds the core:
- `core/` is pure domain plus ports (`typing.Protocol`). It imports only the standard library and itself.
- `adapters/memory/` implements every port used here, in memory.
- One application service, `OrchestrationService`, drives the lifecycle through the ports.

Later phases add real adapters and never edit the core's rules:
- P1: Postgres, pgvector and the hub API.
- P2: the node daemon and the Agent SDK runtime.
- P3: the dashboard.
- P4: the pilot.

**Tech Stack:** Python 3.11+ (CI 3.11, local 3.12), stdlib `dataclasses`/`enum`/`typing`, pytest, mypy `--strict`, ruff.

**Spec:** `docs/superpowers/specs/2026-12-22-cross-service-orchestration-design.md` (§4 ports, §5 domain, §6.2–6.3 flow and profiles, §6.6 usage, §11 decisions)

## Global Constraints

- `src/orchestra/core/**` imports only the stdlib and `src.orchestra.core`. No pydantic, FastAPI, SQLAlchemy, litellm, `src.agents`, `src.orchestrator` or `src.api`. Task 1 enforces this with a test.
- No service names in code (`argus`, `yasambildirim` and so on appear only in tests as data). No `if service == ...` branches.
- Domain records are `@dataclass(frozen=True)`. State changes return new instances (`dataclasses.replace`).
- Every message/event dataclass that crosses a boundary has `schema_version: int = 1`.
- Policies: `automatic` | `approved`. The default for a new `Service` is `approved`.
- Request kinds: `ask` | `change` | `notify` | `handoff`. `handoff` is treated as `change` by policy.
- `ask` and `notify` never need approval, in either mode.
- In `approved` mode a `change`/`handoff` goes to `planning`, then `awaiting_approval` (with a Plan), then `queued`.
- Plan steps of category `restart`, `deploy` or `send` need a separate per-action approval, even inside an approved plan.
- Contracts become `agreed` only by an operator approval. Agent endorsements never suffice.
- Billing mode per node: `subscription` (caps in tokens, dollars notional) | `api` (caps in USD).
- Builder calls fixed here:
  - automatic chain depth limit `MAX_CHAIN_DEPTH = 5`;
  - approval expiry `APPROVAL_TTL = timedelta(hours=24)`;
  - worktree cleanup after 14 days (P2; only the constant `WORKTREE_TTL = timedelta(days=14)` lives in core).
- Every task: `pytest` green, `mypy src/ --strict` clean, `ruff check .` and `ruff format --check .` clean.
- Branch `feature/orch-p0-core` off `develop`. CHANGELOG `[Unreleased]` is updated in the last task. Push and PR are allowed without asking (user, 2026-12-21). Merge is **user-gated**.

## Review Focus

1. **Duplicate sends** (the same `idempotency_key` submitted twice, as seen in the recon) return the existing request. No second request, no second `request.submitted` trace event. *(Task 5)*
2. **Policy flipped while a request is pending.** A request snapshots the target's policy at submit. Switching the service to `automatic` later does not auto-run a request already `awaiting_approval`. *(Task 5)*
3. **Action outside the approved plan, or a restart without its per-action approval.** `check_action` returns a deny verdict with a reason. Nothing is silently allowed. *(Task 3)*
4. **Runaway automatic chains** (A asks B, B asks A, and so on). The request whose chain depth would exceed `MAX_CHAIN_DEPTH` is rejected with reason `chain_depth_exceeded`. *(Task 5)*
5. **Late or contradictory operator actions.** Approving an expired, rejected or already-approved request raises `InvalidTransition` and changes nothing. *(Tasks 1 and 5)*

---

## File structure

```
src/orchestra/__init__.py                  package marker (docstring only)
src/orchestra/core/__init__.py             re-exports the public core API
src/orchestra/core/types.py                ids, enums, frozen domain records (§5)
src/orchestra/core/lifecycle.py            request state machine
src/orchestra/core/ports.py                Protocols used by the core service
src/orchestra/core/policy.py               routing + plan/action enforcement
src/orchestra/core/usage.py                pricing + budget guard
src/orchestra/core/service.py              OrchestrationService (application service)
src/orchestra/adapters/__init__.py
src/orchestra/adapters/memory.py           in-memory adapters for every port in ports.py
tests/orchestra/__init__.py
tests/orchestra/test_purity.py
tests/orchestra/test_lifecycle.py
tests/orchestra/test_memory_adapters.py
tests/orchestra/test_policy.py
tests/orchestra/test_usage.py
tests/orchestra/test_service.py
tests/orchestra/test_contracts.py
```

---

### Task 1: Domain types, lifecycle state machine, import purity

**Files:**
- Create: `src/orchestra/__init__.py`, `src/orchestra/core/__init__.py`, `src/orchestra/core/types.py`, `src/orchestra/core/lifecycle.py`
- Test: `tests/orchestra/__init__.py`, `tests/orchestra/test_purity.py`, `tests/orchestra/test_lifecycle.py`

**Interfaces — Produces (`types.py`):**
- Aliases: `ServiceName = str`, `NodeName = str`, `RequestId = str`, `ConversationId = str`.
- Enums subclass `enum.StrEnum` (available since Python 3.11, the project floor):
  - `Policy`: `AUTOMATIC="automatic"`, `APPROVED="approved"`
  - `RequestKind`: `ASK="ask"`, `CHANGE="change"`, `NOTIFY="notify"`, `HANDOFF="handoff"`
  - `RequestStatus`: `QUEUED`, `PLANNING`, `AWAITING_APPROVAL`, `RUNNING`, `ANSWERED`, `DELIVERED`, `REJECTED`, `FAILED`, `EXPIRED` (values are lowercase names, e.g. `"awaiting_approval"`)
  - `BillingMode`: `SUBSCRIPTION="subscription"`, `API="api"`
  - `StepCategory`: `EDIT="edit"`, `COMMAND="command"`, `RESTART="restart"`, `DEPLOY="deploy"`, `SEND="send"`
  - `ApprovalSubject`: `PLAN="plan"`, `ACTION="action"`, `CONTRACT="contract"`
  - `Verdict`: `APPROVE="approve"`, `REJECT="reject"`
  - `ContractStatus`: `PROPOSED="proposed"`, `AGREED="agreed"`, `SUPERSEDED="superseded"`
  - `MemoryScope`: `INCLUDE="include"`, `EXCLUDE="exclude"`
- Constants: `MAX_CHAIN_DEPTH = 5`, `APPROVAL_TTL = timedelta(hours=24)`, `WORKTREE_TTL = timedelta(days=14)`.
- Frozen dataclasses. Fields are listed in order; defaults are shown.
  - `Service(name: ServiceName, node: NodeName, path: str, description: str = "", docs: tuple[str, ...] = ("CLAUDE.md",), policy: Policy = Policy.APPROVED, memory: MemoryScope = MemoryScope.INCLUDE, tags: tuple[str, ...] = ())`
  - `Node(name: NodeName, os: str, billing: BillingMode = BillingMode.SUBSCRIPTION, last_heartbeat: datetime | None = None)`
  - `Usage(input_tokens: int = 0, output_tokens: int = 0, cache_tokens: int = 0, model: str = "", cost_usd: float = 0.0)`, with method `total_tokens -> int` (sum of the three token fields) and `__add__(other: Usage) -> Usage` (sums the numbers; keeps `self.model` if set, else `other.model`).
  - `PlanStep(category: StepCategory, target: str, detail: str = "")`. `target` is a file path for `EDIT`, or the exact command text otherwise.
  - `Plan(request_id: RequestId, steps: tuple[PlanStep, ...], risk_notes: str, created_at: datetime, schema_version: int = 1)`
  - `Request(id: RequestId, idempotency_key: str, from_service: ServiceName, to_service: ServiceName, kind: RequestKind, body: str, status: RequestStatus, policy_snapshot: Policy, conversation_id: ConversationId, created_at: datetime, updated_at: datetime, parent_id: RequestId | None = None, depth: int = 0, deadline: datetime | None = None, plan: Plan | None = None, approved_actions: frozenset[int] = frozenset(), reason: str = "", schema_version: int = 1)`. `approved_actions` holds the indexes of plan steps whose per-action approval was granted.
  - `Reply(request_id: RequestId, body: str, usage: Usage, created_at: datetime, delivered_ref: str = "", schema_version: int = 1)`. `delivered_ref` holds e.g. a branch name.
  - `Approval(request_id: str, subject: ApprovalSubject, verdict: Verdict, note: str, decided_at: datetime, step_index: int | None = None)`. Contract approvals put the contract id in `request_id`.
  - `Contract(id: str, name: str, parties: tuple[ServiceName, ...], text: str, version: int, status: ContractStatus, endorsed_by: frozenset[ServiceName], source_request_ids: tuple[RequestId, ...], created_at: datetime)`
  - `DecisionRecord(id: str, scope: str, text: str, source: str, created_at: datetime)`
  - `TraceEvent(seq: int, ts: datetime, type: str, subject_ids: tuple[str, ...], payload: Mapping[str, object], usage: Usage | None = None, schema_version: int = 1)`
- Errors: `class OrchestraError(Exception)`, plus `InvalidTransition(OrchestraError)`, `UnknownService(OrchestraError)`, `PlanRequired(OrchestraError)`.

**Interfaces — Produces (`lifecycle.py`):**
- `ALLOWED: Mapping[RequestStatus, frozenset[RequestStatus]]`, exactly:
  - `QUEUED → {RUNNING, REJECTED, EXPIRED}`
  - `PLANNING → {AWAITING_APPROVAL, FAILED, REJECTED}`
  - `AWAITING_APPROVAL → {QUEUED, PLANNING, REJECTED, EXPIRED}` (`PLANNING` releases a budget-held change into the normal approved path)
  - `RUNNING → {ANSWERED, DELIVERED, FAILED, AWAITING_APPROVAL}` (`AWAITING_APPROVAL` is for a per-action approval mid-run)
  - `ANSWERED`, `DELIVERED`, `REJECTED`, `FAILED`, `EXPIRED` → `{}` (terminal)
- `TERMINAL: frozenset[RequestStatus]` (the five terminal states).
- `transition(req: Request, to: RequestStatus, now: datetime, reason: str = "") -> Request`. Raises `InvalidTransition(f"{req.status} -> {to}")` when not allowed. Otherwise returns a copy with `status=to` and `updated_at=now`, and `reason` set if given.

- [ ] **Step 1: Write the failing tests**

```python
# tests/orchestra/test_purity.py
import ast, pathlib
CORE = pathlib.Path("src/orchestra/core")
def test_core_imports_only_stdlib_and_itself():
    allowed_prefixes = ("src.orchestra.core",)
    import sys
    stdlib = set(sys.stdlib_module_names)
    for f in CORE.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for n in names:
                assert n.split(".")[0] in stdlib or n.startswith(allowed_prefixes), f"{f}: {n}"
```

```python
# tests/orchestra/test_lifecycle.py — names and assertions
def test_queued_to_running_sets_status_and_updated_at(): ...   # status RUNNING, updated_at == now, created_at unchanged
def test_terminal_states_reject_any_transition(): ...          # for each s in TERMINAL, transition(..., QUEUED) raises InvalidTransition
def test_awaiting_approval_to_queued_allowed_to_running_not(): ... # QUEUED ok; RUNNING raises
def test_transition_records_reason(): ...                      # reason="chain_depth_exceeded" kept on REJECTED
def test_transition_does_not_mutate_original(): ...            # original.status unchanged
def test_usage_add_and_total_tokens(): ...                     # Usage(1,2,3,"m",0.5)+Usage(4,5,6,"",1.0) == Usage(5,7,9,"m",1.5); total_tokens == 21
def test_service_defaults_to_approved_policy(): ...            # Service("x","n","/p").policy is Policy.APPROVED
```

Build requests in tests with a local helper `make_request(**overrides) -> Request`, in `tests/orchestra/__init__.py`, with fixed datetimes.

- [ ] **Step 2: Run** `pytest tests/orchestra -v`. Expected: FAIL (ImportError: `src.orchestra`).
- [ ] **Step 3: Implement** `types.py` and `lifecycle.py` per the Interfaces. `core/__init__.py` re-exports all public names.
- [ ] **Step 4: Run** `pytest tests/orchestra -v && mypy src/ --strict && ruff check . && ruff format --check .`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(orchestra): core domain types and request lifecycle`

---

### Task 2: Ports and in-memory adapters

**Files:**
- Create: `src/orchestra/core/ports.py`, `src/orchestra/adapters/__init__.py`, `src/orchestra/adapters/memory.py`
- Test: `tests/orchestra/test_memory_adapters.py`

**Interfaces:**
- Consumes: Task 1 types.
- Produces (`ports.py`, all `typing.Protocol`):
  - `Clock`: `now() -> datetime` (timezone-aware UTC).
  - `IdGenerator`: `new_id(prefix: str) -> str`.
  - `ServiceRegistry`: `get(name: ServiceName) -> Service | None`; `list() -> list[Service]`; `upsert(service: Service) -> None`; `get_node(name: NodeName) -> Node | None`; `upsert_node(node: Node) -> None`.
  - `RequestRepository`: `add(req: Request) -> None`; `get(id: RequestId) -> Request | None`; `by_idempotency_key(key: str) -> Request | None`; `update(req: Request) -> None` (raises `KeyError` if missing); `list(status: RequestStatus | None = None) -> list[Request]`; `add_reply(reply: Reply) -> None`; `get_reply(id: RequestId) -> Reply | None`; `add_approval(a: Approval) -> None`; `approvals_for(id: str) -> list[Approval]`.
  - `MessageQueue`: `enqueue(req_id: RequestId, node: NodeName) -> None`; `claim(node: NodeName) -> RequestId | None` (FIFO per node; a claimed id is not returned again); `ack(req_id: RequestId) -> None`.
  - `TraceStore`: `append(type: str, subject_ids: tuple[str, ...], payload: Mapping[str, object], ts: datetime, usage: Usage | None = None) -> TraceEvent` (assigns `seq`, 0-based, monotonic); `list(subject_id: str | None = None) -> list[TraceEvent]`.
  - `ApprovalChannel`: `notify_pending(req: Request) -> None`; `notify_contract(contract: Contract) -> None`.
  - `KnowledgeRepository`: `add_contract(c: Contract) -> None`; `get_contract(id: str) -> Contract | None`; `update_contract(c: Contract) -> None`; `contracts(name: str | None = None) -> list[Contract]`; `add_decision(d: DecisionRecord) -> None`; `decisions(scope: str | None = None) -> list[DecisionRecord]`.
  - `UsageLedger`: `record(service: ServiceName, usage: Usage, at: datetime) -> None`; `total_for_day(service: ServiceName, day: date) -> Usage`.
- Produces (`adapters/memory.py`): `FixedClock(start: datetime)` with `advance(delta: timedelta) -> None`; `SequentialIds()` returning `f"{prefix}-{n}"` with `n` starting at 1; and `InMemoryRegistry`, `InMemoryRequests`, `InMemoryQueue`, `InMemoryTrace`, `RecordingApprovalChannel` (lists `.pending` and `.contracts`), `InMemoryKnowledge`, `InMemoryUsageLedger`. Each satisfies its Protocol structurally.

- [ ] **Step 1: Write the failing tests** in `tests/orchestra/test_memory_adapters.py`:
  - `test_queue_fifo_per_node_and_claim_once`: enqueue r1, r2 on `n1` and r3 on `n2`. Claim on `n1` gives r1, then r2, then None. Claim on `n2` gives r3.
  - `test_trace_seq_monotonic_from_zero_and_filter_by_subject`: seqs `[0, 1, 2]`. `list("r1")` returns only events whose `subject_ids` contain `"r1"`.
  - `test_requests_by_idempotency_key_and_update_missing_raises`.
  - `test_usage_ledger_sums_per_service_per_day`: two records on the same UTC day are summed; a record the next day is separate.
  - `test_adapters_satisfy_protocols`: every Protocol in `ports.py` is `@runtime_checkable`. For every adapter/port pair, assert `isinstance(adapter, Port)`. mypy only checks `src/`, so the runtime check is the real assertion.
  - `test_sequential_ids`: `new_id("req")` returns `"req-1"`, then `"req-2"`.
- [ ] **Step 2: Run** `pytest tests/orchestra/test_memory_adapters.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** `ports.py` and `adapters/memory.py`.
- [ ] **Step 4: Run** the full gate (Task 1 Step 4 command). Expected: pass.
- [ ] **Step 5: Commit** `feat(orchestra): core ports and in-memory adapters`

---

### Task 3: Policy — routing and plan/action enforcement

**Files:**
- Create: `src/orchestra/core/policy.py`
- Test: `tests/orchestra/test_policy.py`

**Interfaces:**
- Consumes: Task 1 types.
- Produces:
  - `needs_approval(kind: RequestKind) -> bool`: True for `CHANGE` and `HANDOFF`.
  - `initial_status(kind: RequestKind, policy: Policy) -> RequestStatus`: `ASK`/`NOTIFY` give `QUEUED`; `CHANGE`/`HANDOFF` give `QUEUED` under `AUTOMATIC` and `PLANNING` under `APPROVED`.
  - `PER_ACTION_CATEGORIES: frozenset[StepCategory] = {RESTART, DEPLOY, SEND}`.
  - `@dataclass(frozen=True) class ActionCheck: allowed: bool; reason: str; step_index: int | None = None`.
  - `check_action(req: Request, category: StepCategory, target: str) -> ActionCheck`. Rules, in order:
    1. `req.kind` in (`ASK`, `NOTIFY`): allowed only if `category` is neither `EDIT` nor in `PER_ACTION_CATEGORIES`. A `COMMAND` is allowed; the read-only command allow-list is enforced by the runtime in P2, not here. Otherwise deny with reason `"read_only_request"`.
    2. `req.policy_snapshot` is `AUTOMATIC` and kind is `CHANGE`/`HANDOFF`: allow `EDIT`/`COMMAND`. `PER_ACTION_CATEGORIES` give deny `"per_action_approval_required"`. The spec says restart/deploy/send are never available in automatic mode unless listed per service; the per-service list is a P2 config, so core denies.
    3. `APPROVED` with `req.plan is None`: deny `"no_approved_plan"`.
    4. `APPROVED` with a plan: find the first index `i` where `steps[i].category == category and steps[i].target == target` (exact match). None gives deny `"not_in_plan"`. If found and the category is in `PER_ACTION_CATEGORIES` and `i not in req.approved_actions`: deny `"per_action_approval_required"` with `step_index=i`. Otherwise allow with `step_index=i`.

- [ ] **Step 1: Write the failing tests** in `tests/orchestra/test_policy.py`:
  - `test_initial_status_table`: parametrized over all 8 (kind, policy) pairs with the expected statuses above.
  - `test_ask_allows_command_denies_edit_and_restart`: reasons `"read_only_request"`.
  - `test_automatic_change_allows_edit_denies_restart`: reason `"per_action_approval_required"`.
  - `test_approved_without_plan_denied`: reason `"no_approved_plan"`.
  - `test_approved_plan_allows_listed_edit_denies_unlisted`: plan `[EDIT src/a.py]`; `EDIT src/a.py` is allowed with `step_index` 0; `EDIT src/b.py` is denied `"not_in_plan"`.
  - `test_plan_target_match_is_exact`: `EDIT src/a.py ` (trailing space) is denied `"not_in_plan"`.
  - `test_restart_in_plan_needs_per_action_approval`: plan `[RESTART "docker restart yb"]`. Denied with `step_index=0`; after `approved_actions=frozenset({0})` it is allowed.
- [ ] **Step 2: Run** `pytest tests/orchestra/test_policy.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `policy.py`.
- [ ] **Step 4: Run** the full gate. Expected: pass.
- [ ] **Step 5: Commit** `feat(orchestra): approval routing and plan-scoped action checks`

---

### Task 4: Usage pricing and budget guard

**Files:**
- Create: `src/orchestra/core/usage.py`
- Test: `tests/orchestra/test_usage.py`

**Interfaces:**
- Consumes: Task 1 (`Usage`, `BillingMode`, `RequestKind`), Task 2 (`UsageLedger`).
- Produces:
  - `@dataclass(frozen=True) class ModelPrice: input_per_mtok: float; output_per_mtok: float; cache_per_mtok: float`.
  - `@dataclass(frozen=True) class PriceTable: version: str; models: Mapping[str, ModelPrice]` with `price(usage: Usage) -> Usage`. It returns `usage` with `cost_usd` computed as `(in*ip + out*op + cache*cp) / 1_000_000`, rounded to 6 decimals. An unknown model gives `cost_usd=0.0`. It never raises.
  - `@dataclass(frozen=True) class Budget: daily_tokens: int | None = None; daily_usd: float | None = None`.
  - `@dataclass(frozen=True) class BudgetCheck: over: bool; reason: str`.
  - `check_budget(spent: Usage, budget: Budget, billing: BillingMode) -> BudgetCheck`:
    - `SUBSCRIPTION` compares `spent.total_tokens >= budget.daily_tokens` (when set); reason `"daily_token_cap"`.
    - `API` compares `spent.cost_usd >= budget.daily_usd` (when set); reason `"daily_usd_cap"`.
    - A cap that is `None` means no cap. The comparison is on the cap of the node's billing mode only.
  - `over_budget_status(kind: RequestKind) -> RequestStatus | None`: `CHANGE`/`HANDOFF` give `AWAITING_APPROVAL`; `ASK`/`NOTIFY` give `REJECTED` (the reason is set by the service as `"budget_exceeded"`).

- [ ] **Step 1: Write the failing tests**:
  - `test_price_known_model`: 1_000_000 input at 3.0, 500_000 output at 15.0 and 0 cache give `cost_usd == 10.5`.
  - `test_price_unknown_model_is_zero_and_keeps_tokens`.
  - `test_subscription_ignores_usd_cap_uses_tokens`: spent `cost_usd=999` with `daily_usd=1` and `daily_tokens=None` gives not over.
  - `test_api_ignores_token_cap_uses_usd`.
  - `test_cap_reached_at_equality`: tokens equal to the cap give over, reason `"daily_token_cap"`.
  - `test_over_budget_status_by_kind`.
- [ ] **Step 2: Run** `pytest tests/orchestra/test_usage.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `usage.py`.
- [ ] **Step 4: Run** the full gate. Expected: pass.
- [ ] **Step 5: Commit** `feat(orchestra): usage pricing and per-mode budget guard`

---

### Task 5: OrchestrationService — request lifecycle

**Files:**
- Create: `src/orchestra/core/service.py`
- Test: `tests/orchestra/test_service.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - `class OrchestrationService.__init__(self, *, registry: ServiceRegistry, requests: RequestRepository, queue: MessageQueue, trace: TraceStore, approvals: ApprovalChannel, knowledge: KnowledgeRepository, ledger: UsageLedger, prices: PriceTable, budgets: Mapping[ServiceName, Budget], clock: Clock, ids: IdGenerator) -> None`.
  - `submit(self, *, from_service: ServiceName, to_service: ServiceName, kind: RequestKind, body: str, idempotency_key: str, parent_id: RequestId | None = None) -> Request`:
    1. If `by_idempotency_key` hits, return that request; do nothing else.
    2. Unknown `to_service` or `from_service` raises `UnknownService(name)`. `from_service == to_service` raises `OrchestraError("self_request")`.
    3. `depth = parent.depth + 1` if `parent_id` is set (an unknown parent raises `OrchestraError("unknown_parent")`), else 0. `conversation_id` is the parent's, else a new `ids.new_id("conv")`.
    4. The status is `initial_status(kind, target.policy)`, with `policy_snapshot=target.policy` and `deadline = now + APPROVAL_TTL`.
    5. If `depth > MAX_CHAIN_DEPTH`, the status is `REJECTED` with reason `"chain_depth_exceeded"`.
    6. Budget (skipped if already `REJECTED`): `today = clock.now().date()` (UTC). The billing mode is `registry.get_node(target.node).billing`, or `BillingMode.SUBSCRIPTION` if the node is unregistered. The budget is `budgets.get(to_service, Budget())`. `spent = ledger.total_for_day(to_service, today)`. If `check_budget(...)` is over, apply `over_budget_status(kind)`. `AWAITING_APPROVAL` reason `"budget_exceeded"` (and `ApprovalChannel.notify_pending`); `REJECTED` reason `"budget_exceeded"`.
    7. Persist; trace `"request.submitted"` with payload `{kind, from, to, status, depth}`. If `QUEUED`, `queue.enqueue(id, target.node)`. If `PLANNING`, `queue.enqueue(id, target.node)` too (the node runs the read-only planning step).
  - `attach_plan(self, req_id: RequestId, steps: Sequence[PlanStep], risk_notes: str) -> Request`: requires status `PLANNING`, else `InvalidTransition`. Duplicate `(category, target)` steps raise `OrchestraError("duplicate_plan_step")` (Task 3 review ruling: per-action approvals are keyed by first index). Creates the `Plan`, transitions to `AWAITING_APPROVAL`, resets `deadline = now + APPROVAL_TTL`, calls `notify_pending`, traces `"plan.attached"`.
  - `decide(self, req_id: RequestId, verdict: Verdict, note: str = "", step_index: int | None = None) -> Request`:
    - `step_index is None` decides the plan. `APPROVE` moves `AWAITING_APPROVAL` to `QUEUED` (enqueue); `REJECT` moves it to `REJECTED`.
    - A budget hold has `plan is None` and reason `"budget_exceeded"`. Its `APPROVE` moves it to `initial_status(kind, policy_snapshot)`, so an approved-mode change still goes through `PLANNING` and never runs without a plan, then enqueues.
    - `step_index` set is a per-action approval for a request in `AWAITING_APPROVAL` mid-run. `APPROVE` adds the index to `approved_actions` and moves to `QUEUED`; `REJECT` moves to `REJECTED`.
    - Records an `Approval` and traces `"approval.decided"`.
    - A request whose deadline has passed is first expired (via `expire_overdue`), and the decision then raises `InvalidTransition`.
  - `claim(self, node: NodeName) -> Request | None`: `queue.claim`, then the request moves `QUEUED`→`RUNNING` (traced `"request.running"`). A claimed `PLANNING` request is returned as-is; it stays `PLANNING` while the node plans.
  - `request_action_approval(self, req_id: RequestId, step_index: int) -> Request`: `RUNNING`→`AWAITING_APPROVAL`, reason `f"action:{step_index}"`, resets `deadline = now + APPROVAL_TTL`, `notify_pending`, trace `"approval.requested"`.
  - `complete(self, req_id: RequestId, body: str, usage: Usage, delivered_ref: str = "") -> Reply`: prices the usage, records it in the ledger under `to_service`, and transitions `RUNNING` to `DELIVERED` if `delivered_ref` is set, else to `ANSWERED`. Stores the `Reply`, `queue.ack`, and traces `"request.completed"` with `usage`.
  - `fail(self, req_id: RequestId, error: str) -> Request`: `RUNNING|PLANNING`→`FAILED`, reason set, traced `"request.failed"`.
  - `expire_overdue(self) -> list[Request]`: every `QUEUED`/`AWAITING_APPROVAL` request with `deadline < now` becomes `EXPIRED` (traced `"request.expired"`).

- [ ] **Step 1: Write the failing tests** in `tests/orchestra/test_service.py`. A fixture wires all in-memory adapters, a `FixedClock` and services `a` (`node n1`, `AUTOMATIC`) and `b` (`node n2`, `APPROVED`):
  - `test_ask_to_approved_service_is_queued_on_target_node`: status `QUEUED`; `claim("n2")` returns it as `RUNNING`.
  - `test_duplicate_idempotency_key_returns_same_request_single_trace`: Review Focus 1.
  - `test_unknown_and_self_targets_raise`.
  - `test_change_to_approved_goes_planning_then_awaiting_with_plan_then_queued`: full path; the `ApprovalChannel` received it once.
  - `test_policy_flip_does_not_release_pending_request`: Review Focus 2. Submit `CHANGE` to `b`, attach a plan, upsert `b` as `AUTOMATIC`. The request is still `AWAITING_APPROVAL` and `policy_snapshot` is still `APPROVED`.
  - `test_change_to_automatic_is_queued_directly`.
  - `test_chain_depth_limit`: Review Focus 4. Build a parent chain of depth 5 (allowed); the next one is `REJECTED` with reason `"chain_depth_exceeded"`.
  - `test_decide_on_expired_raises_and_stays_expired`: Review Focus 5. Advance the clock 25 h, then `decide(APPROVE)` raises `InvalidTransition`; the status is `EXPIRED`.
  - `test_double_approve_raises`: Review Focus 5.
  - `test_per_action_approval_round_trip`: running request → `request_action_approval(id, 0)`, status `AWAITING_APPROVAL`, then `decide(APPROVE, step_index=0)` gives `QUEUED` with `0 in approved_actions`.
  - `test_complete_prices_usage_records_ledger_and_delivered_ref`: with a price table for `"m"`, `reply.usage.cost_usd > 0`, `ledger.total_for_day("b", today)` equals the priced usage, and status `DELIVERED` when `delivered_ref="orch/req-1"`.
  - `test_budget_over_rejects_ask_and_holds_change`: subscription node, `daily_tokens=10`, ledger pre-filled with 10 tokens for `b`. `ASK` to `b` gives `REJECTED` (`"budget_exceeded"`). `CHANGE` to `b` gives `AWAITING_APPROVAL` (`"budget_exceeded"`, `plan is None`). `decide(APPROVE)` on it gives `PLANNING`, because `b` is approved-mode, never `QUEUED` without a plan.
  - `test_attach_plan_rejects_duplicate_steps`: two identical `RESTART` steps raise `OrchestraError("duplicate_plan_step")`; status stays `PLANNING`.
  - `test_every_transition_is_traced_in_order`: the event types for one change flow equal `["request.submitted","plan.attached","approval.decided","request.running","request.completed"]`.
- [ ] **Step 2: Run** `pytest tests/orchestra/test_service.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `service.py`.
- [ ] **Step 4: Run** the full gate. Expected: pass.
- [ ] **Step 5: Commit** `feat(orchestra): orchestration service request lifecycle`

---

### Task 6: Contracts and decisions; docs

**Files:**
- Create: `src/orchestra/core/knowledge.py`. It holds `KnowledgeService(*, registry, knowledge, trace, approvals, clock, ids)`, which contains the contract and decision logic. *(Ruling after Task 5: `service.py` is already ~370 lines.)*
- Modify: `src/orchestra/core/service.py`. `OrchestrationService` builds one `KnowledgeService` from its own ports and exposes the methods below as one-line delegations, so callers see one service. Also modify `src/orchestra/core/__init__.py`, `CHANGELOG.md` and `docs/03_roadmap.md`.
- Test: `tests/orchestra/test_contracts.py`

**Interfaces:**
- Consumes: Task 5 service, Task 2 `KnowledgeRepository`.
- Produces: methods on `KnowledgeService`, each delegated from `OrchestrationService` with the same signature.
  - `propose_contract(self, *, name: str, parties: Sequence[ServiceName], text: str, proposer: ServiceName, source_request_ids: Sequence[RequestId] = ()) -> Contract`:
    - The proposer must be in `parties` and every party must be registered (`UnknownService`).
    - `version` is the highest version for that name plus 1. The status is `PROPOSED` and `endorsed_by={proposer}`.
    - Calls `notify_contract` and traces `"contract.proposed"`.
  - `endorse_contract(self, contract_id: str, service: ServiceName) -> Contract`: the service must be a party (`OrchestraError("not_a_party")`). Adds it to `endorsed_by`; the status **stays** `PROPOSED`. Traced `"contract.endorsed"`.
  - `decide_contract(self, contract_id: str, verdict: Verdict, note: str = "") -> Contract`:
    - Only a `PROPOSED` contract can be decided (`InvalidTransition`).
    - `APPROVE` sets it to `AGREED` and every earlier `AGREED` version with the same name to `SUPERSEDED`. `REJECT` sets it to `SUPERSEDED`.
    - Records an `Approval(subject=CONTRACT)` and traces `"contract.decided"`.
  - `binding_contracts(self, service: ServiceName) -> list[Contract]`: only `AGREED` contracts where the service is a party.
  - `record_decision(self, *, scope: str, text: str, source: str) -> DecisionRecord`: traced `"decision.recorded"`.

- [ ] **Step 1: Write the failing tests**:
  - `test_contract_needs_operator_approval_even_when_all_parties_endorse`: propose by `a` with parties `(a, b)`, `b` endorses. The status is still `PROPOSED` and `binding_contracts("a") == []`.
  - `test_approve_agrees_and_supersedes_previous_version`: v1 agreed, v2 proposed and approved, so v1 is `SUPERSEDED` and v2 `AGREED`. `binding_contracts` returns `[v2]`.
  - `test_non_party_cannot_endorse_and_proposer_must_be_party`.
  - `test_decide_twice_raises`.
  - `test_record_decision_traced`.
- [ ] **Step 2: Run** `pytest tests/orchestra/test_contracts.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the methods.
- [ ] **Step 4: Run** the full gate: `pytest && mypy src/ --strict && ruff check . && ruff format --check .`. Expected: all pass, with the existing 390 tests unchanged.
- [ ] **Step 5: Docs**:
  - CHANGELOG `[Unreleased]` `#### Added (Orchestra P0 — cross-service orchestration core)`, listing domain/lifecycle, plan-scoped approvals, budgets, contracts and in-memory adapters.
  - Roadmap: add the Orchestra track P0–P4 with P0 done.
- [ ] **Step 6: Commit** `feat(orchestra): contracts and decisions with operator approval`
- [ ] **Step 7:** Push `feature/orch-p0-core` and open a PR to `develop`. Merge is the **user gate**.

---

## Follow-on plans (written after P0 merges, one per phase, from the same spec)

- **P1 Hub:** *Required (final review I2):* the queue gets a lease (visibility timeout) with `SKIP LOCKED`; an expired lease is reaped, not re-delivered (P1 plan ruling R1: re-running a half-done change is unsafe). A PLANNING or RUNNING request whose lease expires is failed with a traced `request.failed`, reason `lease_expired`, so a dead node never leaves a request running forever. *Required (final review T6-M1):* replace the `RequestRepository` dependency of `KnowledgeService` with a narrower `ApprovalStore` port. *Required (final review M3):* add a unique index on `(from_service, idempotency_key)`. *Required (final re-review):* `cancel` first expires an overdue request, so an overdue request ends as `expired` and not `cancelled`. The operator identity is validated against the hub's authenticated user and stored on the `Approval` record, not only in the trace. *Required (Task 5 review):* the service reads, checks, then writes. Postgres adapters must use conditional updates (`UPDATE … WHERE id=? AND status=?`) or row locks, and each `OrchestrationService` mutating method (notably `complete`: request update, reply and ledger) must run as one transaction (unit of work). Postgres adapters for `RequestRepository`, `MessageQueue` (`SKIP LOCKED` + `LISTEN/NOTIFY`), `TraceStore`, `ServiceRegistry` (seeded from YAML), `KnowledgeRepository` and `UsageLedger`; Alembic migrations; pgvector `MemoryStore` with a local `Embedder`; rule-based `Redactor`; FastAPI hub API + WS.
- **P2 Node:** *Required (final review M1):* per-action approvals become one-shot. A new `consume_action(req_id, step_index)` uses up the approval when the step runs, so one approved restart allows exactly one restart. Until then, an approval allows unlimited repeats of that step within the run; this is a known P0 limitation. *Required (final review M2):* the runtime applies the read-profile allow-list (read-only commands) before `authorize_action`, so plans don't have to list every read command. *Required:* the runtime enforces every action through `OrchestrationService.authorize_action`, which traces denials, and never through `check_action` directly. *Required (Task 5 fix):* when an automatic-policy change needs a restart, deploy or send, the core denies it (`per_action_approval_required`, no step index). That is fail-closed and correct per spec. P2 adds a core method, `escalate_to_plan(req_id)`. It moves a RUNNING automatic change to PLANNING with `policy_snapshot=APPROVED`, so the work goes through plan approval and per-action approval. It also adds the per-service allow-list for automatic-mode restarts. Windows node daemon, `NodeTransport` (HTTPS/WS + node token), `AgentRuntime` (Agent SDK, with a CLI fallback for subscription logins) enforcing every action through `OrchestrationService.authorize_action` from its permission callbacks, worktree lifecycle (`WORKTREE_TTL`), `orchestrator` MCP server, transition hook for native `SendMessage`.
- **P3 Dashboard:** services map, conversations/trace, approvals (plan, action and contract), services/policy toggles, usage, memory search (EVA-UI `modern`).
- **P4 Pilot:** Argus, YasamBildirim and YasamPanel on the hospital PC; then Linux-Server and the pano repos.

**Deferred from P0 (not built yet; final review M8):** the per-request token/USD cap from spec §6.6 (only daily caps exist; moved to P2, because only the runtime can stop an agent mid-run: P1 plan ruling R2), `Node.capabilities` from §5 (P2, together with the node daemon), and the `AgentSession` record from §5 (P2, together with `AgentRuntime`).
