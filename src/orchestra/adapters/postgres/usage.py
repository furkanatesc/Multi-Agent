"""Postgres UsageLedger on ``orchestra_usage`` (one row per record)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres.models import UsageRow
from src.orchestra.core.types import ServiceName, Usage


def usage_to_row(service: ServiceName, u: Usage, at: datetime) -> UsageRow:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return UsageRow(
        service=service,
        at=at,
        day=at.astimezone(UTC).date(),
        input_tokens=u.input_tokens,
        output_tokens=u.output_tokens,
        cache_tokens=u.cache_tokens,
        cost_usd=Decimal(str(u.cost_usd)),
        model=u.model,
    )


def usage_from_row(r: UsageRow) -> Usage:
    return Usage(
        input_tokens=r.input_tokens,
        output_tokens=r.output_tokens,
        cache_tokens=r.cache_tokens,
        model=r.model,
        cost_usd=float(r.cost_usd),
    )


class PgUsageLedger:
    """Never commits; the caller's unit of work owns the transaction."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def record(self, service: ServiceName, usage: Usage, at: datetime) -> None:
        self._s.add(usage_to_row(service, usage, at))
        self._s.flush()

    def total_for_day(self, service: ServiceName, day: date) -> Usage:
        # Folded in insertion order so `model` matches the in-memory ledger.
        stmt = (
            select(UsageRow)
            .where(UsageRow.service == service, UsageRow.day == day)
            .order_by(UsageRow.id)
        )
        total = Usage()
        for row in self._s.scalars(stmt):
            total = total + usage_from_row(row)
        return total


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.UsageLedger:
        return PgUsageLedger(s)
