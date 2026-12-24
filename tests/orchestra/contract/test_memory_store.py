"""MemoryStore contract, plus the Postgres-only no-PII-at-rest test."""

from __future__ import annotations

import math
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.orchestra.core.memory import MemoryChunk, MemoryHit, MemoryKind, MemoryStore
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters

DIM = 384
_n = 0


def _vec(**weights: float) -> tuple[float, ...]:
    """A DIM-long vector with the given entries set, e.g. `_vec(e0=1, e1=1)`."""
    v = [0.0] * DIM
    for key, w in weights.items():
        v[int(key[1:])] = w
    return tuple(v)


def _chunk(
    service: str, kind: MemoryKind, source_ref: str, index: int, body: str = "metin"
) -> MemoryChunk:
    global _n
    _n += 1
    return MemoryChunk(
        id=f"mem-{_n}",
        service=service,
        kind=kind,
        source_ref=source_ref,
        chunk_index=index,
        text=body,
        created_at=T0 + timedelta(seconds=_n),
    )


def _put(
    store: MemoryStore, *rows: tuple[MemoryChunk, tuple[float, ...]]
) -> list[MemoryChunk]:
    """Store each row under its own source via replace_source."""
    for chunk, vector in rows:
        store.replace_source(
            chunk.service, chunk.kind, chunk.source_ref, [chunk], [vector]
        )
    return [chunk for chunk, _ in rows]


def _keys(hits: list[MemoryHit]) -> list[tuple[str, str, str, int]]:
    return [
        (h.chunk.service, str(h.chunk.kind), h.chunk.source_ref, h.chunk.chunk_index)
        for h in hits
    ]


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.memory, MemoryStore)


def test_search_orders_by_score_and_roundtrips(adapters: Adapters) -> None:
    store = adapters.memory
    a0 = _chunk("svc-a", MemoryKind.DOC, "s1", 0, "ğüşıöçĞÜŞİÖÇ birinci")
    a1 = _chunk("svc-a", MemoryKind.DOC, "s1", 1, "ikinci")
    store.replace_source(
        "svc-a", MemoryKind.DOC, "s1", [a0, a1], [_vec(e0=1), _vec(e0=1, e1=1)]
    )
    (b0, r0) = _put(
        store,
        (_chunk("svc-b", MemoryKind.DOC, "s2", 0), _vec(e0=2)),
        (_chunk("svc-a", MemoryKind.REPLY, "s3", 0), _vec(e1=1)),
    )
    hits = store.search(_vec(e0=1), k=10, service=None)
    assert [h.chunk for h in hits] == [a0, b0, a1, r0]  # 1 tie 1 by service
    assert [h.score for h in hits] == pytest.approx([1, 1, 1 / math.sqrt(2), 0])
    assert [h.chunk for h in store.search(_vec(e0=1), k=2, service=None)] == [a0, b0]


def test_search_service_filter(adapters: Adapters) -> None:
    store = adapters.memory
    (a, b) = _put(
        store,
        (_chunk("svc-a", MemoryKind.DOC, "s1", 0), _vec(e0=1)),
        (_chunk("svc-b", MemoryKind.DOC, "s1", 0), _vec(e1=1)),
    )
    assert [h.chunk for h in store.search(_vec(e0=1), k=5, service="svc-b")] == [b]
    assert [h.chunk for h in store.search(_vec(e1=1), k=5, service="svc-a")] == [a]
    assert store.search(_vec(e0=1), k=5, service="svc-x") == []


def test_search_kind_filter(adapters: Adapters) -> None:
    store = adapters.memory
    (doc, reply) = _put(
        store,
        (_chunk("svc-a", MemoryKind.DOC, "s1", 0), _vec(e0=1)),
        (_chunk("svc-a", MemoryKind.REPLY, "s2", 0), _vec(e0=1)),
    )
    hits = store.search(_vec(e0=1), k=5, service=None, kind=MemoryKind.REPLY)
    assert [h.chunk for h in hits] == [reply]
    hits = store.search(_vec(e0=1), k=5, service="svc-a", kind=MemoryKind.DOC)
    assert [h.chunk for h in hits] == [doc]
    assert store.search(_vec(e0=1), k=5, service=None, kind=MemoryKind.DECISION) == []


def test_search_tie_order(adapters: Adapters) -> None:
    store = adapters.memory
    doc, reply = MemoryKind.DOC, MemoryKind.REPLY
    _put(
        store,
        (_chunk("svc-b", doc, "a", 0), _vec(e0=1)),
        (_chunk("svc-a", reply, "a", 0), _vec(e0=1)),
        (_chunk("svc-a", doc, "b", 0), _vec(e0=1)),
    )
    store.replace_source(
        "svc-a",
        doc,
        "a",
        [_chunk("svc-a", doc, "a", 1), _chunk("svc-a", doc, "a", 0)],
        [_vec(e0=3), _vec(e0=1)],
    )
    assert _keys(store.search(_vec(e0=1), k=10, service=None)) == [
        ("svc-a", "doc", "a", 0),
        ("svc-a", "doc", "a", 1),
        ("svc-a", "doc", "b", 0),
        ("svc-a", "reply", "a", 0),
        ("svc-b", "doc", "a", 0),
    ]


