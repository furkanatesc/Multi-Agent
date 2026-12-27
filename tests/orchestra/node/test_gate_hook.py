from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.orchestra.node import gate_hook
from src.orchestra.node.gate_protocol import ENV_GATE_KEY, ENV_GATE_URL
from src.orchestra.node.gate_server import GateServer
from src.orchestra.node.ports import GateVerdict

HOOK_IN = {
    "session_id": "s",
    "hook_event_name": "PreToolUse",
    "tool_name": "Read",
    "tool_input": {"file_path": "a.py"},
    "tool_use_id": "toolu_1",
}


class FakeGate:
    def __init__(self, allow: bool = True, reason: str = "") -> None:
        self.allow = allow
        self.reason = reason
        self.calls: list[tuple[str, Mapping[str, object]]] = []

    @property
    def denials(self) -> list[tuple[str, str]]:
        return []

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        self.calls.append((tool, tool_input))
        return GateVerdict(self.allow, self.reason, "none", None)

    def pending(self) -> GateVerdict | None:
        return None


def run_hook(
    env: Mapping[str, str], stdin: str = json.dumps(HOOK_IN), timeout: float = 5.0
) -> tuple[int, dict[str, object] | None, str]:
    out, err = io.BytesIO(), io.BytesIO()
    code = gate_hook.main(
        stdin=io.BytesIO(stdin.encode("utf-8")),
        stdout=out,
        stderr=err,
        env=env,
        timeout=timeout,
    )
    text = out.getvalue().decode("utf-8")
    return code, (json.loads(text) if text.strip() else None), err.getvalue().decode()


def _deny_reason(doc: dict[str, object] | None) -> str:
    assert doc is not None
    hso = doc["hookSpecificOutput"]
    assert isinstance(hso, dict)
    assert hso["hookEventName"] == "PreToolUse"
    assert hso["permissionDecision"] == "deny"
    reason = hso["permissionDecisionReason"]
    assert isinstance(reason, str) and reason
    return reason


@pytest.fixture
def allow_server() -> Iterator[tuple[GateServer, FakeGate]]:
    gate = FakeGate()
    with GateServer(gate, None) as srv:
        yield srv, gate


def test_allow_prints_allow_json_and_exits_0(
    allow_server: tuple[GateServer, FakeGate],
) -> None:
    srv, gate = allow_server
    code, doc, _ = run_hook({ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key})
    assert code == 0
    assert doc == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
        }
    }
    assert gate.calls == [("Read", {"file_path": "a.py"})]
    assert srv.checked_ids() == {"toolu_1"}


def test_deny_exits_2_with_reason() -> None:
    gate = FakeGate(allow=False, reason="outside_cwd")
    with GateServer(gate, None) as srv:
        code, doc, err = run_hook({ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key})
    assert code == 2
    assert _deny_reason(doc) == "outside_cwd"
    assert "outside_cwd" in err


def test_wrong_key_is_denied(allow_server: tuple[GateServer, FakeGate]) -> None:
    srv, gate = allow_server
    code, doc, _ = run_hook({ENV_GATE_URL: srv.url, ENV_GATE_KEY: "0" * 64})
    assert code == 2 and _deny_reason(doc)
    assert gate.calls == []


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


class _Garbage(BaseHTTPRequestHandler):
    body = b"not json"
    status = 200

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def _serve(handler: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _stop(srv: ThreadingHTTPServer) -> None:
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"not json", 200),
        (b"[1, 2]", 200),
        (b'{"allow": "yes", "reason": ""}', 200),
        (b'{"allow": true}', 200),
        (b'{"allow": true, "reason": ""}', 500),
    ],
)
def test_cli_hook_denies_on_gate_error_garbage(body: bytes, status: int) -> None:
    handler = type("H", (_Garbage,), {"body": body, "status": status})
    srv, url = _serve(handler)
    try:
        code, doc, _ = run_hook({ENV_GATE_URL: url, ENV_GATE_KEY: "k" * 64})
    finally:
        _stop(srv)
    assert code == 2 and _deny_reason(doc)


