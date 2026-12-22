"""Postgres MessageQueue on ``orchestra_queue``: SKIP LOCKED claims with leases.

Enqueue issues NOTIFY orchestra_queue with the node name as payload.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import CursorResult, TextClause, text
from sqlalchemy.orm import Session

from src.orchestra.core.types import QUEUE_LEASE, NodeName, RequestId

QUEUE_CHANNEL = "orchestra_queue"

# clock_timestamp(), not now(): now() is the transaction start, so several
# enqueues in one unit of work would tie and FIFO would fall back to req_id.
# Re-enqueueing an id resets it to a fresh, unclaimed entry.
_ENQUEUE = text(
    """
    INSERT INTO orchestra_queue (req_id, node, enqueued_at, claimed_at, lease_until)
    VALUES (:req_id, :node, clock_timestamp(), NULL, NULL)
    ON CONFLICT (req_id) DO UPDATE
       SET node = EXCLUDED.node,
           enqueued_at = EXCLUDED.enqueued_at,
           claimed_at = NULL,
           lease_until = NULL
    """
)
_NOTIFY = text("SELECT pg_notify(:channel, :node)")
_CLAIM = text(
    """
    WITH next AS (
        SELECT req_id FROM orchestra_queue
         WHERE node = :node AND claimed_at IS NULL
         ORDER BY enqueued_at, req_id
         LIMIT 1
           FOR UPDATE SKIP LOCKED
    )
    UPDATE orchestra_queue AS q
       SET claimed_at = :now, lease_until = :lease_until
      FROM next
     WHERE q.req_id = next.req_id
    RETURNING q.req_id
    """
)
# "Held" = claimed with a lease still running; an ended lease fails closed.
_EXTEND = text(
    """
    UPDATE orchestra_queue SET lease_until = :lease_until
     WHERE req_id = :req_id AND claimed_at IS NOT NULL AND lease_until > :now
    """
)
_ACK = text(
    """
    DELETE FROM orchestra_queue
     WHERE req_id = :req_id AND claimed_at IS NOT NULL AND lease_until > :now
    """
)
_REAP = text(
    """
    WITH gone AS (
        DELETE FROM orchestra_queue
         WHERE claimed_at IS NOT NULL AND lease_until <= :now
        RETURNING req_id, claimed_at
    )
    SELECT req_id FROM gone ORDER BY claimed_at, req_id
    """
)


class PgQueue:
    """Never commits; the caller's unit of work owns the transaction, and
    listeners get the NOTIFY when it commits. Time comes in through `now`."""

    def __init__(self, session: Session, lease: timedelta = QUEUE_LEASE) -> None:
        self._s = session
        self._lease = lease

    def enqueue(self, req_id: RequestId, node: NodeName) -> None:
        self._s.execute(_ENQUEUE, {"req_id": req_id, "node": node})
        self._s.execute(_NOTIFY, {"channel": QUEUE_CHANNEL, "node": node})

    def claim(self, node: NodeName, now: datetime) -> RequestId | None:
        params = {"node": node, "now": now, "lease_until": now + self._lease}
        return self._s.execute(_CLAIM, params).scalar_one_or_none()

    def _on_held(
        self, stmt: TextClause, params: Mapping[str, object], req_id: RequestId
    ) -> None:
        result = cast("CursorResult[Any]", self._s.execute(stmt, params))
        if result.rowcount == 0:
            raise KeyError(req_id)  # not claimed, or its lease has ended

    def ack(self, req_id: RequestId, now: datetime) -> None:
        self._on_held(_ACK, {"req_id": req_id, "now": now}, req_id)

    def extend(self, req_id: RequestId, now: datetime) -> None:
        params = {"req_id": req_id, "now": now, "lease_until": now + self._lease}
        self._on_held(_EXTEND, params, req_id)

    def reap(self, now: datetime) -> list[RequestId]:
        return list(self._s.scalars(_REAP, {"now": now}))


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.MessageQueue:
        return PgQueue(s)
