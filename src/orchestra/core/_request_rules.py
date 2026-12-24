"""Pure request rules behind OrchestrationService (stdlib + core only).

Each helper validates or computes without writing, so the service can run
every check before it persists anything.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from src.orchestra.core.policy import (
    PER_ACTION_CATEGORIES,
    initial_status,
    needs_approval,
)
from src.orchestra.core.ports import MessageQueue, RequestRepository
from src.orchestra.core.types import (
    InvalidTransition,
    OrchestraError,
    PlanRequired,
    Policy,
    Request,
    RequestId,
    RequestKind,
    RequestStatus,
    ServiceName,
)

BUDGET_EXCEEDED = "budget_exceeded"


def utc_day(now: datetime) -> date:
    """The billing day: budgets and the ledger both count UTC days."""
    return now.astimezone(UTC).date()


def check_replay(
    existing: Request,
    *,
    from_service: ServiceName,
    to_service: ServiceName,
    kind: RequestKind,
    body: str,
) -> None:
    """A reused idempotency key must carry the same request."""
    same = (existing.from_service, existing.to_service, existing.kind, existing.body)
    if same != (from_service, to_service, kind, body):
        raise OrchestraError("idempotency_conflict")


def require_operator(operator: str) -> None:
    """Every approval names a human operator; blank names are refused."""
    if not operator.strip():
        raise OrchestraError("operator_required")


def check_hold(req: Request, step_index: int | None) -> None:
    """Plan decisions and per-action decisions must match the kind of hold."""
    if step_index is None and req.reason.startswith("action:"):
        raise InvalidTransition("action_hold_needs_step_index")
    if step_index is not None and req.reason != f"action:{step_index}":
        raise InvalidTransition("step_index_mismatch")


def approval_target(req: Request, step_index: int | None) -> RequestStatus:
    """Status an approval moves `req` to; an approved change never runs unplanned."""
    if step_index is not None:
        to = RequestStatus.QUEUED
    elif req.plan is None and req.reason == BUDGET_EXCEEDED:
        to = initial_status(req.kind, req.policy_snapshot)
    else:
        to = RequestStatus.QUEUED
    if (
        to is RequestStatus.QUEUED
        and req.plan is None
        and needs_approval(req.kind)
        and req.policy_snapshot is not Policy.AUTOMATIC
    ):
        raise PlanRequired(req.id)
    return to


def check_action_step(req: Request, step_index: int) -> None:
    """Per-action approval needs a planned restart/deploy/send step."""
    steps = () if req.plan is None else req.plan.steps
    if not (
        0 <= step_index < len(steps)
        and steps[step_index].category in PER_ACTION_CATEGORIES
    ):
        raise OrchestraError("invalid_step_index")


def ack_claim(
    queue: MessageQueue, req_id: RequestId, now: datetime, misuse: str
) -> None:
    """Ack a claim that must be held; a missing or expired claim is a misuse."""
    try:
        queue.ack(req_id, now)
    except KeyError:
        raise InvalidTransition(misuse) from None


def extend_claim(queue: MessageQueue, req_id: RequestId, now: datetime) -> None:
    """Renew a held claim; a missing or expired claim is a misuse."""
    try:
        queue.extend(req_id, now)
    except KeyError:
        raise InvalidTransition("heartbeat_without_claim") from None


def reap_claims(
    queue: MessageQueue, requests: RequestRepository, now: datetime
) -> list[Request]:
    """Reap expired leases; return the PLANNING/RUNNING requests that held them."""
    live = (RequestStatus.PLANNING, RequestStatus.RUNNING)
    found = (requests.get(req_id) for req_id in queue.reap(now))
    return [r for r in found if r is not None and r.status in live]


def release_claim(queue: MessageQueue, req_id: RequestId, now: datetime) -> None:
    """Ack a claim if held (failure and cancel are always recordable)."""
    try:
        queue.ack(req_id, now)
    except KeyError:
        pass
