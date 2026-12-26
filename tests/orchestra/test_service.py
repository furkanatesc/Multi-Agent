from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import cast

import pytest

from src.orchestra.adapters.memory import (
    FixedClock,
    InMemoryApprovals,
    InMemoryKnowledge,
    InMemoryQueue,
    InMemoryRegistry,
    InMemoryRequests,
    InMemoryTrace,
    InMemoryUsageLedger,
    RecordingApprovalChannel,
    SequentialIds,
)
from src.orchestra.core import (
    QUEUE_LEASE,
    ActionCheck,
    Budget,
    InvalidTransition,
    ModelPrice,
    Node,
    OrchestraError,
    OrchestrationService,
    PlanStep,
    Policy,
    PriceTable,
    Request,
    RequestKind,
    RequestStatus,
    Service,
    ServiceName,
    StepCategory,
    UnknownService,
    Usage,
    Verdict,
)
from tests.orchestra import T0

_S = RequestStatus
STEPS = (
    PlanStep(StepCategory.EDIT, "src/a.py"),
    PlanStep(StepCategory.RESTART, "systemctl restart b"),
)


@dataclass
class Env:
    svc: OrchestrationService
    registry: InMemoryRegistry
    requests: InMemoryRequests
    approval_store: InMemoryApprovals
    queue: InMemoryQueue
    trace: InMemoryTrace
    approvals: RecordingApprovalChannel
    ledger: InMemoryUsageLedger
    clock: FixedClock


def _env(budgets: Mapping[ServiceName, Budget] | None = None) -> Env:
    registry = InMemoryRegistry()
    registry.upsert(Service("a", node="n1", path="/a", policy=Policy.AUTOMATIC))
    registry.upsert(Service("b", node="n2", path="/b", policy=Policy.APPROVED))
    registry.upsert_node(Node("n1", os="linux"))
    registry.upsert_node(Node("n2", os="windows"))
    requests = InMemoryRequests()
    approvals_store = InMemoryApprovals()
    queue = InMemoryQueue()
    trace = InMemoryTrace()
    approvals = RecordingApprovalChannel()
    ledger = InMemoryUsageLedger()
    clock = FixedClock(T0)
    svc = OrchestrationService(
        registry=registry,
        requests=requests,
        approval_store=approvals_store,
        queue=queue,
        trace=trace,
        approvals=approvals,
        knowledge=InMemoryKnowledge(),
        ledger=ledger,
        prices=PriceTable(version="v1", models={"m": ModelPrice(3.0, 15.0, 0.3)}),
        budgets=budgets or {},
        clock=clock,
        ids=SequentialIds(),
    )
    return Env(
        svc, registry, requests, approvals_store, queue, trace, approvals, ledger, clock
    )


@pytest.fixture
def env() -> Env:
    return _env()


def _submit(
    env: Env,
    kind: RequestKind = RequestKind.ASK,
    to: ServiceName = "b",
    frm: ServiceName = "a",
    key: str = "k1",
    parent_id: str | None = None,
) -> Request:
    return env.svc.submit(
        from_service=frm,
        to_service=to,
        kind=kind,
        body="please",
        idempotency_key=key,
        parent_id=parent_id,
    )


def _planned_change(env: Env) -> Request:
    req = _submit(env, RequestKind.CHANGE)
    claimed = env.svc.claim("n2")
    assert claimed is not None and claimed.status is _S.PLANNING
    return env.svc.attach_plan(req.id, STEPS, "low risk")


def _running_change(env: Env) -> Request:
    req = _planned_change(env)
    env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    running = env.svc.claim("n2")
    assert running is not None and running.status is _S.RUNNING
    return running


def test_ask_to_approved_service_is_queued_on_target_node(env: Env) -> None:
    req = _submit(env)
    assert req.status is _S.QUEUED
    assert req.depth == 0 and req.conversation_id.startswith("conv")
    assert env.svc.claim("n1") is None
    claimed = env.svc.claim("n2")
    assert claimed is not None
    assert claimed.id == req.id and claimed.status is _S.RUNNING


