"""The `adapters` fixture: one namespace per backend (memory, postgres)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy.orm import Session

from src.orchestra.core import ports


@dataclass(frozen=True)
class Adapters:
    registry: ports.ServiceRegistry
    requests: ports.RequestRepository
    approvals: ports.ApprovalStore
    trace: ports.TraceStore
    knowledge: ports.KnowledgeRepository
    usage: ports.UsageLedger


def _memory() -> Adapters:
    from src.orchestra.adapters import memory as m

    return Adapters(
        registry=m.InMemoryRegistry(),
        requests=m.InMemoryRequests(),
        approvals=m.InMemoryApprovals(),
        trace=m.InMemoryTrace(),
        knowledge=m.InMemoryKnowledge(),
        usage=m.InMemoryUsageLedger(),
    )


def _postgres(session: Session) -> Adapters:
    from src.orchestra.adapters.postgres.approvals import PgApprovals
    from src.orchestra.adapters.postgres.knowledge import PgKnowledge
    from src.orchestra.adapters.postgres.registry import PgServiceRegistry
    from src.orchestra.adapters.postgres.requests import PgRequests
    from src.orchestra.adapters.postgres.trace import PgTrace
    from src.orchestra.adapters.postgres.usage import PgUsageLedger

    return Adapters(
        registry=PgServiceRegistry(session),
        requests=PgRequests(session),
        approvals=PgApprovals(session),
        trace=PgTrace(session),
        knowledge=PgKnowledge(session),
        usage=PgUsageLedger(session),
    )


@pytest.fixture(
    params=["memory", pytest.param("postgres", marks=pytest.mark.integration)]
)
def adapters(request: pytest.FixtureRequest) -> Adapters:
    if request.param == "memory":
        return _memory()
    session: Session = request.getfixturevalue("pg_session")
    return _postgres(session)
