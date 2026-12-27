"""Ports (interfaces) the Orchestra core depends on. Stdlib + core types only."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Protocol, runtime_checkable

from src.orchestra.core.types import (
    AgentSession,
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


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime:
        """Current time, timezone-aware UTC."""
        ...


@runtime_checkable
class IdGenerator(Protocol):
    def new_id(self, prefix: str) -> str: ...


@runtime_checkable
class ServiceRegistry(Protocol):
    def get(self, name: ServiceName) -> Service | None: ...
    def list(self) -> list[Service]: ...
    def upsert(self, service: Service) -> None: ...
    def get_node(self, name: NodeName) -> Node | None: ...
    def upsert_node(self, node: Node) -> None: ...


@runtime_checkable
class RequestRepository(Protocol):
    def add(self, req: Request) -> None:
        """Store a request.

        ValueError on a duplicate id; DuplicateIdempotencyKey on a duplicate
        (from_service, idempotency key) pair (the same key from different
        senders is allowed).
        """
        ...

    def get(self, id: RequestId) -> Request | None: ...  # noqa: A002
    def by_idempotency_key(self, from_service: ServiceName, key: str) -> Request | None:
        """The request this sender submitted with `key`, if any."""
        ...

    def update(self, req: Request) -> None:
        """Replace a stored request.

        Raises KeyError if missing, and ConcurrentUpdate if the stored record
        changed since `req` was read (adapters with optimistic concurrency).
        Callers must read the request through the same repository instance
        first.
        """
        ...

    def list(self, status: RequestStatus | None = None) -> list[Request]: ...
    def add_reply(self, reply: Reply) -> None:
        """Store the reply; ValueError if the request already has one."""
        ...

    def get_reply(self, id: RequestId) -> Reply | None: ...  # noqa: A002


@runtime_checkable
class ApprovalStore(Protocol):
    """Operator decisions, for requests and contracts alike."""

    def add_approval(self, a: Approval) -> None: ...
    def approvals_for(self, subject_id: str) -> list[Approval]:
        """Decisions recorded for a request or contract id, oldest first."""
        ...


@runtime_checkable
class MessageQueue(Protocol):
    def enqueue(self, req_id: RequestId, node: NodeName) -> None:
        """Queue an id for a node.

        ValueError if the id is already present: pending on any node, or
        claimed (an ended but not yet reaped lease included).
        """
        ...

    def claim(self, node: NodeName, now: datetime) -> RequestId | None:
        """FIFO per node; a claimed id is not returned again.

        The claim holds a lease until `now + lease` (the adapter's lease,
        default QUEUE_LEASE).
        """
        ...

    def ack(self, req_id: RequestId, now: datetime) -> None:
        """Release a claimed id.

        Raises KeyError if it is not claimed, or if its lease has ended
        (lease end <= `now`): an expired claim is no longer held, even before
        reap. Reap still returns it.
        """
        ...

    def extend(self, req_id: RequestId, now: datetime) -> None:
        """Renew the lease to `now + lease` (the adapter's lease).

        Raises KeyError if not claimed or if the lease has already ended
        (lease end <= `now`); reap still returns such an id.
        """
        ...

    def reap(self, now: datetime) -> list[RequestId]:
        """Remove and return claimed ids whose lease ended at or before `now`.

        The order of the returned ids is unspecified. A reaped id is no longer
        claimed (ack/extend raise KeyError) and is not claimable again.
        """
        ...


@runtime_checkable
class TraceStore(Protocol):
    def append(
        self,
        type: str,  # noqa: A002
        subject_ids: tuple[str, ...],
        payload: Mapping[str, object],
        ts: datetime,
        usage: Usage | None = None,
    ) -> TraceEvent:
        """Append an event, assigning a monotonic 0-based `seq`."""
        ...

    def list(self, subject_id: str | None = None) -> list[TraceEvent]: ...


@runtime_checkable
class ApprovalChannel(Protocol):
    def notify_pending(self, req: Request) -> None: ...
    def notify_contract(self, contract: Contract) -> None: ...


@runtime_checkable
class KnowledgeRepository(Protocol):
    def add_contract(self, c: Contract) -> None: ...
    def get_contract(self, id: str) -> Contract | None: ...  # noqa: A002
    def update_contract(self, c: Contract, expected_version: int) -> None:
        """Replace a stored contract and increment its `row_version`.

        Raises KeyError if missing, and ConcurrentUpdate if the stored
        `row_version` is not `expected_version`.
        """
        ...

    def contracts(self, name: str | None = None) -> list[Contract]: ...
    def add_decision(self, d: DecisionRecord) -> None: ...
    def decisions(self, scope: str | None = None) -> list[DecisionRecord]: ...


@runtime_checkable
class UsageLedger(Protocol):
    def record(self, service: ServiceName, usage: Usage, at: datetime) -> None: ...
    def total_for_day(self, service: ServiceName, day: date) -> Usage: ...


@runtime_checkable
class AgentSessionStore(Protocol):
    """Agent sessions keyed by ``(service, request_id)``.

    ``request_id=None`` is the service's current session (heartbeats and
    escalations report it); a request id holds the resume ref an action
    approval stored for that very request, so several requests of one
    service can each wait for their own approval and resume."""

    def upsert(self, s: AgentSession) -> None: ...
    def for_node(self, node: NodeName) -> list[AgentSession]: ...
    def get(
        self, service: ServiceName, request_id: RequestId | None = None
    ) -> AgentSession | None: ...
