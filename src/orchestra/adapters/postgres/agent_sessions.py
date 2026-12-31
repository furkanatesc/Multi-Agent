"""Postgres AgentSessionStore on ``orchestra_agent_sessions``: one row per
``(service, request_id)``; a service's current session (``request_id=None``)
is stored with ``request_id = ''`` so the key can be the primary key."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Table, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import utc
from src.orchestra.adapters.postgres.models import AgentSessionRow
from src.orchestra.core.types import (
    AgentSession,
    AgentSessionState,
    NodeName,
    RequestId,
    ServiceName,
)

_TABLE = cast(Table, AgentSessionRow.__table__)
_NO_REQUEST = ""


def _values(s: AgentSession) -> dict[str, Any]:
    return {
        "service": s.service,
        "node": s.node,
        "runtime": s.runtime,
        "session_ref": s.session_ref,
        "state": str(s.state),
        "request_id": _NO_REQUEST if s.request_id is None else s.request_id,
        "started_at": s.started_at,
        "last_used_at": s.last_used_at,
        "schema_version": s.schema_version,
    }


def _from_row(r: AgentSessionRow) -> AgentSession:
    return AgentSession(
        service=r.service,
        node=r.node,
        runtime=r.runtime,
        session_ref=r.session_ref,
        state=AgentSessionState(r.state),
        started_at=utc(r.started_at),
        last_used_at=utc(r.last_used_at),
        request_id=r.request_id or None,
        schema_version=r.schema_version,
    )


class PgAgentSessions:
    """Never commits; the caller's unit of work owns the transaction."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def upsert(self, s: AgentSession) -> None:
        values = _values(s)
        stmt = (
            pg_insert(_TABLE)
            .values(**values)
            .on_conflict_do_update(
                index_elements=["service", "request_id"],
                set_={
                    k: v
                    for k, v in values.items()
                    if k not in ("service", "request_id")
                },
            )
        )
        self._s.execute(stmt)

    def for_node(self, node: NodeName) -> list[AgentSession]:
        stmt = (
            select(AgentSessionRow)
            .where(AgentSessionRow.node == node)
            .order_by(AgentSessionRow.service, AgentSessionRow.request_id)
            .execution_options(populate_existing=True)
        )
        return [_from_row(r) for r in self._s.scalars(stmt)]

    def get(
        self, service: ServiceName, request_id: RequestId | None = None
    ) -> AgentSession | None:
        key = _NO_REQUEST if request_id is None else request_id
        stmt = (
            select(AgentSessionRow)
            .where(AgentSessionRow.service == service)
            .where(AgentSessionRow.request_id == key)
            .execution_options(populate_existing=True)
        )
        row = self._s.scalars(stmt).one_or_none()
        return None if row is None else _from_row(row)


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.AgentSessionStore:
        return PgAgentSessions(s)
