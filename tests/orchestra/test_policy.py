"""Tests for approval routing and plan-scoped action checks."""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from src.orchestra.core.policy import (
    PER_ACTION_CATEGORIES,
    ActionCheck,
    DenyReason,
    check_action,
    initial_status,
    needs_approval,
)
from src.orchestra.core.types import (
    OrchestraError,
    Plan,
    PlanStep,
    Policy,
    Request,
    RequestKind,
    RequestStatus,
    StepCategory,
)
from tests.orchestra import make_request as _make_request


def make_request(**overrides: Any) -> Request:
    """Running request by default; the status gate has its own tests."""
    overrides.setdefault("status", RequestStatus.RUNNING)
    return _make_request(**overrides)


def _plan(*steps: PlanStep) -> Plan:
    return Plan(
        request_id="req-1",
        steps=steps,
        risk_notes="",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (RequestKind.ASK, False),
        (RequestKind.NOTIFY, False),
        (RequestKind.CHANGE, True),
        (RequestKind.HANDOFF, True),
    ],
)
def test_needs_approval(kind: RequestKind, expected: bool) -> None:
    assert needs_approval(kind) is expected


@pytest.mark.parametrize(
    ("kind", "policy", "expected"),
    [
        (RequestKind.ASK, Policy.AUTOMATIC, RequestStatus.QUEUED),
        (RequestKind.ASK, Policy.APPROVED, RequestStatus.QUEUED),
        (RequestKind.NOTIFY, Policy.AUTOMATIC, RequestStatus.QUEUED),
        (RequestKind.NOTIFY, Policy.APPROVED, RequestStatus.QUEUED),
        (RequestKind.CHANGE, Policy.AUTOMATIC, RequestStatus.QUEUED),
        (RequestKind.CHANGE, Policy.APPROVED, RequestStatus.PLANNING),
        (RequestKind.HANDOFF, Policy.AUTOMATIC, RequestStatus.QUEUED),
        (RequestKind.HANDOFF, Policy.APPROVED, RequestStatus.PLANNING),
    ],
)
def test_initial_status_table(
    kind: RequestKind, policy: Policy, expected: RequestStatus
) -> None:
    assert initial_status(kind, policy) is expected


def test_per_action_categories() -> None:
    assert PER_ACTION_CATEGORIES == {
        StepCategory.RESTART,
        StepCategory.DEPLOY,
        StepCategory.SEND,
    }


@pytest.mark.parametrize("kind", [RequestKind.ASK, RequestKind.NOTIFY])
@pytest.mark.parametrize("category", list(StepCategory))
def test_read_only_kinds_allow_only_command(
    kind: RequestKind, category: StepCategory
) -> None:
    result = check_action(make_request(kind=kind), category, "x")
    if category is StepCategory.COMMAND:
        assert result == ActionCheck(True, "")
    else:
        assert result == ActionCheck(False, DenyReason.READ_ONLY_REQUEST)


@pytest.mark.parametrize("kind", [RequestKind.CHANGE, RequestKind.HANDOFF])
def test_automatic_allows_edit_command_denies_per_action(kind: RequestKind) -> None:
    req = make_request(kind=kind, policy_snapshot=Policy.AUTOMATIC)
    assert check_action(req, StepCategory.EDIT, "src/a.py").allowed
    assert check_action(req, StepCategory.COMMAND, "pytest").allowed
    for category in PER_ACTION_CATEGORIES:
        result = check_action(req, category, "x")
        assert result == ActionCheck(False, "per_action_approval_required")


@pytest.mark.parametrize("kind", [RequestKind.CHANGE, RequestKind.HANDOFF])
def test_approved_without_plan_denied(kind: RequestKind) -> None:
    req = make_request(kind=kind, policy_snapshot=Policy.APPROVED, plan=None)
    result = check_action(req, StepCategory.EDIT, "src/a.py")
    assert result == ActionCheck(False, "no_approved_plan")


def _approved(*steps: PlanStep, kind: RequestKind = RequestKind.CHANGE) -> Request:
    return make_request(kind=kind, policy_snapshot=Policy.APPROVED, plan=_plan(*steps))


def test_approved_plan_allows_listed_edit_denies_unlisted() -> None:
    req = _approved(PlanStep(StepCategory.EDIT, "src/a.py"))
    ok = check_action(req, StepCategory.EDIT, "src/a.py")
    assert ok.allowed
    assert ok.step_index == 0
    denied = check_action(req, StepCategory.EDIT, "src/b.py")
    assert denied == ActionCheck(False, "not_in_plan")


def test_handoff_follows_plan() -> None:
    req = _approved(PlanStep(StepCategory.EDIT, "a"), kind=RequestKind.HANDOFF)
    assert check_action(req, StepCategory.EDIT, "a").allowed
    assert check_action(req, StepCategory.EDIT, "b").reason == "not_in_plan"


def test_plan_category_must_match() -> None:
    req = _approved(PlanStep(StepCategory.EDIT, "src/a.py"))
    assert check_action(req, StepCategory.COMMAND, "src/a.py").reason == "not_in_plan"


