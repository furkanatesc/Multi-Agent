from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.orchestra.core.types import PlanStep, RequestKind, RequestStatus, StepCategory
from src.orchestra.node.gate_protocol import (
    ENV_GATE_KEY,
    ENV_GATE_URL,
    ENV_MCP_FROM_SERVICE,
    ENV_MCP_PARENT_ID,
    ENV_MCP_PROFILE,
)
from src.orchestra.node.mcp_server import _gate_sink, build_server, make_tools
from src.orchestra.node.models import RequestInfo, RequestView, ServiceInfo
from src.orchestra.node.ports import ORCHESTRATOR_TOOL_NAMES
from src.orchestra.node.tools import OrchestratorTools
from tests.orchestra.node.test_tools import T, svc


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


def test_wrappers_are_coroutines_and_reach_transport() -> None:
    t = T()
    srv = build_server(OrchestratorTools(t, "a", "p9"), FakeFastMCP)
    assert all(inspect.iscoroutinefunction(f) for f in srv.registered.values())
    assert asyncio.run(srv.registered["notify"]("b", "hi")) == "r1 queued"
    assert t.submits[0]["parent"] == "p9"


def test_ask_does_not_block_the_loop() -> None:
    class Slow(T):
        def get_request(self, request_id: str) -> RequestView:
            time.sleep(0.4)
            info = RequestInfo(
                request_id, "a", "b", RequestKind.ASK, RequestStatus.ANSWERED, ""
            )
            return RequestView(info, "ok", "")

    srv = build_server(OrchestratorTools(Slow(), "a"), FakeFastMCP)
    ask = srv.registered["ask"]

    async def both() -> list[str]:
        return list(await asyncio.gather(ask("b", "q1"), ask("b", "q2")))

    t0 = time.monotonic()
    assert asyncio.run(both()) == ["ok", "ok"]
    assert time.monotonic() - t0 < 0.75  # ~one delay, not two


def test_real_fastmcp_tool_list() -> None:
    pytest.importorskip("mcp")
    srv = build_server(OrchestratorTools(T(), "a", None, lambda s, n: None))
    names = {x.name for x in asyncio.run(srv.list_tools())}
    assert names == set(ORCHESTRATOR_TOOL_NAMES)


# -- main wiring: env, exposure gate, wire contract --------------------------------

GATE = "http://127.0.0.1:5555"
PLAN_ENV = {ENV_GATE_URL: GATE, ENV_GATE_KEY: "k-123", ENV_MCP_PROFILE: "plan"}


def _plan_enabled(env: dict[str, str]) -> bool:
    return make_tools(T(), env, Path("C:/a")).plan_enabled


def test_submit_plan_exposure_gate() -> None:
    base = {ENV_MCP_FROM_SERVICE: "a", **PLAN_ENV}
    assert _plan_enabled(base)
    assert not _plan_enabled({k: v for k, v in base.items() if k != ENV_GATE_URL})
    assert not _plan_enabled({k: v for k, v in base.items() if k != ENV_GATE_KEY})
    assert not _plan_enabled({**base, ENV_MCP_PROFILE: "read"})
    assert not _plan_enabled({k: v for k, v in base.items() if k != ENV_MCP_PROFILE})
    assert not _plan_enabled({**base, ENV_GATE_URL: "http://example.com:5555"})
    assert not _plan_enabled({**base, ENV_GATE_URL: "http://127.evil.example:5555"})
    assert not _plan_enabled({**base, ENV_GATE_URL: "http://10.0.0.5:5555"})
    # run mode accepts only loopback IP literals (a hosts file could move localhost)
    assert not _plan_enabled({**base, ENV_GATE_URL: "http://localhost:1"})
    assert _plan_enabled({**base, ENV_GATE_URL: "http://[::1]:1"})


def test_gate_post_wire_contract() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    sink = _gate_sink(GATE + "/", "k-123", client)
    assert sink is not None
    sink((PlanStep(StepCategory.EDIT, "a.py", "why"),), "risky")
    req = seen[0]
    assert req.method == "POST" and req.url.path == "/plan" and not req.url.query
    assert req.headers["X-Orchestra-Gate-Key"] == "k-123"
    assert json.loads(req.content) == {
        "steps": [{"category": "edit", "target": "a.py", "detail": "why"}],
        "risk_notes": "risky",
    }


def test_gate_rejection_surfaces_as_tool_error() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    sink = _gate_sink(GATE, "k", client)
    tools = OrchestratorTools(T(), "a", None, sink)
    out = tools.submit_plan([{"category": "edit", "target": "a"}], "n")
    assert out == "error: plan_failed_HTTPStatusError"


def test_env_from_and_parent() -> None:
    t = T()
    tools = make_tools(
        t, {ENV_MCP_FROM_SERVICE: "a", ENV_MCP_PARENT_ID: "req-7"}, Path("/x")
    )
    tools.notify("b", "hi")
    assert t.submits[0]["f"] == "a" and t.submits[0]["parent"] == "req-7"


def test_cwd_fallback_without_env() -> None:
    class Svcs(T):
        def services(self) -> list[ServiceInfo]:
            return [svc("a", "C:/repos/a"), svc("b", None)]

    t = Svcs()
    tools = make_tools(t, {}, Path("C:/repos/a/sub"))
    assert tools.notify("b", "hi") == "r1 queued"
    assert t.submits[0]["f"] == "a" and t.submits[0]["parent"] is None
    outside = make_tools(Svcs(), {}, Path("C:/elsewhere"))
    assert outside.notify("b", "hi") == "not a registered service folder"
