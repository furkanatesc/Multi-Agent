"""Stdio MCP server ``orchestrator`` (``python -m src.orchestra.node.mcp_server``,
or ``python -I mcp_entry.py`` when the CLI runtime starts it for a run).

In run mode (gate URL and key in the environment) the tools are relayed to
the node (``relay.py``) and no ``NodeSettings`` or token are read. Otherwise
(user-scope, standalone) it reads ``NodeSettings`` from the environment
(never printed). stdout belongs to
the MCP protocol: all logging goes to stderr and never carries tool input.
The ``mcp`` package is imported lazily so this module imports without it.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import anyio
import anyio.to_thread
import httpx

from src.orchestra.node.gate_protocol import (
    ENV_GATE_KEY,
    ENV_GATE_URL,
    ENV_MCP_FROM_SERVICE,
    ENV_MCP_PARENT_ID,
    ENV_MCP_PROFILE,
    PLAN_PROFILE,
)
from src.orchestra.node.ports import NodeTransport
from src.orchestra.node.relay import RelayTools, RelayTransport
from src.orchestra.node.settings import ConfigError, load_settings
from src.orchestra.node.tools import (
    OrchestratorTools,
    PlanSink,
    ToolSurface,
    resolve_service,
)

_F = TypeVar("_F", bound=Callable[..., Any])
log = logging.getLogger("orchestra.mcp")


def _default_server_cls() -> Any:
    """The MCP SDK's decorator-style server class: ``MCPServer`` in mcp 2.x,
    ``FastMCP`` in mcp 1.x (same ``tool()``/``run()``/``list_tools()`` API)."""
    try:
        return importlib.import_module("mcp.server.mcpserver").MCPServer
    except ImportError:
        return importlib.import_module("mcp.server.fastmcp").FastMCP


def build_server(tools: ToolSurface, fastmcp_cls: Any = None) -> Any:
    """An MCP server with the orchestrator tools registered (``submit_plan``
    only if `tools` has a plan sink). `fastmcp_cls` is injectable for tests."""
    if fastmcp_cls is None:
        fastmcp_cls = _default_server_cls()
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
            deploy|send), target (edit: path relative to the service
            folder (your working directory), forward slashes; otherwise the
            command exactly as you will run it) and detail, plus risk notes."""
            return await anyio.to_thread.run_sync(tools.submit_plan, steps, risk_notes)

    return server


def _gate_sink(
    url: str, key: str, client: httpx.Client | None = None
) -> PlanSink | None:
    """A sink POSTing the plan to the loopback gate server's ``/plan``; None
    (submit_plan stays hidden) unless the URL is ``http://<loopback IP>``."""
    sink = RelayTransport(url, key, client).plan_sink()
    if sink is None:
        log.error("gate url is not a loopback address; submit_plan disabled")
    return sink


def make_tools(
    transport: NodeTransport | None,
    env: Mapping[str, str],
    cwd: Path,
    gate_client: httpx.Client | None = None,
) -> ToolSurface:
    """The tools for this process.

    - Run mode (``ORCHESTRA_GATE_URL`` and ``ORCHESTRA_GATE_KEY`` set: the
      node started this server for one run): every tool is relayed to the
      node's gate server (:mod:`relay`); `transport` is not used and no node
      settings or token are needed. ``submit_plan`` only in the plan profile.
    - Standalone (user-scope) mode: tools over `transport`; from/parent from
      env, else the service is resolved from `cwd` on the first call; no
      ``submit_plan``."""
    url, key = env.get(ENV_GATE_URL), env.get(ENV_GATE_KEY)
    if url and key:
        relay = RelayTransport(url, key, gate_client)
        if not relay.usable:
            log.error("gate url is not a loopback address; tools disabled")
        return RelayTools(relay, plan=env.get(ENV_MCP_PROFILE) == PLAN_PROFILE)
    if transport is None:
        raise ValueError("standalone mode needs a node transport")
    hub = transport
    from_service: str | Callable[[], str | None] | None = (
        env.get(ENV_MCP_FROM_SERVICE) or None
    )
    if from_service is None:

        def from_service() -> str | None:
            return resolve_service(cwd, hub.services())

    return OrchestratorTools(hub, from_service, env.get(ENV_MCP_PARENT_ID) or None)


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if os.environ.get(ENV_GATE_URL) and os.environ.get(ENV_GATE_KEY):
        tools = make_tools(None, os.environ, Path.cwd())
    else:
        try:
            settings = load_settings()
        except ConfigError as exc:
            log.error("invalid node configuration: %s", exc)
            raise SystemExit(2) from None
        from src.orchestra.node.transport_http import HttpNodeTransport

        tools = make_tools(HttpNodeTransport(settings), os.environ, Path.cwd())
    build_server(tools).run()


if __name__ == "__main__":
    main()
