"""Building blocks of the Agent SDK runtime: ``ClaudeAgentOptions``, the
PreToolUse hook and the in-process ``orchestrator`` MCP server (see
``runtime_sdk``). Work on an injected ``claude_agent_sdk`` module object."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from src.orchestra.node.cli_config import DISALLOWED_TOOLS
from src.orchestra.node.gate_protocol import (
    HOOK_TIMEOUT_SECONDS,
    RELAY_TOOL_ARGS,
    relay_args,
)
from src.orchestra.node.ports import ORCHESTRATOR_TOOL_NAMES, GatePort, RunSpec
from src.orchestra.node.tools import OrchestratorTools

Hook = Callable[[Any, Any, Any], Awaitable[dict[str, Any]]]

_DESCRIPTIONS = {
    "list_services": "List the services known to the hub, with their node and "
    "description.",
    "ask": "Ask another service a question and wait for its answer (up to two "
    "minutes).",
    "request_change": "Ask another service to make a code change. Returns the "
    "request id.",
    "notify": "Send another service a one-way notification.",
    "handoff": "Hand a task over to another service with a summary of the state.",
    "search_memory": "Search the shared project memory, optionally of one service.",
    "record_decision": "Record a lasting decision for a scope.",
    "propose_contract": "Propose a contract between services; the parties endorse it.",
    "submit_plan": "Submit the plan: steps with category (edit|command|restart|"
    "deploy|send), target (edit: path relative to the service folder (your "
    "working directory), forward slashes; "
    "otherwise the command exactly as you will run it) and detail, plus risk "
    "notes.",
}
_JSON_TYPES: dict[str, dict[str, Any]] = {
    "str": {"type": "string"},
    "opt_str": {"type": ["string", "null"]},
    "str_list": {"type": "array", "items": {"type": "string"}},
}
_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "target": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["category", "target"],
            },
        },
        "risk_notes": {"type": "string"},
    },
    "required": ["steps", "risk_notes"],
}


def sdk_env_overrides(environ: Mapping[str, str]) -> dict[str, str]:
    """``options.env`` for the SDK's CLI child: blank every ``ORCHESTRA_*``
    variable and ``CLAUDE_CODE_SIMPLE`` (the SDK merges this over the node's
    environment, so a blank value is the only way to drop one)."""
    out = {name: "" for name in environ if name.upper().startswith("ORCHESTRA_")}
    out["CLAUDE_CODE_SIMPLE"] = ""
    return out


def _decision(allow: bool, reason: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow" if allow else "deny",
    }
    if not allow:
        out["permissionDecisionReason"] = reason or "denied"
    return {"hookSpecificOutput": out}


def make_pre_tool_use(
    gate: GatePort,
    on_pending: Callable[[], None],
    *,
    timeout: float = HOOK_TIMEOUT_SECONDS,
) -> Hook:
    """The PreToolUse hook: the gate decides within `timeout` (the CLI hook's
    5 s); a timeout or any error denies. `on_pending` is called (on the event
    loop) when the gate's verdict is pending, so the run loop interrupts at
    once. A gate call that timed out keeps running in its worker thread (a
    thread cannot be cancelled); its late verdict is ignored."""

    async def pre_tool_use(
        input_data: Any, tool_use_id: Any, context: Any
    ) -> dict[str, Any]:
        try:
            if not isinstance(input_data, dict):
                return _decision(False, "hook_input_invalid")
            tool, tool_input = input_data.get("tool_name"), input_data.get("tool_input")
            if not isinstance(tool, str) or not isinstance(tool_input, dict):
                return _decision(False, "hook_input_invalid")
            try:
                verdict = await asyncio.wait_for(
                    asyncio.to_thread(gate.check, tool, tool_input), timeout
                )
            except TimeoutError:
                return _decision(False, "gate_timeout")
            if verdict.pending != "none":
                on_pending()
            return _decision(verdict.allow is True, str(verdict.reason))
        except Exception as exc:  # noqa: BLE001 - fail closed; class name only
            return _decision(False, f"gate_error:{type(exc).__name__}")

    return pre_tool_use


def _schema(name: str) -> dict[str, Any]:
    if name == "submit_plan":
        return _PLAN_SCHEMA
    spec = RELAY_TOOL_ARGS[name]
    return {
        "type": "object",
        "properties": {arg: _JSON_TYPES[kind] for arg, kind, _ in spec},
        "required": [arg for arg, _, required in spec if required],
    }


def _text(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _plan_args(args: Any) -> dict[str, object] | None:
    if not isinstance(args, dict) or set(args) != {"steps", "risk_notes"}:
        return None
    steps, notes = args["steps"], args["risk_notes"]
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        return None
    if not isinstance(notes, str):
        return None
    return {"steps": steps, "risk_notes": notes}


def build_mcp_server(sdk: Any, tools: OrchestratorTools) -> Any:
    names = [
        n for n in ORCHESTRATOR_TOOL_NAMES if n != "submit_plan" or tools.plan_enabled
    ]
    sdk_tools = []
    for name in names:

        def make(tool_name: str) -> Callable[[Any], Awaitable[dict[str, Any]]]:
            async def handler(args: Any) -> dict[str, Any]:
                checked = (
                    _plan_args(args)
                    if tool_name == "submit_plan"
                    else relay_args(tool_name, args)
                )
                if checked is None:
                    return _text("error: bad_tool_call")
                fn = getattr(tools, tool_name)
                return _text(await asyncio.to_thread(lambda: fn(**checked)))

            return handler

        sdk_tools.append(sdk.tool(name, _DESCRIPTIONS[name], _schema(name))(make(name)))
    return sdk.create_sdk_mcp_server(
        name="orchestrator", version="1.0.0", tools=sdk_tools
    )


def build_options(
    sdk: Any, spec: RunSpec, server: Any, hook: Hook, env: Mapping[str, str]
) -> Any:
    matcher_kw: dict[str, Any] = {"matcher": None, "hooks": [hook]}
    try:
        params = inspect.signature(sdk.HookMatcher).parameters
    except (TypeError, ValueError):
        params = {}  # type: ignore[assignment]
    if "on_failure" in params:
        matcher_kw["on_failure"] = "block"
    return sdk.ClaudeAgentOptions(
        cwd=str(spec.cwd),
        permission_mode="default",
        setting_sources=[],
        resume=spec.resume_session_ref,
        model=spec.model or None,
        max_turns=spec.max_turns,
        mcp_servers={"orchestrator": server},
        hooks={"PreToolUse": [sdk.HookMatcher(**matcher_kw)]},
        disallowed_tools=list(DISALLOWED_TOOLS),
        env=dict(env),
    )
