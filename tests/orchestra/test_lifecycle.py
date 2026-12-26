from datetime import UTC, datetime

import pytest

from src.orchestra.core.lifecycle import ALLOWED, TERMINAL, transition
from src.orchestra.core.types import (
    InvalidTransition,
    Policy,
    RequestStatus,
    Service,
    TraceEvent,
    Usage,
)
from tests.orchestra import T0, make_request

NOW = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)


def test_queued_to_running_sets_status_and_updated_at() -> None:
    out = transition(make_request(), RequestStatus.RUNNING, NOW)
    assert out.status is RequestStatus.RUNNING
    assert out.updated_at == NOW
    assert out.created_at == T0


def test_terminal_states_reject_any_transition() -> None:
    assert len(TERMINAL) == 5
    for s in TERMINAL:
        with pytest.raises(InvalidTransition):
            transition(make_request(status=s), RequestStatus.QUEUED, NOW)


def test_awaiting_approval_to_queued_allowed_to_running_not() -> None:
    req = make_request(status=RequestStatus.AWAITING_APPROVAL)
    assert transition(req, RequestStatus.QUEUED, NOW).status is RequestStatus.QUEUED
    with pytest.raises(InvalidTransition):
        transition(req, RequestStatus.RUNNING, NOW)


def test_transition_records_reason() -> None:
    out = transition(
        make_request(), RequestStatus.REJECTED, NOW, reason="chain_depth_exceeded"
    )
    assert out.status is RequestStatus.REJECTED
    assert out.reason == "chain_depth_exceeded"


def test_transition_does_not_mutate_original() -> None:
    req = make_request()
    transition(req, RequestStatus.RUNNING, NOW)
    assert req.status is RequestStatus.QUEUED
    assert req.updated_at == T0


def test_usage_add_and_total_tokens() -> None:
    total = Usage(1, 2, 3, "m", 0.5) + Usage(4, 5, 6, "", 1.0)
    assert total == Usage(5, 7, 9, "m", 1.5)
    assert total.total_tokens == 21


def test_service_defaults_to_approved_policy() -> None:
    assert Service("x", "n", "/p").policy is Policy.APPROVED


_S = RequestStatus
EXPECTED: dict[RequestStatus, set[RequestStatus]] = {
    _S.QUEUED: {_S.RUNNING, _S.REJECTED, _S.EXPIRED},
    _S.PLANNING: {_S.AWAITING_APPROVAL, _S.FAILED, _S.REJECTED},
    _S.AWAITING_APPROVAL: {_S.QUEUED, _S.PLANNING, _S.REJECTED, _S.EXPIRED},
    _S.RUNNING: {
        _S.ANSWERED,
        _S.DELIVERED,
        _S.FAILED,
        _S.AWAITING_APPROVAL,
        _S.PLANNING,
    },
    _S.ANSWERED: set(),
    _S.DELIVERED: set(),
    _S.REJECTED: set(),
    _S.FAILED: set(),
    _S.EXPIRED: set(),
}
EDGES = [(a, b) for a in RequestStatus for b in RequestStatus]


@pytest.mark.parametrize(("src", "dst"), EDGES)
def test_every_edge_matches_expected_table(
    src: RequestStatus, dst: RequestStatus
) -> None:
    req = make_request(status=src)
    if dst in EXPECTED[src]:
        assert transition(req, dst, NOW).status is dst
    else:
        with pytest.raises(InvalidTransition):
            transition(req, dst, NOW)


def test_allowed_is_immutable() -> None:
    with pytest.raises(TypeError):
        ALLOWED[RequestStatus.QUEUED] = frozenset()  # type: ignore[index]


def test_trace_event_payload_is_immutable_copy() -> None:
    src: dict[str, object] = {"a": 1}
    ev = TraceEvent(1, T0, "t", ("x",), src)
    src["a"] = 2
    assert ev.payload["a"] == 1
    with pytest.raises(TypeError):
        ev.payload["b"] = 3  # type: ignore[index]
