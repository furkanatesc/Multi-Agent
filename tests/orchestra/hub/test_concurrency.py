"""Final review I1-I3: one lock order for writers, a read-only path that never
queues behind them, retryable DB errors as 409, no request body in logs, and
PATCH /services without lost updates.

Every test here needs Postgres (``ORCHESTRA_TEST_DATABASE_URL``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg.errors
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from src.orchestra.adapters.memory import FixedClock
from src.orchestra.adapters.postgres.models import RequestRow
from src.orchestra.adapters.postgres.requests import IMMUTABLE_COLUMNS
from src.orchestra.core.service import OrchestrationService
from src.orchestra.core.types import (
    PlanStep,
    Policy,
    RequestKind,
    RequestStatus,
    StepCategory,
)
from src.orchestra.hub import composition
from src.orchestra.hub.api import apply_service_patch
from src.orchestra.hub.composition import Hub, SweepReport, hub_engine
from tests.orchestra import T0
from tests.orchestra.hub.api_support import (
    AUTH,
    OPERATOR,
    PREFIX,
    make_client,
    make_hub,
)

pytestmark = pytest.mark.integration

_WAITERS = text(
    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
    "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
)
BODY_MARKER = "GIZLI-HASTA-GOVDESI-7731"


def _wait_for_lock_waiter(engine: Engine) -> None:
    deadline = time.monotonic() + 10
    with engine.connect() as conn:
        while conn.scalar(_WAITERS) == 0:
            if time.monotonic() > deadline:
                pytest.fail("the second writer never waited on a lock")
            time.sleep(0.02)
            conn.rollback()  # fresh snapshot of pg_stat_activity


def _in_thread(fn: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """Run `fn` in a thread; the list gets its result or the exception."""
    out: list[Any] = []

    def run() -> None:
        try:
            out.append(fn())
        except BaseException as exc:  # asserted by the caller
            out.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, out


def _submit(hub: Hub, key: str, *, to: str = "svc-b", body: str = "merhaba") -> str:
    kind = RequestKind.CHANGE if to == "svc-c" else RequestKind.ASK
    with hub.unit_of_work() as uow:
        return uow.orchestration.submit(
            from_service="svc-a",
            to_service=to,
            kind=kind,
            body=body,
            idempotency_key=key,
        ).id


def _awaiting(hub: Hub, key: str) -> str:
    req_id = _submit(hub, key, to="svc-c")
    with hub.unit_of_work() as uow:
        claimed = uow.orchestration.claim("node-1")
        assert claimed is not None and claimed.id == req_id
        uow.orchestration.attach_plan(
            req_id, [PlanStep(StepCategory.EDIT, "app.py")], "low"
        )
    return req_id


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def hub(pg_committing_engine: Engine, tmp_path: Path, clock: FixedClock) -> Hub:
    return make_hub(pg_committing_engine, tmp_path, clock)


@pytest.fixture
def client(hub: Hub) -> TestClient:
    return make_client(hub)


# -- I1: lock order ---------------------------------------------------------------


def test_writer_queues_behind_trace_lock_instead_of_deadlocking(
    hub: Hub, client: TestClient
) -> None:
    """The deadlock shape from the review: a sweep-like UoW has traced (holds
    the trace lock) and then touches request Z, while an operator decides Z.

    With the lock taken first by every write UoW, the operator queues before
    touching Z, so the first UoW commits and the operator gets a clean 409.
    """
    z = _awaiting(hub, "z")
    with hub.unit_of_work() as uow:
        uow.trace.append("test.first", ("x",), {}, T0)
        worker, out = _in_thread(
            lambda: client.post(
                f"{PREFIX}/requests/{z}/decision",
                headers=AUTH,
                json={"verdict": "approve"},
            )
        )
        _wait_for_lock_waiter(hub.engine)
        cancelled = uow.orchestration.cancel(z, operator=OPERATOR)
        assert cancelled.status is RequestStatus.REJECTED
    worker.join(timeout=20)
    assert not worker.is_alive()

    [resp] = out
    assert isinstance(resp, Response), repr(resp)
    assert resp.status_code == 409
    assert resp.json() == {"error": "rejected -> decide"}


def test_second_write_uow_blocks_then_proceeds(hub: Hub) -> None:
    def second() -> int:
        with hub.unit_of_work() as uow:
            return uow.trace.append("test.second", ("x",), {}, T0).seq

    with hub.unit_of_work() as uow:  # holds the trace lock from its start
        worker, out = _in_thread(second)
        _wait_for_lock_waiter(hub.engine)
        assert worker.is_alive()
        first = uow.trace.append("test.first", ("x",), {}, T0).seq
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert out == [first + 1]  # it ran after the first committed


def test_read_only_does_not_queue_behind_a_writer(hub: Hub) -> None:
    with hub.unit_of_work() as uow:
        uow.trace.append("test.held", ("x",), {}, T0)
        started = time.monotonic()
        worker, out = _in_thread(lambda: _read(hub))
        worker.join(timeout=3)
        assert not worker.is_alive(), "read_only queued behind the writer"
        assert time.monotonic() - started < 3
    assert out == [[]]  # the uncommitted event is not visible


def _read(hub: Hub) -> list[object]:
    with hub.read_only() as uow:
        return list(uow.trace.since(-1))


def test_read_only_rejects_writes(hub: Hub) -> None:
    with pytest.raises(DBAPIError) as exc, hub.read_only() as uow:
        uow.trace.append("test.write", ("x",), {}, T0)
    assert isinstance(exc.value.orig, psycopg.errors.ReadOnlySqlTransaction)
    with hub.read_only() as uow:
        assert uow.trace.since(-1) == []


def test_lock_wait_is_bounded(
    hub: Hub, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stuck writer makes others fail fast with 409 retry, not hang."""
    monkeypatch.setattr(composition, "LOCK_TIMEOUT", "200ms")
    z = _awaiting(hub, "z")
    with hub.unit_of_work():
        resp = client.post(
            f"{PREFIX}/requests/{z}/decision", headers=AUTH, json={"verdict": "approve"}
        )
    assert resp.status_code == 409
    assert resp.json() == {"error": "retry"}
    with hub.read_only() as uow:
        stored = uow.requests.get(z)
    assert stored is not None and stored.status is RequestStatus.AWAITING_APPROVAL


