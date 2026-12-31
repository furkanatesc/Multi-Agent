"""Test doubles for the node daemon: a recording hub transport, a gate that
delegates to it (ruling R6; the real Gate arrives in Task 5) and worktrees."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from src.orchestra.core.types import (
    PlanStep,
    Policy,
    RequestKind,
    RequestStatus,
    StepCategory,
    Usage,
)
from src.orchestra.node.models import (
    Authorization,
    Claim,
    ClaimContext,
    ClaimPlan,
    ClaimRequest,
    ClaimService,
    ContractInfo,
    DecisionInfo,
    MemoryHit,
    Profile,
    RequestCap,
    RequestInfo,
    RequestView,
    ServiceCommands,
    ServiceInfo,
    SessionReport,
)
from src.orchestra.node.ports import Delivery, GateVerdict, NodeTransport

RESTART_CMD = "systemctl restart api"
# An absolute service folder on this OS: ``C:/repos/svc-b`` is a relative
# path on POSIX, where the node would read it (and every absolute plan target
# under it) as something else entirely.
SVC_PATH = "C:/repos/svc-b" if sys.platform == "win32" else "/repos/svc-b"
OTHER_SVC_PATH = "C:/repos/other" if sys.platform == "win32" else "/repos/other"
PER_ACTION = "per_action_approval_required"


def make_claim(
    *,
    request_id: str = "req-1",
    profile: Profile = "read",
    service: str = "svc-b",
    path: str = SVC_PATH,
    body: str = "What is the API version?",
    cap: RequestCap | None = None,
    context: ClaimContext | None = None,
    plan: ClaimPlan | None = None,
    resume_session_ref: str | None = None,
    policy: Policy = Policy.APPROVED,
    kind: RequestKind | None = None,
) -> Claim:
    if kind is None:
        kind = RequestKind.ASK if profile == "read" else RequestKind.CHANGE
    status = RequestStatus.PLANNING if profile == "plan" else RequestStatus.RUNNING
    return Claim(
        request=ClaimRequest(
            id=request_id,
            from_service="svc-a",
            to_service=service,
            kind=kind,
            body=body,
            status=status,
            conversation_id="conv-1",
            parent_id=None,
            depth=0,
        ),
        profile=profile,
        service=ClaimService(name=service, path=path, policy=policy),
        commands=ServiceCommands(
            read=("git status",),
            actions={StepCategory.RESTART: (RESTART_CMD,)},
            automatic=(),
        ),
        cap=cap or RequestCap(),
        context=context or ClaimContext(),
        plan=plan,
        resume_session_ref=resume_session_ref,
    )


@dataclass
class FakeTransport:
    """Records every call as (method, kwargs). ``fail_on`` maps a method name
    to the exception it raises; ``claims`` feeds ``claim``."""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail_on: dict[str, Exception] = field(default_factory=dict)
    claims: list[Claim | None | Exception] = field(default_factory=list)
    approved: set[int] = field(default_factory=set)
    action_steps: dict[str, int] = field(default_factory=lambda: {RESTART_CMD: 0})
    on_claim_empty: Callable[[], None] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def _record(self, name: str, **kwargs: Any) -> None:
        with self.lock:
            self.calls.append((name, kwargs))
        exc = self.fail_on.get(name)
        if exc is not None:
            raise exc

    def names(self) -> list[str]:
        with self.lock:
            return [n for n, _ in self.calls]

    def last(self, name: str) -> dict[str, Any]:
        with self.lock:
            return [kw for n, kw in self.calls if n == name][-1]

    # -- the port --------------------------------------------------------------

    def heartbeat(
        self, capabilities: Sequence[str], sessions: Sequence[SessionReport]
    ) -> None:
        self._record(
            "heartbeat", capabilities=list(capabilities), sessions=list(sessions)
        )

    def claim(self, wait: float) -> Claim | None:
        self._record("claim", wait=wait)
        with self.lock:
            nxt = self.claims.pop(0) if self.claims else None
        if isinstance(nxt, Exception):
            raise nxt
        if nxt is None and self.on_claim_empty is not None:
            self.on_claim_empty()
        return nxt

    def lease(self, request_id: str) -> None:
        self._record("lease", request_id=request_id)

    def attach_plan(
        self,
        request_id: str,
        steps: Sequence[PlanStep],
        risk_notes: str,
        usage: Usage | None = None,
    ) -> None:
        self._record(
            "attach_plan",
            request_id=request_id,
            steps=tuple(steps),
            risk_notes=risk_notes,
            usage=usage,
        )

    def authorize(
        self, request_id: str, category: StepCategory, target: str
    ) -> Authorization:
        self._record(
            "authorize", request_id=request_id, category=category, target=target
        )
        if category in (StepCategory.RESTART, StepCategory.DEPLOY, StepCategory.SEND):
            idx = self.action_steps.get(target)
            if idx is not None and idx in self.approved:
                self.approved.discard(idx)  # one-shot (N4)
                return Authorization(True, "approved_action", idx)
            return Authorization(False, PER_ACTION, idx)
        return Authorization(True, "in_plan", None)

    def request_action_approval(
        self,
        request_id: str,
        step_index: int,
        session_ref: str,
        usage: Usage | None = None,
    ) -> None:
        self._record(
            "request_action_approval",
            request_id=request_id,
            step_index=step_index,
            session_ref=session_ref,
            usage=usage,
        )

    def escalate(
        self, request_id: str, session_ref: str, usage: Usage | None = None
    ) -> None:
        self._record(
            "escalate", request_id=request_id, session_ref=session_ref, usage=usage
        )

    def complete(
        self, request_id: str, body: str, usage: Usage, delivered_ref: str = ""
    ) -> None:
        self._record(
            "complete",
            request_id=request_id,
            body=body,
            usage=usage,
            delivered_ref=delivered_ref,
        )

    def fail(self, request_id: str, error: str, usage: Usage | None = None) -> None:
        self._record("fail", request_id=request_id, error=error, usage=usage)

    def submit(
        self,
        from_service: str,
        to_service: str,
        kind: RequestKind,
        body: str,
        idempotency_key: str,
        parent_id: str | None = None,
    ) -> RequestInfo:
        self._record("submit", to_service=to_service, kind=kind)
        return RequestInfo(
            "req-new", from_service, to_service, kind, RequestStatus.QUEUED, ""
        )

    def get_request(self, request_id: str) -> RequestView:
        self._record("get_request", request_id=request_id)
        info = RequestInfo(
            request_id, "a", "b", RequestKind.ASK, RequestStatus.QUEUED, ""
        )
        return RequestView(info, None, "")

    def services(self) -> list[ServiceInfo]:
        self._record("services")
        return []

    def search_memory(
        self,
        query: str,
        service: str | None = None,
        kind: str | None = None,
        k: int = 5,
    ) -> list[MemoryHit]:
        self._record("search_memory")
        return []

    def record_decision(self, service: str, scope: str, text: str) -> DecisionInfo:
        self._record("record_decision")
        return DecisionInfo("d-1", scope)

    def propose_contract(
        self, proposer: str, name: str, parties: Sequence[str], text: str
    ) -> ContractInfo:
        self._record("propose_contract")
        return ContractInfo("c-1", name, tuple(parties), 1, "proposed")

    def endorse_contract(self, contract_id: str, service: str) -> ContractInfo:
        self._record("endorse_contract")
        return ContractInfo(contract_id, "n", (service,), 1, "proposed")

    def post_doc(self, service: str, path: str, text: str) -> int:
        self._record("post_doc")
        return 1

    def post_external(
        self,
        service: str,
        target_label: str,
        direction: str,
        at: datetime,
        length: int,
        sha256: str,
    ) -> None:
        self._record("post_external")

    def post_worktree_notice(
        self, request_id: str, kind: Literal["warning", "removed"]
    ) -> None:
        self._record("post_worktree_notice", request_id=request_id, kind=kind)


class FakeGate:
    """Delegates authorisation to the transport like the real Gate will:
    Read is local; Bash is classified by the claim's action patterns, else
    COMMAND; Edit is EDIT. A per-action denial with a step index is pending
    action_approval, without one it is pending escalate."""

    def __init__(self, transport: NodeTransport, claim: Claim, cwd: Path) -> None:
        self._transport = transport
        self._claim = claim
        self.cwd = cwd
        self.denials: list[tuple[str, str]] = []
        self.verdicts: list[GateVerdict] = []
        self._pending: GateVerdict | None = None

    def pending(self) -> GateVerdict | None:
        return self._pending

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        if tool == "Read":
            verdict = GateVerdict(True, "read", "none", None)
        else:
            if tool == "Bash":
                target = str(tool_input["command"])
                category = StepCategory.COMMAND
                for cat, patterns in self._claim.commands.actions.items():
                    if target in patterns:
                        category = cat
            else:
                target = str(tool_input.get("file_path", ""))
                category = StepCategory.EDIT
            auth = self._transport.authorize(self._claim.request.id, category, target)
            if auth.allowed:
                verdict = GateVerdict(True, auth.reason, "none", auth.step_index)
            elif auth.reason == PER_ACTION:
                pending = (
                    "action_approval" if auth.step_index is not None else "escalate"
                )
                verdict = GateVerdict(False, auth.reason, pending, auth.step_index)
                self._pending = verdict
            else:
                verdict = GateVerdict(False, auth.reason, "none", None)
        if not verdict.allow:
            self.denials.append((tool, verdict.reason))
        self.verdicts.append(verdict)
        return verdict


@dataclass
class FakeWorktrees:
    root: Path
    delivery: Delivery | None = None
    finish_error: Exception | None = None
    created: list[Path] = field(default_factory=list)
    removed: list[Path] = field(default_factory=list)
    discarded: list[Path] = field(default_factory=list)
    finished: list[Path] = field(default_factory=list)

    def _path(self, service_path: Path, request_id: str) -> Path:
        return self.root / service_path.name / request_id

    def create(self, service_path: Path, request_id: str) -> Path:
        path = self._path(service_path, request_id)
        path.mkdir(parents=True)  # refuses an existing one, like Task 6
        self.created.append(path)
        return path

    def find(self, service_path: Path, request_id: str) -> Path | None:
        path = self._path(service_path, request_id)
        return path if path.exists() else None

    def finish(self, path: Path, request_id: str) -> Delivery | None:
        self.finished.append(path)
        if self.finish_error is not None:
            raise self.finish_error
        return self.delivery

    def remove(self, path: Path) -> None:
        self.removed.append(path)

    def discard(self, path: Path, request_id: str) -> None:
        assert path.name == request_id
        self.discarded.append(path)

    def sweep(self, now: datetime) -> list[Any]:
        return []
