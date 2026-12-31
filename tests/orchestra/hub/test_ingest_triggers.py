"""Memory ingest triggers: prepare (embed) outside the write unit of work,
store inside it; an ingest failure never fails the node's call."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from src.orchestra.adapters.memory import FixedClock, HashEmbedder
from src.orchestra.core.types import MemoryScope, Verdict
from src.orchestra.hub import ingest
from src.orchestra.hub.composition import Hub
from src.orchestra.hub.queue_waiter import QueueWaiter
from tests.orchestra import T0
from tests.orchestra.hub.api_support import AUTH, PREFIX, make_client
from tests.orchestra.hub.node_support import (
    N1,
    NODE_PREFIX,
    make_node_hub,
    make_waiter,
    node_client,
)

pytestmark = pytest.mark.integration

_ADVISORY = text(
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted"
)


class SpyEmbedder:
    """Records, at every embed(), how many advisory locks are held anywhere."""

    def __init__(self, engine: Engine, *, fail: bool = False) -> None:
        self._inner = HashEmbedder(384)
        self._engine = engine
        self._fail = fail
        self.locks_seen: list[int] = []

    @property
    def dim(self) -> int:
        return 384

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        with self._engine.connect() as conn:
            self.locks_seen.append(int(conn.scalar(_ADVISORY) or 0))
        if self._fail:
            raise RuntimeError("embedder down")
        return self._inner.embed(texts)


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


def _running(client: TestClient, key: str = "k", body: str = "soru") -> str:
    resp = client.post(
        f"{NODE_PREFIX}/submit",
        headers=N1,
        json={
            "from_service": "svc-a",
            "to_service": "svc-b",
            "kind": "ask",
            "body": body,
            "idempotency_key": key,
        },
    )
    assert resp.status_code == 200, resp.text
    claimed = client.post(f"{NODE_PREFIX}/claim", headers=N1, json={"wait_seconds": 0})
    assert claimed.status_code == 200
    return str(resp.json()["id"])


def _complete(client: TestClient, req_id: str) -> Any:
    return client.post(
        f"{NODE_PREFIX}/requests/{req_id}/complete",
        headers=N1,
        json={"body": "cevap metni", "usage": {"output_tokens": 5}},
    )


def _memory(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT service, kind, source_ref FROM orchestra_memory "
                    "ORDER BY service, kind, source_ref"
                )
            )
        ]


def test_complete_ingests_reply_outside_uow(
    hub: Hub, client: TestClient, pg_committing_engine: Engine
) -> None:
    spy = SpyEmbedder(pg_committing_engine)
    hub.embedder = spy
    req_id = _running(client)

    resp = _complete(client, req_id)

    assert resp.status_code == 200, resp.text
    assert spy.locks_seen, "the reply was never embedded"
    assert all(n == 0 for n in spy.locks_seen), spy.locks_seen
    assert _memory(pg_committing_engine) == [("svc-b", "reply", req_id)]


def test_ingest_failure_does_not_fail_complete(
    hub: Hub,
    client: TestClient,
    pg_committing_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    req_id = _running(client, body="GIZLI-GOVDE-1234")
    hub.embedder = SpyEmbedder(pg_committing_engine, fail=True)

    with caplog.at_level(logging.DEBUG):
        resp = _complete(client, req_id)

    assert resp.status_code == 200, resp.text
    got = client.get(f"{NODE_PREFIX}/requests/{req_id}", headers=N1).json()
    assert got["request"]["status"] == "answered"
    assert _memory(pg_committing_engine) == []
    assert "GIZLI-GOVDE-1234" not in caplog.text
    assert "cevap metni" not in caplog.text


def test_ingest_functions_report_failure_as_none(
    hub: Hub, pg_committing_engine: Engine
) -> None:
    hub.embedder = SpyEmbedder(pg_committing_engine, fail=True)
    assert ingest.ingest_doc(hub, "svc-a", "CLAUDE.md", "metin") is None
    assert ingest.ingest_reply(hub, "req-missing") == 0


def test_excluded_sender_skips_reply_and_traces_it(
    hub: Hub, client: TestClient, pg_committing_engine: Engine
) -> None:
    with hub.unit_of_work() as uow:
        uow.registry.set_toggles("svc-a", memory=MemoryScope.EXCLUDE)
    spy = SpyEmbedder(pg_committing_engine)
    hub.embedder = spy
    req_id = _running(client)

    assert _complete(client, req_id).status_code == 200

    assert _memory(pg_committing_engine) == []
    with pg_committing_engine.connect() as conn:
        skipped = conn.scalar(
            text(
                "SELECT count(*) FROM orchestra_trace WHERE type = 'memory.skipped' "
                "AND subject_ids ? :r"
            ),
            {"r": req_id},
        )
    assert skipped == 1


def test_contract_is_ingested_when_the_operator_agrees(
    hub: Hub, pg_committing_engine: Engine
) -> None:
    with hub.unit_of_work() as uow:
        c = uow.orchestration.propose_contract(
            name="api", parties=["svc-a", "svc-b"], text="sozlesme", proposer="svc-a"
        )
    spy = SpyEmbedder(pg_committing_engine)
    hub.embedder = spy
    operator = make_client(hub)

    resp = operator.post(
        f"{PREFIX}/contracts/{c.id}/decision",
        headers=AUTH,
        json={"verdict": str(Verdict.APPROVE)},
    )

    assert resp.status_code == 200, resp.text
    assert _memory(pg_committing_engine) == [
        ("svc-a", "contract", c.id),
        ("svc-b", "contract", c.id),
    ]
    assert spy.locks_seen and all(n == 0 for n in spy.locks_seen)


def test_proposed_contract_is_not_ingested(
    hub: Hub, pg_committing_engine: Engine
) -> None:
    with hub.unit_of_work() as uow:
        c = uow.orchestration.propose_contract(
            name="api", parties=["svc-a", "svc-b"], text="t", proposer="svc-a"
        )
    assert ingest.ingest_contract_if_agreed(hub, c.id) == 0
    assert _memory(pg_committing_engine) == []


def test_decision_ingest_embeds_outside_uow(
    hub: Hub, client: TestClient, pg_committing_engine: Engine
) -> None:
    spy = SpyEmbedder(pg_committing_engine)
    hub.embedder = spy
    resp = client.post(
        f"{NODE_PREFIX}/decisions",
        headers=N1,
        json={"service": "svc-b", "scope": "svc-b", "text": "kuyruk sirasi"},
    )
    assert resp.status_code == 200
    assert spy.locks_seen and all(n == 0 for n in spy.locks_seen)
    assert _memory(pg_committing_engine) == [("svc-b", "decision", resp.json()["id"])]
