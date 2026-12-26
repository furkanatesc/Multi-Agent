"""QueueWaiter: LISTEN orchestra_queue, per-node events, reconnect with backoff."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, make_url, text

from src.orchestra.adapters.memory import FixedClock
from src.orchestra.core.types import RequestKind
from src.orchestra.hub.composition import Hub
from src.orchestra.hub.queue_waiter import (
    WAITER_APPLICATION_NAME,
    QueueWaiter,
    backoff_delays,
    waiter_dsn,
)
from tests.orchestra import T0
from tests.orchestra.hub.node_support import (
    N1,
    NODE_PREFIX,
    make_node_hub,
    make_waiter,
    node_client,
)

integration = pytest.mark.integration


def test_backoff_doubles_to_thirty_seconds() -> None:
    gen = backoff_delays()
    assert [next(gen) for _ in range(8)] == [1, 2, 4, 8, 16, 30, 30, 30]


def test_waiter_dsn_strips_the_driver() -> None:
    url = make_url("postgresql+psycopg://u:p%40ss@db.local:5433/app")
    assert waiter_dsn(url) == "postgresql://u:p%40ss@db.local:5433/app"
    assert waiter_dsn("postgresql+psycopg://u:p@h/d") == "postgresql://u:p@h/d"


def test_unreachable_database_never_crashes() -> None:
    async def run() -> None:
        waiter = QueueWaiter("postgresql://u:p@127.0.0.1:1/none")
        await waiter.start()
        await asyncio.sleep(0.3)
        assert not waiter.connected
        assert isinstance(waiter.event("node-1"), asyncio.Event)
        assert waiter.event("node-1") is waiter.event("node-1")
        await waiter.stop()
        await waiter.stop()  # idempotent

    asyncio.run(asyncio.wait_for(run(), 10))


def test_stop_without_start_is_harmless() -> None:
    asyncio.run(QueueWaiter("postgresql://u:p@127.0.0.1:1/none").stop())


# -- integration -------------------------------------------------------------------


@integration
def test_waiter_sets_only_the_notified_nodes_event(pg_engine: Engine) -> None:
    async def run() -> None:
        waiter = make_waiter(pg_engine)
        await waiter.start()
        try:
            deadline = time.monotonic() + 10
            while not waiter.connected:
                assert time.monotonic() < deadline
                await asyncio.sleep(0.02)
            one, two = waiter.event("node-1"), waiter.event("node-2")
            one.clear()
            two.clear()
            await asyncio.to_thread(_notify, pg_engine, "node-1")
            await asyncio.wait_for(one.wait(), 3)
            assert not two.is_set()
        finally:
            await waiter.stop()

    asyncio.run(run())


def _notify(engine: Engine, node: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_notify('orchestra_queue', :n)"), {"n": node})


@pytest.fixture
def hub(pg_committing_engine: Engine, tmp_path: Path) -> Hub:
    return make_node_hub(pg_committing_engine, tmp_path, FixedClock(T0))


@pytest.fixture
def waiter(pg_committing_engine: Engine) -> QueueWaiter:
    return make_waiter(pg_committing_engine)


@pytest.fixture
def client(hub: Hub, waiter: QueueWaiter) -> Iterator[TestClient]:
    with node_client(hub, waiter) as c:
        yield c


def _wait_for(cond: Any, what: str, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        time.sleep(0.02)


def _kill_waiter(engine: Engine) -> int:
    with engine.begin() as conn:
        return len(
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE application_name = :app AND pid <> pg_backend_pid()"
                ),
                {"app": WAITER_APPLICATION_NAME},
            ).all()
        )


@integration
def test_waiter_reconnects(
    hub: Hub,
    client: TestClient,
    waiter: QueueWaiter,
    pg_committing_engine: Engine,
) -> None:
    _wait_for(lambda: waiter.connected, "the first connection")
    assert waiter.connects == 1
    assert _kill_waiter(pg_committing_engine) == 1
    _wait_for(lambda: not waiter.connected, "the waiter to notice the kill")

    # While disconnected (or just reconnected), a waiting claim still finds work.
    out: list[Any] = []

    def claim() -> None:
        out.append(
            client.post(f"{NODE_PREFIX}/claim", headers=N1, json={"wait_seconds": 8})
        )

    thread = threading.Thread(target=claim)
    thread.start()
    time.sleep(0.2)
    start = time.monotonic()
    with hub.unit_of_work() as uow:
        req = uow.orchestration.submit(
            from_service="svc-a",
            to_service="svc-b",
            kind=RequestKind.ASK,
            body="tekrar",
            idempotency_key="reconnect",
        )
    thread.join(timeout=8)
    assert not thread.is_alive()
    assert out[0].status_code == 200
    assert out[0].json()["request"]["id"] == req.id
    assert time.monotonic() - start < 3.0  # polling every 2 s at worst

    _wait_for(lambda: waiter.connected and waiter.connects >= 2, "the reconnect")


@integration
def test_claim_polls_when_the_waiter_never_connects(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    """No LISTEN at all: the claim loop's POLL_SECONDS fallback finds the work."""
    hub = make_node_hub(pg_committing_engine, tmp_path, FixedClock(T0))
    waiter = QueueWaiter("postgresql://u:p@127.0.0.1:1/none")
    with node_client(hub, waiter) as client:
        time.sleep(0.2)
        assert not waiter.connected and waiter.connects == 0
        out: list[Any] = []

        def claim() -> None:
            out.append(
                client.post(
                    f"{NODE_PREFIX}/claim", headers=N1, json={"wait_seconds": 8}
                )
            )

        thread = threading.Thread(target=claim)
        thread.start()
        time.sleep(0.2)
        start = time.monotonic()
        with hub.unit_of_work() as uow:
            req = uow.orchestration.submit(
                from_service="svc-a",
                to_service="svc-b",
                kind=RequestKind.ASK,
                body="yoklama",
                idempotency_key="poll",
            )
        thread.join(timeout=8)
        elapsed = time.monotonic() - start
        assert not thread.is_alive()
        assert out[0].status_code == 200
        assert out[0].json()["request"]["id"] == req.id
        assert elapsed < 2.5
        assert waiter.connects == 0  # it really was polling
