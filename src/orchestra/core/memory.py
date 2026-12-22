"""Shared memory: chunking, ports and MemoryService (stdlib + core only)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from src.orchestra.core.ports import Clock, IdGenerator, ServiceRegistry, TraceStore
from src.orchestra.core.types import (
    Contract,
    DecisionRecord,
    MemoryScope,
    Reply,
    Request,
    ServiceName,
    UnknownService,
)


class MemoryKind(StrEnum):
    DOC = "doc"
    REPLY = "reply"
    DECISION = "decision"
    CONTRACT = "contract"


@dataclass(frozen=True)
class MemoryChunk:
    id: str
    service: ServiceName
    kind: MemoryKind
    source_ref: str
    chunk_index: int
    text: str
    created_at: datetime
    schema_version: int = 1


@dataclass(frozen=True)
class MemoryHit:
    chunk: MemoryChunk
    score: float


@dataclass(frozen=True)
class Redaction:
    text: str
    counts: Mapping[str, int]


@runtime_checkable
class Embedder(Protocol):
    @property
    def dim(self) -> int: ...

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]: ...


@runtime_checkable
class MemoryStore(Protocol):
    def replace_source(
        self,
        service: ServiceName,
        kind: MemoryKind,
        source_ref: str,
        chunks: Sequence[MemoryChunk],
        vectors: Sequence[tuple[float, ...]],
    ) -> None:
        """Delete the old chunks of this source, then insert the new ones."""
        ...

    def search(
        self, vector: tuple[float, ...], *, k: int, service: ServiceName | None
    ) -> list[MemoryHit]:
        """Top-k by descending cosine score; ties by (service, kind, source_ref,
        chunk_index) ascending."""
        ...


@runtime_checkable
class Redactor(Protocol):
    def redact(self, text: str) -> Redaction: ...


def chunk_text(text: str, size: int = 1000, overlap: int = 150) -> list[str]:
    """Split into chunks of <= `size` chars sharing `overlap` chars.

    Splits at a blank line, else a newline, else hard.
    """
    if size <= overlap:
        raise ValueError("size must exceed overlap")
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            floor = start + overlap  # a split below this would not advance
            for sep in ("\n\n", "\n"):
                idx = text.rfind(sep, floor, end)
                if idx != -1 and idx + len(sep) > floor:
                    end = idx + len(sep)
                    break
        piece = text[start:end]
        if piece.strip():
            chunks.append(piece)
        if end >= len(text):
            break
        start = end - overlap
    return chunks


class MemoryService:
    """Redacts, chunks, embeds and stores text; searches it. Redaction always
    runs first, and services with `memory: exclude` are never stored."""

    def __init__(
        self,
        *,
        registry: ServiceRegistry,
        store: MemoryStore,
        embedder: Embedder,
        redactor: Redactor,
        trace: TraceStore,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._registry = registry
        self._store = store
        self._embedder = embedder
        self._redactor = redactor
        self._trace = trace
        self._clock = clock
        self._ids = ids

    def ingest(
        self, service: ServiceName, kind: MemoryKind, source_ref: str, text: str
    ) -> int:
        svc = self._registry.get(service)
        if svc is None:
            raise UnknownService(service)
        now = self._clock.now()
        base = {"service": service, "kind": str(kind), "source_ref": source_ref}
        if svc.memory is MemoryScope.EXCLUDE:
            self._trace.append("memory.skipped", (service, source_ref), base, now)
            return 0
        redacted = self._redactor.redact(text)
        pieces = chunk_text(redacted.text)
        chunks = [
            MemoryChunk(
                id=self._ids.new_id("mem"),
                service=service,
                kind=kind,
                source_ref=source_ref,
                chunk_index=i,
                text=piece,
                created_at=now,
            )
            for i, piece in enumerate(pieces)
        ]
        vectors = self._embedder.embed(pieces) if pieces else []
        self._store.replace_source(service, kind, source_ref, chunks, vectors)
        self._trace.append(
            "memory.ingested",
            (service, source_ref),
            {
                **base,
                "chunks": len(chunks),
                "redactions": sum(redacted.counts.values()),
            },
            now,
        )
        return len(chunks)

    def ingest_reply(self, req: Request, reply: Reply) -> int:
        text = f"Q: {req.body}\n\nA: {reply.body}"
        return self.ingest(req.to_service, MemoryKind.REPLY, req.id, text)

    def ingest_decision(self, d: DecisionRecord, service: ServiceName) -> int:
        return self.ingest(service, MemoryKind.DECISION, d.id, d.text)

    def ingest_contract(self, c: Contract) -> int:
        return sum(
            self.ingest(party, MemoryKind.CONTRACT, c.id, c.text) for party in c.parties
        )

    def search(
        self, query: str, *, service: ServiceName | None = None, k: int = 5
    ) -> list[MemoryHit]:
        vector = self._embedder.embed([self._redactor.redact(query).text])[0]
        return self._store.search(vector, k=k, service=service)
