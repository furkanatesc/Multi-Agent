from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from src.orchestra.node.mcp_server import build_server
from src.orchestra.node.ports import ORCHESTRATOR_TOOL_NAMES
from src.orchestra.node.tools import OrchestratorTools
from tests.orchestra.node.test_tools import T


class FakeFastMCP:
    def __init__(self, name: str) -> None:
        self.name = name
        self.registered: dict[str, Callable[..., Any]] = {}

    def tool(self) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.registered[fn.__name__] = fn
            return fn

        return deco


def test_registers_expected_tools_without_plan() -> None:
    srv = build_server(OrchestratorTools(T(), "a"), FakeFastMCP)
    assert srv.name == "orchestrator"
    assert set(srv.registered) == set(ORCHESTRATOR_TOOL_NAMES) - {"submit_plan"}


def test_plan_tool_only_with_sink() -> None:
    srv = build_server(
        OrchestratorTools(T(), "a", None, lambda s, n: None), FakeFastMCP
    )
    assert set(srv.registered) == set(ORCHESTRATOR_TOOL_NAMES)


def test_call_reaches_transport() -> None:
    t = T()
    srv = build_server(OrchestratorTools(t, "a", "p9"), FakeFastMCP)
    assert srv.registered["notify"]("b", "hi") == "r1 queued"
    assert t.submits[0]["parent"] == "p9"


def test_real_fastmcp_tool_list() -> None:
    pytest.importorskip("mcp")
    import asyncio

    srv = build_server(OrchestratorTools(T(), "a", None, lambda s, n: None))
    names = {x.name for x in asyncio.run(srv.list_tools())}
    assert names == set(ORCHESTRATOR_TOOL_NAMES)
