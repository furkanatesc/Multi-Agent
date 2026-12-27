"""Domain types for Orchestra's pure core (stdlib only)."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType

ServiceName = str
NodeName = str
RequestId = str
ConversationId = str

MAX_CHAIN_DEPTH = 5
APPROVAL_TTL = timedelta(hours=24)
QUEUE_LEASE = timedelta(minutes=10)
WORKTREE_TTL = timedelta(days=14)
WORKTREE_WARN_BEFORE = timedelta(days=2)


class Policy(enum.StrEnum):
    AUTOMATIC = "automatic"
    APPROVED = "approved"


class RequestKind(enum.StrEnum):
    ASK = "ask"
    CHANGE = "change"
    NOTIFY = "notify"
    HANDOFF = "handoff"


class RequestStatus(enum.StrEnum):
    QUEUED = "queued"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    ANSWERED = "answered"
    DELIVERED = "delivered"
    REJECTED = "rejected"
    FAILED = "failed"
    EXPIRED = "expired"


class BillingMode(enum.StrEnum):
    SUBSCRIPTION = "subscription"
    API = "api"


class StepCategory(enum.StrEnum):
    EDIT = "edit"
    COMMAND = "command"
    RESTART = "restart"
    DEPLOY = "deploy"
    SEND = "send"


class ApprovalSubject(enum.StrEnum):
    PLAN = "plan"
    ACTION = "action"
    CONTRACT = "contract"


class Verdict(enum.StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ContractStatus(enum.StrEnum):
    PROPOSED = "proposed"
    AGREED = "agreed"
    SUPERSEDED = "superseded"


class MemoryScope(enum.StrEnum):
    INCLUDE = "include"
    EXCLUDE = "exclude"


class AgentSessionState(enum.StrEnum):
    STARTING = "starting"
    IDLE = "idle"
    BUSY = "busy"
    STOPPED = "stopped"


class OrchestraError(Exception):
    """Base class for Orchestra errors."""


class InvalidTransition(OrchestraError):  # noqa: N818
    """Requested request-status transition is not allowed."""


class UnknownService(OrchestraError):  # noqa: N818
    """Service name is not registered."""


class PlanRequired(OrchestraError):  # noqa: N818
    """A plan is required before this operation."""


class ConcurrentUpdate(OrchestraError):  # noqa: N818
    """A stored record changed since it was read (optimistic concurrency)."""


class DuplicateIdempotencyKey(OrchestraError):  # noqa: N818
    """A (from_service, idempotency_key) pair is already stored."""


@dataclass(frozen=True)
class Service:
    name: ServiceName
    node: NodeName
    path: str
    description: str = ""
    docs: tuple[str, ...] = ("CLAUDE.md",)
    policy: Policy = Policy.APPROVED
    memory: MemoryScope = MemoryScope.INCLUDE
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Node:
    name: NodeName
    os: str
    billing: BillingMode = BillingMode.SUBSCRIPTION
    last_heartbeat: datetime | None = None
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentSession:
    """A node's long-lived agent session for one service."""

    service: ServiceName
    node: NodeName
    runtime: str
    session_ref: str
    state: AgentSessionState
    started_at: datetime
    last_used_at: datetime
    request_id: RequestId | None = None
    schema_version: int = 1


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_tokens: int = 0
    model: str = ""
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        """Every token, cache reads/writes included (recorded and shown)."""
        return self.input_tokens + self.output_tokens + self.cache_tokens

    @property
    def capped_tokens(self) -> int:
        """The tokens that count toward token caps (per request and daily):
        input + output only. Cache tokens stay recorded and shown but are not
        counted: Claude Code re-reads tens of thousands of cached tokens on
        every turn, which would trip a per-request cap after a few turns.
        USD caps are unaffected (cache tokens are priced in ``cost_usd``)."""
        return self.input_tokens + self.output_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_tokens=self.cache_tokens + other.cache_tokens,
            model=self.model or other.model,
            cost_usd=self.cost_usd + other.cost_usd,
        )


@dataclass(frozen=True)
class PlanStep:
    """`target` is a POSIX path relative to the service root for EDIT
    (``src/x.py``), otherwise the whitespace-normalised command text: the
    form the node gate authorises (the node normalises submitted plans)."""

    category: StepCategory
    target: str
    detail: str = ""


@dataclass(frozen=True)
class Plan:
    request_id: RequestId
    steps: tuple[PlanStep, ...]
    risk_notes: str
    created_at: datetime
    schema_version: int = 1


@dataclass(frozen=True)
class Request:
    """`approved_actions` holds indexes of plan steps with per-action approval."""

    id: RequestId
    idempotency_key: str
    from_service: ServiceName
    to_service: ServiceName
    kind: RequestKind
    body: str
    status: RequestStatus
    policy_snapshot: Policy
    conversation_id: ConversationId
    created_at: datetime
    updated_at: datetime
    parent_id: RequestId | None = None
    depth: int = 0
    deadline: datetime | None = None
    plan: Plan | None = None
    approved_actions: frozenset[int] = frozenset()
    reason: str = ""
    schema_version: int = 1


@dataclass(frozen=True)
class Reply:
    """`delivered_ref` holds e.g. a branch name."""

    request_id: RequestId
    body: str
    usage: Usage
    created_at: datetime
    delivered_ref: str = ""
    schema_version: int = 1


@dataclass(frozen=True)
class Approval:
    """Contract approvals put the contract id in `request_id`."""

    request_id: str
    subject: ApprovalSubject
    verdict: Verdict
    note: str
    decided_at: datetime
    operator: str
    step_index: int | None = None


@dataclass(frozen=True)
class Contract:
    id: str
    name: str
    parties: tuple[ServiceName, ...]
    text: str
    version: int
    status: ContractStatus
    endorsed_by: frozenset[ServiceName]
    source_request_ids: tuple[RequestId, ...]
    created_at: datetime
    row_version: int = 0


@dataclass(frozen=True)
class DecisionRecord:
    id: str
    scope: str
    text: str
    source: str
    created_at: datetime


@dataclass(frozen=True)
class TraceEvent:
    seq: int
    ts: datetime
    type: str
    subject_ids: tuple[str, ...]
    payload: Mapping[str, object]
    usage: Usage | None = None
    schema_version: int = 1

    def __post_init__(self) -> None:
        # Keep frozen semantics: payload is a read-only copy.
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))