def test_duplicate_idempotency_key_returns_same_request_single_trace(
    env: Env,
) -> None:
    first = _submit(env)
    second = _submit(env)
    assert second == first
    assert len(env.requests.list()) == 1
    assert [e.type for e in env.trace.list()] == ["request.submitted"]
    assert env.svc.claim("n2") is not None
    assert env.svc.claim("n2") is None  # enqueued once


def test_unknown_and_self_targets_raise(env: Env) -> None:
    with pytest.raises(UnknownService):
        _submit(env, to="zzz")
    with pytest.raises(UnknownService):
        _submit(env, frm="zzz")
    with pytest.raises(OrchestraError, match="self_request"):
        _submit(env, frm="b", to="b")
    with pytest.raises(OrchestraError, match="unknown_parent"):
        _submit(env, parent_id="nope")
    assert env.requests.list() == []


def test_change_to_approved_goes_planning_then_awaiting_with_plan_then_queued(
    env: Env,
) -> None:
    req = _submit(env, RequestKind.CHANGE)
    assert req.status is _S.PLANNING
    assert req.policy_snapshot is Policy.APPROVED
    assert req.deadline == T0 + timedelta(hours=24)
    env.clock.advance(timedelta(hours=1))
    assert env.svc.claim("n2") == req  # returned as-is, still PLANNING
    planned = env.svc.attach_plan(req.id, STEPS, "low risk")
    assert planned.status is _S.AWAITING_APPROVAL
    assert planned.plan is not None and planned.plan.steps == STEPS
    assert planned.deadline == T0 + timedelta(hours=25)
    assert env.approvals.pending == [planned]
    approved = env.svc.decide(req.id, Verdict.APPROVE, note="ok", operator="op")
    assert approved.status is _S.QUEUED
    assert [a.verdict for a in env.approval_store.approvals_for(req.id)] == [
        Verdict.APPROVE
    ]
    claimed = env.svc.claim("n2")
    assert claimed is not None and claimed.status is _S.RUNNING
    assert len(env.approvals.pending) == 1


def test_attach_plan_before_claim_raises(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE)
    with pytest.raises(InvalidTransition, match="plan_before_claim"):
        env.svc.attach_plan(req.id, STEPS, "")
    stored = env.requests.get(req.id)
    assert stored is not None and stored.status is _S.PLANNING


def test_policy_flip_does_not_release_pending_request(env: Env) -> None:
    req = _planned_change(env)
    env.registry.upsert(Service("b", node="n2", path="/b", policy=Policy.AUTOMATIC))
    stored = env.requests.get(req.id)
    assert stored is not None
    assert stored.status is _S.AWAITING_APPROVAL
    assert stored.policy_snapshot is Policy.APPROVED
    assert env.svc.claim("n2") is None


def test_change_to_automatic_is_queued_directly(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE, to="a", frm="b")
    assert req.status is _S.QUEUED
    assert req.policy_snapshot is Policy.AUTOMATIC
    claimed = env.svc.claim("n1")
    assert claimed is not None and claimed.status is _S.RUNNING


def test_chain_depth_limit(env: Env) -> None:
    parent = _submit(env, key="k0")
    for i in range(1, 6):
        parent = _submit(env, key=f"k{i}", parent_id=parent.id)
        assert parent.depth == i and parent.status is _S.QUEUED
    root_conv = env.requests.list()[0].conversation_id
    assert parent.conversation_id == root_conv
    too_deep = _submit(env, key="k6", parent_id=parent.id)
    assert too_deep.depth == 6
    assert too_deep.status is _S.REJECTED
    assert too_deep.reason == "chain_depth_exceeded"


def test_decide_on_expired_raises_and_stays_expired(env: Env) -> None:
    req = _planned_change(env)
    env.clock.advance(timedelta(hours=25))
    with pytest.raises(InvalidTransition):
        env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    stored = env.requests.get(req.id)
    assert stored is not None and stored.status is _S.EXPIRED
    assert env.approval_store.approvals_for(req.id) == []


def test_expire_overdue_skips_stale_queue_entries(env: Env) -> None:
    req = _submit(env)
    env.clock.advance(timedelta(hours=25))
    expired = env.svc.expire_overdue()
    assert [r.id for r in expired] == [req.id]
    assert expired[0].status is _S.EXPIRED
    assert env.trace.list()[-1].type == "request.expired"
    assert env.svc.claim("n2") is None


