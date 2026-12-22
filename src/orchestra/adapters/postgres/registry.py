"""Postgres ServiceRegistry on ``orchestra_services`` and ``orchestra_nodes``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import utc_or_none
from src.orchestra.adapters.postgres.models import NodeRow, ServiceRow
from src.orchestra.core.types import (
    BillingMode,
    MemoryScope,
    Node,
    NodeName,
    Policy,
    Service,
    ServiceName,
)


def service_to_row(s: Service) -> ServiceRow:
    return ServiceRow(
        name=s.name,
        node=s.node,
        path=s.path,
        description=s.description,
        docs=list(s.docs),
        policy=str(s.policy),
        memory=str(s.memory),
        tags=list(s.tags),
        schema_version=1,
    )


def service_from_row(r: ServiceRow) -> Service:
    return Service(
        name=r.name,
        node=r.node,
        path=r.path,
        description=r.description,
        docs=tuple(r.docs),
        policy=Policy(r.policy),
        memory=MemoryScope(r.memory),
        tags=tuple(r.tags),
    )


def node_to_row(n: Node) -> NodeRow:
    return NodeRow(
        name=n.name,
        os=n.os,
        billing=str(n.billing),
        last_heartbeat=n.last_heartbeat,
        schema_version=1,
    )


def node_from_row(r: NodeRow) -> Node:
    return Node(
        name=r.name,
        os=r.os,
        billing=BillingMode(r.billing),
        last_heartbeat=utc_or_none(r.last_heartbeat),
    )


class PgServiceRegistry:
    """Never commits; the caller's unit of work owns the transaction."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def get(self, name: ServiceName) -> Service | None:
        row = self._s.get(ServiceRow, name, populate_existing=True)
        return None if row is None else service_from_row(row)

    def list(self) -> list[Service]:
        stmt = select(ServiceRow).order_by(ServiceRow.name)
        rows = self._s.scalars(stmt.execution_options(populate_existing=True))
        return [service_from_row(r) for r in rows]

    def upsert(self, service: Service) -> None:
        self._s.merge(service_to_row(service))
        self._s.flush()

    def get_node(self, name: NodeName) -> Node | None:
        row = self._s.get(NodeRow, name, populate_existing=True)
        return None if row is None else node_from_row(row)

    def upsert_node(self, node: Node) -> None:
        self._s.merge(node_to_row(node))
        self._s.flush()


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.ServiceRegistry:
        return PgServiceRegistry(s)
