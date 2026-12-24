"""Postgres ApprovalStore on ``orchestra_approvals``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import utc
from src.orchestra.adapters.postgres.models import ApprovalRow
from src.orchestra.core.types import Approval, ApprovalSubject, Verdict


def approval_to_row(a: Approval) -> ApprovalRow:
    return ApprovalRow(
        subject_id=a.request_id,
        subject=str(a.subject),
        verdict=str(a.verdict),
        note=a.note,
        operator=a.operator,
        decided_at=a.decided_at,
        step_index=a.step_index,
        schema_version=1,
    )


def approval_from_row(r: ApprovalRow) -> Approval:
    return Approval(
        request_id=r.subject_id,
        subject=ApprovalSubject(r.subject),
        verdict=Verdict(r.verdict),
        note=r.note,
        decided_at=utc(r.decided_at),
        operator=r.operator,
        step_index=r.step_index,
    )


class PgApprovals:
    """Never commits; the caller's unit of work owns the transaction."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def add_approval(self, a: Approval) -> None:
        self._s.add(approval_to_row(a))
        self._s.flush()

    def approvals_for(self, subject_id: str) -> list[Approval]:
        stmt = (
            select(ApprovalRow)
            .where(ApprovalRow.subject_id == subject_id)
            .order_by(ApprovalRow.id)
        )
        return [approval_from_row(r) for r in self._s.scalars(stmt)]


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.ApprovalStore:
        return PgApprovals(s)
