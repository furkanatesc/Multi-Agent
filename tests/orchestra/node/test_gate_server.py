from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from src.orchestra.core.types import PlanStep, StepCategory
from src.orchestra.node.gate_protocol import (
    ENV_GATE_KEY,
    ENV_GATE_URL,
    ENV_MCP_PROFILE,
    GATE_KEY_HEADER,
    MAX_BODY_BYTES,
    RELAY_TOOL_ARGS,
)
from src.orchestra.node.gate_server import GateServer
from src.orchestra.node.mcp_server import make_tools
from src.orchestra.node.ports import ORCHESTRATOR_TOOL_NAMES, GateVerdict
from src.orchestra.node.relay import RelayTools, RelayTransport
from src.orchestra.node.tools import OrchestratorTools
from tests.orchestra.node.test_tools import T


class PendingGate:
    def __init__(self, pending: bool = False) -> None:
        self.calls: list[str] = []
        self._pending = pending

    @property
    def denials(self) -> list[tuple[str, str]]:
        return []

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        self.calls.append(tool)
        if tool == "Boom":
            raise RuntimeError("secret detail")
        if self._pending:
            return GateVerdict(False, "per_action", "action_approval", 0)
        return GateVerdict(True, "", "none", None)

    def pending(self) -> GateVerdict | None:
        return None


