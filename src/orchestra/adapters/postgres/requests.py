"""Postgres RequestRepository on ``orchestra_requests`` and ``orchestra_replies``.

Optimistic concurrency: every read remembers the row's ``version`` in this
adapter instance, and ``update`` only writes when that version is still current
(``WHERE id = :id AND version = :seen``), bumping it by one. A lost update
therefore raises :class:`ConcurrentUpdate` instead of overwriting silently.

Rows are read and written with table-level statements so the ORM identity map
can never serve a stale copy.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import CursorResult, RowMapping, Select, Table, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.orchestra.adapters.postgres._mapping import (
    usage_from_json,
    usage_to_json,
    utc,
    utc_or_none,
)
from src.orchestra.adapters.postgres.models import ReplyRow, RequestRow
from src.orchestra.core.types import (
    ConcurrentUpdate,
    DuplicateIdempotencyKey,
    OrchestraError,
    Plan,
    PlanStep,
    Policy,
    Reply,
    Request,
    RequestId,
    RequestKind,
    RequestStatus,
    ServiceName,
    StepCategory,
)

_REQ = cast(Table, RequestRow.__table__)
_REPLY = cast(Table, ReplyRow.__table__)
CONCURRENT_UPDATE = "concurrent_update"
UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"
IDEM_INDEX = "uq_orchestra_requests_idem"


def _sqlstate(exc: IntegrityError) -> str | None:
    return cast("str | None", getattr(exc.orig, "sqlstate", None))


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return cast("str | None", getattr(diag, "constraint_name", None))


# Set once by `add`; `update` never rewrites them. `body` is here too: no core
# path changes it, and keeping it out of UPDATE parameters keeps it out of any
# DB error text.
IMMUTABLE_COLUMNS = frozenset(
    {
        "id",
        "body",
        "idempotency_key",
        "from_service",
        "to_service",
        "kind",
        "created_at",
        "conversation_id",
        "parent_id",
        "depth",
    }
)


def plan_to_json(p: Plan) -> dict[str, Any]:
    return {
        "request_id": p.request_id,
        "steps": [
            {"category": str(s.category), "target": s.target, "detail": s.detail}
            for s in p.steps
        ],
        "risk_notes": p.risk_notes,
        "created_at": p.created_at.isoformat(),
        "schema_version": p.schema_version,
    }


def plan_from_json(d: Mapping[str, Any]) -> Plan:
    return Plan(
        request_id=d["request_id"],
        steps=tuple(
            PlanStep(StepCategory(s["category"]), s["target"], s["detail"])
            for s in d["steps"]
        ),
        risk_notes=d["risk_notes"],
        created_at=utc(datetime.fromisoformat(d["created_at"])),
        schema_version=int(d["schema_version"]),
    )


def request_to_values(r: Request) -> dict[str, Any]:
    """Column values for a request row, without ``version``."""
    return {
        "id": r.id,
        "idempotency_key": r.idempotency_key,
        "from_service": r.from_service,
        "to_service": r.to_service,
        "kind": str(r.kind),
        "body": r.body,
        "status": str(r.status),
        "policy_snapshot": str(r.policy_snapshot),
        "conversation_id": r.conversation_id,
        "created_at": r.created_at,
        "updated_at": r.updated_at,
        "parent_id": r.parent_id,
        "depth": r.depth,
        "deadline": r.deadline,
        "plan": None if r.plan is None else plan_to_json(r.plan),
        "approved_actions": sorted(r.approved_actions),
        "reason": r.reason,
        "schema_version": r.schema_version,
    }


def _mutable_values(r: Request) -> dict[str, Any]:
    values = request_to_values(r)
    return {k: v for k, v in values.items() if k not in IMMUTABLE_COLUMNS}


def request_from_row(m: RowMapping) -> Request:
    return Request(
        id=m["id"],
        idempotency_key=m["idempotency_key"],
        from_service=m["from_service"],
        to_service=m["to_service"],
        kind=RequestKind(m["kind"]),
        body=m["body"],
        status=RequestStatus(m["status"]),
        policy_snapshot=Policy(m["policy_snapshot"]),
        conversation_id=m["conversation_id"],
        created_at=utc(m["created_at"]),
        updated_at=utc(m["updated_at"]),
        parent_id=m["parent_id"],
        depth=m["depth"],
        deadline=utc_or_none(m["deadline"]),
        plan=None if m["plan"] is None else plan_from_json(m["plan"]),
        approved_actions=frozenset(int(i) for i in m["approved_actions"]),
        reason=m["reason"],
        schema_version=m["schema_version"],
    )


def reply_to_values(r: Reply) -> dict[str, Any]:
    return {
        "request_id": r.request_id,
        "body": r.body,
        "usage": usage_to_json(r.usage),
        "created_at": r.created_at,
        "delivered_ref": r.delivered_ref,
        "schema_version": r.schema_version,
    }


def reply_from_row(m: RowMapping) -> Reply:
    return Reply(
        request_id=m["request_id"],
        body=m["body"],
        usage=usage_from_json(m["usage"]),
        created_at=utc(m["created_at"]),
        delivered_ref=m["delivered_ref"],
        schema_version=m["schema_version"],
    )


class PgRequests:
    """Never commits; the caller's unit of work owns the transaction.

    Use one instance per unit of work: the versions it remembers are the
    versions that unit of work read.
    """

    def __init__(self, session: Session) -> None:
        self._s = session
        self._seen: dict[RequestId, int] = {}

    def _load(self, stmt: Select[Any]) -> list[Request]:
        out: list[Request] = []
        for m in self._s.execute(stmt).mappings():
            self._seen[m["id"]] = m["version"]
            out.append(request_from_row(m))
        return out

    def _exists(self, id: RequestId) -> bool:  # noqa: A002
        stmt = select(_REQ.c.id).where(_REQ.c.id == id)
        return self._s.execute(stmt).first() is not None

    def add(self, req: Request) -> None:
        values = request_to_values(req) | {"version": 1}
        try:
            with self._s.begin_nested():  # keeps the session usable on conflict
                self._s.execute(insert(_REQ).values(**values))
        except IntegrityError as exc:
            if _sqlstate(exc) == UNIQUE_VIOLATION and _constraint(exc) == IDEM_INDEX:
                raise DuplicateIdempotencyKey(req.idempotency_key) from exc
            raise ValueError(f"duplicate request: {req.id}") from exc
        self._seen[req.id] = 1

    def get(self, id: RequestId) -> Request | None:  # noqa: A002
        found = self._load(select(_REQ).where(_REQ.c.id == id))
        return found[0] if found else None

    def by_idempotency_key(self, from_service: ServiceName, key: str) -> Request | None:
        stmt = select(_REQ).where(
            _REQ.c.from_service == from_service, _REQ.c.idempotency_key == key
        )
        found = self._load(stmt)
        return found[0] if found else None

    def update(self, req: Request) -> None:
        seen = self._seen.get(req.id)
        if seen is None:  # never read here: nothing to compare against
            if not self._exists(req.id):
                raise KeyError(req.id)
            raise ConcurrentUpdate(CONCURRENT_UPDATE)
        stmt = (
            update(_REQ)
            .where(_REQ.c.id == req.id, _REQ.c.version == seen)
            .values(**_mutable_values(req), version=_REQ.c.version + 1)
        )
        result = cast(CursorResult[Any], self._s.execute(stmt))
        if result.rowcount == 0:
            if not self._exists(req.id):
                del self._seen[req.id]
                raise KeyError(req.id)
            raise ConcurrentUpdate(CONCURRENT_UPDATE)
        self._seen[req.id] = seen + 1

    def list(self, status: RequestStatus | None = None) -> list[Request]:
        stmt = select(_REQ).order_by(_REQ.c.created_at, _REQ.c.id)
        if status is not None:
            stmt = stmt.where(_REQ.c.status == str(status))
        return self._load(stmt)

    def add_reply(self, reply: Reply) -> None:
        try:
            with self._s.begin_nested():  # keeps the session usable on conflict
                self._s.execute(insert(_REPLY).values(**reply_to_values(reply)))
        except IntegrityError as exc:
            state = _sqlstate(exc)
            if state == FOREIGN_KEY_VIOLATION:
                raise OrchestraError("unknown_request") from exc
            if state == UNIQUE_VIOLATION:
                raise ValueError(f"duplicate reply: {reply.request_id}") from exc
            raise

    def get_reply(self, id: RequestId) -> Reply | None:  # noqa: A002
        row = (
            self._s.execute(select(_REPLY).where(_REPLY.c.request_id == id))
            .mappings()
            .first()
        )
        return None if row is None else reply_from_row(row)


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms(s: Session) -> _p.RequestRepository:
        return PgRequests(s)