def test_double_approve_raises(env: Env) -> None:
    req = _planned_change(env)
    env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    events_before = len(env.trace.list())
    with pytest.raises(InvalidTransition):
        env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    assert len(env.approval_store.approvals_for(req.id)) == 1
    assert len(env.trace.list()) == events_before
    stored = env.requests.get(req.id)
    assert stored is not None and stored.status is _S.QUEUED
    claimed = env.svc.claim("n2")
    assert claimed is not None and claimed.id == req.id
    assert env.svc.claim("n2") is None  # enqueued exactly once


def test_approve_rejected_raises(env: Env) -> None:
    req = _planned_change(env)
    env.svc.decide(req.id, Verdict.REJECT, operator="op")
    with pytest.raises(InvalidTransition):
        env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    stored = env.requests.get(req.id)
    assert stored is not None and stored.status is _S.REJECTED


def test_request_action_approval_without_claim_raises(env: Env) -> None:
    running = _running_change(env)
    env.queue.ack(running.id, env.clock.now())
    with pytest.raises(InvalidTransition, match="action_without_claim"):
        env.svc.request_action_approval(running.id, 1)
    stored = env.requests.get(running.id)
    assert stored is not None and stored.status is _S.RUNNING


@pytest.mark.parametrize("step_index", [-1, 2, 0])  # 0 is EDIT, not per-action
def test_request_action_approval_rejects_invalid_step(
    env: Env, step_index: int
) -> None:
    running = _running_change(env)
    events_before = len(env.trace.list())
    with pytest.raises(OrchestraError, match="invalid_step_index"):
        env.svc.request_action_approval(running.id, step_index)
    assert env.requests.get(running.id) == running
    assert len(env.trace.list()) == events_before
    env.svc.request_action_approval(running.id, 1)  # claim still held


def test_request_action_approval_without_plan_raises(env: Env) -> None:
    _submit(env)
    running = env.svc.claim("n2")
    assert running is not None and running.plan is None
    with pytest.raises(OrchestraError, match="invalid_step_index"):
        env.svc.request_action_approval(running.id, 0)
    assert env.requests.get(running.id) == running


def test_reject_plan(env: Env) -> None:
    req = _planned_change(env)
    rejected = env.svc.decide(req.id, Verdict.REJECT, note="no", operator="op")
    assert rejected.status is _S.REJECTED
    assert env.svc.claim("n2") is None


def test_per_action_approval_round_trip(env: Env) -> None:
    running = _running_change(env)
    env.clock.advance(timedelta(minutes=9))
    env.svc.heartbeat(running.id)  # the node keeps its lease alive
    held = env.svc.request_action_approval(running.id, 1)
    assert held.status is _S.AWAITING_APPROVAL
    assert held.reason == "action:1"
    assert held.deadline == env.clock.now() + timedelta(hours=24)
    assert env.approvals.pending[-1] == held
    with pytest.raises(InvalidTransition):
        env.svc.decide(running.id, Verdict.APPROVE, step_index=0, operator="op")
    approved = env.svc.decide(running.id, Verdict.APPROVE, step_index=1, operator="op")
    assert approved.status is _S.QUEUED
    assert 1 in approved.approved_actions
    again = env.svc.claim("n2")
    assert again is not None and again.status is _S.RUNNING
    assert 1 in again.approved_actions


def test_complete_prices_usage_records_ledger_and_delivered_ref(env: Env) -> None:
    running = _running_change(env)
    usage = Usage(input_tokens=1000, output_tokens=200, model="m")
    reply = env.svc.complete(running.id, "done", usage, delivered_ref="orch/req-1")
    assert reply.usage.cost_usd > 0
    today = env.clock.now().date()
    assert env.ledger.total_for_day("b", today) == reply.usage
    assert env.requests.get_reply(running.id) == reply
    stored = env.requests.get(running.id)
    assert stored is not None and stored.status is _S.DELIVERED
    last = env.trace.list()[-1]
    assert last.type == "request.completed" and last.usage == reply.usage