def test_zero_query_scores_zero_in_tie_order(adapters: Adapters) -> None:
    store = adapters.memory
    _put(
        store,
        (_chunk("svc-b", MemoryKind.DOC, "s", 0), _vec(e0=1)),
        (_chunk("svc-a", MemoryKind.DOC, "s", 0), _vec(e1=1)),
    )
    hits = store.search(_vec(), k=5, service=None)
    assert _keys(hits) == [("svc-a", "doc", "s", 0), ("svc-b", "doc", "s", 0)]
    assert [h.score for h in hits] == [0.0, 0.0]


def test_replace_source_replaces_only_that_source(adapters: Adapters) -> None:
    store = adapters.memory
    doc = MemoryKind.DOC
    old = [_chunk("svc-a", doc, "s1", i) for i in range(3)]
    store.replace_source("svc-a", doc, "s1", old, [_vec(e0=1)] * 3)
    (other,) = _put(store, (_chunk("svc-a", MemoryKind.REPLY, "s1", 0), _vec(e0=1)))
    new = _chunk("svc-a", doc, "s1", 0, "yeni")
    store.replace_source("svc-a", doc, "s1", [new], [_vec(e0=1)])
    assert [h.chunk for h in store.search(_vec(e0=1), k=10, service=None)] == [
        new,
        other,
    ]
    store.replace_source("svc-a", doc, "s1", [], [])
    assert [h.chunk for h in store.search(_vec(e0=1), k=10, service=None)] == [other]


def test_delete_service_returns_rows_removed(adapters: Adapters) -> None:
    store = adapters.memory
    doc = MemoryKind.DOC
    store.replace_source(
        "svc-a",
        doc,
        "s1",
        [_chunk("svc-a", doc, "s1", i) for i in range(2)],
        [_vec(e0=1)] * 2,
    )
    (keep,) = _put(
        store,
        (_chunk("svc-a", MemoryKind.REPLY, "s2", 0), _vec(e0=1)),
        (_chunk("svc-b", doc, "s1", 0), _vec(e0=1)),
    )[1:]
    assert store.delete_service("svc-a") == 3
    assert store.delete_service("svc-a") == 0
    assert [h.chunk for h in store.search(_vec(e0=1), k=10, service=None)] == [keep]


def test_dim_mismatch_and_bad_k_raise_before_any_sql(adapters: Adapters) -> None:
    store = adapters.memory
    c = _chunk("svc-a", MemoryKind.DOC, "s1", 0)
    with pytest.raises(ValueError):
        store.replace_source("svc-a", MemoryKind.DOC, "s1", [c], [(1.0, 0.0)])
    with pytest.raises(ValueError):
        store.replace_source("svc-a", MemoryKind.DOC, "s1", [c], [])
    for wrong in (
        _chunk("svc-b", MemoryKind.DOC, "s1", 0),
        _chunk("svc-a", MemoryKind.REPLY, "s1", 0),
        _chunk("svc-a", MemoryKind.DOC, "s2", 0),
    ):
        with pytest.raises(ValueError):
            store.replace_source(
                "svc-a", MemoryKind.DOC, "s1", [c, wrong], [_vec(e0=1)] * 2
            )
    with pytest.raises(ValueError):
        store.search((1.0,) * (DIM + 1), k=5, service=None)
    with pytest.raises(ValueError):
        store.search(_vec(e0=1), k=0, service=None)
    # Nothing ran (a failed statement would also poison a Postgres transaction).
    assert store.search(_vec(e0=1), k=5, service=None) == []
    _put(store, (c, _vec(e0=1)))
    assert [h.chunk for h in store.search(_vec(e0=1), k=5, service=None)] == [c]


@pytest.mark.integration
def test_memory_row_has_no_pii(pg_session: Session) -> None:
    from src.orchestra.adapters.memory import (
        FixedClock,
        HashEmbedder,
        InMemoryRegistry,
        InMemoryTrace,
        SequentialIds,
    )
    from src.orchestra.adapters.postgres.memory_store import PgMemoryStore
    from src.orchestra.adapters.redaction import RuleRedactor
    from src.orchestra.core.memory import MemoryService
    from src.orchestra.core.types import Service

    registry = InMemoryRegistry()
    registry.upsert(Service(name="svc-a", node="n1", path="/x"))
    svc = MemoryService(
        registry=registry,
        store=PgMemoryStore(pg_session),
        embedder=HashEmbedder(),
        redactor=RuleRedactor(),
        trace=InMemoryTrace(),
        clock=FixedClock(T0),
        ids=SequentialIds(),
    )
    body = "Hasta TCKN 10000000146, telefon 0532 123 45 67, randevu yarın."
    assert svc.ingest("svc-a", MemoryKind.DOC, "d1", body) == 1
    stored = pg_session.scalars(text("SELECT text FROM orchestra_memory")).all()
    assert len(stored) == 1
    for fragment in ("0532 123 45 67", "123 45 67", "0000000146"):
        assert fragment not in stored[0]
    assert "randevu yarın" in stored[0]
