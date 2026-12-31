"""Ports of the node daemon: the hub transport, the agent runtime, the
permission gate and git worktrees, plus the hub errors every adapter raises.

Contracts that span ports (binding for Tasks 5, 6 and 8):

**Gate pending verdicts.** ``GatePort.check`` decides one tool call. A denial
that needs the operator (a per-action approval naming a plan step, or an
automatic-policy restart/deploy/send that needs a plan) carries
``pending="action_approval"`` (with ``step_index``) or ``pending="escalate"``.
The gate remembers it: ``pending()`` returns the most recent verdict whose
``pending`` is not ``"none"`` (sticky for the rest of the run), or None.
``denials`` lists ``(tool, reason)`` of every denied call in order; the runner
puts them in a failure reason. Reasons are short codes, never tool input.

**Interrupts through on_usage.** A runtime calls
``on_usage(usage_so_far)`` after every assistant turn / tool round with the
run's *cumulative* usage. It returns False when the run must stop: the cap is
passed, the gate has a pending verdict, or the request's lease was lost. On
False the runtime interrupts the agent promptly (SDK ``interrupt()``, CLI
process interrupt), drains, and returns ``outcome="interrupted"`` with the
usage and ``session_ref`` it has. ``usage_so_far.cost_usd`` is the runtime's
own running cost estimate, used only for the node-side USD cap; the hub
prices tokens itself and never receives a cost from the node.

**Resume.** ``RunSpec.resume_session_ref`` is set only when the claim was
re-queued after an approved action (rulings R1/R2); the runtime resumes that
session with ``RunSpec.prompt`` (the "approved; continue" prompt).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol, TypeAlias

from src.orchestra.core.types import PlanStep, RequestKind, StepCategory, Usage
from src.orchestra.node.models import (
    Authorization,
    Claim,
    ContractInfo,
    DecisionInfo,
    MemoryHit,
    Profile,
    RequestInfo,
    RequestView,
    ServiceInfo,
    SessionReport,
)

HEARTBEAT_SECONDS = 60.0  # request lease heartbeat while a run is going
CLAIM_WAIT_SECONDS = 20.0  # long-poll wait the node asks the hub for
NODE_HEARTBEAT_SECONDS = 30.0  # node presence heartbeat

# -- hub errors ---------------------------------------------------------------------


class HubError(Exception):
    """Base of every transport failure. Messages hold codes, never bodies or
    the token."""


class NodeAuthError(HubError):
    """401: the hub does not accept this node's token."""

    def __init__(self) -> None:
        super().__init__("node_unauthorized")


class HubConflict(HubError):  # noqa: N818
    """409 with the hub's error code (``lease_expired``, ``retry``, ...)."""

    def __init__(self, error: str) -> None:
        super().__init__(f"hub conflict: {error}")
        self.error = error


