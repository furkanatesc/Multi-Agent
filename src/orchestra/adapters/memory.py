"""In-memory adapters for the core ports (tests and local runs)."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from src.orchestra.core.memory import (
    MemoryChunk,
    MemoryHit,
    MemoryKind,
    validate_source,
)
from src.orchestra.core.types import (
    QUEUE_LEASE,
    AgentSession,
    Approval,
    ConcurrentUpdate,
    Contract,
    DecisionRecord,
    DuplicateIdempotencyKey,
    Node,
    NodeName,
    Reply,
    Request,
    RequestId,
    RequestStatus,
    Service,
    ServiceName,
    TraceEvent,
    Usage,
)


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value


class FixedClock:
    def __init__(self, start: datetime) -> None:
        self._now = _require_aware(start)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


class SequentialIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"


class InMemoryRegistry:
    def __init__(self) -> None:
        self._services: dict[ServiceName, Service] = {}
        self._nodes: dict[NodeName, Node] = {}

    def get(self, name: ServiceName) -> Service | None:
        return self._services.get(name)

    def list(self) -> list[Service]:
        return list(self._services.values())

    def upsert(self, service: Service) -> None:
        self._services[service.name] = service

    def get_node(self, name: NodeName) -> Node | None:
        return self._nodes.get(name)

    def upsert_node(self, node: Node) -> None:
        self._nodes[node.name] = node


class InMemoryRequests:
    def __init__(self) -> None:
        self._requests: dict[RequestId, Request] = {}
        self._replies: dict[RequestId, Reply] = {}

    def add(self, req: Request) -> None:
        if req.id in self._requests:
            raise ValueError(f"duplicate request id: {req.id}")
        if self.by_idempotency_key(req.from_service, req.idempotency_key) is not None:
            raise DuplicateIdempotencyKey(req.idempotency_key)
        self._requests[req.id] = req

    def get(self, id: RequestId) -> Request | None:  # noqa: A002
        return self._requests.get(id)

    def by_idempotency_key(self, from_service: ServiceName, key: str) -> Request | None:
        for req in self._requests.values():
            if req.from_service == from_service and req.idempotency_key == key:
                return req
        return None

    def update(self, req: Request) -> None:
        if req.id not in self._requests:
            raise KeyError(req.id)
        self._requests[req.id] = req

    def list(self, status: RequestStatus | None = None) -> list[Request]:
        return [
            r for r in self._requests.values() if status is None or r.status == status
        ]

    def add_reply(self, reply: Reply) -> None:
        if reply.request_id in self._replies:
            raise ValueError(f"duplicate reply: {reply.request_id}")
        self._replies[reply.request_id] = reply

    def get_reply(self, id: RequestId) -> Reply | None:  # noqa: A002
        return self._replies.get(id)


class InMemoryApprovals:
    def __init__(self) -> None:
        self._approvals: dict[str, list[Approval]] = defaultdict(list)

    def add_approval(self, a: Approval) -> None:
        self._approvals[a.request_id].append(a)

    def approvals_for(self, subject_id: str) -> list[Approval]:
        return list(self._approvals.get(subject_id, []))


class InMemoryQueue:
    """Time comes in through the `now` arguments; the queue has no clock."""

    def __init__(self, lease: timedelta = QUEUE_LEASE) -> None:
        self._lease = lease
        self._pending: dict[NodeName, deque[RequestId]] = defaultdict(deque)
        self._queued: set[RequestId] = set()  # pending on some node
        self._claimed: dict[RequestId, datetime] = {}  # id -> lease end

    def enqueue(self, req_id: RequestId, node: NodeName) -> None:
        if req_id in self._queued or req_id in self._claimed:
            raise ValueError(f"already queued or claimed: {req_id}")
        self._queued.add(req_id)
        self._pending[node].append(req_id)

    def claim(self, node: NodeName, now: datetime) -> RequestId | None:
        queue = self._pending.get(node)
        if not queue:
            return None
        req_id = queue.popleft()
        self._queued.discard(req_id)
        self._claimed[req_id] = now + self._lease
        return req_id

    def _require_held(self, req_id: RequestId, now: datetime) -> None:
        if self._claimed[req_id] <= now:  # KeyError if not claimed
            raise KeyError(req_id)  # lease ended: no longer held, reap returns it

    def ack(self, req_id: RequestId, now: datetime) -> None:
        self._require_held(req_id, now)
        del self._claimed[req_id]

    def extend(self, req_id: RequestId, now: datetime) -> None:
        self._require_held(req_id, now)
        self._claimed[req_id] = now + self._lease

    def reap(self, now: datetime) -> list[RequestId]:
        expired = [r for r, end in self._claimed.items() if end <= now]
        for req_id in expired:
            del self._claimed[req_id]
        return expired


class InMemoryTrace:
    def __init__(self) -> None:
        self._events: list[TraceEvent] = []

    def append(
        self,
        type: str,  # noqa: A002
        subject_ids: tuple[str, ...],
        payload: Mapping[str, object],
        ts: datetime,
        usage: Usage | None = None,
    ) -> TraceEvent:
        event = TraceEvent(
            seq=len(self._events),
            ts=ts,
            type=type,
            subject_ids=subject_ids,
            payload=payload,
            usage=usage,
        )
        self._events.append(event)
        return event

    def list(self, subject_id: str | None = None) -> list[TraceEvent]:
        return [
            e for e in self._events if subject_id is None or subject_id in e.subject_ids
        ]


class RecordingApprovalChannel:
    def __init__(self) -> None:
        self.pending: list[Request] = []
        self.contracts: list[Contract] = []

    def notify_pending(self, req: Request) -> None:
        self.pending.append(req)

    def notify_contract(self, contract: Contract) -> None:
        self.contracts.append(contract)


class InMemoryKnowledge:
    def __init__(self) -> None:
        self._contracts: dict[str, Contract] = {}
        self._decisions: list[DecisionRecord] = []

    def add_contract(self, c: Contract) -> None:
        self._contracts[c.id] = c

    def get_contract(self, id: str) -> Contract | None:  # noqa: A002
        return self._contracts.get(id)

    def update_contract(self, c: Contract, expected_version: int) -> None:
        stored = self._contracts.get(c.id)
        if stored is None:
            raise KeyError(c.id)
        if stored.row_version != expected_version:
            raise ConcurrentUpdate(c.id)
        self._contracts[c.id] = replace(c, row_version=expected_version + 1)

    def contracts(self, name: str | None = None) -> list[Contract]:
        return [c for c in self._contracts.values() if name is None or c.name == name]

    def add_decision(self, d: DecisionRecord) -> None:
        self._decisions.append(d)

    def decisions(self, scope: str | None = None) -> list[DecisionRecord]:
        return [d for d in self._decisions if scope is None or d.scope == scope]


class InMemoryUsageLedger:
    def __init__(self) -> None:
        self._totals: dict[tuple[ServiceName, date], Usage] = {}

    def record(self, service: ServiceName, usage: Usage, at: datetime) -> None:
        day = _require_aware(at).astimezone(UTC).date()
        key = (service, day)
        self._totals[key] = self._totals.get(key, Usage()) + usage

    def total_for_day(self, service: ServiceName, day: date) -> Usage:
        return self._totals.get((service, day), Usage())


class InMemoryAgentSessions:
    """Keyed by ``(service, request_id)`` (see ``AgentSessionStore``)."""

    def __init__(self) -> None:
        self._sessions: dict[tuple[ServiceName, RequestId | None], AgentSession] = {}

    def upsert(self, s: AgentSession) -> None:
        self._sessions[(s.service, s.request_id)] = s

    def for_node(self, node: NodeName) -> list[AgentSession]:
        return [s for s in self._sessions.values() if s.node == node]

    def get(
        self, service: ServiceName, request_id: RequestId | None = None
    ) -> AgentSession | None:
        return self._sessions.get((service, request_id))


class HashEmbedder:
    """Deterministic token-hash bag-of-words, L2-normalised.

    A test double: it is NOT semantic (only shared tokens score), so never use
    it outside tests and local runs.
    """

    def __init__(self, dim: int = 384) -> None:
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> tuple[float, ...]:
        vec = [0.0] * self._dim
        for token in text.casefold().split():
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            vec[int.from_bytes(digest[:8], "big") % self._dim] += 1.0
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0.0:
            return tuple(vec)
        return tuple(x / norm for x in vec)


class InMemoryMemoryStore:
    """Brute-force cosine search; vectors must have length `dim`."""

    def __init__(self, dim: int = 384) -> None:
        self._dim = dim
        self._rows: dict[
            tuple[ServiceName, MemoryKind, str],
            list[tuple[MemoryChunk, tuple[float, ...]]],
        ] = {}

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
        key = (service, kind, source_ref)
        self._rows.pop(key, None)
        if chunks:
            self._rows[key] = list(zip(chunks, vectors, strict=True))

    def delete_service(self, service: ServiceName) -> int:
        doomed = [key for key in self._rows if key[0] == service]
        removed = sum(len(self._rows[key]) for key in doomed)
        for key in doomed:
            del self._rows[key]
        return removed

    def search(
        self,
        vector: tuple[float, ...],
        *,
        k: int,
        service: ServiceName | None,
        kind: MemoryKind | None = None,
    ) -> list[MemoryHit]:
        if k < 1:
            raise ValueError("k must be >= 1")
        self._check(vector)
        qn = math.sqrt(sum(x * x for x in vector))
        hits: list[MemoryHit] = []
        for rows in self._rows.values():
            for chunk, vec in rows:
                if service is not None and chunk.service != service:
                    continue
                if kind is not None and chunk.kind != kind:
                    continue
                vn = math.sqrt(sum(x * x for x in vec))
                dot = sum(a * b for a, b in zip(vector, vec, strict=True))
                score = dot / (qn * vn) if qn and vn else 0.0
                hits.append(MemoryHit(chunk=chunk, score=score))
        hits.sort(
            key=lambda h: (
                -h.score,
                h.chunk.service,
                str(h.chunk.kind),
                h.chunk.source_ref,
                h.chunk.chunk_index,
            )
        )
        return hits[:k]


if TYPE_CHECKING:
    # Static conformance: mypy --strict flags any signature drift vs. the ports.
    from src.orchestra.core import memory as _m
    from src.orchestra.core import ports as _p

    _clock: _p.Clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    _ids: _p.IdGenerator = SequentialIds()
    _registry: _p.ServiceRegistry = InMemoryRegistry()
    _requests: _p.RequestRepository = InMemoryRequests()
    _approval_store: _p.ApprovalStore = InMemoryApprovals()
    _queue: _p.MessageQueue = InMemoryQueue()
    _trace: _p.TraceStore = InMemoryTrace()
    _channel: _p.ApprovalChannel = RecordingApprovalChannel()
    _knowledge: _p.KnowledgeRepository = InMemoryKnowledge()
    _ledger: _p.UsageLedger = InMemoryUsageLedger()
    _sessions: _p.AgentSessionStore = InMemoryAgentSessions()
    _embedder: _m.Embedder = HashEmbedder()
    _memory_store: _m.MemoryStore = InMemoryMemoryStore()
