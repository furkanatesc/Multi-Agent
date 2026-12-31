"""Wire contract between a run's agent processes and the node's loopback gate
server (served by the runtime on ``127.0.0.1:0`` for one run).

Every request is a ``POST`` with a JSON object body (at most
``MAX_BODY_BYTES``) and the per-run key in ``GATE_KEY_HEADER``. Bodies never go
in URLs. Every error answer is a non-200 status with
``{"error": <code>, "allow": false, "reason": <code>}``, so a reader that only
looks at ``allow`` still denies.

- ``GATE_CHECK_PATH`` (the PreToolUse hook, ``gate_hook.py``):
  body ``{"tool_name": str, "tool_input": object, "tool_use_id": str}``
  → 200 ``{"allow": bool, "reason": str}``.
- ``GATE_PLAN_PATH`` (``submit_plan``, plan profile only, ruling R5):
  body ``{"steps": [{"category": str, "target": str, "detail": str}, ...],
  "risk_notes": str}`` → 200 ``{"ok": true}``.
- ``GATE_TOOL_PATH`` (the stdio MCP server's ``RelayTransport``, ruling R8):
  body ``{"tool": <name in RELAY_TOOL_ARGS>, "args": object}``
  → 200 ``{"result": str}``. The server runs the tool on the run's own
  ``OrchestratorTools`` (sender and parent fixed by the node), so the agent's
  process tree never holds the node token.
"""

from __future__ import annotations

import ipaddress

ENV_GATE_URL = "ORCHESTRA_GATE_URL"
ENV_GATE_KEY = "ORCHESTRA_GATE_KEY"
ENV_MCP_PROFILE = "ORCHESTRA_MCP_PROFILE"
ENV_MCP_FROM_SERVICE = "ORCHESTRA_MCP_FROM_SERVICE"
ENV_MCP_PARENT_ID = "ORCHESTRA_MCP_PARENT_ID"

PLAN_PROFILE = "plan"
GATE_PLAN_PATH = "/plan"
GATE_CHECK_PATH = "/check"
GATE_TOOL_PATH = "/tool"
GATE_KEY_HEADER = "X-Orchestra-Gate-Key"

MAX_BODY_BYTES = 4 * 1024 * 1024
HOOK_TIMEOUT_SECONDS = 5.0
# Total time the node gives the hub's ``authorize`` (retries included),
# strictly below the hook budget: a verdict that arrives later is discarded
# (deny), so it can never land after the agent was already denied.
AUTHORIZE_BUDGET_SECONDS = HOOK_TIMEOUT_SECONDS - 1.0
RELAY_TIMEOUT_SECONDS = 180.0  # ask() polls the hub for up to two minutes

# Arguments of every relayed tool: (name, kind, required); kind is "str",
# "opt_str" (str or null) or "str_list". Unknown or missing arguments, or a
# wrong type, refuse the call. ``submit_plan`` is not relayed (it uses /plan).
RELAY_TOOL_ARGS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "list_services": (),
    "ask": (
        ("service", "str", True),
        ("question", "str", True),
        ("context", "str", False),
    ),
    "request_change": (
        ("service", "str", True),
        ("task", "str", True),
        ("reason", "str", True),
    ),
    "notify": (("service", "str", True), ("message", "str", True)),
    "handoff": (
        ("service", "str", True),
        ("task", "str", True),
        ("summary", "str", True),
    ),
    "search_memory": (("query", "str", True), ("service", "opt_str", False)),
    "record_decision": (("scope", "str", True), ("text", "str", True)),
    "propose_contract": (
        ("parties", "str_list", True),
        ("name", "str", True),
        ("text", "str", True),
    ),
}


def relay_args(tool: str, args: object) -> dict[str, object] | None:
    """`args` checked against ``RELAY_TOOL_ARGS[tool]``; None if the tool is
    unknown or any argument is unknown, missing or of the wrong type."""
    spec = RELAY_TOOL_ARGS.get(tool) if isinstance(tool, str) else None
    if spec is None or not isinstance(args, dict):
        return None
    names = {name for name, _, _ in spec}
    if any(not isinstance(k, str) or k not in names for k in args):
        return None
    out: dict[str, object] = {}
    for name, kind, required in spec:
        if name not in args:
            if required:
                return None
            continue
        value = args[name]
        if kind == "str":
            ok = isinstance(value, str)
        elif kind == "opt_str":
            ok = value is None or isinstance(value, str)
        else:
            ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
        if not ok:
            return None
        out[name] = value
    return out


def is_loopback_ip(host: str) -> bool:
    """True only for a loopback IP literal (``localhost`` is refused: a hosts
    file could point it anywhere)."""
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False
