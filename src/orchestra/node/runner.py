"""Runs one claim and is the single place that maps a run outcome to hub calls.

Mapping, in order:

1. the runtime (or its factory, or the gate factory) raises →
   ``fail("runtime_error:<ExceptionClass>")``;
2. interrupted with the cap passed → ``fail("request_budget_exceeded", usage)``;
3. gate pending ``action_approval`` → ``request_action_approval(step,
   session_ref)`` (N5);
4. gate pending ``escalate`` → ``escalate(session_ref)``;
5. outcome ``error`` → ``fail("runtime_error:<code>[; denied:...]", usage)``;
6. other interruption → ``fail("lease_lost" | "interrupted", usage)``;
7. ``done``: plan profile → ``attach_plan`` (or ``fail("no_plan_returned")``);
   change → worktree ``finish`` then ``complete`` with ``delivered_ref`` and the
   diffstat at the end of the body, or without a ref on an empty diff (N9);
   read → ``complete``.

Worktrees (change profile only; read and plan runs use the service folder,
read-only): kept when the hub did not confirm the outcome (409, unreachable),
after a delivery (removed at review or by the TTL sweep, spec §11), after a
delivery error and after an action-approval request (the approved run resumes
in the same directory so the session still fits). Removed only when the hub
accepted a failure or an escalation (the plan run and the change after it
start afresh).

While the runtime runs, a :class:`LeaseKeeper` beats the request lease every
``HEARTBEAT_SECONDS``; ``on_usage`` returns False (interrupt) once the cap is
passed, the gate reports a pending verdict, or the lease is lost.

Logs carry ids, profiles, outcomes and error class names only.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from src.core.logging import logger
from src.orchestra.core.types import AgentSessionState, Usage
from src.orchestra.node.lease import LeaseKeeper
from src.orchestra.node.models import Claim, RequestCap, SessionReport
from src.orchestra.node.ports import (
    HEARTBEAT_SECONDS,
    AgentRuntime,
    GateFactory,
    GatePort,
    HubError,
    NodeTransport,
    RunResult,
    RunSpec,
    UsageSoFar,
    Worktrees,
)
from src.orchestra.node.prompt import RESUME_PROMPT, build_prompt

MAX_ERROR_LENGTH = 200  # the hub's FailIn.error limit


def failure_reason(head: str, denials: list[tuple[str, str]]) -> str:
    """`head` plus the gate's denials, cut to the hub's limit."""
    if denials:
        head += "; denied:" + ",".join(f"{tool}:{why}" for tool, why in denials)
    return head[:MAX_ERROR_LENGTH]


class _RunWatch:
    """The ``on_usage`` callback of one run."""

    def __init__(self, cap: RequestCap, gate: GatePort, lease: LeaseKeeper) -> None:
        self._cap = cap
        self._gate = gate
        self._lease = lease
        self.over_cap = False

    def on_usage(self, usage: UsageSoFar) -> bool:
        if self._cap.tokens is not None and usage.total_tokens > self._cap.tokens:
            self.over_cap = True
        if self._cap.usd is not None and usage.cost_usd > self._cap.usd:
            self.over_cap = True
        return not (
            self.over_cap or self._gate.pending() is not None or self._lease.lost
        )


class Runner:
    def __init__(
        self,
        transport: NodeTransport,
        runtime_factory: Callable[[], AgentRuntime],
        worktrees: Worktrees,
        gate_factory: GateFactory,
        clock: Callable[[], float] = time.monotonic,
        *,
        runtime_name: str = "cli",
        model: str = "",
        max_turns: int = 40,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        self._t = transport
        self._runtime_factory = runtime_factory
        self._worktrees = worktrees
        self._gate_factory = gate_factory
        self._clock = clock
        self._runtime_name = runtime_name
        self._model = model
        self._max_turns = max_turns
        self._heartbeat_seconds = heartbeat_seconds
        self._sessions: dict[str, SessionReport] = {}
        self._sessions_lock = threading.Lock()

    def sessions(self) -> list[SessionReport]:
        """The last session per service, for the node heartbeat."""
        with self._sessions_lock:
            return list(self._sessions.values())

    # -- one claim -----------------------------------------------------------------

    def handle(self, claim: Claim) -> None:
        rid = claim.request_id
        started = self._clock()
        logger.info(
            "orchestra.node_run_start",
            request_id=rid,
            service=claim.service.name,
            profile=claim.profile,
            resume=claim.resume_session_ref is not None,
        )
        try:
            cwd = self._workdir(claim)
        except Exception as exc:
            self._fail(claim, None, f"worktree_error:{type(exc).__name__}", None)
            return
        worktree = cwd if claim.profile == "change" else None
        try:
            gate = self._gate_factory(self._t, claim, cwd)
            spec = RunSpec(
                request_id=rid,
                profile=claim.profile,
                cwd=cwd,
                prompt=RESUME_PROMPT
                if claim.resume_session_ref is not None
                else build_prompt(claim),
                resume_session_ref=claim.resume_session_ref,
                gate=gate,
                mcp_from_service=claim.service.name,
                model=self._model,
                max_turns=self._max_turns,
            )
            with LeaseKeeper(self._t, rid, self._heartbeat_seconds) as lease:
                watch = _RunWatch(claim.cap, gate, lease)
                result = self._runtime_factory().run(spec, watch.on_usage)
        except Exception as exc:
            logger.warning(
                "orchestra.node_run_error", request_id=rid, error=type(exc).__name__
            )
            self._fail(claim, worktree, f"runtime_error:{type(exc).__name__}", None)
            return
        self._remember(claim, result.session_ref)
        logger.info(
            "orchestra.node_run_end",
            request_id=rid,
            outcome=result.outcome,
            tokens=result.usage.total_tokens,
            seconds=round(self._clock() - started, 1),
        )
        self._report(claim, worktree, gate, watch, lease.lost, result)

    def _workdir(self, claim: Claim) -> Path:
        service_path = Path(claim.service.path)
        if claim.profile != "change":
            return service_path
        if claim.resume_session_ref is not None:
            found = self._worktrees.find(service_path, claim.request_id)
            if found is not None:
                return found
        return self._worktrees.create(service_path, claim.request_id)

    def _remember(self, claim: Claim, session_ref: str) -> None:
        if not session_ref:
            return
        with self._sessions_lock:
            self._sessions[claim.service.name] = SessionReport(
                service=claim.service.name,
                runtime=self._runtime_name,
                session_ref=session_ref,
                state=AgentSessionState.IDLE,
            )

    # -- outcome → hub ---------------------------------------------------------------

    def _report(
        self,
        claim: Claim,
        worktree: Path | None,
        gate: GatePort,
        watch: _RunWatch,
        lease_lost: bool,
        result: RunResult,
    ) -> None:
        rid = claim.request_id
        pending = gate.pending()
        if result.outcome == "interrupted" and watch.over_cap:
            self._fail(claim, worktree, "request_budget_exceeded", result.usage)
        elif pending is not None and pending.pending != "none":
            if not result.session_ref:
                self._fail(claim, worktree, "no_session_ref", result.usage)
            elif (
                pending.pending == "action_approval" and pending.step_index is not None
            ):
                step, ref = pending.step_index, result.session_ref
                self._send(
                    rid,
                    "action_approval",
                    lambda: self._t.request_action_approval(rid, step, ref),
                )
            elif self._send(
                rid, "escalate", lambda: self._t.escalate(rid, result.session_ref)
            ):
                self._drop(worktree)
        elif result.outcome == "error":
            reason = failure_reason(
                f"runtime_error:{result.error or 'error'}", gate.denials
            )
            self._fail(claim, worktree, reason, result.usage)
        elif result.outcome == "interrupted":
            head = "lease_lost" if lease_lost else "interrupted"
            self._fail(
                claim, worktree, failure_reason(head, gate.denials), result.usage
            )
        elif claim.profile == "plan":
            self._report_plan(claim, result)
        elif worktree is not None:
            self._deliver(claim, worktree, result)
        else:
            self._send(
                rid,
                "complete",
                lambda: self._t.complete(rid, result.text, result.usage),
            )

    def _report_plan(self, claim: Claim, result: RunResult) -> None:
        rid = claim.request_id
        plan = result.plan
        if not plan:
            self._fail(claim, None, "no_plan_returned", result.usage)
            return
        self._send(
            rid,
            "attach_plan",
            lambda: self._t.attach_plan(rid, plan, result.risk_notes),
        )

    def _deliver(self, claim: Claim, worktree: Path, result: RunResult) -> None:
        rid = claim.request_id
        try:
            delivery = self._worktrees.finish(worktree, rid)
        except Exception as exc:
            reason = f"delivery_error:{type(exc).__name__}"
            self._fail(claim, worktree, reason, result.usage, keep=True)
            return
        if delivery is None:  # empty diff: ANSWERED, no ref; finish removed it
            self._send(
                rid,
                "complete",
                lambda: self._t.complete(rid, result.text, result.usage),
            )
            return
        body = f"{result.text}\n\n{delivery.diffstat}"
        self._send(
            rid,
            "complete",
            lambda: self._t.complete(rid, body, result.usage, delivery.ref),
        )

    def _fail(
        self,
        claim: Claim,
        worktree: Path | None,
        reason: str,
        usage: Usage | None,
        *,
        keep: bool = False,
    ) -> None:
        rid = claim.request_id
        accepted = self._send(rid, "fail", lambda: self._t.fail(rid, reason, usage))
        if accepted and not keep:
            self._drop(worktree)

    def _send(self, request_id: str, call: str, fn: Callable[[], None]) -> bool:
        """The final hub call; False (logged) if the hub did not accept it.
        A 409 means the request moved on without us (e.g. reaped): stop."""
        try:
            fn()
        except HubError as exc:
            logger.warning(
                "orchestra.node_report_rejected",
                request_id=request_id,
                call=call,
                error=type(exc).__name__,
                code=getattr(exc, "error", ""),
            )
            return False
        logger.info("orchestra.node_reported", request_id=request_id, call=call)
        return True

    def _drop(self, worktree: Path | None) -> None:
        if worktree is None:
            return
        try:
            self._worktrees.remove(worktree)
        except Exception as exc:
            logger.warning(
                "orchestra.node_worktree_remove_failed", error=type(exc).__name__
            )
