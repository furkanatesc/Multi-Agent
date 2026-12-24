"""Postgres MemoryStore on ``orchestra_memory`` (pgvector cosine search)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import CursorResult, delete, func, insert, literal, select
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import utc
from src.orchestra.adapters.postgres.models import EMBED_DIM, MemoryRow
from src.orchestra.core.memory import (
    MemoryChunk,
    MemoryHit,
    MemoryKind,
    validate_source,
)
from src.orchestra.core.types import ServiceName


def chunk_from_row(r: MemoryRow) -> MemoryChunk:
    return MemoryChunk(
        id=r.id,
        service=r.service,
        kind=MemoryKind(r.kind),
        source_ref=r.source_ref,
        chunk_index=r.chunk_index,
        text=r.text,
        created_at=utc(r.created_at),
        schema_version=r.schema_version,
    )


class PgMemoryStore:
    """Exact cosine search, ordered like the in-memory store. Vectors must have
    length `dim` (checked before any SQL). Never commits."""

    def __init__(self, session: Session, dim: int = EMBED_DIM) -> None:
        self._s = session
        self._dim = dim

    def _check(self, vector: Sequence[float]) -> None:
        if len(vector) != self._dim:
            raise ValueError(f"vector length {len(vector)} != dim {self._dim}")

    def replace_source(
        self,
        service: ServiceName,
        kind: MemoryKind,
        source_ref: str,
        chunks: Sequence[MemoryChunk],
        vectors: Sequence[tuple[float, ...]],
    ) -> None:
        validate_source(service, kind, source_ref, chunks, vectors)
        for v in vectors:
            self._check(v)
        self._s.execute(
            delete(MemoryRow).where(
                MemoryRow.service == service,
                MemoryRow.kind == str(kind),
                MemoryRow.source_ref == source_ref,
            )
        )
        if not chunks:
            return
        rows = [
            {
                "id": c.id,
                "service": c.service,
                "kind": str(c.kind),
                "source_ref": c.source_ref,
                "chunk_index": c.chunk_index,
                "text": c.text,
                "embedding": list(v),
                "created_at": c.created_at,
                "schema_version": c.schema_version,
            }
            for c, v in zip(chunks, vectors, strict=True)
        ]
        self._s.execute(insert(MemoryRow), rows)

    def delete_service(self, service: ServiceName) -> int:
        result = self._s.execute(delete(MemoryRow).where(MemoryRow.service == service))
        return cast("CursorResult[Any]", result).rowcount

    def search(
        self,
        vector: tuple[float, ...],
        *,
        k: int,
        service: ServiceName | None,
        kind: MemoryKind | None = None,
    ) -> list[MemoryHit]:
        """pgvector stores float4 while the in-memory store computes in float64,
        so near-ties on real embeddings may order differently between them."""
        if k < 1:
            raise ValueError("k must be >= 1")
        self._check(vector)
        # pgvector yields NaN for a zero vector; score it 0 like the in-memory
        # store (distance 1). NULLIF matches NaN because NaN = NaN in Postgres.
        raw = MemoryRow.embedding.cosine_distance(list(vector))
        distance = func.coalesce(func.nullif(raw, literal(math.nan)), 1.0)
        stmt = select(MemoryRow, (1 - distance).label("score"))
        if service is not None:
            stmt = stmt.where(MemoryRow.service == service)
        if kind is not None:
            stmt = stmt.where(MemoryRow.kind == str(kind))
        # COLLATE "C" orders ties by code point, as Python's str comparison does.
        stmt = stmt.order_by(
            distance,
            MemoryRow.service.collate("C"),
            MemoryRow.kind.collate("C"),
            MemoryRow.source_ref.collate("C"),
            MemoryRow.chunk_index,
        ).limit(k)
        return [
            MemoryHit(chunk=chunk_from_row(row), score=float(score))
            for row, score in self._s.execute(stmt).tuples()
        ]


if TYPE_CHECKING:
    from src.orchestra.core import memory as _m

    def _conforms(s: Session) -> _m.MemoryStore:
        return PgMemoryStore(s)