def test_complete_without_ref_is_answered(env: Env) -> None:
    _submit(env)
    running = env.svc.claim("n2")
    assert running is not None
    env.svc.complete(running.id, "42", Usage(input_tokens=1, model="m"))
    stored = env.requests.get(running.id)
    assert stored is not None and stored.status is _S.ANSWERED


def test_fail_records_reason(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE)
    failed = env.svc.fail(req.id, "boom")  # PLANNING, never claimed
    assert failed.status is _S.FAILED and failed.reason == "boom"
    assert env.trace.list()[-1].type == "request.failed"


def test_budget_over_rejects_ask_and_holds_change() -> None:
    env = _env(budgets={"b": Budget(daily_tokens=10)})
    env.ledger.record("b", Usage(input_tokens=10), T0)
    ask = _submit(env, key="k1")
    assert ask.status is _S.REJECTED and ask.reason == "budget_exceeded"
    change = _submit(env, RequestKind.CHANGE, key="k2")
    assert change.status is _S.AWAITING_APPROVAL
    assert change.reason == "budget_exceeded" and change.plan is None
    assert env.approvals.pending == [change]
    assert env.svc.claim("n2") is None
    released = env.svc.decide(change.id, Verdict.APPROVE, operator="op")
    assert released.status is _S.PLANNING
    claimed = env.svc.claim("n2")
    assert claimed is not None and claimed.status is _S.PLANNING


def test_budget_ignores_other_billing_mode() -> None:
    env = _env(budgets={"b": Budget(daily_usd=0.01)})
    env.ledger.record("b", Usage(input_tokens=1, cost_usd=5.0), T0)
    assert _submit(env).status is _S.QUEUED  # n2 is subscription: tokens only


def test_attach_plan_rejects_duplicate_steps(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE)
    env.svc.claim("n2")
    step = PlanStep(StepCategory.RESTART, "systemctl restart b")
    with pytest.raises(OrchestraError, match="duplicate_plan_step"):
        env.svc.attach_plan(req.id, (step, replace(step, detail="x")), "")
    stored = env.requests.get(req.id)
    assert stored is not None and stored.status is _S.PLANNING


def test_attach_plan_requires_planning(env: Env) -> None:
    req = _submit(env)
    with pytest.raises(InvalidTransition):
        env.svc.attach_plan(req.id, STEPS, "")


def test_every_transition_is_traced_in_order(env: Env) -> None:
    running = _running_change(env)
    env.svc.complete(running.id, "done", Usage(model="m"))
    events = env.trace.list(running.id)
    assert [e.type for e in events] == [
        "request.submitted",
        "request.planning",
        "plan.attached",
        "approval.decided",
        "request.running",
        "request.completed",
    ]
    assert [e.seq for e in events] == sorted(e.seq for e in events)
    assert events[0].payload == {
        "kind": "change",
        "from": "a",
        "to": "b",
        "status": "planning",
        "depth": 0,
    }


def test_budget_hold_on_automatic_service_approves_to_queued() -> None:
    env = _env(budgets={"a": Budget(daily_tokens=10)})
    env.ledger.record("a", Usage(input_tokens=10), T0)
    held = _submit(env, RequestKind.CHANGE, to="a", frm="b")
    assert held.status is _S.AWAITING_APPROVAL and held.reason == "budget_exceeded"
    released = env.svc.decide(held.id, Verdict.APPROVE, operator="op")
    assert released.status is _S.QUEUED
    claimed = env.svc.claim("n1")
    assert claimed is not None and claimed.status is _S.RUNNING


def test_complete_persists_request_before_ledger(env: Env) -> None:
    running = _running_change(env)
    seen: list[RequestStatus] = []

    class SpyLedger(InMemoryUsageLedger):
        def record(self, service: ServiceName, usage: Usage, at: datetime) -> None:
            stored = env.requests.get(running.id)
            assert stored is not None and env.requests.get_reply(running.id)
            seen.append(stored.status)
            super().record(service, usage, at)

    env.svc._ledger = SpyLedger()
    env.svc.complete(running.id, "done", Usage(model="m"))
    assert seen == [_S.ANSWERED]


