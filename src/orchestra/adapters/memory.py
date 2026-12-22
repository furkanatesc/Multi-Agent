"""In-memory adapters for the core ports (tests and local runs)."""

from __future__ import annotations

import builtins
from collections import defaultdict, deque
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from src.orchestra.core.types import (
    Approval,
    Contract,
    DecisionRecord,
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
        self._approvals: dict[str, list[Approval]] = defaultdict(list)

    def add(self, req: Request) -> None:
        if req.id in self._requests:
            raise ValueError(f"duplicate request id: {req.id}")
        if self.by_idempotency_key(req.idempotency_key) is not None:
            raise ValueError(f"duplicate idempotency key: {req.idempotency_key}")
        self._requests[req.id] = req

    def get(self, id: RequestId) -> Request | None:  # noqa: A002
        return self._requests.get(id)

    def by_idempotency_key(self, key: str) -> Request | None:
        for req in self._requests.values():
            if req.idempotency_key == key:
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
        self._replies[reply.request_id] = reply

    def get_reply(self, id: RequestId) -> Reply | None:  # noqa: A002
        return self._replies.get(id)

    def add_approval(self, a: Approval) -> None:
        self._approvals[a.request_id].append(a)

    def approvals_for(self, id: str) -> builtins.list[Approval]:  # noqa: A002
        return list(self._approvals.get(id, []))


class InMemoryQueue:
    def __init__(self) -> None:
        self._pending: dict[NodeName, deque[RequestId]] = defaultdict(deque)
        self._claimed: set[RequestId] = set()

    def enqueue(self, req_id: RequestId, node: NodeName) -> None:
        self._pending[node].append(req_id)

    def claim(self, node: NodeName) -> RequestId | None:
        queue = self._pending.get(node)
        if not queue:
            return None
        req_id = queue.popleft()
        self._claimed.add(req_id)
        return req_id

    def ack(self, req_id: RequestId) -> None:
        self._claimed.remove(req_id)  # KeyError if not currently claimed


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

    def update_contract(self, c: Contract) -> None:
        if c.id not in self._contracts:
            raise KeyError(c.id)
        self._contracts[c.id] = c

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


if TYPE_CHECKING:
    # Static conformance: mypy --strict flags any signature drift vs. the ports.
    from src.orchestra.core import ports as _p

    _clock: _p.Clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    _ids: _p.IdGenerator = SequentialIds()
    _registry: _p.ServiceRegistry = InMemoryRegistry()
    _requests: _p.RequestRepository = InMemoryRequests()
    _queue: _p.MessageQueue = InMemoryQueue()
    _trace: _p.TraceStore = InMemoryTrace()
    _channel: _p.ApprovalChannel = RecordingApprovalChannel()
    _knowledge: _p.KnowledgeRepository = InMemoryKnowledge()
    _ledger: _p.UsageLedger = InMemoryUsageLedger()
