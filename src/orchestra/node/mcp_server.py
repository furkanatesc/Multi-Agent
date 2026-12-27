"""Stdio MCP server ``orchestrator`` (``python -m src.orchestra.node.mcp_server``).

Reads ``NodeSettings`` from the environment (never printed). stdout belongs to
the MCP protocol: all logging goes to stderr and never carries tool input.
The ``mcp`` package is imported lazily so this module imports without it.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import httpx

from src.orchestra.core.types import PlanStep
from src.orchestra.node.gate_protocol import (
    ENV_GATE_KEY,
    ENV_GATE_URL,
    ENV_MCP_FROM_SERVICE,
    ENV_MCP_PARENT_ID,
    ENV_MCP_PROFILE,
    GATE_KEY_HEADER,
    GATE_PLAN_PATH,
    PLAN_PROFILE,
)
from src.orchestra.node.ports import HubError
from src.orchestra.node.settings import ConfigError, load_settings
from src.orchestra.node.tools import OrchestratorTools, PlanSink, resolve_service
from src.orchestra.node.transport_http import HttpNodeTransport

_F = TypeVar("_F", bound=Callable[..., Any])
log = logging.getLogger("orchestra.mcp")
_LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")


def build_server(tools: OrchestratorTools, fastmcp_cls: Any = None) -> Any:
    """A FastMCP server with the orchestrator tools registered (``submit_plan``
    only if `tools` has a plan sink). `fastmcp_cls` is injectable for tests."""
    if fastmcp_cls is None:
        from mcp.server.fastmcp import FastMCP

        fastmcp_cls = FastMCP
    server = fastmcp_cls("orchestrator")
    tool: Callable[[], Callable[[_F], _F]] = server.tool

    @tool()
    def list_services() -> str:
        """List the services known to the hub, with their node and description."""
        return tools.list_services()

    @tool()
    def ask(service: str, question: str, context: str = "") -> str:
        """Ask another service a question and wait for its answer (up to two
        minutes; otherwise 'pending: <request id>')."""
        return tools.ask(service, question, context)

    @tool()
    def request_change(service: str, task: str, reason: str) -> str:
        """Ask another service to make a code change. Returns the request id."""
        return tools.request_change(service, task, reason)

    @tool()
    def notify(service: str, message: str) -> str:
        """Send another service a one-way notification."""
        return tools.notify(service, message)

    @tool()
    def handoff(service: str, task: str, summary: str) -> str:
        """Hand a task over to another service with a summary of the state."""
        return tools.handoff(service, task, summary)

    @tool()
    def search_memory(query: str, service: str | None = None) -> str:
        """Search the shared project memory, optionally of one service."""
        return tools.search_memory(query, service)

    @tool()
    def record_decision(scope: str, text: str) -> str:
        """Record a lasting decision for a scope."""
        return tools.record_decision(scope, text)

    @tool()
    def propose_contract(parties: list[str], name: str, text: str) -> str:
        """Propose a contract between services; the parties endorse it."""
        return tools.propose_contract(parties, name, text)

    if tools.plan_enabled:

        @tool()
        def submit_plan(steps: list[dict[str, str]], risk_notes: str) -> str:
            """Submit the plan: steps with category (edit|command|restart|
            deploy|send), target and detail, plus risk notes."""
            return tools.submit_plan(steps, risk_notes)

    return server


def _gate_sink(url: str, key: str) -> PlanSink | None:
    host = httpx.URL(url).host
    if host not in _LOOPBACK and not host.startswith("127."):
        log.error("gate url is not loopback; submit_plan disabled")
        return None
    endpoint = url.rstrip("/") + GATE_PLAN_PATH

    def sink(steps: tuple[PlanStep, ...], risk_notes: str) -> None:
        body = {
            "steps": [
                {"category": s.category.value, "target": s.target, "detail": s.detail}
                for s in steps
            ],
            "risk_notes": risk_notes,
        }
        resp = httpx.post(
            endpoint,
            json=body,
            headers={GATE_KEY_HEADER: key},
            timeout=10.0,
            trust_env=False,
        )
        resp.raise_for_status()

    return sink


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(message)s"
    )
    try:
        settings = load_settings()
    except ConfigError as exc:
        log.error("invalid node configuration: %s", exc)
        raise SystemExit(2) from None
    transport = HttpNodeTransport(settings)
    from_service: str | None = os.environ.get(ENV_MCP_FROM_SERVICE) or None
    if from_service is None:
        try:
            from_service = resolve_service(Path.cwd(), transport.services())
        except HubError as exc:
            log.error("service lookup failed: %s", type(exc).__name__)
    if from_service is None:
        log.warning("not a registered service folder; tools will refuse")
    parent_id = os.environ.get(ENV_MCP_PARENT_ID) or None
    sink: PlanSink | None = None
    url = os.environ.get(ENV_GATE_URL)
    key = os.environ.get(ENV_GATE_KEY)
    if url and key and os.environ.get(ENV_MCP_PROFILE) == PLAN_PROFILE:
        sink = _gate_sink(url, key)
    server = build_server(OrchestratorTools(transport, from_service, parent_id, sink))
    server.run()


if __name__ == "__main__":
    main()