def post(
    srv: GateServer,
    path: str,
    body: object,
    *,
    key: str | None = None,
    raw: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    u = urlsplit(srv.url)
    conn = http.client.HTTPConnection(u.hostname or "", u.port, timeout=5)
    data = raw if raw is not None else json.dumps(body).encode()
    hdrs = {"Content-Type": "application/json", GATE_KEY_HEADER: key or srv.key}
    hdrs.update(headers or {})
    try:
        conn.request("POST", path, body=data, headers=hdrs)
        resp = conn.getresponse()
        text = resp.read()
    finally:
        conn.close()
    return resp.status, json.loads(text) if text else None


def test_key_is_fresh_32_byte_hex_and_url_loopback() -> None:
    with GateServer(PendingGate(), None) as a, GateServer(PendingGate(), None) as b:
        assert len(a.key) == 64 and int(a.key, 16) >= 0
        assert a.key != b.key
        assert a.url.startswith("http://127.0.0.1:")


def test_check_requires_key() -> None:
    gate = PendingGate()
    with GateServer(gate, None) as srv:
        body = {"tool_name": "Read", "tool_input": {}}
        status, doc = post(srv, "/check", body, key="f" * 64)
        assert status == 401 and doc["allow"] is False
        status, doc = post(srv, "/check", body, headers={GATE_KEY_HEADER: ""})
        assert status == 401
        assert gate.calls == []
        status, doc = post(srv, "/check", body)
        assert status == 200 and doc == {"allow": True, "reason": ""}


def test_errors_deny_and_never_echo_input() -> None:
    gate = PendingGate()
    with GateServer(gate, None) as srv:
        status, doc = post(srv, "/check", None, raw=b"{nope")
        assert status == 400 and doc["allow"] is False
        status, doc = post(srv, "/check", [1])
        assert status == 400
        status, doc = post(srv, "/check", {"tool_name": "Boom", "tool_input": {}})
        assert status == 500 and doc["allow"] is False
        assert "secret" not in json.dumps(doc)
        status, doc = post(srv, "/nowhere", {})
        assert status == 404 and doc["allow"] is False


def test_body_size_cap() -> None:
    with GateServer(PendingGate(), None) as srv:
        u = urlsplit(srv.url)
        conn = http.client.HTTPConnection(u.hostname or "", u.port, timeout=5)
        try:
            conn.putrequest("POST", "/check")
            conn.putheader(GATE_KEY_HEADER, srv.key)
            conn.putheader("Content-Length", str(MAX_BODY_BYTES + 1))
            conn.endheaders()
            resp = conn.getresponse()
            assert resp.status == 413
            assert json.loads(resp.read())["allow"] is False
        finally:
            conn.close()


def test_get_is_refused() -> None:
    with GateServer(PendingGate(), None) as srv:
        u = urlsplit(srv.url)
        conn = http.client.HTTPConnection(u.hostname or "", u.port, timeout=5)
        try:
            conn.request("GET", "/check", headers={GATE_KEY_HEADER: srv.key})
            assert conn.getresponse().status == 405
        finally:
            conn.close()


def test_pending_verdict_notifies() -> None:
    hits: list[int] = []
    with GateServer(
        PendingGate(pending=True), None, on_pending=lambda: hits.append(1)
    ) as srv:
        status, doc = post(srv, "/check", {"tool_name": "Bash", "tool_input": {}})
    assert status == 200 and doc["allow"] is False and hits == [1]


def test_shutdown_joins_thread() -> None:
    before = threading.active_count()
    srv = GateServer(PendingGate(), None)
    srv.start()
    srv.close()
    srv.close()  # idempotent
    assert threading.active_count() == before


# -- /plan -------------------------------------------------------------------


def test_plan_is_captured_only_in_plan_mode(tmp_path: Path) -> None:
    body = {
        "steps": [{"category": "edit", "target": "a.py", "detail": "why"}],
        "risk_notes": "risky",
    }
    with GateServer(PendingGate(), None, plan=True, cwd=tmp_path) as srv:
        assert post(srv, "/plan", body) == (200, {"ok": True})
        assert srv.plan() == ((PlanStep(StepCategory.EDIT, "a.py", "why"),), "risky")
        bad = {"steps": [{"category": "nuke", "target": "x"}], "risk_notes": ""}
        status, doc = post(srv, "/plan", bad)
        assert status == 422 and doc["error"] == "unknown_category"
        assert post(srv, "/plan", {"steps": "x", "risk_notes": ""})[0] == 400
    with GateServer(PendingGate(), None) as srv:
        status, doc = post(srv, "/plan", body)
        assert status == 403 and srv.plan() is None
    with GateServer(PendingGate(), None, plan=True) as srv:  # no cwd: closed
        status, doc = post(srv, "/plan", body)
        assert status == 403 and srv.plan() is None


def test_plan_targets_are_normalised_against_cwd(tmp_path: Path) -> None:
    body = {
        "steps": [
            {"category": "edit", "target": str(tmp_path / "src" / "x.py")},
            {"category": "command", "target": "  pytest   -q\ttests "},
        ],
        "risk_notes": "",
    }
    with GateServer(PendingGate(), None, plan=True, cwd=tmp_path) as srv:
        assert post(srv, "/plan", body) == (200, {"ok": True})
        assert srv.plan() == (
            (
                PlanStep(StepCategory.EDIT, "src/x.py", ""),
                PlanStep(StepCategory.COMMAND, "pytest -q tests", ""),
            ),
            "",
        )


@pytest.mark.parametrize(
    ("step", "code"),
    [
        ({"category": "edit", "target": "../other/x.py"}, "target_outside_service: 1"),
        (
            {"category": "edit", "target": "\\\\srv\\share\\x"},
            "target_outside_service: 1",
        ),
        ({"category": "edit", "target": "src/NUL.txt"}, "target_outside_service: 1"),
        ({"category": "edit", "target": "a\x1b.py"}, "target_outside_service: 1"),
        ({"category": "edit", "target": ".git/hooks/pre-commit"}, "protected_path: 1"),
        (
            {"category": "restart", "target": "svc\u200brestart"},
            "unsafe_command_chars: 1",
        ),
    ],
)
def test_plan_with_an_unauthorisable_target_is_refused(
    tmp_path: Path, step: dict[str, str], code: str
) -> None:
    ok = {"category": "edit", "target": "a.py"}
    body = {"steps": [ok, step], "risk_notes": ""}
    with GateServer(PendingGate(), None, plan=True, cwd=tmp_path) as srv:
        status, doc = post(srv, "/plan", body)
        assert (status, doc["error"]) == (422, code)
        assert srv.plan() is None
        relay = RelayTools(RelayTransport(srv.url, srv.key), plan=True)
        assert relay.submit_plan([ok, step], "") == f"error: {code}"


# -- /tool and the relay ---------------------------------------------------------


def test_tool_runs_on_server_side_tools_with_fixed_identity() -> None:
    t = T()
    tools = OrchestratorTools(t, "svc-b", "req-9")
    with GateServer(PendingGate(), tools) as srv:
        status, doc = post(
            srv,
            "/tool",
            {"tool": "notify", "args": {"service": "a", "message": "hi"}},
        )
        assert status == 200 and doc == {"result": "r1 queued"}
    assert t.submits[0]["f"] == "svc-b" and t.submits[0]["parent"] == "req-9"


@pytest.mark.parametrize(
    "body",
    [
        {"tool": "submit_plan", "args": {}},
        {"tool": "complete", "args": {}},
        {"tool": "notify", "args": {"service": "a"}},
        {"tool": "notify", "args": {"service": "a", "message": 3}},
        {"tool": "notify", "args": {"service": "a", "message": "m", "from": "x"}},
        {
            "tool": "propose_contract",
            "args": {"parties": "a", "name": "n", "text": "t"},
        },
        {"tool": "notify", "args": []},
        {"args": {}},
    ],
)
def test_tool_refuses_bad_calls(body: dict[str, object]) -> None:
    t = T()
    with GateServer(PendingGate(), OrchestratorTools(t, "svc-b", "r")) as srv:
        status, doc = post(srv, "/tool", body)
    assert status == 400 and doc["error"] == "bad_tool_call"
    assert t.submits == []


def test_tool_without_tools_is_refused() -> None:
    with GateServer(PendingGate(), None) as srv:
        status, _ = post(srv, "/tool", {"tool": "list_services", "args": {}})
    assert status == 403


def test_relay_names_match_orchestrator_tools() -> None:
    assert set(RELAY_TOOL_ARGS) == set(ORCHESTRATOR_TOOL_NAMES) - {"submit_plan"}


def test_relay_tools_round_trip(tmp_path: Path) -> None:
    t = T()
    with GateServer(
        PendingGate(), OrchestratorTools(t, "svc-b", "req-1"), plan=True, cwd=tmp_path
    ) as srv:
        relay = RelayTools(RelayTransport(srv.url, srv.key), plan=True)
        assert relay.plan_enabled
        assert relay.notify("a", "hello") == "r1 queued"
        assert "a (n1)" in relay.list_services()
        assert relay.search_memory("q", None)
        out = relay.submit_plan([{"category": "edit", "target": "a.py"}], "n")
        assert out == "plan submitted (1 steps)"
        assert srv.plan() == ((PlanStep(StepCategory.EDIT, "a.py", ""),), "n")
        assert relay.notify("zzz", "x") == "error: unknown_service"
    assert t.submits[0]["f"] == "svc-b"


def test_relay_errors_are_codes() -> None:
    with GateServer(PendingGate(), None) as srv:
        wrong = RelayTools(RelayTransport(srv.url, "0" * 64), plan=False)
        assert wrong.notify("a", "x") == "error: relay_401"
        assert wrong.submit_plan([], "") == "error: plan_not_available"
    far = RelayTools(RelayTransport("http://10.1.1.1:9", "k"), plan=True)
    assert not far.plan_enabled
    assert far.notify("a", "x") == "error: gate_url_invalid"
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="x"))
    )
    odd = RelayTools(RelayTransport("http://127.0.0.1:9", "k", client), plan=False)
    assert odd.notify("a", "x") == "error: relay_bad_response"


