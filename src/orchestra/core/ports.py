"""Ports (interfaces) the Orchestra core depends on. Stdlib + core types only."""

from __future__ import annotations

import builtins
from collections.abc import Mapping
from datetime import date, datetime
from typing import Protocol, runtime_checkable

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
        """Store a request; ValueError on duplicate id or idempotency key."""
        ...

    def get(self, id: RequestId) -> Request | None: ...  # noqa: A002
    def by_idempotency_key(self, key: str) -> Request | None: ...
    def update(self, req: Request) -> None:
        """Replace a stored request; raises KeyError if missing."""
        ...

    def list(self, status: RequestStatus | None = None) -> list[Request]: ...
    def add_reply(self, reply: Reply) -> None: ...
    def get_reply(self, id: RequestId) -> Reply | None: ...  # noqa: A002
    def add_approval(self, a: Approval) -> None: ...
    def approvals_for(self, id: str) -> builtins.list[Approval]: ...  # noqa: A002


@runtime_checkable
class MessageQueue(Protocol):
    def enqueue(self, req_id: RequestId, node: NodeName) -> None: ...
    def claim(self, node: NodeName) -> RequestId | None:
        """FIFO per node; a claimed id is not returned again."""
        ...

    def ack(self, req_id: RequestId) -> None:
        """Release a claimed id; raises KeyError if it is not claimed."""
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
    def update_contract(self, c: Contract) -> None:
        """Replace a stored contract; raises KeyError if missing."""
        ...

    def contracts(self, name: str | None = None) -> list[Contract]: ...
    def add_decision(self, d: DecisionRecord) -> None: ...
    def decisions(self, scope: str | None = None) -> list[DecisionRecord]: ...


@runtime_checkable
class UsageLedger(Protocol):
    def record(self, service: ServiceName, usage: Usage, at: datetime) -> None: ...
    def total_for_day(self, service: ServiceName, day: date) -> Usage: ...
