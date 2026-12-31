"""Request lifecycle state machine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from types import MappingProxyType

from src.orchestra.core.types import InvalidTransition, Request, RequestStatus

_S = RequestStatus

ALLOWED: Mapping[RequestStatus, frozenset[RequestStatus]] = MappingProxyType(
    {
        _S.QUEUED: frozenset({_S.RUNNING, _S.REJECTED, _S.EXPIRED}),
        _S.PLANNING: frozenset({_S.AWAITING_APPROVAL, _S.FAILED, _S.REJECTED}),
        # PLANNING releases a budget-held change into the normal approved path.
        _S.AWAITING_APPROVAL: frozenset(
            {_S.QUEUED, _S.PLANNING, _S.REJECTED, _S.EXPIRED}
        ),
        # AWAITING_APPROVAL mid-run is a per-action approval; PLANNING is an
        # escalation of an automatic change to a planned run.
        _S.RUNNING: frozenset(
            {_S.ANSWERED, _S.DELIVERED, _S.FAILED, _S.AWAITING_APPROVAL, _S.PLANNING}
        ),
        _S.ANSWERED: frozenset(),
        _S.DELIVERED: frozenset(),
        _S.REJECTED: frozenset(),
        _S.FAILED: frozenset(),
        _S.EXPIRED: frozenset(),
    }
)

TERMINAL: frozenset[RequestStatus] = frozenset(
    {_S.ANSWERED, _S.DELIVERED, _S.REJECTED, _S.FAILED, _S.EXPIRED}
)


def transition(
    req: Request, to: RequestStatus, now: datetime, reason: str = ""
) -> Request:
    """Return a copy of `req` moved to `to`, or raise InvalidTransition."""
    if to not in ALLOWED[req.status]:
        raise InvalidTransition(f"{req.status} -> {to}")
    if reason:
        return replace(req, status=to, updated_at=now, reason=reason)
    return replace(req, status=to, updated_at=now)
