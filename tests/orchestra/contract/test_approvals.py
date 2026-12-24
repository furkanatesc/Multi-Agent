"""ApprovalStore contract."""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from src.orchestra.adapters.memory import (
    FixedClock,
    InMemoryQueue,
    RecordingApprovalChannel,
    SequentialIds,
)
from src.orchestra.core import ports
from src.orchestra.core.service import OrchestrationService
from src.orchestra.core.types import (
    Approval,
    ApprovalSubject,
    ConcurrentUpdate,
    Node,
    Plan,
    PlanStep,
    RequestKind,
    RequestStatus,
    Service,
    StepCategory,
    Verdict,
)
from src.orchestra.core.usage import PriceTable
from tests.orchestra import T0, make_request
from tests.orchestra.contract.conftest import Adapters


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.approvals, ports.ApprovalStore)


def test_approvals_for_subject(adapters: Adapters) -> None:
    store = adapters.approvals
    a = Approval("req-1", ApprovalSubject.PLAN, Verdict.APPROVE, "", T0, "op")
    store.add_approval(a)
    assert store.approvals_for("req-1") == [a]
    assert store.approvals_for("nope") == []


def test_approvals_oldest_first_with_all_fields(adapters: Adapters) -> None:
    store = adapters.approvals
    first = Approval(
        "req-1", ApprovalSubject.ACTION, Verdict.REJECT, "hayır: ğüş", T0, "op", 2
    )
    second = Approval(
        "req-1",
        ApprovalSubject.PLAN,
        Verdict.APPROVE,
        "",
        T0 + timedelta(minutes=1),
        "op2",
    )
    other = Approval("c1", ApprovalSubject.CONTRACT, Verdict.APPROVE, "", T0, "op")
    store.add_approval(first)
    store.add_approval(other)
    store.add_approval(second)
    assert store.approvals_for("req-1") == [first, second]
    assert store.approvals_for("c1") == [other]


# -- Postgres-only: two operators approve the same request at once -----------


def _service(session: Session) -> OrchestrationService:
    from src.orchestra.adapters.postgres.approvals import PgApprovals
    from src.orchestra.adapters.postgres.knowledge import PgKnowledge
    from src.orchestra.adapters.postgres.registry import PgServiceRegistry
    from src.orchestra.adapters.postgres.requests import PgRequests
    from src.orchestra.adapters.postgres.trace import PgTrace
    from src.orchestra.adapters.postgres.usage import PgUsageLedger

    return OrchestrationService(
        registry=PgServiceRegistry(session),
        requests=PgRequests(session),
        approval_store=PgApprovals(session),
        queue=InMemoryQueue(),
        trace=PgTrace(session),
        approvals=RecordingApprovalChannel(),
        knowledge=PgKnowledge(session),
        ledger=PgUsageLedger(session),
        prices=PriceTable(version="v1", models={}),
        budgets={},
        clock=FixedClock(T0),
        ids=SequentialIds(),
    )


def _seed_awaiting(engine: Engine) -> None:
    from src.orchestra.adapters.postgres.registry import PgServiceRegistry
    from src.orchestra.adapters.postgres.requests import PgRequests

    plan = Plan("req-1", (PlanStep(StepCategory.EDIT, "a.py"),), "", T0)
    with Session(engine) as s:
        reg = PgServiceRegistry(s)
        reg.upsert_node(Node(name="n1", os="linux"))
        reg.upsert(Service(name="svc-b", node="n1", path="/b"))
        PgRequests(s).add(
            make_request(
                kind=RequestKind.CHANGE,
                status=RequestStatus.AWAITING_APPROVAL,
                plan=plan,
                deadline=T0 + timedelta(hours=24),
            )
        )
        s.commit()


_OP_B_APP = "orchestra-test-op-b"


def _wait_for_lock_waiter(engine: Engine) -> None:
    sql = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock' "
        "AND application_name = :app"
    )
    deadline = time.monotonic() + 10
    with engine.connect() as conn:
        while conn.scalar(sql, {"app": _OP_B_APP}) == 0:
            if time.monotonic() > deadline:
                pytest.fail("second decide never blocked on the row lock")
            time.sleep(0.02)
            conn.rollback()  # fresh snapshot of pg_stat_activity


@pytest.mark.integration
def test_double_approve_one_wins(pg_committing_engine: Engine) -> None:
    _seed_awaiting(pg_committing_engine)
    errors: list[BaseException] = []

    def second_operator() -> None:
        with Session(pg_committing_engine) as s2:
            try:
                # Tag this connection so the lock probe only sees operator B.
                s2.execute(text(f"SET LOCAL application_name = '{_OP_B_APP}'"))
                _service(s2).decide("req-1", Verdict.APPROVE, operator="op-b")
                s2.commit()
            except BaseException as exc:  # recorded and asserted below
                errors.append(exc)
                s2.rollback()

    with Session(pg_committing_engine) as s1:
        _service(s1).decide("req-1", Verdict.APPROVE, operator="op-a")
        # The second decide reads the old version, then blocks on the row lock.
        worker = threading.Thread(target=second_operator)
        worker.start()
        _wait_for_lock_waiter(pg_committing_engine)
        s1.commit()
    worker.join(timeout=10)
    assert not worker.is_alive()

    assert len(errors) == 1
    # It read before the first commit, so the version check must catch it.
    assert isinstance(errors[0], ConcurrentUpdate), repr(errors[0])
    assert str(errors[0]) == "concurrent_update"
    with Session(pg_committing_engine) as s:
        from src.orchestra.adapters.postgres.approvals import PgApprovals
        from src.orchestra.adapters.postgres.trace import PgTrace

        decided = [e for e in PgTrace(s).list("req-1") if e.type == "approval.decided"]
        approvals = PgApprovals(s).approvals_for("req-1")
    assert len(decided) == 1
    assert [a.operator for a in approvals] == ["op-a"]
