"""Postgres TraceStore on ``orchestra_trace``; append issues NOTIFY orchestra_trace."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select, text, type_coerce
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import (
    usage_from_json,
    usage_to_json,
    utc,
)
from src.orchestra.adapters.postgres.models import TraceRow
from src.orchestra.core.types import TraceEvent, Usage

TRACE_CHANNEL = "orchestra_trace"
_NOTIFY = text("SELECT pg_notify(:channel, :seq)")
# Transaction-scoped advisory lock key serializing trace writers (see PgTrace).
TRACE_APPEND_LOCK = 0x6F72_6368_7472  # "orchtr"
_LOCK = text("SELECT pg_advisory_xact_lock(:key)")


def event_from_row(r: TraceRow) -> TraceEvent:
    return TraceEvent(
        seq=r.seq,
        ts=utc(r.ts),
        type=r.type,
        subject_ids=tuple(r.subject_ids),
        payload=r.payload,
        usage=None if r.usage is None else usage_from_json(r.usage),
        schema_version=r.schema_version,
    )


class PgTrace:
    """Never commits; listeners get the NOTIFY when the caller commits.

    Commit order equals ``seq`` order: ``append`` first takes the
    transaction-scoped advisory lock ``TRACE_APPEND_LOCK``, held until the
    caller's unit of work commits or rolls back, so a second writer cannot
    draw a seq until the first has committed. A reader polling ``since(last)``
    therefore never sees a higher seq commit before a lower one, and never
    skips an event. The cost: trace writers are serialized for the rest of
    each unit of work (fine at pilot volume).
    """

    def __init__(self, session: Session) -> None:
        self._s = session

    def append(
        self,
        type: str,  # noqa: A002
        subject_ids: tuple[str, ...],
        payload: Mapping[str, object],
        ts: datetime,
        usage: Usage | None = None,
    ) -> TraceEvent:
        self._s.execute(_LOCK, {"key": TRACE_APPEND_LOCK})
        row = TraceRow(
            ts=ts,
            type=type,
            subject_ids=list(subject_ids),
            payload=dict(payload),
            usage=None if usage is None else usage_to_json(usage),
            schema_version=1,
        )
        self._s.add(row)
        self._s.flush()  # assigns the DB seq
        self._s.execute(_NOTIFY, {"channel": TRACE_CHANNEL, "seq": str(row.seq)})
        return event_from_row(row)

    def since(self, after_seq: int, limit: int = 500) -> list[TraceEvent]:
        """Events with `seq > after_seq`, oldest first (API paging; not a port)."""
        stmt = (
            select(TraceRow)
            .where(TraceRow.seq > after_seq)
            .order_by(TraceRow.seq)
            .limit(limit)
        )
        return [event_from_row(r) for r in self._s.scalars(stmt)]

    def list(self, subject_id: str | None = None) -> list[TraceEvent]:
        stmt = select(TraceRow).order_by(TraceRow.seq)
        if subject_id is not None:
            ids = type_coerce(TraceRow.subject_ids, JSONB)
            stmt = stmt.where(ids.contains([subject_id]))
        return [event_from_row(r) for r in self._s.scalars(stmt)]


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.TraceStore:
        return PgTrace(s)