def test_make_tools_relay_mode_needs_no_transport() -> None:
    env = {
        ENV_GATE_URL: "http://127.0.0.1:9",
        ENV_GATE_KEY: "k",
        ENV_MCP_PROFILE: "plan",
    }
    tools = make_tools(None, env, Path("C:/a"))
    assert isinstance(tools, RelayTools) and tools.plan_enabled
    read = make_tools(None, {**env, ENV_MCP_PROFILE: "read"}, Path("C:/a"))
    assert isinstance(read, RelayTools) and not read.plan_enabled


def test_make_tools_standalone_needs_transport() -> None:
    with pytest.raises(ValueError):
        make_tools(None, {}, Path("C:/a"))


# -- fix round 1 ------------------------------------------------------------------


def test_preflight_probe_is_denied_without_the_gate() -> None:
    gate = PendingGate(pending=True)
    hits: list[int] = []
    with GateServer(gate, None, on_pending=lambda: hits.append(1)) as srv:
        body = {"tool_name": "X", "tool_input": {}, "tool_use_id": srv.preflight_id}
        status, doc = post(srv, "/check", body)
        assert status == 200 and doc == {"allow": False, "reason": "preflight"}
        assert srv.check_records() == [] and srv.checked_ids() == set()
    assert gate.calls == [] and hits == []


def test_check_records_keep_ids_and_tools() -> None:
    with GateServer(PendingGate(), None) as srv:
        post(srv, "/check", {"tool_name": "Read", "tool_input": {}, "tool_use_id": "a"})
        post(srv, "/check", {"tool_name": "Bash", "tool_input": {}})
        assert srv.check_records() == [("a", "Read"), ("", "Bash")]


