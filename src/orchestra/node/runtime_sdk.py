"""``AgentRuntime`` over the Claude Agent SDK (api billing, caps in USD).

``ClaudeSDKClient`` with ``ClaudeAgentOptions(cwd, permission_mode="default",
setting_sources=[], resume, model, max_turns, mcp_servers={"orchestrator":
<in-process server>}, hooks={"PreToolUse": [HookMatcher(matcher=None,
hooks=[pre_tool_use])]}, disallowed_tools, env)``.

- ``pre_tool_use`` calls ``spec.gate.check`` (in a worker thread: it may call
  the hub) and allows or denies; any error denies. ``on_failure="block"`` is
  passed when the installed SDK's ``HookMatcher`` accepts it.
- The in-process MCP server serves the run's ``OrchestratorTools``
  (``from_service`` = the claim's service, ``parent_id`` = the request);
  tool names are exactly ``ORCHESTRATOR_TOOL_NAMES``, ``submit_plan`` only in
  the plan profile, where its sink captures the plan for the RunResult.
- The SDK starts the Claude CLI with the node's environment merged with
  ``options.env``: every ``ORCHESTRA_*`` variable (the node token above all)
  and ``CLAUDE_CODE_SIMPLE`` are blanked there (ruling R8).
  ``ANTHROPIC_API_KEY`` must be set (``ConfigError`` at construction); it is
  never logged.
- Messages: ``AssistantMessage.usage`` (when the SDK provides it) and every
  user message feed ``on_usage``; False → ``client.interrupt()``, then the
  response is drained. ``ResultMessage`` gives usage, ``session_id``,
  ``is_error`` and the model (``model_usage`` keys). A wall-clock limit
  interrupts too.

``claude_agent_sdk`` is imported lazily (it is an optional dependency); its
module is injectable for tests.
"""

from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from src.orchestra.core.types import PlanStep, Usage
from src.orchestra.node.cli_stream import final_usage, valid_model, valid_session_ref
from src.orchestra.node.ports import (
    NodeTransport,
    Outcome,
    RunResult,
    RunSpec,
    UsageSoFar,
)
from src.orchestra.node.runtime_cli import GRACE_SECONDS, WALL_CLOCK_SECONDS
from src.orchestra.node.sdk_options import (
    build_mcp_server,
    build_options,
    make_pre_tool_use,
    sdk_env_overrides,
)
from src.orchestra.node.settings import ConfigError, NodeSettings
from src.orchestra.node.tools import OrchestratorTools
from src.orchestra.node.usage_map import estimate_cost_usd, to_usage

__all__ = [
    "ClaudeSdkRuntime",
    "build_options",
    "make_pre_tool_use",
    "sdk_env_overrides",
]


def _load_sdk() -> Any:
    try:
        return importlib.import_module("claude_agent_sdk")
    except ImportError:
        raise ConfigError(
            "sdk runtime needs the claude-agent-sdk package (pip install -e .[node])"
        ) from None


class _Usage:
    """Running usage per assistant message (last per message id wins)."""

    def __init__(self) -> None:
        self._raw: dict[str, dict[str, int]] = {}
        self._anon = 0
        self.model = ""

    def add(self, msg: Any) -> None:
        model = getattr(msg, "model", "")
        if isinstance(model, str) and model:
            self.model = model
        raw = getattr(msg, "usage", None)
        if not isinstance(raw, dict):
            return
        mid = getattr(msg, "message_id", None) or getattr(msg, "id", None)
        if not isinstance(mid, str) or not mid:
            self._anon += 1
            mid = f"\0anon{self._anon}"
        self._raw[mid] = {k: v for k, v in raw.items() if type(v) is int}

    def total(self) -> Usage:
        total = Usage(model=self.model)
        cost = 0.0
        for raw in self._raw.values():
            total = total + to_usage(raw, self.model)
            cost += estimate_cost_usd(raw, self.model)
        return replace(total, model=self.model, cost_usd=cost)


def _final(result: Any, running: Usage) -> tuple[Usage, str]:
    model_usage = getattr(result, "model_usage", None)
    model = running.model
    if isinstance(model_usage, dict) and model_usage:
        first = next(iter(model_usage))
        if isinstance(first, str):
            model = first
    usage = final_usage(
        getattr(result, "usage", None),
        getattr(result, "total_cost_usd", None),
        replace(running, model=model),
    )
    session = getattr(result, "session_id", "")
    return usage, session if isinstance(session, str) else ""


