"""Node-side copies of what the hub's node API sends and returns.

The node talks to the hub only over HTTP and never imports ``src.orchestra.hub``;
these frozen dataclasses mirror the JSON of ``/api/orchestra/node`` (see the
hub's ``node_schemas.py``) with only the fields the node uses. Core enums and
``PlanStep`` come from the stdlib-only core.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from src.orchestra.core.types import (
    AgentSessionState,
    PlanStep,
    Policy,
    RequestKind,
    RequestStatus,
    StepCategory,
)

Profile = Literal["read", "plan", "change"]


def _empty_actions() -> Mapping[StepCategory, tuple[str, ...]]:
    return MappingProxyType({})


@dataclass(frozen=True)
class ServiceCommands:
    """N3 allow-lists for the claimed service, from hub config: ``read`` globs,
    ``actions`` (category → globs) and ``automatic`` globs."""

    read: tuple[str, ...] = ()
    actions: Mapping[StepCategory, tuple[str, ...]] = field(
        default_factory=_empty_actions
    )
    automatic: tuple[str, ...] = ()


@dataclass(frozen=True)
class RequestCap:
    """N8: the per-request cap for the node's billing mode; only one is set
    (tokens for subscription, USD for api); None means no cap. `tokens`
    counts input + output only (``Usage.capped_tokens``), never cache."""

    tokens: int | None = None
    usd: float | None = None


@dataclass(frozen=True)
class ClaimService:
    name: str
    path: str
    policy: Policy


@dataclass(frozen=True)
class ClaimRequest:
    id: str
    from_service: str
    to_service: str
    kind: RequestKind
    body: str
    status: RequestStatus
    conversation_id: str
    parent_id: str | None
    depth: int


@dataclass(frozen=True)
class ClaimPlan:
    steps: tuple[PlanStep, ...]
    risk_notes: str


@dataclass(frozen=True)
class ThreadItem:
    """An ancestor exchange of the claimed request, with its reply."""

    from_service: str
    to_service: str
    body: str
    reply: str | None


@dataclass(frozen=True)
class MemoryHit:
    service: str
    kind: str
    source_ref: str
    text: str
    score: float


@dataclass(frozen=True)
class ContractBrief:
    name: str
    text: str
    status: str


@dataclass(frozen=True)
class DecisionBrief:
    scope: str
    text: str


@dataclass(frozen=True)
class ClaimContext:
    thread: tuple[ThreadItem, ...] = ()
    memory: tuple[MemoryHit, ...] = ()
    contracts: tuple[ContractBrief, ...] = ()
    decisions: tuple[DecisionBrief, ...] = ()


@dataclass(frozen=True)
class Claim:
    """A claimed request with everything the node needs to run it.

    ``resume_session_ref`` is set only when this very request was claimed
    again after an action approval (ruling R1)."""

    request: ClaimRequest
    profile: Profile
    service: ClaimService
    commands: ServiceCommands
    cap: RequestCap
    context: ClaimContext = field(default_factory=ClaimContext)
    plan: ClaimPlan | None = None
    resume_session_ref: str | None = None

    @property
    def request_id(self) -> str:
        return self.request.id


# -- other route results --------------------------------------------------------


@dataclass(frozen=True)
class Authorization:
    """The hub's ``authorize_action`` verdict for one action."""

    allowed: bool
    reason: str
    step_index: int | None


@dataclass(frozen=True)
class SessionReport:
    """One agent session as the node heartbeat reports it."""

    service: str
    runtime: str
    session_ref: str
    state: AgentSessionState


@dataclass(frozen=True)
class RequestInfo:
    id: str
    from_service: str
    to_service: str
    kind: RequestKind
    status: RequestStatus
    reason: str


@dataclass(frozen=True)
class RequestView:
    request: RequestInfo
    reply_body: str | None
    delivered_ref: str


@dataclass(frozen=True)
class ServiceInfo:
    """``path`` and ``docs`` (the globs of the docs the node posts to the hub)
    are set only for services on this node."""

    name: str
    node: str
    description: str
    policy: Policy
    path: str | None
    docs: tuple[str, ...] = ()


@dataclass(frozen=True)
class DecisionInfo:
    id: str
    scope: str


@dataclass(frozen=True)
class ContractInfo:
    id: str
    name: str
    parties: tuple[str, ...]
    version: int
    status: str