def test_decide_unknown_verdict_fails_closed(env: Env) -> None:
    req = _planned_change(env)
    events_before = len(env.trace.list())
    with pytest.raises(OrchestraError, match="unknown_verdict"):
        # plain str, not the enum
        env.svc.decide(req.id, cast(Verdict, "reject"), operator="op")
    assert env.requests.get(req.id) == req
    assert env.approval_store.approvals_for(req.id) == []
    assert len(env.trace.list()) == events_before


def test_submit_to_service_with_str_policy_fails_closed(env: Env) -> None:
    env.registry.upsert(
        Service("c", node="n2", path="/c", policy=cast(Policy, "approved"))
    )
    with pytest.raises(OrchestraError, match="unknown_policy"):
        _submit(env, RequestKind.CHANGE, to="c")
    assert env.requests.list() == []


def test_approve_budget_hold_with_str_policy_snapshot_fails_closed(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE)
    held = replace(
        req,
        status=_S.AWAITING_APPROVAL,
        reason="budget_exceeded",
        policy_snapshot=cast(Policy, "approved"),
    )
    env.requests.update(held)
    with pytest.raises(OrchestraError):
        env.svc.decide(req.id, Verdict.APPROVE, operator="op")
    assert env.requests.get(req.id) == held


@pytest.mark.parametrize("stage", ["queued", "planning", "awaiting"])
def test_cancel_pending_request(env: Env, stage: str) -> None:
    if stage == "queued":
        req = _submit(env)
    elif stage == "planning":
        req = _submit(env, RequestKind.CHANGE)
        env.svc.claim("n2")  # node holds the planning claim
    else:
        req = _planned_change(env)
    cancelled = env.svc.cancel(req.id, operator="ops", note="not needed")
    assert cancelled.status is _S.REJECTED and cancelled.reason == "cancelled"
    [approval] = env.approval_store.approvals_for(req.id)
    assert approval.verdict is Verdict.REJECT and approval.note == "not needed"
    last = env.trace.list()[-1]
    assert last.type == "request.cancelled" and last.payload["operator"] == "ops"
    assert env.svc.claim("n2") is None  # claim released / stale entry skipped
    if stage == "planning":
        with pytest.raises(KeyError):
            env.queue.ack(req.id, env.clock.now())  # the planning claim was released


def test_cancel_running_or_terminal_raises(env: Env) -> None:
    running = _running_change(env)
    with pytest.raises(InvalidTransition):
        env.svc.cancel(running.id, operator="ops")
    env.svc.complete(running.id, "done", Usage(model="m"))
    with pytest.raises(InvalidTransition):
        env.svc.cancel(running.id, operator="ops")
    assert env.approval_store.approvals_for(running.id)[-1].verdict is Verdict.APPROVE


def test_authorize_action_traces_allow_and_deny(env: Env) -> None:
    running = _running_change(env)
    allowed = env.svc.authorize_action(running.id, StepCategory.EDIT, "src/a.py")
    assert allowed == ActionCheck(True, "", 0)
    denied = env.svc.authorize_action(
        running.id, StepCategory.RESTART, "systemctl restart b"
    )
    assert not denied.allowed and denied.step_index == 1
    allow_ev, deny_ev = env.trace.list()[-2:]
    assert allow_ev.type == "action.allowed"
    assert allow_ev.payload == {
        "category": "edit",
        "target": "src/a.py",
        "step_index": 0,
    }
    assert deny_ev.type == "action.denied"
    assert deny_ev.payload == {
        "category": "restart",
        "target": "systemctl restart b",
        "reason": "per_action_approval_required",
        "step_index": 1,
    }
    assert env.requests.get(running.id) == running  # never mutates


def test_authorize_action_uses_stored_request(env: Env) -> None:
    running = _running_change(env)
    env.svc.fail(running.id, "boom")  # caller still holds the RUNNING copy
    check = env.svc.authorize_action(running.id, StepCategory.EDIT, "src/a.py")
    assert not check.allowed and check.reason == "not_running"
    assert env.trace.list()[-1].type == "action.denied"


def test_idempotency_conflict_raises(env: Env) -> None:
    first = _submit(env)
    assert _submit(env) == first  # identical replay
    with pytest.raises(OrchestraError, match="idempotency_conflict"):
        _submit(env, kind=RequestKind.CHANGE)
    assert len(env.requests.list()) == 1


