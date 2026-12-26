"""Approval routing and plan-scoped action checks (stdlib only)."""

from __future__ import annotations

import enum
from dataclasses import dataclass

from src.orchestra.core.types import (
    OrchestraError,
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


class DenyReason(enum.StrEnum):
    READ_ONLY_REQUEST = "read_only_request"
    PER_ACTION_APPROVAL_REQUIRED = "per_action_approval_required"
    NO_APPROVED_PLAN = "no_approved_plan"
    NOT_IN_PLAN = "not_in_plan"
    PLANNING_READ_ONLY = "planning_read_only"
    NOT_RUNNING = "not_running"
    UNKNOWN_CATEGORY = "unknown_category"


@dataclass(frozen=True)
class ActionCheck:
    allowed: bool
    reason: str
    step_index: int | None = None


def _deny(reason: DenyReason, step_index: int | None = None) -> ActionCheck:
    return ActionCheck(False, reason, step_index)


def needs_approval(kind: RequestKind) -> bool:
    return kind in _CHANGING_KINDS


def initial_status(kind: RequestKind, policy: Policy) -> RequestStatus:
    """Fail closed: unknown policies raise; unknown kinds need a plan."""
    if policy is not Policy.AUTOMATIC and policy is not Policy.APPROVED:
        raise OrchestraError("unknown_policy")
    if kind in _READ_ONLY_KINDS or policy is Policy.AUTOMATIC:
        return RequestStatus.QUEUED
    return RequestStatus.PLANNING


def check_action(
    req: Request,
    category: StepCategory,
    target: str,
    *,
    automatic_allowed: bool = False,
) -> ActionCheck:
    """Decide whether `req` may perform `category` on `target`; deny by default.

    Only RUNNING requests follow the kind/policy/plan rules; PLANNING allows
    read-only COMMANDs; every other status is denied. Plan steps match by the
    first index with equal (category, target); duplicate steps are rejected at
    plan creation (attach_plan), not here.

    `automatic_allowed` is the caller's verdict that `target` is on the
    service's ``automatic_actions`` list (the hub decides it from its own
    config). It matters only for a RUNNING change/handoff under the automatic
    policy, where it lets a restart/deploy/send run without a plan; it never
    widens any other branch.
    """
    if req.status is RequestStatus.PLANNING:
        if category is StepCategory.COMMAND:
            return ActionCheck(True, "")
        return _deny(DenyReason.PLANNING_READ_ONLY)
    if req.status is not RequestStatus.RUNNING:
        return _deny(DenyReason.NOT_RUNNING)

    if req.kind in _READ_ONLY_KINDS:
        if category is StepCategory.COMMAND:
            return ActionCheck(True, "")
        return _deny(DenyReason.READ_ONLY_REQUEST)
    if req.kind not in _CHANGING_KINDS:
        return _deny(DenyReason.READ_ONLY_REQUEST)

    if req.policy_snapshot is Policy.AUTOMATIC:
        if category in PER_ACTION_CATEGORIES:
            if automatic_allowed:
                return ActionCheck(True, "")
            return _deny(DenyReason.PER_ACTION_APPROVAL_REQUIRED)
        if category in (StepCategory.EDIT, StepCategory.COMMAND):
            return ActionCheck(True, "")
        return _deny(DenyReason.UNKNOWN_CATEGORY)

    if req.policy_snapshot is not Policy.APPROVED or req.plan is None:
        return _deny(DenyReason.NO_APPROVED_PLAN)

    for i, step in enumerate(req.plan.steps):
        if step.category == category and step.target == target:
            if category in PER_ACTION_CATEGORIES and i not in req.approved_actions:
                return _deny(DenyReason.PER_ACTION_APPROVAL_REQUIRED, i)
            return ActionCheck(True, "", i)
    return _deny(DenyReason.NOT_IN_PLAN)
