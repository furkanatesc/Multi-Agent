"""Postgres KnowledgeRepository on the contracts and decisions tables."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import CursorResult, Table, select, update
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import utc
from src.orchestra.adapters.postgres.models import ContractRow, DecisionRow
from src.orchestra.core.types import (
    ConcurrentUpdate,
    Contract,
    ContractStatus,
    DecisionRecord,
)

_CONTRACT = cast(Table, ContractRow.__table__)


def contract_to_row(c: Contract) -> ContractRow:
    return ContractRow(
        id=c.id,
        name=c.name,
        parties=list(c.parties),
        text=c.text,
        version=c.version,
        status=str(c.status),
        endorsed_by=sorted(c.endorsed_by),
        source_request_ids=list(c.source_request_ids),
        created_at=c.created_at,
        row_version=c.row_version,
        schema_version=1,
    )


def contract_to_values(c: Contract) -> dict[str, Any]:
    """Mutable columns of a contract row (everything but id, row_version)."""
    return {
        "name": c.name,
        "parties": list(c.parties),
        "text": c.text,
        "version": c.version,
        "status": str(c.status),
        "endorsed_by": sorted(c.endorsed_by),
        "source_request_ids": list(c.source_request_ids),
        "created_at": c.created_at,
        "schema_version": 1,
    }


def contract_from_row(r: ContractRow) -> Contract:
    return Contract(
        id=r.id,
        name=r.name,
        parties=tuple(r.parties),
        text=r.text,
        version=r.version,
        status=ContractStatus(r.status),
        endorsed_by=frozenset(r.endorsed_by),
        source_request_ids=tuple(r.source_request_ids),
        created_at=utc(r.created_at),
        row_version=r.row_version,
    )


def decision_to_row(d: DecisionRecord) -> DecisionRow:
    return DecisionRow(
        id=d.id,
        scope=d.scope,
        text=d.text,
        source=d.source,
        created_at=d.created_at,
        schema_version=1,
    )


def decision_from_row(r: DecisionRow) -> DecisionRecord:
    return DecisionRecord(
        id=r.id,
        scope=r.scope,
        text=r.text,
        source=r.source,
        created_at=utc(r.created_at),
    )


class PgKnowledge:
    """Never commits; the caller's unit of work owns the transaction."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def add_contract(self, c: Contract) -> None:
        self._s.add(contract_to_row(c))
        self._s.flush()

    def get_contract(self, id: str) -> Contract | None:  # noqa: A002
        row = self._s.get(ContractRow, id, populate_existing=True)
        return None if row is None else contract_from_row(row)

    def update_contract(self, c: Contract, expected_version: int) -> None:
        """Compare-and-swap on ``row_version``: the stored version becomes
        ``expected_version + 1``; a stale ``expected_version`` raises
        :class:`ConcurrentUpdate`, a missing contract ``KeyError``."""
        values = contract_to_values(c) | {"row_version": expected_version + 1}
        stmt = (
            update(_CONTRACT)
            .where(_CONTRACT.c.id == c.id, _CONTRACT.c.row_version == expected_version)
            .values(**values)
        )
        result = cast(CursorResult[Any], self._s.execute(stmt))
        if result.rowcount == 0:
            exists = self._s.execute(
                select(_CONTRACT.c.id).where(_CONTRACT.c.id == c.id)
            ).first()
            if exists is None:
                raise KeyError(c.id)
            raise ConcurrentUpdate(c.id)
        self._s.expire_all()  # drop any ORM copy of the row we just rewrote

    def contracts(self, name: str | None = None) -> list[Contract]:
        stmt = select(ContractRow).order_by(ContractRow.created_at, ContractRow.id)
        if name is not None:
            stmt = stmt.where(ContractRow.name == name)
        rows = self._s.scalars(stmt.execution_options(populate_existing=True))
        return [contract_from_row(r) for r in rows]

    def add_decision(self, d: DecisionRecord) -> None:
        self._s.add(decision_to_row(d))
        self._s.flush()

    def decisions(self, scope: str | None = None) -> list[DecisionRecord]:
        stmt = select(DecisionRow).order_by(DecisionRow.created_at, DecisionRow.id)
        if scope is not None:
            stmt = stmt.where(DecisionRow.scope == scope)
        return [decision_from_row(r) for r in self._s.scalars(stmt)]


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.KnowledgeRepository:
        return PgKnowledge(s)