class ClaudeSdkRuntime:
    def __init__(
        self,
        settings: NodeSettings,
        transport: NodeTransport,
        *,
        environ: Mapping[str, str] | None = None,
        sdk: Any = None,
        wall_clock_seconds: float = WALL_CLOCK_SECONDS,
        grace_seconds: float = GRACE_SECONDS,
    ) -> None:
        env = environ if environ is not None else os.environ
        if not env.get("ANTHROPIC_API_KEY", "").strip():
            raise ConfigError("sdk runtime needs ANTHROPIC_API_KEY")
        self._environ = environ
        self._sdk = sdk if sdk is not None else _load_sdk()
        self._transport = transport
        self._wall = wall_clock_seconds
        self._grace = grace_seconds

    def run(self, spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]) -> RunResult:
        return asyncio.run(self._run(spec, on_usage))

    async def _run(
        self, spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]
    ) -> RunResult:
        sdk = self._sdk
        ref = spec.resume_session_ref
        if ref is not None and not valid_session_ref(ref):
            return _result(Usage(), "", "error", "invalid_session_ref")
        if spec.model and not valid_model(spec.model):
            return _result(Usage(), "", "error", "invalid_model")
        captured: list[tuple[tuple[PlanStep, ...], str]] = []

        def sink(steps: tuple[PlanStep, ...], risk_notes: str) -> None:
            captured.append((steps, risk_notes))

        tools = OrchestratorTools(
            self._transport,
            spec.mcp_from_service,
            spec.request_id,
            sink if spec.profile == "plan" else None,
        )
        hook = make_pre_tool_use(spec.gate, lambda: None)
        environ = self._environ if self._environ is not None else os.environ
        running = _Usage()
        result: Any = None
        interrupted = False
        error = ""
        try:
            options = build_options(
                sdk,
                spec,
                build_mcp_server(sdk, tools),
                hook,
                sdk_env_overrides(environ),
            )
            async with sdk.ClaudeSDKClient(options=options) as client:
                await client.query(spec.prompt)

                async def consume() -> None:
                    nonlocal result, interrupted
                    async for msg in client.receive_response():
                        if isinstance(msg, sdk.ResultMessage):
                            result = msg
                            break
                        is_user = isinstance(msg, getattr(sdk, "UserMessage", ()))
                        if isinstance(msg, sdk.AssistantMessage):
                            running.add(msg)
                        elif not is_user:
                            continue
                        if not interrupted and not on_usage(running.total()):
                            interrupted = True
                            await client.interrupt()

                try:
                    await asyncio.wait_for(consume(), timeout=self._wall)
                except TimeoutError:
                    error = "wall_clock_timeout"
                    try:
                        await asyncio.wait_for(client.interrupt(), timeout=self._grace)
                        await asyncio.wait_for(consume(), timeout=self._grace)
                    except Exception:  # noqa: BLE001, S110 - leaving the client kills the CLI
                        pass
        except Exception as exc:  # noqa: BLE001 - class name only, never content
            return _result(running.total(), "", "error", type(exc).__name__)
        if error:
            return _result(running.total(), _session(result), "error", error)
        if result is None:
            outcome: Outcome = "interrupted" if interrupted else "error"
            return _result(
                running.total(), "", outcome, "" if interrupted else "no_result"
            )
        usage, session = _final(result, running.total())
        if interrupted:
            return _result(usage, session, "interrupted", "")
        if getattr(result, "is_error", None) is not False:
            return _result(usage, session, "error", "is_error")
        text = getattr(result, "result", "")
        plan = captured[-1] if captured else None
        return RunResult(
            text=text if isinstance(text, str) else "",
            usage=usage,
            session_ref=session,
            outcome="done",
            plan=plan[0] if plan else None,
            risk_notes=plan[1] if plan else "",
        )


def _session(result: Any) -> str:
    session = getattr(result, "session_id", "") if result is not None else ""
    return session if isinstance(session, str) else ""


def _result(usage: Usage, session: str, outcome: Outcome, error: str) -> RunResult:
    return RunResult(
        text="",
        usage=usage,
        session_ref=session,
        outcome=outcome,
        plan=None,
        risk_notes="",
        error=error,
    )
