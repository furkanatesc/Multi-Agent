"""Read-only queries for the operator and dashboard API.

Lists, filters and aggregates that no core port offers. Nothing here writes:
every state change goes through OrchestrationService or MemoryService, which
trace it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, cast

from sqlalchemy import Table, func, or_, select, text
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import usage_from_json
from src.orchestra.adapters.postgres.approvals import PgApprovals
from src.orchestra.adapters.postgres.knowledge import PgKnowledge, decision_from_row
from src.orchestra.adapters.postgres.models import (
    DecisionRow,
    NodeRow,
    ReplyRow,
    RequestRow,
    UsageRow,
)
from src.orchestra.adapters.postgres.registry import node_from_row
from src.orchestra.adapters.postgres.requests import request_from_row
from src.orchestra.core.types import (
    Approval,
    Contract,
    DecisionRecord,
    Node,
    Request,
    RequestStatus,
    ServiceName,
    Usage,
)

_REQ = cast(Table, RequestRow.__table__)
# Mirrors PgQueue's claim filter: only never-claimed rows are claimable (an
# ended lease is reaped, never handed out again).
_CLAIMABLE = text(
    "SELECT 1 FROM orchestra_queue WHERE node = :node AND claimed_at IS NULL LIMIT 1"
)


def day_start(day: date) -> datetime:
    """Midnight UTC at the start of `day`."""
    return datetime.combine(day, time(), tzinfo=UTC)


@dataclass(frozen=True)
class Tiles:
    requests_today: int
    awaiting_approval: int
    cost_today_usd: float
    failed_today: int


@dataclass(frozen=True)
class Edge:
    from_service: ServiceName
    to_service: ServiceName
    count: int


@dataclass(frozen=True)
class ServiceDayUsage:
    service: ServiceName
    day: date
    usage: Usage


@dataclass(frozen=True)
class PairUsage:
    from_service: ServiceName
    to_service: ServiceName
    requests: int
    usage: Usage


class HubQueries:
    """Read-only; shares the unit of work's Session."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def requests(
        self,
        *,
        status: RequestStatus | None = None,
        service: ServiceName | None = None,
        conversation_id: str | None = None,
        limit: int = 100,
    ) -> list[Request]:
        """Newest first; `service` matches the sender or the receiver."""
        stmt = select(_REQ).order_by(_REQ.c.created_at.desc(), _REQ.c.id.desc())
        if status is not None:
            stmt = stmt.where(_REQ.c.status == str(status))
        if service is not None:
            stmt = stmt.where(
                or_(_REQ.c.from_service == service, _REQ.c.to_service == service)
            )
        if conversation_id is not None:
            stmt = stmt.where(_REQ.c.conversation_id == conversation_id)
        rows = self._s.execute(stmt.limit(limit)).mappings()
        return [request_from_row(m) for m in rows]

    def has_claimable(self, node: str) -> bool:
        """Whether `node` has a queue entry a claim could take (no row lock)."""
        return self._s.execute(_CLAIMABLE, {"node": node}).first() is not None

    def approvals_for(self, subject_id: str) -> list[Approval]:
        return PgApprovals(self._s).approvals_for(subject_id)

    def nodes(self) -> list[Node]:
        rows = self._s.scalars(select(NodeRow).order_by(NodeRow.name))
        return [node_from_row(r) for r in rows]

    def contracts(self, name: str | None = None) -> list[Contract]:
        return PgKnowledge(self._s).contracts(name)

    def decisions(self, scope: str | None = None) -> list[DecisionRecord]:
        return PgKnowledge(self._s).decisions(scope)

    def contract(self, contract_id: str) -> Contract | None:
        return PgKnowledge(self._s).get_contract(contract_id)

    def decisions_for(self, service: ServiceName, limit: int) -> list[DecisionRecord]:
        """The last `limit` decisions scoped to `service` or recorded by it
        (source ``service:<name>``), oldest first."""
        d = DecisionRow
        stmt = (
            select(d)
            .where(or_(d.scope == service, d.source == f"service:{service}"))
            .order_by(d.created_at.desc(), d.id.desc())
            .limit(limit)
        )
        return [decision_from_row(r) for r in reversed(self._s.scalars(stmt).all())]

    def tiles(self, now: datetime) -> Tiles:
        today = now.astimezone(UTC).date()
        start = day_start(today)
        r = RequestRow
        requests_today = self._count(r.created_at >= start)
        awaiting = self._count(r.status == str(RequestStatus.AWAITING_APPROVAL))
        failed = self._count(
            r.status == str(RequestStatus.FAILED), r.updated_at >= start
        )
        cost = self._s.scalar(
            select(func.coalesce(func.sum(UsageRow.cost_usd), 0)).where(
                UsageRow.day == today
            )
        )
        return Tiles(requests_today, awaiting, float(cost or 0), failed)

    def _count(self, *where: Any) -> int:
        stmt = select(func.count()).select_from(RequestRow).where(*where)
        return int(self._s.scalar(stmt) or 0)

    def edges(
        self, now: datetime, window: timedelta = timedelta(hours=24)
    ) -> list[Edge]:
        """Requests per (sender, receiver) created within `window` before `now`."""
        r = RequestRow
        stmt = (
            select(r.from_service, r.to_service, func.count())
            .where(r.created_at >= now - window)
            .group_by(r.from_service, r.to_service)
            .order_by(r.from_service, r.to_service)
        )
        return [Edge(a, b, int(n)) for a, b, n in self._s.execute(stmt)]

    def usage_by_service_day(self, since: date) -> list[ServiceDayUsage]:
        """Ledger totals per service and UTC day, from `since` on."""
        u = UsageRow
        stmt = (
            select(
                u.service,
                u.day,
                func.sum(u.input_tokens),
                func.sum(u.output_tokens),
                func.sum(u.cache_tokens),
                func.sum(u.cost_usd),
            )
            .where(u.day >= since)
            .group_by(u.service, u.day)
            .order_by(u.service, u.day)
        )
        return [
            ServiceDayUsage(
                service,
                day,
                Usage(
                    input_tokens=int(inp),
                    output_tokens=int(out),
                    cache_tokens=int(cache),
                    cost_usd=float(cost),
                ),
            )
            for service, day, inp, out, cache, cost in self._s.execute(stmt)
        ]

    def usage_by_pair(self, since: date) -> list[PairUsage]:
        """Reply usage per (sender, receiver) for replies from `since` on."""
        stmt = (
            select(RequestRow.from_service, RequestRow.to_service, ReplyRow.usage)
            .join(ReplyRow, ReplyRow.request_id == RequestRow.id)
            .where(ReplyRow.created_at >= day_start(since))
        )
        totals: dict[tuple[str, str], tuple[int, Usage]] = {}
        for sender, receiver, usage_json in self._s.execute(stmt):
            count, total = totals.get((sender, receiver), (0, Usage()))
            usage = usage_from_json(usage_json)
            totals[(sender, receiver)] = (count + 1, total + usage)
        return [
            PairUsage(sender, receiver, count, total)
            for (sender, receiver), (count, total) in sorted(totals.items())
        ]
