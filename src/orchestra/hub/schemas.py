"""Pydantic boundary models of the operator and dashboard API.

Request bodies forbid unknown fields, so a client can never smuggle in an
``operator``: the operator name always comes from ``HubSettings``. Responses
are built from the core dataclasses with the ``from_*`` constructors.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.orchestra.core.memory import MemoryHit, MemoryKind
from src.orchestra.core.types import (
    Approval,
    Contract,
    DecisionRecord,
    MemoryScope,
    Node,
    Plan,
    Policy,
    Reply,
    Request,
    Service,
    TraceEvent,
    Usage,
    Verdict,
)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Out(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


# -- request bodies -----------------------------------------------------------


class ServicePatch(_In):
    policy: Policy | None = None
    memory: MemoryScope | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> ServicePatch:
        if self.policy is None and self.memory is None:
            raise ValueError("give policy or memory")
        return self


class DecisionIn(_In):
    verdict: Verdict
    note: str = ""
    step_index: int | None = None


class CancelIn(_In):
    note: str = ""


class ContractDecisionIn(_In):
    verdict: Verdict
    note: str = ""


class MemorySearchIn(_In):
    """A body, not a query string, so the raw query (it may hold patient data)
    never lands in access logs, proxies or browser history."""

    q: str
    service: str | None = None
    kind: MemoryKind | None = None
    k: int = Field(default=5, ge=1, le=20)


# -- WebSocket frames -----------------------------------------------------------


class AuthFrame(_In):
    type: Literal["auth"]
    token: str


class SubscribeFrame(_In):
    """``after_seq`` -1 streams from the first event (seq is 0-based)."""

    type: Literal["subscribe"]
    after_seq: int = -1


# -- responses --------------------------------------------------------------------


class UsageOut(_Out):
    input_tokens: int
    output_tokens: int
    cache_tokens: int
    total_tokens: int
    model: str
    cost_usd: float

    @classmethod
    def from_usage(cls, u: Usage) -> UsageOut:
        return cls(
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_tokens=u.cache_tokens,
            total_tokens=u.total_tokens,
            model=u.model,
            cost_usd=u.cost_usd,
        )


class ServiceOut(_Out):
    name: str
    node: str
    path: str
    description: str
    docs: list[str]
    policy: Policy
    memory: MemoryScope
    tags: list[str]

    @classmethod
    def from_service(cls, s: Service) -> ServiceOut:
        return cls(
            name=s.name,
            node=s.node,
            path=s.path,
            description=s.description,
            docs=list(s.docs),
            policy=s.policy,
            memory=s.memory,
            tags=list(s.tags),
        )


class NodeOut(_Out):
    name: str
    os: str
    billing: str
    last_heartbeat: datetime | None

    @classmethod
    def from_node(cls, n: Node) -> NodeOut:
        return cls(
            name=n.name,
            os=n.os,
            billing=str(n.billing),
            last_heartbeat=n.last_heartbeat,
        )


class RequestOut(_Out):
    id: str
    from_service: str
    to_service: str
    kind: str
    body: str
    status: str
    reason: str
    policy_snapshot: str
    conversation_id: str
    parent_id: str | None
    depth: int
    created_at: datetime
    updated_at: datetime
    deadline: datetime | None
    approved_actions: list[int]

    @classmethod
    def from_request(cls, r: Request) -> RequestOut:
        return cls(
            id=r.id,
            from_service=r.from_service,
            to_service=r.to_service,
            kind=str(r.kind),
            body=r.body,
            status=str(r.status),
            reason=r.reason,
            policy_snapshot=str(r.policy_snapshot),
            conversation_id=r.conversation_id,
            parent_id=r.parent_id,
            depth=r.depth,
            created_at=r.created_at,
            updated_at=r.updated_at,
            deadline=r.deadline,
            approved_actions=sorted(r.approved_actions),
        )


class PlanStepOut(_Out):
    category: str
    target: str
    detail: str


class PlanOut(_Out):
    steps: list[PlanStepOut]
    risk_notes: str
    created_at: datetime

    @classmethod
    def from_plan(cls, p: Plan) -> PlanOut:
        return cls(
            steps=[
                PlanStepOut(category=str(s.category), target=s.target, detail=s.detail)
                for s in p.steps
            ],
            risk_notes=p.risk_notes,
            created_at=p.created_at,
        )


class ReplyOut(_Out):
    body: str
    usage: UsageOut
    created_at: datetime
    delivered_ref: str

    @classmethod
    def from_reply(cls, r: Reply) -> ReplyOut:
        return cls(
            body=r.body,
            usage=UsageOut.from_usage(r.usage),
            created_at=r.created_at,
            delivered_ref=r.delivered_ref,
        )


class ApprovalOut(_Out):
    subject: str
    verdict: str
    note: str
    operator: str
    decided_at: datetime
    step_index: int | None

    @classmethod
    def from_approval(cls, a: Approval) -> ApprovalOut:
        return cls(
            subject=str(a.subject),
            verdict=str(a.verdict),
            note=a.note,
            operator=a.operator,
            decided_at=a.decided_at,
            step_index=a.step_index,
        )


class TraceEventOut(_Out):
    """``event_type`` (not ``type``) so a stream frame can carry
    ``{"type": "event", ...}`` without a clash."""

    seq: int
    ts: datetime
    event_type: str
    subject_ids: list[str]
    payload: dict[str, Any]
    usage: UsageOut | None

    @classmethod
    def from_event(cls, e: TraceEvent) -> TraceEventOut:
        return cls(
            seq=e.seq,
            ts=e.ts,
            event_type=e.type,
            subject_ids=list(e.subject_ids),
            payload=dict(e.payload),
            usage=None if e.usage is None else UsageOut.from_usage(e.usage),
        )


class RequestDetailOut(_Out):
    request: RequestOut
    plan: PlanOut | None
    reply: ReplyOut | None
    approvals: list[ApprovalOut]
    trace: list[TraceEventOut]


class ContractOut(_Out):
    id: str
    name: str
    parties: list[str]
    text: str
    version: int
    status: str
    endorsed_by: list[str]
    source_request_ids: list[str]
    created_at: datetime

    @classmethod
    def from_contract(cls, c: Contract) -> ContractOut:
        return cls(
            id=c.id,
            name=c.name,
            parties=list(c.parties),
            text=c.text,
            version=c.version,
            status=str(c.status),
            endorsed_by=sorted(c.endorsed_by),
            source_request_ids=list(c.source_request_ids),
            created_at=c.created_at,
        )


class DecisionOut(_Out):
    id: str
    scope: str
    text: str
    source: str
    created_at: datetime

    @classmethod
    def from_decision(cls, d: DecisionRecord) -> DecisionOut:
        return cls(
            id=d.id,
            scope=d.scope,
            text=d.text,
            source=d.source,
            created_at=d.created_at,
        )


class ServiceDayUsageOut(_Out):
    service: str
    day: date
    input_tokens: int
    output_tokens: int
    cache_tokens: int
    total_tokens: int
    cost_usd: float


class PairUsageOut(_Out):
    from_service: str = Field(serialization_alias="from")
    to_service: str = Field(serialization_alias="to")
    requests: int
    total_tokens: int
    cost_usd: float


class UsageReportOut(_Out):
    days: int
    since: date
    by_service: list[ServiceDayUsageOut]
    by_pair: list[PairUsageOut]


class MemoryHitOut(_Out):
    service: str
    kind: str
    source_ref: str
    text: str
    score: float

    @classmethod
    def from_hit(cls, h: MemoryHit) -> MemoryHitOut:
        return cls(
            service=h.chunk.service,
            kind=str(h.chunk.kind),
            source_ref=h.chunk.source_ref,
            text=h.chunk.text,
            score=h.score,
        )


class MemorySearchOut(_Out):
    """``query`` is the redacted query that was embedded."""

    query: str
    hits: list[MemoryHitOut]


class TilesOut(_Out):
    requests_today: int
    awaiting_approval: int
    cost_today_usd: float
    failed_today: int


class EdgeOut(_Out):
    from_service: str = Field(serialization_alias="from")
    to_service: str = Field(serialization_alias="to")
    count_24h: int


class NodeServicesOut(_Out):
    """``status`` is ``unknown`` for a node that services name but that is not
    registered; its ``os`` and ``billing`` are then null."""

    name: str
    status: Literal["registered", "unknown"]
    os: str | None
    billing: str | None
    last_heartbeat: datetime | None
    services: list[ServiceOut]


class OverviewOut(_Out):
    tiles: TilesOut
    edges: list[EdgeOut]
    nodes: list[NodeServicesOut]
