"""Tests for approval routing and plan-scoped action checks."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from src.orchestra.core.policy import (
    PER_ACTION_CATEGORIES,
    ActionCheck,
    check_action,
    initial_status,
    needs_approval,
)
from src.orchestra.core.types import (
    Plan,
    PlanStep,
    Policy,
    RequestKind,
    RequestStatus,
    StepCategory,
)
from tests.orchestra import make_request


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


def test_ask_allows_command_denies_edit_and_restart() -> None:
    req = make_request(kind=RequestKind.ASK)
    assert check_action(req, StepCategory.COMMAND, "ls").allowed
    for category in (StepCategory.EDIT, StepCategory.RESTART):
        result = check_action(req, category, "x")
        assert result == ActionCheck(False, "read_only_request")


def test_notify_is_read_only() -> None:
    req = make_request(kind=RequestKind.NOTIFY)
    assert check_action(req, StepCategory.SEND, "x").reason == "read_only_request"


def test_automatic_change_allows_edit_denies_restart() -> None:
    req = make_request(kind=RequestKind.CHANGE, policy_snapshot=Policy.AUTOMATIC)
    assert check_action(req, StepCategory.EDIT, "src/a.py").allowed
    assert check_action(req, StepCategory.COMMAND, "pytest").allowed
    for category in PER_ACTION_CATEGORIES:
        result = check_action(req, category, "x")
        assert result == ActionCheck(False, "per_action_approval_required")


def test_approved_without_plan_denied() -> None:
    req = make_request(kind=RequestKind.CHANGE, plan=None)
    result = check_action(req, StepCategory.EDIT, "src/a.py")
    assert result == ActionCheck(False, "no_approved_plan")


def test_approved_plan_allows_listed_edit_denies_unlisted() -> None:
    req = make_request(
        kind=RequestKind.CHANGE,
        plan=_plan(PlanStep(StepCategory.EDIT, "src/a.py")),
    )
    ok = check_action(req, StepCategory.EDIT, "src/a.py")
    assert ok.allowed
    assert ok.step_index == 0
    denied = check_action(req, StepCategory.EDIT, "src/b.py")
    assert denied == ActionCheck(False, "not_in_plan")


def test_plan_category_must_match() -> None:
    req = make_request(
        kind=RequestKind.CHANGE,
        plan=_plan(PlanStep(StepCategory.EDIT, "src/a.py")),
    )
    assert check_action(req, StepCategory.COMMAND, "src/a.py").reason == "not_in_plan"


def test_plan_target_match_is_exact() -> None:
    req = make_request(
        kind=RequestKind.CHANGE,
        plan=_plan(PlanStep(StepCategory.EDIT, "src/a.py")),
    )
    result = check_action(req, StepCategory.EDIT, "src/a.py ")
    assert result == ActionCheck(False, "not_in_plan")


def test_restart_in_plan_needs_per_action_approval() -> None:
    req = make_request(
        kind=RequestKind.CHANGE,
        plan=_plan(PlanStep(StepCategory.RESTART, "docker restart yb")),
    )
    denied = check_action(req, StepCategory.RESTART, "docker restart yb")
    assert denied == ActionCheck(False, "per_action_approval_required", 0)
    approved = replace(req, approved_actions=frozenset({0}))
    allowed = check_action(approved, StepCategory.RESTART, "docker restart yb")
    assert allowed.allowed
    assert allowed.step_index == 0


def test_duplicate_steps_use_first_index() -> None:
    req = make_request(
        kind=RequestKind.CHANGE,
        plan=_plan(
            PlanStep(StepCategory.EDIT, "a"),
            PlanStep(StepCategory.EDIT, "a"),
        ),
    )
    assert check_action(req, StepCategory.EDIT, "a").step_index == 0
