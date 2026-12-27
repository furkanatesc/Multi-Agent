"""Stdio MCP server ``orchestrator`` (``python -m src.orchestra.node.mcp_server``).

Reads ``NodeSettings`` from the environment (never printed). stdout belongs to
the MCP protocol: all logging goes to stderr and never carries tool input.
The ``mcp`` package is imported lazily so this module imports without it.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import anyio
import anyio.to_thread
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
from src.orchestra.node.ports import NodeTransport
from src.orchestra.node.settings import ConfigError, load_settings
from src.orchestra.node.tools import OrchestratorTools, PlanSink, resolve_service
from src.orchestra.node.transport_http import HttpNodeTransport

_F = TypeVar("_F", bound=Callable[..., Any])
log = logging.getLogger("orchestra.mcp")


def build_server(tools: OrchestratorTools, fastmcp_cls: Any = None) -> Any:
    """A FastMCP server with the orchestrator tools registered (``submit_plan``
    only if `tools` has a plan sink). `fastmcp_cls` is injectable for tests."""
    if fastmcp_cls is None:
        from mcp.server.fastmcp import FastMCP

        fastmcp_cls = FastMCP
    server = fastmcp_cls("orchestrator")
    tool: Callable[[], Callable[[_F], _F]] = server.tool

    @tool()
    async def list_services() -> str:
        """List the services known to the hub, with their node and description."""
        return await anyio.to_thread.run_sync(tools.list_services)

    @tool()
    async def ask(service: str, question: str, context: str = "") -> str:
        """Ask another service a question and wait for its answer (up to two
        minutes; otherwise 'pending: <request id>')."""
        return await anyio.to_thread.run_sync(tools.ask, service, question, context)

    @tool()
    async def request_change(service: str, task: str, reason: str) -> str:
        """Ask another service to make a code change. Returns the request id."""
        return await anyio.to_thread.run_sync(
            tools.request_change, service, task, reason
        )

    @tool()
    async def notify(service: str, message: str) -> str:
        """Send another service a one-way notification."""
        return await anyio.to_thread.run_sync(tools.notify, service, message)

    @tool()
    async def handoff(service: str, task: str, summary: str) -> str:
        """Hand a task over to another service with a summary of the state."""
        return await anyio.to_thread.run_sync(tools.handoff, service, task, summary)

    @tool()
    async def search_memory(query: str, service: str | None = None) -> str:
        """Search the shared project memory, optionally of one service."""
        return await anyio.to_thread.run_sync(tools.search_memory, query, service)

    @tool()
    async def record_decision(scope: str, text: str) -> str:
        """Record a lasting decision for a scope."""
        return await anyio.to_thread.run_sync(tools.record_decision, scope, text)

    @tool()
    async def propose_contract(parties: list[str], name: str, text: str) -> str:
        """Propose a contract between services; the parties endorse it."""
        return await anyio.to_thread.run_sync(
            tools.propose_contract, parties, name, text
        )

    if tools.plan_enabled:

        @tool()
        async def submit_plan(steps: list[dict[str, str]], risk_notes: str) -> str:
            """Submit the plan: steps with category (edit|command|restart|
            deploy|send), target and detail, plus risk notes."""
            return await anyio.to_thread.run_sync(tools.submit_plan, steps, risk_notes)

    return server


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _gate_sink(
    url: str, key: str, client: httpx.Client | None = None
) -> PlanSink | None:
    """A sink POSTing the plan to the loopback gate server; None (submit_plan
    stays hidden) if the URL is not loopback."""
    try:
        host = httpx.URL(url).host
    except httpx.InvalidURL:
        host = ""
    if not _is_loopback(host):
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
        headers = {GATE_KEY_HEADER: key}
        if client is not None:
            resp = client.post(endpoint, json=body, headers=headers, timeout=10.0)
        else:
            resp = httpx.post(
                endpoint, json=body, headers=headers, timeout=10.0, trust_env=False
            )
        resp.raise_for_status()

    return sink


def make_tools(
    transport: NodeTransport,
    env: Mapping[str, str],
    cwd: Path,
    gate_client: httpx.Client | None = None,
) -> OrchestratorTools:
    """The tools for this process: from/parent from env (else the service is
    resolved from `cwd` on the first call), ``submit_plan`` only in the plan
    profile with a loopback gate URL and key."""
    from_service: str | Callable[[], str | None] | None = (
        env.get(ENV_MCP_FROM_SERVICE) or None
    )
    if from_service is None:

        def from_service() -> str | None:
            return resolve_service(cwd, transport.services())

    sink: PlanSink | None = None
    url, key = env.get(ENV_GATE_URL), env.get(ENV_GATE_KEY)
    if url and key and env.get(ENV_MCP_PROFILE) == PLAN_PROFILE:
        sink = _gate_sink(url, key, gate_client)
    return OrchestratorTools(
        transport, from_service, env.get(ENV_MCP_PARENT_ID) or None, sink
    )


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = load_settings()
    except ConfigError as exc:
        log.error("invalid node configuration: %s", exc)
        raise SystemExit(2) from None
    tools = make_tools(HttpNodeTransport(settings), os.environ, Path.cwd())
    build_server(tools).run()


if __name__ == "__main__":
    main()