class HubRefused(HubError):  # noqa: N818
    """Any other 4xx (403 foreign_service, 404 unknown_request, 422 ...)."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(f"hub refused: {status} {error}")
        self.status = status
        self.error = error


class HubUnavailable(HubError):  # noqa: N818
    """Connection error, timeout or 5xx: the hub could not answer."""


class HubBadResponse(HubError):  # noqa: N818
    """The hub answered with JSON the node cannot read."""


# -- transport ------------------------------------------------------------------------


class NodeTransport(Protocol):
    """Node → hub calls, one per node API route. Raises :class:`HubError`s.

    Every call that ends a run (``attach_plan``, ``request_action_approval``,
    ``escalate``, ``complete``, ``fail``) carries the run's usage, so the hub
    bills it (N8: spend is never lost)."""

    # presence and claiming
    def heartbeat(
        self, capabilities: Sequence[str], sessions: Sequence[SessionReport]
    ) -> None: ...

    def claim(self, wait: float) -> Claim | None: ...

    # reports on a claimed request
    def lease(self, request_id: str) -> None: ...

    def attach_plan(
        self,
        request_id: str,
        steps: Sequence[PlanStep],
        risk_notes: str,
        usage: Usage | None = None,
    ) -> None: ...

    def authorize(
        self, request_id: str, category: StepCategory, target: str
    ) -> Authorization: ...

    def request_action_approval(
        self,
        request_id: str,
        step_index: int,
        session_ref: str,
        usage: Usage | None = None,
    ) -> None: ...

    def escalate(
        self, request_id: str, session_ref: str, usage: Usage | None = None
    ) -> None: ...

    def complete(
        self, request_id: str, body: str, usage: Usage, delivered_ref: str = ""
    ) -> None: ...

    def fail(self, request_id: str, error: str, usage: Usage | None = None) -> None: ...

    # speaking as a service of this node
    def submit(
        self,
        from_service: str,
        to_service: str,
        kind: RequestKind,
        body: str,
        idempotency_key: str,
        parent_id: str | None = None,
    ) -> RequestInfo: ...

    def get_request(self, request_id: str) -> RequestView: ...

    def services(self) -> list[ServiceInfo]: ...

    def search_memory(
        self,
        query: str,
        service: str | None = None,
        kind: str | None = None,
        k: int = 5,
    ) -> list[MemoryHit]: ...

    def record_decision(self, service: str, scope: str, text: str) -> DecisionInfo: ...

    def propose_contract(
        self, proposer: str, name: str, parties: Sequence[str], text: str
    ) -> ContractInfo: ...

    def endorse_contract(self, contract_id: str, service: str) -> ContractInfo: ...

    def post_doc(self, service: str, path: str, text: str) -> int: ...

    def post_external(
        self,
        service: str,
        target_label: str,
        direction: str,
        at: datetime,
        length: int,
        sha256: str,
    ) -> None: ...

    def post_worktree_notice(
        self, request_id: str, kind: Literal["warning", "removed"]
    ) -> None: ...


# -- gate ------------------------------------------------------------------------------

Pending = Literal["none", "action_approval", "escalate"]

ORCHESTRATOR_PREFIX = "mcp__orchestrator__"
ORCHESTRATOR_TOOL_NAMES: tuple[str, ...] = (
    "list_services",
    "ask",
    "request_change",
    "notify",
    "handoff",
    "search_memory",
    "record_decision",
    "propose_contract",
    "submit_plan",
)
"""The node's ``orchestrator`` MCP server tools (spec §6.1 plus
``submit_plan``); Task 7 serves exactly these."""
ORCHESTRATOR_TOOLS: frozenset[str] = frozenset(
    ORCHESTRATOR_PREFIX + name for name in ORCHESTRATOR_TOOL_NAMES
)
"""Agent-visible tool names; the gate allows exactly these, nothing else
under the prefix."""


@dataclass(frozen=True)
class GateVerdict:
    allow: bool
    reason: str
    pending: Pending
    step_index: int | None


class GatePort(Protocol):
    """Decides every tool call of one run (implemented in Task 5). See the
    module docstring for ``pending()`` and ``denials``."""

    @property
    def denials(self) -> Sequence[tuple[str, str]]:
        """A snapshot of ``(tool, reason)`` per denied call, in order."""
        ...

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict: ...

    def pending(self) -> GateVerdict | None: ...


GateFactory: TypeAlias = Callable[[NodeTransport, Claim, Path], GatePort]
"""Builds the gate for one claim and its working directory. Task 5 supplies
``lambda t, c, cwd: Gate(t, c.request_id, c.profile, cwd, c.commands,
c.service.policy)``."""

# -- runtime ---------------------------------------------------------------------------

UsageSoFar: TypeAlias = Usage
"""Cumulative usage of the current run; ``cost_usd`` is the runtime's own
estimate (node-side USD cap only)."""

Outcome = Literal["done", "interrupted", "error"]


@dataclass(frozen=True)
class RunSpec:
    request_id: str
    profile: Profile
    cwd: Path
    prompt: str
    resume_session_ref: str | None
    gate: GatePort
    mcp_from_service: str
    model: str
    max_turns: int


@dataclass(frozen=True)
class RunResult:
    """``error`` is a short code (an exception class name or exit status),
    never model output or tool input: it reaches the hub's failure reason.

    ``unmatched_checks`` names the tools of gate checks that matched no tool
    call of the agent's stream (e.g. a shell command of the agent calling the
    gate server with the per-run key); the runner lists them with the denials
    as ``<tool>:unmatched_check``.

    ``interrupted_checks`` names the tools of gate checks denied because the
    runtime was already stopping the run (``run_interrupted``); the runner
    lists them with the denials as ``<tool>:run_interrupted``."""

    text: str
    usage: Usage
    session_ref: str
    outcome: Outcome
    plan: tuple[PlanStep, ...] | None
    risk_notes: str
    error: str = ""
    unmatched_checks: tuple[str, ...] = ()
    interrupted_checks: tuple[str, ...] = ()


class AgentRuntime(Protocol):
    """Runs one agent session (Task 8). Calls the gate before every tool call
    and ``on_usage`` after every turn; stops when it returns False."""

    def run(
        self, spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]
    ) -> RunResult: ...


# -- worktrees -------------------------------------------------------------------------


@dataclass(frozen=True)
class Delivery:
    """``ref`` is ``orchestra/<request_id>@<short_sha>``; ``diffstat`` is
    ``git diff --stat`` of the delivered commit."""

    ref: str
    diffstat: str


@dataclass(frozen=True)
class WorktreeNotice:
    request_id: str
    kind: Literal["warning", "removed"]


class Worktrees(Protocol):
    """Git worktrees for change runs (implemented in Task 6).

    One worktree per request, on branch ``orchestra/<request_id>``. A change
    run never commits before ``finish``, so a branch without a delivery holds
    no work. Cleanup comes in two strengths:

    - ``remove``: the directory only, the branch stays (TTL sweep, cleanup
      after a delivery whose branch awaits review);
    - ``discard``: the directory **and** the branch (the runner, after the hub
      accepted an escalation or a failure of an undelivered run). The same
      request id can come back (escalate → plan run → change run), and
      ``create`` must then find no branch.
    """

    def create(self, service_path: Path, request_id: str) -> Path:
        """A new worktree on a new branch ``orchestra/<request_id>``; raises
        if the directory or the branch exists."""
        ...

    def find(self, service_path: Path, request_id: str) -> Path | None:
        """The existing worktree of `request_id`, if any (used to resume an
        approved run in the same directory, so the session still fits)."""
        ...

    def finish(self, path: Path, request_id: str) -> Delivery | None:
        """Commit everything; None on an empty diff (worktree then removed)."""
        ...

    def remove(self, path: Path) -> None:
        """Remove the worktree directory, keeping its branch."""
        ...

    def discard(self, path: Path, request_id: str) -> None:
        """Remove the worktree directory and delete branch
        ``orchestra/<request_id>`` (it holds no delivered work)."""
        ...

    def sweep(self, now: datetime) -> list[WorktreeNotice]: ...
