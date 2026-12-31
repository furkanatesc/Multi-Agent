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
    Service,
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


@dataclass(frozen=True)
class PreparedSource:
    """A redacted, chunked and embedded source, ready for `MemoryService.store`."""

    service: ServiceName
    kind: MemoryKind
    source_ref: str
    chunks: tuple[MemoryChunk, ...]
    vectors: tuple[tuple[float, ...], ...]
    redactions: int
    gate: tuple[ServiceName, ...] = ()
    """Services that must all still be included at store time (empty: `service`)."""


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
        """Delete the old chunks of this source, then insert the new ones.

        ValueError if chunks and vectors differ in length, or if a chunk's
        (service, kind, source_ref) differs from the arguments.
        """
        ...

    def search(
        self,
        vector: tuple[float, ...],
        *,
        k: int,
        service: ServiceName | None,
        kind: MemoryKind | None = None,
    ) -> list[MemoryHit]:
        """Top-k by descending cosine score; ties by (service, kind, source_ref,
        chunk_index) ascending. `service` and `kind` filter when given."""
        ...

    def delete_service(self, service: ServiceName) -> int:
        """Remove every chunk of a service; returns the number removed."""
        ...


@runtime_checkable
class Redactor(Protocol):
    def redact(self, text: str) -> Redaction: ...


def validate_source(
    service: ServiceName,
    kind: MemoryKind,
    source_ref: str,
    chunks: Sequence[MemoryChunk],
    vectors: Sequence[tuple[float, ...]],
) -> None:
    """For MemoryStore.replace_source adapters: ValueError unless the lengths
    match and every chunk belongs to the source being replaced."""
    if len(chunks) != len(vectors):
        raise ValueError("chunks and vectors differ in length")
    for c in chunks:
        if (c.service, c.kind, c.source_ref) != (service, kind, source_ref):
            raise ValueError(f"chunk {c.id} does not belong to this source")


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
                if idx != -1:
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

    def prepare(
        self,
        service: ServiceName,
        kind: MemoryKind,
        source_ref: str,
        text: str,
        gate: tuple[ServiceName, ...] | None = None,
    ) -> PreparedSource | None:
        """Redact, chunk and embed `text`. Writes nothing and traces nothing,
        so a caller may run it outside a unit of work. None if excluded."""
        svc = self._require(service)
        if svc.memory is MemoryScope.EXCLUDE:
            return None
        now = self._clock.now()
        redacted = self._redactor.redact(text)
        pieces = chunk_text(redacted.text)
        chunks = tuple(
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
        )
        vectors = tuple(self._embedder.embed(pieces)) if pieces else ()
        return PreparedSource(
            service=service,
            kind=kind,
            source_ref=source_ref,
            chunks=chunks,
            vectors=vectors,
            redactions=sum(redacted.counts.values()),
            gate=(service,) if gate is None else gate,
        )

    def store(self, prepared: PreparedSource) -> int:
        """Persist a prepared source, re-checking the memory scope of every
        gated service (it may have changed since `prepare`)."""
        service, kind, ref = prepared.service, prepared.kind, prepared.source_ref
        gate = prepared.gate or (service,)
        if any(self._require(g).memory is MemoryScope.EXCLUDE for g in gate):
            return self.skip(service, kind, ref)
        self._store.replace_source(
            service, kind, ref, prepared.chunks, prepared.vectors
        )
        self._trace.append(
            "memory.ingested",
            (service, ref),
            {
                "service": service,
                "kind": str(kind),
                "source_ref": ref,
                "chunks": len(prepared.chunks),
                "redactions": prepared.redactions,
            },
            self._clock.now(),
        )
        return len(prepared.chunks)

    def ingest(
        self, service: ServiceName, kind: MemoryKind, source_ref: str, text: str
    ) -> int:
        prepared = self.prepare(service, kind, source_ref, text)
        if prepared is None:
            return self.skip(service, kind, source_ref)
        return self.store(prepared)

    def skip(self, service: ServiceName, kind: MemoryKind, source_ref: str) -> int:
        """Trace that a source was not stored (excluded); returns 0. Public so
        a caller that ran `prepare` outside the unit of work can record it."""
        self._trace.append(
            "memory.skipped",
            (service, source_ref),
            {
                "service": service,
                "kind": str(kind),
                "source_ref": source_ref,
                "reason": "excluded",
            },
            self._clock.now(),
        )
        return 0

    def _require(self, service: ServiceName) -> Service:
        svc = self._registry.get(service)
        if svc is None:
            raise UnknownService(service)
        return svc

    def prepare_reply(self, req: Request, reply: Reply) -> PreparedSource | None:
        """None if either side of the exchange is excluded."""
        sender = self._require(req.from_service)
        if sender.memory is MemoryScope.EXCLUDE:
            return None
        text = f"Q: {req.body}\n\nA: {reply.body}"
        return self.prepare(
            req.to_service,
            MemoryKind.REPLY,
            req.id,
            text,
            gate=(req.to_service, req.from_service),
        )

    def ingest_reply(self, req: Request, reply: Reply) -> int:
        """Stores nothing if either side of the exchange is excluded."""
        prepared = self.prepare_reply(req, reply)
        if prepared is None:
            return self.skip(req.to_service, MemoryKind.REPLY, req.id)
        return self.store(prepared)

    def ingest_decision(self, d: DecisionRecord, service: ServiceName) -> int:
        return self.ingest(service, MemoryKind.DECISION, d.id, d.text)

    def prepare_contract(self, c: Contract) -> list[PreparedSource]:
        """One copy per party; empty if any party is excluded."""
        parties = [self._require(party) for party in c.parties]
        if any(p.memory is MemoryScope.EXCLUDE for p in parties):
            return []
        prepared = (
            self.prepare(
                party, MemoryKind.CONTRACT, c.id, c.text, gate=tuple(c.parties)
            )
            for party in c.parties
        )
        return [p for p in prepared if p is not None]

    def ingest_contract(self, c: Contract) -> int:
        """One copy per party; stores nothing if any party is excluded (the
        same rule as replies)."""
        prepared = self.prepare_contract(c)
        if not prepared:
            for party in c.parties:
                self.skip(party, MemoryKind.CONTRACT, c.id)
            return 0
        return sum(self.store(p) for p in prepared)

    def forget_service(self, service: ServiceName) -> int:
        """Purge a service's memory (e.g. when it is switched to exclude)."""
        removed = self._store.delete_service(service)
        self._trace.append(
            "memory.purged",
            (service,),
            {"service": service, "chunks": removed},
            self._clock.now(),
        )
        return removed

    def search(
        self,
        query: str,
        *,
        service: ServiceName | None = None,
        kind: MemoryKind | None = None,
        k: int = 5,
    ) -> list[MemoryHit]:
        if k < 1:
            raise ValueError("k must be >= 1")
        vector = self._embedder.embed([self._redactor.redact(query).text])[0]
        return self._store.search(vector, k=k, service=service, kind=kind)