class SlowTools(OrchestratorTools):
    def __init__(self) -> None:
        super().__init__(T(), "svc-b", "r")
        self.started = threading.Event()
        self.release = threading.Event()

    def list_services(self) -> str:
        self.started.set()
        self.release.wait(5)
        return "done"


def test_close_waits_for_in_flight_and_refuses_new_tool_calls() -> None:
    import time

    tools = SlowTools()
    srv = GateServer(PendingGate(), tools)
    srv.start()
    out: list[tuple[int, Any]] = []
    t = threading.Thread(
        target=lambda: out.append(
            post(srv, "/tool", {"tool": "list_services", "args": {}})
        )
    )
    t.start()
    assert tools.started.wait(5)
    threading.Timer(0.3, tools.release.set).start()
    t0 = time.monotonic()
    srv.close()
    assert time.monotonic() - t0 < 3  # waited for the handler (≤ 2 s)
    t.join(5)
    assert out == [(200, {"result": "done"})]


def test_tool_refused_once_closing() -> None:
    srv = GateServer(PendingGate(), OrchestratorTools(T(), "svc-b", "r"))
    srv.start()
    srv._closing = True  # the state close() sets first
    try:
        status, doc = post(srv, "/tool", {"tool": "list_services", "args": {}})
    finally:
        srv.close()
    assert status == 503 and doc["error"] == "closing"


def test_close_wait_is_bounded() -> None:
    import time

    tools = SlowTools()
    srv = GateServer(PendingGate(), tools)
    srv.start()
    t = threading.Thread(
        target=lambda: post(srv, "/tool", {"tool": "list_services", "args": {}}),
        daemon=True,
    )
    t.start()
    assert tools.started.wait(5)
    t0 = time.monotonic()
    srv.close()
    took = time.monotonic() - t0
    tools.release.set()
    t.join(5)
    assert 1.5 < took < 4


# -- sealing (the runtime is stopping the run) ------------------------------------


def test_sealed_server_denies_every_check_without_asking_the_gate() -> None:
    gate = PendingGate()
    with GateServer(gate, None) as srv:
        body = {"tool_name": "Read", "tool_input": {}, "tool_use_id": "t1"}
        assert post(srv, "/check", body) == (200, {"allow": True, "reason": ""})
        assert srv.allowed_ids() == {"t1"}
        srv.seal()
        late = {"tool_name": "Bash", "tool_input": {}, "tool_use_id": "t2"}
        status, doc = post(srv, "/check", late)
        assert status == 200 and doc == {"allow": False, "reason": "run_interrupted"}
        assert gate.calls == ["Read"]  # never asked after the seal
        assert srv.interrupted_checks() == ("Bash",)
        assert srv.allowed_ids() == {"t1"}
        assert "t2" in srv.checked_ids()


def test_allow_decided_while_sealing_is_turned_into_a_denial() -> None:
    entered, release = threading.Event(), threading.Event()

    class SlowGate(PendingGate):
        def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
            entered.set()
            release.wait(5)
            return super().check(tool, tool_input)

    with GateServer(SlowGate(), None) as srv:
        got: list[tuple[int, Any]] = []
        body = {"tool_name": "Edit", "tool_input": {}, "tool_use_id": "t1"}
        worker = threading.Thread(target=lambda: got.append(post(srv, "/check", body)))
        worker.start()
        assert entered.wait(5)
        srv.seal()  # the interrupt lands while the gate is still deciding
        release.set()
        worker.join(10)
        assert got == [(200, {"allow": False, "reason": "run_interrupted"})]
        assert srv.interrupted_checks() == ("Edit",)
        assert srv.allowed_ids() == set()


def test_denial_decided_while_sealing_keeps_its_reason() -> None:
    """A pending denial (the very check that makes the runtime interrupt)
    keeps its own reason; only allows are overridden."""
    entered, release = threading.Event(), threading.Event()

    class SlowPending(PendingGate):
        def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
            entered.set()
            release.wait(5)
            return super().check(tool, tool_input)

    with GateServer(SlowPending(pending=True), None) as srv:
        got: list[tuple[int, Any]] = []
        body = {"tool_name": "Bash", "tool_input": {}}
        worker = threading.Thread(target=lambda: got.append(post(srv, "/check", body)))
        worker.start()
        assert entered.wait(5)
        srv.seal()
        release.set()
        worker.join(10)
        assert got == [(200, {"allow": False, "reason": "per_action"})]
        assert srv.interrupted_checks() == ()
