"""Postgres ServiceRegistry on ``orchestra_services`` and ``orchestra_nodes``."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from sqlalchemy import Table, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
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
        capabilities=list(n.capabilities),
        schema_version=1,
    )


def node_from_row(r: NodeRow) -> Node:
    return Node(
        name=r.name,
        os=r.os,
        billing=BillingMode(r.billing),
        last_heartbeat=utc_or_none(r.last_heartbeat),
        capabilities=tuple(r.capabilities),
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

    def get_for_update(self, name: ServiceName) -> Service | None:
        """Read the row with SELECT ... FOR UPDATE (fresh, locked until the
        unit of work ends)."""
        stmt = (
            select(ServiceRow)
            .where(ServiceRow.name == name)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        row = self._s.scalars(stmt).one_or_none()
        return None if row is None else service_from_row(row)

    def set_toggles(
        self,
        name: ServiceName,
        *,
        policy: Policy | None = None,
        memory: MemoryScope | None = None,
    ) -> None:
        """UPDATE only the toggles given; the other columns stay as stored."""
        values = {
            key: str(value)
            for key, value in (("policy", policy), ("memory", memory))
            if value is not None
        }
        if not values:
            return
        table = cast(Table, ServiceRow.__table__)
        self._s.execute(update(table).where(table.c.name == name).values(**values))

    def upsert(self, service: Service) -> None:
        self._s.merge(service_to_row(service))
        self._s.flush()

    def get_node(self, name: NodeName) -> Node | None:
        row = self._s.get(NodeRow, name, populate_existing=True)
        return None if row is None else node_from_row(row)

    def upsert_node(self, node: Node) -> None:
        self._s.merge(node_to_row(node))
        self._s.flush()


def _insert_missing(session: Session, row: NodeRow | ServiceRow) -> bool:
    """INSERT ... ON CONFLICT (name) DO NOTHING; True if a row was inserted.

    Seeding uses this so a row written concurrently is never overwritten.
    """
    table = cast(Table, row.__table__)
    values = {
        c.key: getattr(row, c.key)
        for c in table.columns
        if getattr(row, c.key) is not None
    }
    stmt = (
        pg_insert(table)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["name"])
        .returning(table.c.name)
    )
    return session.execute(stmt).scalar_one_or_none() is not None


def insert_missing_node(session: Session, node: Node) -> bool:
    return _insert_missing(session, node_to_row(node))


def insert_missing_service(session: Session, service: Service) -> bool:
    return _insert_missing(session, service_to_row(service))


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.ServiceRegistry:
        return PgServiceRegistry(s)
