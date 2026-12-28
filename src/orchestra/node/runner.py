"""Runs one claim and is the single place that maps a run outcome to hub calls.

Mapping, in order:

1. the runtime (or its factory, or the gate factory) raises →
   ``fail("runtime_error:<ExceptionClass>")``;
2. interrupted with the cap passed → ``fail("request_budget_exceeded", usage)``;
3. gate pending ``action_approval`` → ``request_action_approval(step,
   session_ref, usage)`` (N5); one without a step index breaks the gate
   contract → ``fail("gate_contract")``;
4. gate pending ``escalate`` → ``escalate(session_ref, usage)``;
5. outcome ``error`` → ``fail("runtime_error:<code>[; denied:...]", usage)``;
6. other interruption → ``fail("lease_lost" | "interrupted", usage)``;
7. ``done``: plan profile → ``attach_plan(steps, risk_notes, usage)`` after
   node-side validation (targets normalised against the service folder with
   ``gate.normalize_plan``, as ``submit_plan`` already did: a target the gate
   could never authorise → ``fail("invalid_plan:<code>")``; duplicates
   dropped; an empty target or unknown category → ``fail("invalid_plan")``;
   no plan → ``fail("no_plan_returned")``);
   change → worktree ``finish`` then ``complete`` with ``delivered_ref`` and the
   diffstat at the end of the body, or without a ref on an empty diff (N9);
   read → ``complete``.

Every run's usage reaches the hub with whichever call ends it (N8).

A report the hub refuses while the request is still ours (see
``reporting.py``: e.g. ``duplicate_plan_step``, a 422) is followed by
``fail("report_refused:<code>", usage)``, so the request never waits for the
reaper. A stale claim (the request moved on) or an unreachable hub stops
reporting.

Worktrees (change profile only; read and plan runs use the service folder,
read-only):

- kept after an action-approval request (the approved run resumes in the
  same directory, found with ``Worktrees.find``; if it is gone, the resumed
  claim fails with ``resume_worktree_missing``); a *fresh* change claim of
  the same request (no resume ref) reuses a kept worktree with a fresh
  prompt instead of failing on the existing directory;
- kept after a delivery (removed at review or by the TTL sweep, spec §11) and
  after a delivery error;
- kept whenever the hub did not accept the final call (stale, unreachable:
  Review Focus 5);
- discarded (worktree **and** branch ``orchestra/<id>``) when the hub accepted
  an escalation or a failure of a run with no delivery: the request may come
  back under the same id (plan run, then a change run that creates the
  branch again).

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
from src.orchestra.node.gate import normalize_plan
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
from src.orchestra.node.reporting import (
    InvalidPlan,
    clean_plan,
    failure_reason,
    refusal_code,
)
from src.orchestra.node.tools import PlanRejected


class _ResumeWorktreeMissing(Exception):  # noqa: N818
    pass


class _RunWatch:
    """The ``on_usage`` callback of one run."""

    def __init__(self, cap: RequestCap, gate: GatePort, lease: LeaseKeeper) -> None:
        self._cap = cap
        self._gate = gate
        self._lease = lease
        self.over_cap = False

    def on_usage(self, usage: UsageSoFar) -> bool:
        # token caps count input + output only (Usage.capped_tokens)
        if self._cap.tokens is not None and usage.capped_tokens > self._cap.tokens:
            self.over_cap = True
        if self._cap.usd is not None and usage.cost_usd > self._cap.usd:
            self.over_cap = True
        return not (
            self.over_cap or self._gate.pending() is not None or self._lease.lost
        )


def _denials(gate: GatePort, result: RunResult) -> list[tuple[str, str]]:
    """The gate's denials plus the run's unmatched and interrupted checks."""
    return [
        *gate.denials,
        *((t, "unmatched_check") for t in result.unmatched_checks),
        *((t, "run_interrupted") for t in result.interrupted_checks),
    ]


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
        except _ResumeWorktreeMissing:
            self._fail(claim, None, "resume_worktree_missing", None)
            return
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
            if found is None:  # never resume the old session in a new cwd
                raise _ResumeWorktreeMissing
            return found
        kept = self._worktrees.find(service_path, claim.request_id)
        if kept is not None:
            # A fresh claim (no resume ref) of a request whose worktree was
            # kept after an action approval: reuse it with a fresh prompt.
            logger.warning(
                "orchestra.node_worktree_reused", request_id=claim.request_id
            )
            return kept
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
        rid, usage, ref = claim.request_id, result.usage, result.session_ref
        pending = gate.pending()
        if result.outcome == "interrupted" and watch.over_cap:
            self._fail(claim, worktree, "request_budget_exceeded", usage)
        elif pending is not None and pending.pending != "none":
            step = pending.step_index
            if not ref:
                self._fail(claim, worktree, "no_session_ref", usage)
            elif pending.pending == "escalate":
                self._report_call(
                    claim,
                    worktree,
                    "escalate",
                    lambda: self._t.escalate(rid, ref, usage),
                    usage,
                    on_ok=lambda: self._discard(claim, worktree),
                )
            elif step is None:
                self._fail(claim, worktree, "gate_contract", usage)
            else:
                self._report_call(
                    claim,
                    worktree,
                    "action_approval",
                    lambda: self._t.request_action_approval(rid, step, ref, usage),
                    usage,
                )
        elif result.outcome == "error":
            head = f"runtime_error:{result.error or 'error'}"
            self._fail(
                claim, worktree, failure_reason(head, _denials(gate, result)), usage
            )
        elif result.outcome == "interrupted":
            head = "lease_lost" if lease_lost else "interrupted"
            self._fail(
                claim, worktree, failure_reason(head, _denials(gate, result)), usage
            )
        elif claim.profile == "plan":
            self._report_plan(claim, result)
        elif worktree is not None:
            self._deliver(claim, worktree, result)
        else:
            self._report_call(
                claim,
                None,
                "complete",
                lambda: self._t.complete(rid, result.text, usage),
                usage,
            )

    def _report_plan(self, claim: Claim, result: RunResult) -> None:
        rid, usage = claim.request_id, result.usage
        if not result.plan:
            self._fail(claim, None, "no_plan_returned", usage)
            return
        try:
            steps = clean_plan(result.plan)
            steps = clean_plan(normalize_plan(steps, Path(claim.service.path)))
        except InvalidPlan:
            self._fail(claim, None, "invalid_plan", usage)
            return
        except PlanRejected as rejected:
            self._fail(claim, None, f"invalid_plan:{rejected.code}", usage)
            return
        self._report_call(
            claim,
            None,
            "attach_plan",
            lambda: self._t.attach_plan(rid, steps, result.risk_notes, usage),
            usage,
        )

    def _deliver(self, claim: Claim, worktree: Path, result: RunResult) -> None:
        rid, usage = claim.request_id, result.usage
        try:
            delivery = self._worktrees.finish(worktree, rid)
        except Exception as exc:
            reason = f"delivery_error:{type(exc).__name__}"
            self._fail(claim, worktree, reason, usage, keep=True)
            return
        if delivery is None:  # empty diff: ANSWERED, no ref; finish removed it
            self._report_call(
                claim,
                None,
                "complete",
                lambda: self._t.complete(rid, result.text, usage),
                usage,
            )
            return
        body = f"{result.text}\n\n{delivery.diffstat}"
        self._report_call(
            claim,
            worktree,
            "complete",
            lambda: self._t.complete(rid, body, usage, delivery.ref),
            usage,
            keep=True,  # the branch holds delivered work
        )

    def _report_call(
        self,
        claim: Claim,
        worktree: Path | None,
        call: str,
        fn: Callable[[], None],
        usage: Usage,
        *,
        on_ok: Callable[[], None] | None = None,
        keep: bool = False,
    ) -> None:
        """Send the run's final report; if the hub refuses it while the
        request is still ours, fail the request instead (``keep`` keeps the
        worktree on that failure)."""
        refused = self._send(claim.request_id, call, fn)
        if refused is None:
            if on_ok is not None:
                on_ok()
        elif refused:
            reason = failure_reason(f"report_refused:{refused}")
            self._fail(claim, worktree, reason, usage, keep=keep)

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
        if self._send(rid, "fail", lambda: self._t.fail(rid, reason, usage)) is None:
            if not keep:
                self._discard(claim, worktree)

    def _send(self, request_id: str, call: str, fn: Callable[[], None]) -> str | None:
        """None if the hub accepted the call. Otherwise the refusal code when
        the request is still ours, or "" when nothing more can be reported
        (stale claim, unreachable hub, bad token). Always logged."""
        try:
            fn()
        except HubError as exc:
            code = refusal_code(exc)
            logger.warning(
                "orchestra.node_report_rejected",
                request_id=request_id,
                call=call,
                error=type(exc).__name__,
                code=getattr(exc, "error", ""),
                still_ours=code is not None,
            )
            return code or ""
        logger.info("orchestra.node_reported", request_id=request_id, call=call)
        return None

    def _discard(self, claim: Claim, worktree: Path | None) -> None:
        if worktree is None:
            return
        try:
            self._worktrees.discard(worktree, claim.request_id)
        except Exception as exc:
            logger.warning(
                "orchestra.node_worktree_discard_failed", error=type(exc).__name__
            )
