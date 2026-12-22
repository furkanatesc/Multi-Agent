"""Approval routing and plan-scoped action checks (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass

from src.orchestra.core.types import (
    Policy,
    Request,
    RequestKind,
    RequestStatus,
    StepCategory,
)

PER_ACTION_CATEGORIES: frozenset[StepCategory] = frozenset(
    {StepCategory.RESTART, StepCategory.DEPLOY, StepCategory.SEND}
)

_READ_ONLY_KINDS = (RequestKind.ASK, RequestKind.NOTIFY)
_CHANGING_KINDS = (RequestKind.CHANGE, RequestKind.HANDOFF)


@dataclass(frozen=True)
class ActionCheck:
    allowed: bool
    reason: str
    step_index: int | None = None


def needs_approval(kind: RequestKind) -> bool:
    return kind in _CHANGING_KINDS


def initial_status(kind: RequestKind, policy: Policy) -> RequestStatus:
    if needs_approval(kind) and policy is Policy.APPROVED:
        return RequestStatus.PLANNING
    return RequestStatus.QUEUED


def check_action(req: Request, category: StepCategory, target: str) -> ActionCheck:
    """Decide whether `req` may perform `category` on `target`; deny by default."""
    if req.kind in _READ_ONLY_KINDS:
        if category is StepCategory.EDIT or category in PER_ACTION_CATEGORIES:
            return ActionCheck(False, "read_only_request")
        return ActionCheck(True, "")
    if req.kind not in _CHANGING_KINDS:
        return ActionCheck(False, "read_only_request")

    if req.policy_snapshot is Policy.AUTOMATIC:
        if category in PER_ACTION_CATEGORIES:
            return ActionCheck(False, "per_action_approval_required")
        if category in (StepCategory.EDIT, StepCategory.COMMAND):
            return ActionCheck(True, "")
        return ActionCheck(False, "per_action_approval_required")

    if req.policy_snapshot is not Policy.APPROVED:
        return ActionCheck(False, "no_approved_plan")
    if req.plan is None:
        return ActionCheck(False, "no_approved_plan")

    for i, step in enumerate(req.plan.steps):
        if step.category == category and step.target == target:
            if category in PER_ACTION_CATEGORIES and i not in req.approved_actions:
                return ActionCheck(False, "per_action_approval_required", i)
            return ActionCheck(True, "", i)
    return ActionCheck(False, "not_in_plan")