def test_budget_day_uses_utc_with_non_utc_clock() -> None:
    env = _env(budgets={"b": Budget(daily_tokens=10)})
    plus3 = timezone(timedelta(hours=3))
    # 23:30 UTC on Jan 1 is 02:30 local on Jan 2.
    env.clock._now = T0.replace(hour=23, minute=30).astimezone(plus3)
    env.ledger.record("b", Usage(input_tokens=10), env.clock.now())
    assert _submit(env).status is _S.REJECTED  # same UTC day as the ledger


def test_claim_planning_is_traced(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE)
    claimed = env.svc.claim("n2")
    assert claimed == req
    last = env.trace.list()[-1]
    assert last.type == "request.planning" and last.payload == {"node": "n2"}


def test_decide_records_operator(env: Env) -> None:
    req = _planned_change(env)
    env.svc.decide(req.id, Verdict.APPROVE, operator="furkan")
    assert env.approval_store.approvals_for(req.id)[0].operator == "furkan"


@pytest.mark.parametrize("operator", ["", "  "])
def test_decide_requires_operator(env: Env, operator: str) -> None:
    req = _planned_change(env)
    with pytest.raises(OrchestraError, match="operator_required"):
        env.svc.decide(req.id, Verdict.APPROVE, operator=operator)
    assert env.requests.get(req.id) == req
    assert env.approval_store.approvals_for(req.id) == []


def test_cancel_records_operator(env: Env) -> None:
    req = _submit(env)
    env.svc.cancel(req.id, operator="furkan")
    assert env.approval_store.approvals_for(req.id)[0].operator == "furkan"


def test_cancel_requires_operator(env: Env) -> None:
    req = _submit(env)
    with pytest.raises(OrchestraError, match="operator_required"):
        env.svc.cancel(req.id, operator=" ")
    assert env.requests.get(req.id) == req
    assert env.approval_store.approvals_for(req.id) == []


def test_cancel_overdue_request_expires_instead(env: Env) -> None:
    req = _planned_change(env)
    env.clock.advance(timedelta(hours=25))
    result = env.svc.cancel(req.id, operator="op")
    assert result.status is _S.EXPIRED
    assert env.approval_store.approvals_for(req.id) == []
    types = [e.type for e in env.trace.list(req.id)]
    assert "request.expired" in types and "request.cancelled" not in types


def test_cancel_already_expired_returns_it_unchanged(env: Env) -> None:
    req = _planned_change(env)
    env.clock.advance(timedelta(hours=25))
    expired = env.svc.cancel(req.id, operator="op")
    events = len(env.trace.list())
    assert env.svc.cancel(req.id, operator="op") == expired
    assert len(env.trace.list()) == events
    assert env.approval_store.approvals_for(req.id) == []


def test_idempotency_scoped_per_sender(env: Env) -> None:
    first = _submit(env, key="same")
    other = _submit(env, frm="b", to="a", key="same")
    assert other.id != first.id
    assert _submit(env, key="same") == first
    assert len(env.requests.list()) == 2


def test_reap_stalled_fails_running_request(env: Env) -> None:
    running = _running_change(env)
    env.clock.advance(QUEUE_LEASE)
    [failed] = env.svc.reap_stalled()
    assert failed.id == running.id and failed.status is _S.FAILED
    assert failed.reason == "lease_expired"
    last = env.trace.list(running.id)[-1]
    assert last.type == "request.failed" and last.payload == {"error": "lease_expired"}


def test_heartbeat_keeps_running_request_alive(env: Env) -> None:
    running = _running_change(env)
    env.clock.advance(timedelta(minutes=9))
    before = len(env.trace.list())
    assert env.svc.heartbeat(running.id) == running
    assert len(env.trace.list()) == before  # silent
    env.clock.advance(timedelta(minutes=9))
    assert env.svc.reap_stalled() == []
    env.clock.advance(timedelta(minutes=1))
    assert [r.id for r in env.svc.reap_stalled()] == [running.id]


