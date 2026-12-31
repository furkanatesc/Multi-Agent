"""OrchestrationService: the request lifecycle use cases (stdlib + core only)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from src.orchestra.core._request_rules import (
    BUDGET_EXCEEDED,
    ack_claim,
    approval_target,
    check_action_step,
    check_hold,
    check_replay,
    extend_claim,
    reap_claims,
    release_claim,
    require_operator,
    utc_day,
)
from src.orchestra.core.knowledge import KnowledgeService
from src.orchestra.core.lifecycle import transition
from src.orchestra.core.policy import (
    PER_ACTION_CATEGORIES,
    ActionCheck,
    check_action,
    initial_status,
    needs_approval,
)
from src.orchestra.core.ports import (
    ApprovalChannel,
    ApprovalStore,
    Clock,
    IdGenerator,
    KnowledgeRepository,
    MessageQueue,
    RequestRepository,
    ServiceRegistry,
    TraceStore,
    UsageLedger,
)
from src.orchestra.core.types import (
    APPROVAL_TTL,
    MAX_CHAIN_DEPTH,
    Approval,
    ApprovalSubject,
    BillingMode,
    Contract,
    DecisionRecord,
    DuplicateIdempotencyKey,
    InvalidTransition,
    NodeName,
    OrchestraError,
    Plan,
    PlanStep,
    Policy,
    Reply,
    Request,
    RequestId,
    RequestKind,
    RequestStatus,
    ServiceName,
    StepCategory,
    UnknownService,
    Usage,
    Verdict,
)
from src.orchestra.core.usage import (
    Budget,
    PriceTable,
    RequestCap,
    check_budget,
    over_budget_status,
)

_S = RequestStatus
_ENQUEUED = (_S.QUEUED, _S.PLANNING)
_EXPIRABLE = (_S.QUEUED, _S.AWAITING_APPROVAL)
_CANCELLABLE = (_S.QUEUED, _S.PLANNING, _S.AWAITING_APPROVAL)


class OrchestrationService:
    """Drives requests between services through the lifecycle state machine.

    Every state change goes through `lifecycle.transition` and is traced.
    """

    def __init__(
        self,
        *,
        registry: ServiceRegistry,
        requests: RequestRepository,
        approval_store: ApprovalStore,
        queue: MessageQueue,
        trace: TraceStore,
        approvals: ApprovalChannel,
        knowledge: KnowledgeRepository,
        ledger: UsageLedger,
        prices: PriceTable,
        budgets: Mapping[ServiceName, Budget],
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._registry = registry
        self._requests = requests
        self._approval_store = approval_store
        self._queue = queue
        self._trace = trace
        self._approvals = approvals
        self._ledger = ledger
        self._prices = prices
        self._budgets = budgets
        self._clock = clock
        self._ids = ids
        self._knowledge_service = KnowledgeService(
            registry=registry,
            knowledge=knowledge,
            approval_store=approval_store,
            trace=trace,
            approvals=approvals,
            clock=clock,
            ids=ids,
        )

    # -- submission -------------------------------------------------------

    def submit(
        self,
        *,
        from_service: ServiceName,
        to_service: ServiceName,
        kind: RequestKind,
        body: str,
        idempotency_key: str,
        parent_id: RequestId | None = None,
    ) -> Request:
        existing = self._requests.by_idempotency_key(from_service, idempotency_key)
        if existing is not None:
            return self._replay(existing, from_service, to_service, kind, body)
        target = self._registry.get(to_service)
        if target is None:
            raise UnknownService(to_service)
        if self._registry.get(from_service) is None:
            raise UnknownService(from_service)
        if from_service == to_service:
            raise OrchestraError("self_request")

        if parent_id is not None:
            parent = self._requests.get(parent_id)
            if parent is None:
                raise OrchestraError("unknown_parent")
            depth, conversation_id = parent.depth + 1, parent.conversation_id
        else:
            depth, conversation_id = 0, self._ids.new_id("conv")

        now = self._clock.now()
        status, reason = initial_status(kind, target.policy), ""
        if depth > MAX_CHAIN_DEPTH:
            status, reason = _S.REJECTED, "chain_depth_exceeded"
        elif self._over_budget(to_service, target.node):
            status, reason = over_budget_status(kind), BUDGET_EXCEEDED

        req = Request(
            id=self._ids.new_id("req"),
            idempotency_key=idempotency_key,
            from_service=from_service,
            to_service=to_service,
            kind=kind,
            body=body,
            status=status,
            policy_snapshot=target.policy,
            conversation_id=conversation_id,
            created_at=now,
            updated_at=now,
            parent_id=parent_id,
            depth=depth,
            deadline=now + APPROVAL_TTL,
            reason=reason,
        )
        try:
            self._requests.add(req)
        except DuplicateIdempotencyKey:
            # lost a race with a concurrent submit of the same key
            winner = self._requests.by_idempotency_key(from_service, idempotency_key)
            if winner is None:
                raise
            return self._replay(winner, from_service, to_service, kind, body)
        self._emit(
            "request.submitted",
            req,
            {
                "kind": str(kind),
                "from": from_service,
                "to": to_service,
                "status": str(status),
                "depth": depth,
            },
        )
        if status is _S.AWAITING_APPROVAL:
            self._approvals.notify_pending(req)
        if status in _ENQUEUED:
            self._queue.enqueue(req.id, target.node)
        return req

    @staticmethod
    def _replay(
        existing: Request,
        from_service: ServiceName,
        to_service: ServiceName,
        kind: RequestKind,
        body: str,
    ) -> Request:
        check_replay(
            existing,
            from_service=from_service,
            to_service=to_service,
            kind=kind,
            body=body,
        )
        return existing

    def request_cap(self, req_id: RequestId) -> RequestCap:
        """Per-request cap of the target node's billing mode only (a token
        cap counts ``Usage.capped_tokens``: input + output, no cache)."""
        req = self._get(req_id)
        node_info = self._registry.get_node(self._node_of(req))
        billing = BillingMode.SUBSCRIPTION if node_info is None else node_info.billing
        budget = self._budgets.get(req.to_service, Budget())
        if billing is BillingMode.SUBSCRIPTION:
            return RequestCap(tokens=budget.per_request_tokens, usd=None)
        return RequestCap(tokens=None, usd=budget.per_request_usd)

    def _over_budget(self, service: ServiceName, node: NodeName) -> bool:
        node_info = self._registry.get_node(node)
        billing = BillingMode.SUBSCRIPTION if node_info is None else node_info.billing
        spent = self._ledger.total_for_day(service, utc_day(self._clock.now()))
        budget = self._budgets.get(service, Budget())
        return check_budget(spent, budget, billing).over

    # -- planning and approval ----------------------------------------------

    def attach_plan(
        self,
        req_id: RequestId,
        steps: Sequence[PlanStep],
        risk_notes: str,
        usage: Usage | None = None,
    ) -> Request:
        """Attach the planning run's plan; its `usage` is billed like fail's."""
        req = self._get(req_id)
        if req.status is not _S.PLANNING:
            raise InvalidTransition(f"{req.status} -> attach_plan")
        keys = [(s.category, s.target) for s in steps]
        if len(set(keys)) != len(keys):
            raise OrchestraError("duplicate_plan_step")
        now = self._clock.now()
        plan = Plan(req.id, tuple(steps), risk_notes, now)
        moved = transition(req, _S.AWAITING_APPROVAL, now)
        ack_claim(self._queue, req.id, now, "plan_before_claim")
        moved = replace(moved, plan=plan, deadline=now + APPROVAL_TTL)
        self._requests.update(moved)
        priced = self._bill(req, usage, now)
        self._approvals.notify_pending(moved)
        self._emit("plan.attached", moved, {"steps": len(plan.steps)}, usage=priced)
        return moved

    def decide(
        self,
        req_id: RequestId,
        verdict: Verdict,
        *,
        operator: str,
        note: str = "",
        step_index: int | None = None,
    ) -> Request:
        require_operator(operator)
        if verdict is not Verdict.APPROVE and verdict is not Verdict.REJECT:
            raise OrchestraError("unknown_verdict")
        req = self._expire_if_overdue(self._get(req_id))
        if req.status is not _S.AWAITING_APPROVAL:
            raise InvalidTransition(f"{req.status} -> decide")
        check_hold(req, step_index)

        now = self._clock.now()
        if verdict is Verdict.REJECT:
            moved = transition(req, _S.REJECTED, now, reason="rejected")
        else:
            moved = self._approve(req, step_index)
        node = self._node_of(moved) if moved.status in _ENQUEUED else None
        self._requests.update(moved)
        subject = ApprovalSubject.PLAN if step_index is None else ApprovalSubject.ACTION
        self._approval_store.add_approval(
            Approval(req.id, subject, verdict, note, now, operator, step_index)
        )
        if node is not None:
            self._queue.enqueue(moved.id, node)
        self._emit(
            "approval.decided",
            moved,
            {
                "verdict": str(verdict),
                "step_index": step_index,
                "status": str(moved.status),
            },
        )
        return moved

    def _approve(self, req: Request, step_index: int | None) -> Request:
        now = self._clock.now()
        actions = req.approved_actions
        if step_index is not None:
            actions = actions | {step_index}
        moved = transition(req, approval_target(req, step_index), now)
        return replace(
            moved, reason="", approved_actions=actions, deadline=now + APPROVAL_TTL
        )

    def request_action_approval(
        self, req_id: RequestId, step_index: int, usage: Usage | None = None
    ) -> Request:
        """Hold a RUNNING request for a per-action approval; the interrupted
        run's `usage` is billed like fail's."""
        req = self._get(req_id)
        now = self._clock.now()
        reason = f"action:{step_index}"
        moved = transition(req, _S.AWAITING_APPROVAL, now, reason=reason)
        check_action_step(req, step_index)
        ack_claim(self._queue, req.id, now, "action_without_claim")
        moved = replace(moved, deadline=now + APPROVAL_TTL)
        self._requests.update(moved)
        priced = self._bill(req, usage, now)
        self._approvals.notify_pending(moved)
        self._emit(
            "approval.requested", moved, {"step_index": step_index}, usage=priced
        )
        return moved

    def cancel(self, req_id: RequestId, *, operator: str, note: str = "") -> Request:
        """Operator cancels a request that has not started running.

        An overdue request is expired instead and returned as EXPIRED.
        """
        require_operator(operator)
        req = self._expire_if_overdue(self._get(req_id))
        if req.status is _S.EXPIRED:
            return req
        if req.status not in _CANCELLABLE:
            raise InvalidTransition(f"{req.status} -> cancel")
        now = self._clock.now()
        moved = transition(req, _S.REJECTED, now, reason="cancelled")
        self._requests.update(moved)
        self._approval_store.add_approval(
            Approval(req.id, ApprovalSubject.PLAN, Verdict.REJECT, note, now, operator)
        )
        # unclaimed entries are skipped by claim
        release_claim(self._queue, req.id, now)
        self._emit(
            "request.cancelled",
            moved,
            {"operator": operator, "from_status": str(req.status)},
        )
        return moved

    # -- execution ------------------------------------------------------------

    def claim(self, node: NodeName) -> Request | None:
        while (req_id := self._queue.claim(node, self._clock.now())) is not None:
            req = self._requests.get(req_id)
            if req is None or req.status not in _ENQUEUED:
                self._queue.ack(req_id, self._clock.now())  # stale entry
                continue
            if req.status is _S.PLANNING:
                self._emit("request.planning", req, {"node": node})
                return req
            moved = transition(req, _S.RUNNING, self._clock.now())
            self._requests.update(moved)
            self._emit("request.running", moved, {"node": node})
            return moved
        return None

    def complete(
        self, req_id: RequestId, body: str, usage: Usage, delivered_ref: str = ""
    ) -> Reply:
        """Finish a RUNNING request and bill its usage.

        Persistent adapters must execute complete() as one unit of work.
        """
        req = self._get(req_id)
        now = self._clock.now()
        moved = transition(req, _S.DELIVERED if delivered_ref else _S.ANSWERED, now)
        priced = self._prices.price(usage)
        reply = Reply(req.id, body, priced, now, delivered_ref)
        ack_claim(self._queue, req.id, now, "claim_lost")  # before any write
        self._requests.update(moved)
        self._requests.add_reply(reply)
        self._ledger.record(req.to_service, priced, now)
        self._emit(
            "request.completed",
            moved,
            {"status": str(moved.status), "delivered_ref": delivered_ref},
            usage=priced,
        )
        return reply

    def fail(
        self, req_id: RequestId, error: str, usage: Usage | None = None
    ) -> Request:
        """Fail a request; partial `usage` is priced, billed and traced."""
        req = self._get(req_id)
        now = self._clock.now()
        moved = transition(req, _S.FAILED, now, reason=error)
        self._requests.update(moved)
        release_claim(self._queue, req.id, now)
        priced = self._bill(req, usage, now)
        self._emit("request.failed", moved, {"error": error}, usage=priced)
        return moved

    def escalate_to_plan(
        self, req_id: RequestId, usage: Usage | None = None
    ) -> Request:
        """Send a RUNNING automatic change back through planning and approval.

        The claim is released and the request re-queued on the target's node;
        the next claim hands it out as a planning run under policy APPROVED.
        The interrupted run's `usage` is billed like fail's.
        """
        req = self._get(req_id)
        if (
            req.status is not _S.RUNNING
            or req.policy_snapshot is not Policy.AUTOMATIC
            or not needs_approval(req.kind)
        ):
            raise InvalidTransition(f"{req.status} -> escalate")
        now = self._clock.now()
        moved = replace(
            transition(req, _S.PLANNING, now), policy_snapshot=Policy.APPROVED
        )
        node = self._node_of(moved)
        ack_claim(self._queue, req.id, now, "escalate_without_claim")  # before writes
        self._requests.update(moved)
        priced = self._bill(req, usage, now)
        self._queue.enqueue(moved.id, node)
        self._emit("request.escalated", moved, {"node": node}, usage=priced)
        return moved

    def heartbeat(self, req_id: RequestId) -> Request:
        """Renew the claim lease of a PLANNING or RUNNING request (not traced)."""
        req = self._get(req_id)
        if req.status not in (_S.PLANNING, _S.RUNNING):
            raise InvalidTransition(f"{req.status} -> heartbeat")
        extend_claim(self._queue, req_id, self._clock.now())
        return req

    def reap_stalled(self) -> list[Request]:
        """Fail PLANNING/RUNNING requests whose claim lease ran out.

        Must run inside one unit of work: the queue removal and the request
        failures commit together.
        """
        now = self._clock.now()
        failed: list[Request] = []
        for req in reap_claims(self._queue, self._requests, now):
            moved = transition(req, _S.FAILED, now, reason="lease_expired")
            self._requests.update(moved)
            self._emit("request.failed", moved, {"error": "lease_expired"})
            failed.append(moved)
        return failed

    def expire_overdue(self) -> list[Request]:
        """Expire every overdue request (the sweeper's global pass)."""
        expired: list[Request] = []
        for status in _EXPIRABLE:
            for req in self._requests.list(status):
                moved = self._expire_if_overdue(req)
                if moved is not req:
                    expired.append(moved)
        return expired

    def _expire_if_overdue(self, req: Request) -> Request:
        """`req` expired (written and traced) if it is past its deadline,
        otherwise `req` itself. Operator calls expire only their own target,
        so an unrelated request never makes them conflict with the sweeper."""
        now = self._clock.now()
        if req.status not in _EXPIRABLE or req.deadline is None or req.deadline >= now:
            return req
        moved = transition(req, _S.EXPIRED, now, reason="deadline_passed")
        self._requests.update(moved)
        self._emit("request.expired", moved, {})
        return moved

    def authorize_action(
        self,
        req_id: RequestId,
        category: StepCategory,
        target: str,
        *,
        automatic_allowed: bool = False,
    ) -> ActionCheck:
        """Check an action against the stored request and trace the verdict.

        `automatic_allowed`: `target` is on the service's automatic allow-list
        (see :func:`check_action`); decided by the hub, never by a node."""
        req = self._get(req_id)
        check = check_action(req, category, target, automatic_allowed=automatic_allowed)
        payload: dict[str, object] = {
            "category": str(category),
            "target": target,
            "step_index": check.step_index,
        }
        if check.allowed:
            self._emit("action.allowed", req, payload)
            self._consume_approval(req, category, check)
        else:
            self._emit("action.denied", req, {**payload, "reason": str(check.reason)})
        return check

    def _consume_approval(
        self, req: Request, category: StepCategory, check: ActionCheck
    ) -> None:
        """A per-action approval authorizes one action only."""
        index = check.step_index
        if (
            index is None
            or category not in PER_ACTION_CATEGORIES
            or index not in req.approved_actions
        ):
            return
        moved = replace(
            req,
            approved_actions=req.approved_actions - {index},
            updated_at=self._clock.now(),
        )
        self._requests.update(moved)
        self._emit("action.consumed", moved, {"step_index": index})

    # -- contracts and decisions (delegated to KnowledgeService) ----------------

    def propose_contract(
        self,
        *,
        name: str,
        parties: Sequence[ServiceName],
        text: str,
        proposer: ServiceName,
        source_request_ids: Sequence[RequestId] = (),
    ) -> Contract:
        return self._knowledge_service.propose_contract(
            name=name,
            parties=parties,
            text=text,
            proposer=proposer,
            source_request_ids=source_request_ids,
        )

    def endorse_contract(self, contract_id: str, service: ServiceName) -> Contract:
        return self._knowledge_service.endorse_contract(contract_id, service)

    def decide_contract(
        self, contract_id: str, verdict: Verdict, *, operator: str, note: str = ""
    ) -> Contract:
        return self._knowledge_service.decide_contract(
            contract_id, verdict, operator=operator, note=note
        )

    def binding_contracts(self, service: ServiceName) -> list[Contract]:
        return self._knowledge_service.binding_contracts(service)

    def record_decision(self, *, scope: str, text: str, source: str) -> DecisionRecord:
        return self._knowledge_service.record_decision(
            scope=scope, text=text, source=source
        )

    # -- helpers --------------------------------------------------------------

    def _get(self, req_id: RequestId) -> Request:
        req = self._requests.get(req_id)
        if req is None:
            raise OrchestraError("unknown_request")
        return req

    def _bill(self, req: Request, usage: Usage | None, now: datetime) -> Usage | None:
        """Price `usage` and record it on the target service's ledger (N8:
        spend is never lost); None when the node reported none."""
        if usage is None:
            return None
        priced = self._prices.price(usage)
        self._ledger.record(req.to_service, priced, now)
        return priced

    def _node_of(self, req: Request) -> NodeName:
        service = self._registry.get(req.to_service)
        if service is None:
            raise UnknownService(req.to_service)
        return service.node

    def _emit(
        self,
        type_: str,
        req: Request,
        payload: Mapping[str, object],
        usage: Usage | None = None,
    ) -> None:
        self._trace.append(
            type_, (req.id, req.conversation_id), payload, self._clock.now(), usage
        )
