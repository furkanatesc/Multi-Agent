"""A scripted ``AgentRuntime`` for tests and dry runs: no model, no network.

Each ``run`` plays the next :class:`Script`: every :class:`ToolCall` goes
through ``spec.gate.check`` (a denied call is simply not executed, as in a
real runtime), its usage is added, and ``on_usage`` is called with the
cumulative usage; False stops the run as ``interrupted``, exactly as the
port contract asks of real runtimes.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from src.orchestra.core.types import PlanStep, Usage
from src.orchestra.node.ports import (
    GateVerdict,
    Outcome,
    RunResult,
    RunSpec,
    UsageSoFar,
)


@dataclass(frozen=True)
class ToolCall:
    tool: str
    tool_input: Mapping[str, object] = field(default_factory=dict)
    usage: Usage = Usage()


@dataclass(frozen=True)
class Script:
    calls: tuple[ToolCall, ...] = ()
    text: str = "done"
    usage: Usage = Usage()  # added after the calls (the final turn)
    plan: tuple[PlanStep, ...] | None = None
    risk_notes: str = ""
    outcome: Outcome = "done"
    error: str = ""
    session_ref: str = "scripted-session"
    raises: Exception | None = None
    before_first_call: Callable[[], object] | None = None
    before_finish: Callable[[], object] | None = None


class ScriptedRuntime:
    """Plays `scripts` in order, one per run; records specs, verdicts and
    results for assertions."""

    def __init__(self, scripts: Sequence[Script]) -> None:
        self._scripts = list(scripts)
        self._lock = threading.Lock()
        self.specs: list[RunSpec] = []
        self.verdicts: list[GateVerdict] = []
        self.results: list[RunResult] = []

    def run(self, spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]) -> RunResult:
        with self._lock:
            self.specs.append(spec)
            script = self._scripts.pop(0)
        if script.raises is not None:
            raise script.raises
        if script.before_first_call is not None:
            script.before_first_call()
        usage = Usage()
        for call in script.calls:
            verdict = spec.gate.check(call.tool, call.tool_input)
            self.verdicts.append(verdict)
            usage = usage + call.usage
            if not on_usage(usage):
                return self._done(script, usage, "interrupted", script.error)
        usage = usage + script.usage
        on_usage(usage)
        if script.before_finish is not None:
            script.before_finish()
        return self._done(script, usage, script.outcome, script.error)

    def _done(
        self, script: Script, usage: Usage, outcome: Outcome, error: str
    ) -> RunResult:
        result = RunResult(
            text=script.text if outcome == "done" else "",
            usage=usage,
            session_ref=script.session_ref,
            outcome=outcome,
            plan=script.plan if outcome == "done" else None,
            risk_notes=script.risk_notes,
            error=error,
        )
        self.results.append(result)
        return result