def test_heartbeat_without_claim_raises(env: Env) -> None:
    running = _running_change(env)
    env.queue.ack(running.id, env.clock.now())
    with pytest.raises(InvalidTransition, match="heartbeat_without_claim"):
        env.svc.heartbeat(running.id)
    queued = _submit(env, key="k2")
    with pytest.raises(InvalidTransition):
        env.svc.heartbeat(queued.id)


def test_reap_ignores_requests_already_terminal(env: Env) -> None:
    running = _running_change(env)
    env.svc.complete(running.id, "done", Usage(model="m"))
    env.clock.advance(QUEUE_LEASE)
    assert env.svc.reap_stalled() == []


def test_heartbeat_and_reap_on_planning_request(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE)
    env.svc.claim("n2")
    env.clock.advance(timedelta(minutes=9))
    assert env.svc.heartbeat(req.id).status is _S.PLANNING
    env.clock.advance(timedelta(minutes=9))
    assert env.svc.reap_stalled() == []
    env.clock.advance(timedelta(minutes=1))
    [failed] = env.svc.reap_stalled()
    assert failed.id == req.id and failed.reason == "lease_expired"


def test_heartbeat_after_lease_end_raises_before_reap(env: Env) -> None:
    running = _running_change(env)
    env.clock.advance(QUEUE_LEASE)
    with pytest.raises(InvalidTransition, match="heartbeat_without_claim"):
        env.svc.heartbeat(running.id)
    assert [r.id for r in env.svc.reap_stalled()] == [running.id]


def test_complete_after_lease_end_raises_and_reap_fails_it(env: Env) -> None:
    running = _running_change(env)
    env.clock.advance(QUEUE_LEASE)
    with pytest.raises(InvalidTransition, match="claim_lost"):
        env.svc.complete(running.id, "done", Usage(model="m"))
    stored = env.requests.get(running.id)
    assert stored is not None and stored.status is _S.RUNNING
    assert env.requests.get_reply(running.id) is None
    [failed] = env.svc.reap_stalled()
    assert failed.status is _S.FAILED


# -- final review M2: decide/cancel expire only their own target --------------------


def _overdue_bystander(env: Env) -> tuple[Request, Request]:
    """An unrelated QUEUED request that is overdue, and an awaiting target that
    is not."""
    bystander = _submit(env, to="a", frm="b", key="k-by")
    assert bystander.status is _S.QUEUED and bystander.deadline is not None
    env.clock.advance(timedelta(hours=13))
    target = _planned_change(env)
    env.clock.advance(timedelta(hours=12))
    assert bystander.deadline < env.clock.now()
    assert target.deadline is not None and target.deadline > env.clock.now()
    return bystander, target


def test_decide_does_not_expire_unrelated_requests(env: Env) -> None:
    bystander, target = _overdue_bystander(env)
    moved = env.svc.decide(target.id, Verdict.APPROVE, operator="op")
    assert moved.status is _S.QUEUED
    stored = env.requests.get(bystander.id)
    assert stored is not None and stored.status is _S.QUEUED
    assert "request.expired" not in [e.type for e in env.trace.list()]


def test_cancel_does_not_expire_unrelated_requests(env: Env) -> None:
    bystander, target = _overdue_bystander(env)
    assert env.svc.cancel(target.id, operator="op").status is _S.REJECTED
    stored = env.requests.get(bystander.id)
    assert stored is not None and stored.status is _S.QUEUED
    assert "request.expired" not in [e.type for e in env.trace.list()]


def test_authorize_action_passes_the_automatic_allow_list(env: Env) -> None:
    req = _submit(env, RequestKind.CHANGE, to="a", frm="b")
    running = env.svc.claim("n1")
    assert running is not None and running.status is _S.RUNNING
    denied = env.svc.authorize_action(req.id, StepCategory.RESTART, "pytest -q")
    assert denied == ActionCheck(False, "per_action_approval_required")
    allowed = env.svc.authorize_action(
        req.id, StepCategory.RESTART, "pytest -q", automatic_allowed=True
    )
    assert allowed == ActionCheck(True, "")
    types = [e.type for e in env.trace.list()[-2:]]
    assert types == ["action.denied", "action.allowed"]  # nothing consumed
    assert env.requests.get(req.id) == running
