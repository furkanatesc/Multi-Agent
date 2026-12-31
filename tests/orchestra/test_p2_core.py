"""P2 core contract: one-shot actions, escalate, caps, CAS, prepare/store."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from src.orchestra.adapters.memory import (
    FixedClock,
    HashEmbedder,
    InMemoryKnowledge,
    InMemoryMemoryStore,
    InMemoryRegistry,
    InMemoryRequests,
    InMemoryTrace,
    SequentialIds,
)
from src.orchestra.adapters.redaction import RuleRedactor
from src.orchestra.core import (
    QUEUE_LEASE,
    BillingMode,
    ConcurrentUpdate,
    Contract,
    ContractStatus,
    DuplicateIdempotencyKey,
    InvalidTransition,
    MemoryKind,
    MemoryScope,
    MemoryService,
    Node,
    OrchestraError,
    PlanStep,
    Reply,
    Request,
    RequestCap,
    RequestKind,
    RequestStatus,
    Service,
    StepCategory,
    Usage,
    Verdict,
)
from src.orchestra.core.types import Policy
from src.orchestra.core.usage import Budget
from tests.orchestra import T0, make_request
from tests.orchestra.test_service import Env, _env, _running_change, _submit

_S = RequestStatus
EDIT = PlanStep(StepCategory.EDIT, "src/a.py")
RESTART = PlanStep(StepCategory.RESTART, "svc")


def _types(env: Env) -> list[str]:
    return [e.type for e in env.trace.list()]


def _running_with_restart(env: Env) -> Request:
    req = _submit(env, RequestKind.CHANGE)
    assert env.svc.claim("n2") is not None
    env.svc.attach_plan(req.id, (EDIT, RESTART), "r")
    env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    assert env.svc.claim("n2") is not None
    env.svc.request_action_approval(req.id, 1)
    env.svc.decide(req.id, Verdict.APPROVE, operator="op", step_index=1)
    running = env.svc.claim("n2")
    assert running is not None and running.status is _S.RUNNING
    return running


def test_per_action_approval_is_one_shot() -> None:
    env = _env()
    req = _running_with_restart(env)
    first = env.svc.authorize_action(req.id, StepCategory.RESTART, "svc")
    assert first.allowed
    second = env.svc.authorize_action(req.id, StepCategory.RESTART, "svc")
    assert not second.allowed
    assert second.reason == "per_action_approval_required"
    assert second.step_index == 1
    consumed = [e for e in env.trace.list(req.id) if e.type == "action.consumed"]
    assert len(consumed) == 1 and consumed[0].payload["step_index"] == 1
    stored = env.requests.get(req.id)
    assert stored is not None and stored.approved_actions == frozenset()


def test_escalate_to_plan_moves_running_automatic_change() -> None:
    env = _env()
    req = _submit(env, RequestKind.CHANGE, to="a", frm="b")
    running = env.svc.claim("n1")
    assert running is not None and running.status is _S.RUNNING
    moved = env.svc.escalate_to_plan(req.id)
    assert moved.status is _S.PLANNING and moved.policy_snapshot is Policy.APPROVED
    stored = env.requests.get(req.id)
    assert stored == moved
    assert "request.escalated" in _types(env)
    again = env.svc.claim("n1")  # claim released, re-enqueued as a planning run
    assert again is not None and again.id == req.id
    assert again.status is _S.PLANNING


def test_escalate_to_plan_rejects_other_states() -> None:
    env = _env()
    ask = _submit(env, RequestKind.ASK, to="a", frm="b", key="k-ask")
    running_ask = env.svc.claim("n1")
    assert running_ask is not None and running_ask.id == ask.id
    assert running_ask.status is _S.RUNNING
    with pytest.raises(InvalidTransition):
        env.svc.escalate_to_plan(ask.id)
    approved = _running_change(env)  # policy APPROVED
    with pytest.raises(InvalidTransition):
        env.svc.escalate_to_plan(approved.id)
    queued = _submit(env, RequestKind.CHANGE, to="a", frm="b", key="k-q")
    assert queued.status is _S.QUEUED
    with pytest.raises(InvalidTransition):
        env.svc.escalate_to_plan(queued.id)


def test_escalate_without_claim_raises_and_changes_nothing() -> None:
    env = _env()
    req = _submit(env, RequestKind.CHANGE, to="a", frm="b")
    running = env.svc.claim("n1")
    assert running is not None
    env.clock.advance(QUEUE_LEASE + timedelta(seconds=1))  # lease lapsed
    with pytest.raises(InvalidTransition, match="escalate_without_claim"):
        env.svc.escalate_to_plan(req.id)
    assert env.requests.get(req.id) == running
    assert "request.escalated" not in _types(env)


def test_fail_records_partial_usage() -> None:
    env = _env()
    req = _submit(env)
    env.svc.claim("n2")
    failed = env.svc.fail(
        req.id,
        "request_budget_exceeded",
        Usage(input_tokens=10, output_tokens=5, model="m"),
    )
    assert failed.status is _S.FAILED
    assert env.ledger.total_for_day("b", T0.date()).total_tokens == 15
    event = [e for e in env.trace.list(req.id) if e.type == "request.failed"][-1]
    assert event.usage is not None and event.usage.total_tokens == 15
    assert event.usage.cost_usd > 0


def test_request_cap_follows_billing() -> None:
    budget = Budget(per_request_tokens=1000, per_request_usd=2.0)
    env = _env(budgets={"b": budget, "a": budget})
    env.registry.upsert_node(Node("n2", os="linux", billing=BillingMode.API))
    sub = _submit(env, to="a", frm="b", key="k-a")
    api = _submit(env, to="b", frm="a", key="k-b")
    assert env.svc.request_cap(sub.id) == RequestCap(1000, None)
    assert env.svc.request_cap(api.id) == RequestCap(None, 2.0)


class _RacyRequests(InMemoryRequests):
    """Another writer inserts the same key between the lookup and the add."""

    def __init__(self, rival: Request) -> None:
        super().__init__()
        self._rival = rival
        self._raced = False

    def by_idempotency_key(self, from_service: str, key: str) -> Request | None:
        if not self._raced:
            return None
        return super().by_idempotency_key(from_service, key)

    def add(self, req: Request) -> None:
        if not self._raced:
            self._raced = True
            super().add(self._rival)
            raise DuplicateIdempotencyKey(req.idempotency_key)
        super().add(req)


def _racy_env(rival_body: str) -> tuple[Env, Request]:
    env = _env()
    rival = Request(
        id="req-rival",
        idempotency_key="k1",
        from_service="a",
        to_service="b",
        kind=RequestKind.ASK,
        body=rival_body,
        status=_S.QUEUED,
        policy_snapshot=Policy.APPROVED,
        conversation_id="conv-r",
        created_at=T0,
        updated_at=T0,
    )
    racy = _RacyRequests(rival)
    env.svc._requests = racy  # noqa: SLF001
    return env, rival


def test_concurrent_submit_replays() -> None:
    env, rival = _racy_env("please")
    got = _submit(env)
    assert got == rival


def test_concurrent_submit_with_other_body_conflicts() -> None:
    env, _ = _racy_env("different")
    with pytest.raises(OrchestraError, match="idempotency_conflict"):
        _submit(env)


def test_inmemory_add_raises_duplicate_idempotency_key() -> None:
    env = _env()
    req = _submit(env)
    with pytest.raises(DuplicateIdempotencyKey):
        env.requests.add(replace(req, id="req-other"))


def test_contract_cas() -> None:
    k = InMemoryKnowledge()
    c = Contract(
        "c1", "api", ("a", "b"), "t", 1, ContractStatus.PROPOSED, frozenset(), (), T0
    )
    k.add_contract(c)
    read = k.get_contract("c1")
    assert read is not None and read.row_version == 0
    k.update_contract(replace(read, text="one"), expected_version=0)
    after = k.get_contract("c1")
    assert after is not None and after.row_version == 1 and after.text == "one"
    with pytest.raises(ConcurrentUpdate):
        k.update_contract(replace(read, text="two"), expected_version=0)


class _Rig:
    def __init__(self) -> None:
        self.registry = InMemoryRegistry()
        self.registry.upsert(Service("alpha", node="n", path="/a"))
        self.trace = InMemoryTrace()
        self.store = InMemoryMemoryStore()
        self.calls = 0
        orig = self.store.replace_source

        def counting(*a: object, **k: object) -> None:
            self.calls += 1
            orig(*a, **k)  # type: ignore[arg-type]

        self.store.replace_source = counting  # type: ignore[method-assign]
        self.memory = MemoryService(
            registry=self.registry,
            store=self.store,
            embedder=HashEmbedder(),
            redactor=RuleRedactor(),
            trace=self.trace,
            clock=FixedClock(T0),
            ids=SequentialIds(),
        )


def test_prepare_then_store_rechecks_policy() -> None:
    rig = _Rig()
    prepared = rig.memory.prepare("alpha", MemoryKind.DOC, "CLAUDE.md", "hello world")
    assert prepared is not None and len(prepared.chunks) == 1
    rig.registry.upsert(
        Service("alpha", node="n", path="/a", memory=MemoryScope.EXCLUDE)
    )
    assert rig.memory.store(prepared) == 0
    assert rig.calls == 0
    assert [e.type for e in rig.trace.list()] == ["memory.skipped"]


def test_prepare_makes_no_store_or_trace_calls() -> None:
    rig = _Rig()
    prepared = rig.memory.prepare("alpha", MemoryKind.DOC, "CLAUDE.md", "hello world")
    assert prepared is not None
    assert rig.calls == 0 and rig.trace.list() == []
    assert rig.memory.store(prepared) == 1
    assert rig.calls == 1
    assert [e.type for e in rig.trace.list()] == ["memory.ingested"]


def test_prepare_returns_none_for_excluded_service() -> None:
    rig = _Rig()
    rig.registry.upsert(
        Service("alpha", node="n", path="/a", memory=MemoryScope.EXCLUDE)
    )
    assert rig.memory.prepare("alpha", MemoryKind.DOC, "x", "t") is None
    assert rig.trace.list() == []


def _gated_rig() -> _Rig:
    rig = _Rig()
    rig.registry.upsert(Service("beta", node="n", path="/b"))
    return rig


def _exclude(rig: _Rig, name: str) -> None:
    rig.registry.upsert(Service(name, node="n", path="/x", memory=MemoryScope.EXCLUDE))


def test_reply_store_rechecks_sender() -> None:
    rig = _gated_rig()
    req = replace(make_request(), from_service="beta", to_service="alpha")
    reply = Reply(req.id, "answer", Usage(), T0)
    prepared = rig.memory.prepare_reply(req, reply)
    assert prepared is not None
    _exclude(rig, "beta")  # the sender, not the owner
    assert rig.memory.store(prepared) == 0
    assert rig.calls == 0
    assert [e.type for e in rig.trace.list()] == ["memory.skipped"]


def test_contract_store_rechecks_every_party() -> None:
    rig = _gated_rig()
    c = Contract(
        "c1", "api", ("alpha", "beta"), "text", 1, ContractStatus.AGREED,
        frozenset(), (), T0,
    )  # fmt: skip
    prepared = rig.memory.prepare_contract(c)
    assert len(prepared) == 2
    _exclude(rig, "beta")
    assert [rig.memory.store(p) for p in prepared] == [0, 0]
    assert rig.calls == 0
    assert [e.type for e in rig.trace.list()] == ["memory.skipped"] * 2


def _billed(env: Env, req_id: str, event_type: str) -> None:
    """N8: the reported usage is priced, on the ledger and on the trace."""
    assert env.ledger.total_for_day("b", T0.date()).total_tokens == 15
    event = [e for e in env.trace.list(req_id) if e.type == event_type][-1]
    assert event.usage is not None and event.usage.total_tokens == 15
    assert event.usage.cost_usd > 0


USAGE = Usage(input_tokens=10, output_tokens=5, model="m")


def test_attach_plan_bills_planning_usage() -> None:
    env = _env()
    req = _submit(env, RequestKind.CHANGE)
    assert env.svc.claim("n2") is not None
    env.svc.attach_plan(req.id, (EDIT,), "r", usage=USAGE)
    _billed(env, req.id, "plan.attached")


def test_request_action_approval_bills_run_usage() -> None:
    env = _env()
    req = _submit(env, RequestKind.CHANGE)
    assert env.svc.claim("n2") is not None
    env.svc.attach_plan(req.id, (EDIT, RESTART), "r")
    env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    assert env.svc.claim("n2") is not None
    env.svc.request_action_approval(req.id, 1, usage=USAGE)
    _billed(env, req.id, "approval.requested")


def test_escalate_to_plan_bills_run_usage() -> None:
    env = _env()
    req = _submit(env, RequestKind.CHANGE, to="a", frm="b")
    assert env.svc.claim("n1") is not None
    env.svc.escalate_to_plan(req.id, usage=USAGE)
    assert env.ledger.total_for_day("a", T0.date()).total_tokens == 15
    event = [e for e in env.trace.list(req.id) if e.type == "request.escalated"][-1]
    assert event.usage is not None and event.usage.total_tokens == 15


def test_refused_report_bills_nothing() -> None:
    env = _env()
    req = _submit(env, RequestKind.CHANGE)
    assert env.svc.claim("n2") is not None
    with pytest.raises(OrchestraError, match="duplicate_plan_step"):
        env.svc.attach_plan(req.id, (EDIT, EDIT), "r", usage=USAGE)
    assert env.ledger.total_for_day("b", T0.date()).total_tokens == 0