def test_plan_target_match_is_exact() -> None:
    req = _approved(PlanStep(StepCategory.EDIT, "src/a.py"))
    result = check_action(req, StepCategory.EDIT, "src/a.py ")
    assert result == ActionCheck(False, "not_in_plan")


@pytest.mark.parametrize(
    ("category", "target"),
    [
        (StepCategory.RESTART, "docker restart yb"),
        (StepCategory.DEPLOY, "deploy prod"),
        (StepCategory.SEND, "send mail"),
    ],
)
def test_per_action_step_needs_approval(category: StepCategory, target: str) -> None:
    req = _approved(PlanStep(category, target))
    denied = check_action(req, category, target)
    assert denied == ActionCheck(False, "per_action_approval_required", 0)
    allowed = check_action(
        replace(req, approved_actions=frozenset({0})), category, target
    )
    assert allowed.allowed
    assert allowed.step_index == 0


def test_approval_is_per_index() -> None:
    req = replace(
        _approved(
            PlanStep(StepCategory.RESTART, "a"), PlanStep(StepCategory.RESTART, "b")
        ),
        approved_actions=frozenset({0}),
    )
    assert check_action(req, StepCategory.RESTART, "a").allowed
    assert not check_action(req, StepCategory.RESTART, "b").allowed


def test_duplicate_steps_use_first_index() -> None:
    req = _approved(PlanStep(StepCategory.EDIT, "a"), PlanStep(StepCategory.EDIT, "a"))
    assert check_action(req, StepCategory.EDIT, "a").step_index == 0


@pytest.mark.parametrize(
    "status",
    [
        RequestStatus.QUEUED,
        RequestStatus.AWAITING_APPROVAL,
        RequestStatus.ANSWERED,
        RequestStatus.DELIVERED,
        RequestStatus.REJECTED,
        RequestStatus.FAILED,
        RequestStatus.EXPIRED,
    ],
)
def test_non_running_status_denied(status: RequestStatus) -> None:
    req = replace(_approved(PlanStep(StepCategory.EDIT, "a")), status=status)
    result = check_action(req, StepCategory.EDIT, "a")
    assert result == ActionCheck(False, DenyReason.NOT_RUNNING)
    ask = make_request(kind=RequestKind.ASK, status=status)
    assert check_action(ask, StepCategory.COMMAND, "ls").reason == "not_running"


def test_planning_allows_command_only() -> None:
    req = make_request(kind=RequestKind.CHANGE, status=RequestStatus.PLANNING)
    assert check_action(req, StepCategory.COMMAND, "ls").allowed
    for category in (
        StepCategory.EDIT,
        StepCategory.RESTART,
        StepCategory.DEPLOY,
        StepCategory.SEND,
    ):
        result = check_action(req, category, "x")
        assert result == ActionCheck(False, "planning_read_only")


@pytest.mark.parametrize("kind", list(RequestKind))
def test_initial_status_unknown_policy_fails_closed(kind: RequestKind) -> None:
    with pytest.raises(OrchestraError, match="unknown_policy"):
        initial_status(kind, cast(Policy, "approved"))  # plain str, not the enum


def test_initial_status_unknown_kind_needs_planning() -> None:
    kind = cast(RequestKind, "mystery")
    assert initial_status(kind, Policy.APPROVED) is RequestStatus.PLANNING


@pytest.mark.parametrize("kind", [RequestKind.CHANGE, RequestKind.HANDOFF])
def test_automatic_allow_list_permits_listed_restart(kind: RequestKind) -> None:
    req = make_request(kind=kind, policy_snapshot=Policy.AUTOMATIC)
    for category in PER_ACTION_CATEGORIES:
        listed = check_action(req, category, "pytest -q", automatic_allowed=True)
        assert listed == ActionCheck(True, "")
        unlisted = check_action(req, category, "pytest -q")
        assert unlisted == ActionCheck(False, "per_action_approval_required")
    # the flag changes nothing outside the automatic per-action branch
    assert check_action(
        req, StepCategory.EDIT, "a.py", automatic_allowed=True
    ) == ActionCheck(True, "")
    approved = make_request(kind=kind, policy_snapshot=Policy.APPROVED, plan=None)
    assert check_action(
        approved, StepCategory.RESTART, "x", automatic_allowed=True
    ) == ActionCheck(False, "no_approved_plan")
    ask = make_request(kind=RequestKind.ASK, policy_snapshot=Policy.AUTOMATIC)
    assert check_action(
        ask, StepCategory.RESTART, "x", automatic_allowed=True
    ) == ActionCheck(False, "read_only_request")
    planning = make_request(
        kind=kind, policy_snapshot=Policy.AUTOMATIC, status=RequestStatus.PLANNING
    )
    assert check_action(
        planning, StepCategory.RESTART, "x", automatic_allowed=True
    ) == ActionCheck(False, "planning_read_only")