def test_cli_hook_denies_on_gate_error() -> None:
    """No env, server down, garbage response, timeout → exit 2 (Review Focus)."""
    key = "k" * 64
    # no env
    for env in ({}, {ENV_GATE_URL: "http://127.0.0.1:1"}, {ENV_GATE_KEY: key}):
        code, doc, _ = run_hook(env)
        assert code == 2 and _deny_reason(doc)
    # server down
    url = f"http://127.0.0.1:{_closed_port()}"
    code, doc, _ = run_hook({ENV_GATE_URL: url, ENV_GATE_KEY: key})
    assert code == 2 and _deny_reason(doc)
    # garbage response
    srv, url = _serve(_Garbage)
    try:
        code, doc, _ = run_hook({ENV_GATE_URL: url, ENV_GATE_KEY: key})
    finally:
        _stop(srv)
    assert code == 2 and _deny_reason(doc)
    # timeout
    release = threading.Event()

    class Slow(_Garbage):
        def do_POST(self) -> None:  # noqa: N802
            release.wait(5)
            super().do_POST()

    srv, url = _serve(Slow)
    try:
        code, doc, _ = run_hook({ENV_GATE_URL: url, ENV_GATE_KEY: key}, timeout=0.3)
    finally:
        release.set()
        _stop(srv)
    assert code == 2 and _deny_reason(doc) == "gate_timeout"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:80",
        "http://localhost:5000",
        "http://10.0.0.5:5000",
        "https://127.0.0.1:5000",
        "http://127.0.0.1:5000/x",
        "http://user:pw@127.0.0.1:5000",
        "not a url",
    ],
)
def test_non_loopback_or_odd_url_is_denied(url: str) -> None:
    code, doc, _ = run_hook({ENV_GATE_URL: url, ENV_GATE_KEY: "k" * 64})
    assert code == 2 and _deny_reason(doc) == "gate_url_invalid"


@pytest.mark.parametrize(
    "stdin", ["", "not json", "[]", '{"tool_input": {}}', '{"tool_name": 3}']
)
def test_bad_hook_input_is_denied(
    allow_server: tuple[GateServer, FakeGate], stdin: str
) -> None:
    srv, gate = allow_server
    code, doc, _ = run_hook({ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key}, stdin)
    assert code == 2 and _deny_reason(doc)
    assert gate.calls == []


def test_non_object_tool_input_is_denied(
    allow_server: tuple[GateServer, FakeGate],
) -> None:
    srv, gate = allow_server
    stdin = json.dumps({"tool_name": "Read", "tool_input": "a.py"})
    code, doc, _ = run_hook({ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key}, stdin)
    assert code == 2 and _deny_reason(doc)
    assert gate.calls == []


def test_runs_as_isolated_script(allow_server: tuple[GateServer, FakeGate]) -> None:
    """The real hook command: ``python -I <abs path>``, no PYTHONPATH."""
    srv, gate = allow_server
    script = str(Path(gate_hook.__file__).resolve())
    env = {ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key}
    import os

    for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP"):
        if k in os.environ:
            env[k] = os.environ[k]
    proc = subprocess.run(
        [sys.executable, "-I", script],
        input=json.dumps(HOOK_IN).encode(),
        capture_output=True,
        env=env,
        cwd=str(Path(script).anchor),
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == (
        "allow"
    )
    assert gate.calls == [("Read", {"file_path": "a.py"})]


TURKISH = "şema Ş ğ İ ı"


def test_turkish_tool_input_reaches_gate_exactly(
    allow_server: tuple[GateServer, FakeGate],
) -> None:
    srv, gate = allow_server
    raw = json.dumps(
        {"tool_name": "Read", "tool_input": {"file_path": TURKISH}},
        ensure_ascii=False,
    )
    code, _, _ = run_hook({ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key}, raw)
    assert code == 0
    assert gate.calls == [("Read", {"file_path": TURKISH})]


def test_non_utf8_stdin_is_denied(allow_server: tuple[GateServer, FakeGate]) -> None:
    srv, gate = allow_server
    out, err = io.BytesIO(), io.BytesIO()
    code = gate_hook.main(
        stdin=io.BytesIO(b'{"tool_name": "Read", "tool_input": {"x": "\xff"}}'),
        stdout=out,
        stderr=err,
        env={ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key},
    )
    assert code == 2 and gate.calls == []


def test_isolated_script_reads_utf8_whatever_the_locale(
    allow_server: tuple[GateServer, FakeGate],
) -> None:
    """Raw UTF-8 on stdin of ``python -I`` (locale code page streams)."""
    import os

    srv, gate = allow_server
    script = str(Path(gate_hook.__file__).resolve())
    env = {ENV_GATE_URL: srv.url, ENV_GATE_KEY: srv.key, "PYTHONIOENCODING": "cp1254"}
    for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP"):
        if k in os.environ:
            env[k] = os.environ[k]
    payload = json.dumps(
        {"tool_name": "Read", "tool_input": {"file_path": TURKISH}, "tool_use_id": "t"},
        ensure_ascii=False,
    ).encode("utf-8")
    proc = subprocess.run(
        [sys.executable, "-I", script],
        input=payload,
        capture_output=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert gate.calls == [("Read", {"file_path": TURKISH})]