@pytest.mark.parametrize(
    "orig",
    [
        psycopg.errors.DeadlockDetected,
        psycopg.errors.SerializationFailure,
        psycopg.errors.LockNotAvailable,
    ],
)
def test_retryable_db_errors_map_to_409_retry(
    hub: Hub,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    orig: type[psycopg.Error],
) -> None:
    z = _awaiting(hub, "z")
    real_decide = OrchestrationService.decide

    def decide_then_fail(self: OrchestrationService, *a: Any, **kw: Any) -> Any:
        real_decide(self, *a, **kw)  # wrote, so the rollback must undo it
        raise OperationalError("UPDATE ...", {}, orig("injected"))

    monkeypatch.setattr(OrchestrationService, "decide", decide_then_fail)
    resp = client.post(
        f"{PREFIX}/requests/{z}/decision", headers=AUTH, json={"verdict": "approve"}
    )
    assert resp.status_code == 409
    assert resp.json() == {"error": "retry"}
    with hub.read_only() as uow:
        stored = uow.requests.get(z)
        decided = [e for e in uow.trace.list(z) if e.type == "approval.decided"]
    assert stored is not None and stored.status is RequestStatus.AWAITING_APPROVAL
    assert decided == []


def test_other_db_errors_are_not_retry(
    hub: Hub, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    z = _awaiting(hub, "z")

    def broken(self: OrchestrationService, *a: Any, **kw: Any) -> Any:
        raise OperationalError("UPDATE ...", {}, psycopg.errors.UndefinedTable("x"))

    monkeypatch.setattr(OrchestrationService, "decide", broken)
    with pytest.raises(OperationalError):
        client.post(
            f"{PREFIX}/requests/{z}/decision",
            headers=AUTH,
            json={"verdict": "approve"},
        )


# -- I2: no body in logs ---------------------------------------------------------------


@pytest.fixture
def quiet_engine(pg_committing_engine: Engine) -> Iterator[Engine]:
    engine = hub_engine(pg_committing_engine.url, connect_args={"connect_timeout": 3})
    yield engine
    engine.dispose()


def test_hub_engine_hides_parameters(quiet_engine: Engine) -> None:
    assert quiet_engine.hide_parameters
    with pytest.raises(DBAPIError) as exc, Session(quiet_engine) as s:
        # 1/0 fails without the server echoing the value in its message
        s.execute(text("SELECT CAST(:b AS text), 1 / 0"), {"b": BODY_MARKER})
    assert BODY_MARKER not in str(exc.value)


def test_body_is_never_rewritten_by_update() -> None:
    assert "body" in IMMUTABLE_COLUMNS


def test_sweep_db_error_logs_no_body(
    quiet_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A forced DB error during the sweep's UPDATE: a warning with the error
    class only; neither the body nor the exception text reaches the logs."""
    caplog.set_level(logging.DEBUG)
    clock = FixedClock(T0)
    hub = make_hub(quiet_engine, tmp_path, clock)
    req_id = _submit(hub, "k1", body=f"hasta notu {BODY_MARKER}")
    clock.advance(timedelta(hours=25))
    monkeypatch.setattr(composition, "LOCK_TIMEOUT", "200ms")

    with Session(quiet_engine) as blocker, blocker.begin():
        blocker.execute(
            select(RequestRow.id).where(RequestRow.id == req_id).with_for_update()
        )
        assert hub.sweep() == SweepReport(expired=0, failed=0)

    logs = caplog.text + capsys.readouterr().err
    assert "orchestra.sweep_db_error" in logs
    assert "LockNotAvailable" in logs
    assert BODY_MARKER not in logs
    assert "lock timeout" not in logs.lower()  # no exception text
    assert "Traceback" not in logs
    with hub.read_only() as uow:
        stored = uow.requests.get(req_id)
    assert stored is not None and stored.status is RequestStatus.QUEUED


# -- I3: PATCH /services ----------------------------------------------------------


def _patch(client: TestClient, body: dict[str, str]) -> Response:
    return client.patch(f"{PREFIX}/services/svc-a", headers=AUTH, json=body)


def _stored_toggles(hub: Hub) -> tuple[str, str]:
    with hub.read_only() as uow:
        stored = uow.registry.get("svc-a")
    assert stored is not None
    return str(stored.policy), str(stored.memory)


def test_concurrent_patches_both_survive(hub: Hub, client: TestClient) -> None:
    """Tab A tightens policy while tab B excludes memory: both changes hold."""
    with hub.unit_of_work() as uow:
        a = apply_service_patch(
            uow, "svc-a", policy=Policy.APPROVED, memory=None, operator=OPERATOR, now=T0
        )
        assert (str(a.policy), str(a.memory)) == ("approved", "include")
        worker, out = _in_thread(lambda: _patch(client, {"memory": "exclude"}))
        _wait_for_lock_waiter(hub.engine)
    worker.join(timeout=10)
    assert not worker.is_alive()
    [resp] = out
    assert isinstance(resp, Response), repr(resp)
    assert resp.status_code == 200
    assert (resp.json()["policy"], resp.json()["memory"]) == ("approved", "exclude")

    assert _stored_toggles(hub) == ("approved", "exclude")
    with hub.read_only() as uow:
        events = uow.trace.list("svc-a")
    assert [e.type for e in events] == [
        "service.updated",
        "service.updated",
        "memory.purged",
    ]
    assert [e.payload["policy"] for e in events[:2]] == ["approved", "approved"]


def test_patch_reads_the_row_under_lock(
    hub: Hub, client: TestClient, pg_committing_engine: Engine
) -> None:
    """A writer outside the trace lock holds the row: the PATCH waits for it,
    then changes only its own field on the committed row."""
    with Session(pg_committing_engine) as other, other.begin():
        other.execute(
            text(
                "UPDATE orchestra_services SET policy = 'approved' WHERE name = 'svc-a'"
            )
        )
        worker, out = _in_thread(lambda: _patch(client, {"memory": "exclude"}))
        _wait_for_lock_waiter(pg_committing_engine)
    worker.join(timeout=10)
    assert not worker.is_alive()
    [resp] = out
    assert isinstance(resp, Response), repr(resp)
    assert resp.status_code == 200
    assert (resp.json()["policy"], resp.json()["memory"]) == ("approved", "exclude")
    assert _stored_toggles(hub) == ("approved", "exclude")
