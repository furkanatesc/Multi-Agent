"""Pydantic boundary models of the node-facing API (/api/orchestra/node).

Request bodies forbid unknown fields, so a node can never smuggle in fields
the hub decides itself (cost, operator, the external event's body). Bodies of
requests and replies travel only in JSON bodies, never in URLs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.orchestra.core.types import (
    AgentSessionState,
    Policy,
    RequestKind,
    StepCategory,
    Usage,
)
from src.orchestra.hub.schemas import MemoryHitOut, PlanOut, ReplyOut, RequestOut

CLAIM_WAIT_SECONDS = 20.0
Profile = Literal["read", "plan", "change"]
_SHA256 = r"^[0-9a-f]{64}$"
_NAME = Field(min_length=1, max_length=128)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Out(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


# -- request bodies -----------------------------------------------------------


class UsageIn(_In):
    """Token counts as the runtime reported them; the hub prices them."""

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_tokens: int = Field(default=0, ge=0)
    model: str = Field(default="", max_length=128)

    def to_usage(self) -> Usage:
        return Usage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_tokens=self.cache_tokens,
            model=self.model,
        )


class AgentSessionIn(_In):
    service: str = _NAME
    runtime: str = Field(min_length=1, max_length=64)
    session_ref: str = Field(min_length=1, max_length=512)
    state: AgentSessionState


class HeartbeatIn(_In):
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    sessions: list[AgentSessionIn] = Field(default_factory=list, max_length=256)


class ClaimIn(_In):
    wait_seconds: float = Field(default=CLAIM_WAIT_SECONDS, ge=0, le=CLAIM_WAIT_SECONDS)


class EmptyIn(_In):
    pass


class PlanStepIn(_In):
    category: StepCategory
    target: str = Field(min_length=1)
    detail: str = ""


class PlanIn(_In):
    steps: list[PlanStepIn] = Field(min_length=1)
    risk_notes: str = ""
    usage: UsageIn | None = None  # the planning run's spend (N8)


class AuthorizeIn(_In):
    category: StepCategory
    target: str


class ActionApprovalIn(_In):
    step_index: int = Field(ge=0)
    session_ref: str = Field(min_length=1, max_length=512)
    usage: UsageIn | None = None  # the interrupted run's spend (N8)


class EscalateIn(_In):
    session_ref: str = Field(min_length=1, max_length=512)
    usage: UsageIn | None = None  # the interrupted run's spend (N8)


class CompleteIn(_In):
    body: str
    usage: UsageIn = Field(default_factory=UsageIn)
    delivered_ref: str = Field(default="", max_length=512)


class FailIn(_In):
    error: str = Field(min_length=1, max_length=200)
    usage: UsageIn | None = None


class SubmitIn(_In):
    from_service: str = _NAME
    to_service: str = _NAME
    kind: RequestKind
    body: str
    idempotency_key: str = Field(min_length=1, max_length=256)
    parent_id: str | None = None


class NodeDecisionIn(_In):
    service: str = _NAME
    scope: str = Field(min_length=1, max_length=256)
    text: str = Field(min_length=1)


class ContractProposeIn(_In):
    proposer: str = _NAME
    name: str = Field(min_length=1, max_length=256)
    parties: list[str] = Field(min_length=2)
    text: str = Field(min_length=1)


class EndorseIn(_In):
    service: str = _NAME


class DocIn(_In):
    service: str = _NAME
    path: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=_SHA256)
    text: str


class ExternalIn(_In):
    """N6: metadata of a native agent message; there is no body field."""

    service: str = _NAME
    target_label: str = Field(min_length=1, max_length=256)
    direction: Literal["out", "in"]
    at: datetime
    length: int = Field(ge=0)
    sha256: str = Field(pattern=_SHA256)


class WorktreeNoticeIn(_In):
    """A node's worktree lifecycle notice for one of its requests."""

    request_id: str = Field(min_length=1, max_length=128)
    kind: Literal["warning", "removed"]


# -- responses --------------------------------------------------------------------


class OkOut(_Out):
    ok: bool = True


class AuthorizeOut(_Out):
    allowed: bool
    reason: str
    step_index: int | None


class ChunksOut(_Out):
    chunks: int


class NodeServiceOut(_Out):
    """``path`` and ``docs`` only for the calling node's own services."""

    name: str
    node: str
    description: str
    policy: Policy
    path: str | None
    docs: list[str] = []


class NodeRequestOut(_Out):
    request: RequestOut
    reply: ReplyOut | None


class ClaimServiceOut(_Out):
    name: str
    path: str
    policy: Policy


class ServiceCommandsOut(_Out):
    read: list[str]
    actions: dict[str, list[str]]
    automatic: list[str]


class CapOut(_Out):
    tokens: int | None
    usd: float | None


class ThreadItemOut(_Out):
    from_service: str = Field(serialization_alias="from")
    to_service: str = Field(serialization_alias="to")
    body: str
    reply: str | None


class ContractBriefOut(_Out):
    name: str
    text: str
    status: str


class DecisionBriefOut(_Out):
    scope: str
    text: str


class ClaimContextOut(_Out):
    thread: list[ThreadItemOut]
    memory: list[MemoryHitOut]
    contracts: list[ContractBriefOut]
    decisions: list[DecisionBriefOut]


class ClaimOut(_Out):
    request: RequestOut
    plan: PlanOut | None
    profile: Profile
    service: ClaimServiceOut
    commands: ServiceCommandsOut
    cap: CapOut
    context: ClaimContextOut
    resume_session_ref: str | None
