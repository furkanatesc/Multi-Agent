"""The loopback gate server of one CLI run (wire contract: ``gate_protocol``).

``ThreadingHTTPServer`` on ``127.0.0.1:0`` with a fresh 32-byte hex key,
compared with ``hmac.compare_digest``. Endpoints:

- ``/check``: the PreToolUse hook → ``gate.check`` → ``{allow, reason}``;
  the ``tool_use_id`` of every checked call is remembered so the runtime can
  tell a tool result the gate never saw (a broken hook) and fail closed;
- ``/plan``: ``submit_plan`` (plan profile only) → the captured plan;
- ``/tool``: the stdio MCP server's relay → the run's own
  ``OrchestratorTools`` (sender and parent fixed by the node: ruling R8).

Fails closed: a missing or wrong key, a body over ``MAX_BODY_BYTES``, bad
JSON, an unknown path or any exception answers a non-200 status with
``{"error", "allow": false, "reason"}``. Nothing is logged: not bodies, not
tool inputs, not the request line.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from src.orchestra.core.types import PlanStep
from src.orchestra.node.gate_protocol import (
    GATE_CHECK_PATH,
    GATE_KEY_HEADER,
    GATE_PLAN_PATH,
    GATE_TOOL_PATH,
    MAX_BODY_BYTES,
    relay_args,
)
from src.orchestra.node.ports import GatePort
from src.orchestra.node.tools import OrchestratorTools, parse_plan

_SOCKET_TIMEOUT = 15.0
_MAX_TOOL_USE_ID = 200


class _Reject(Exception):  # noqa: N818
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class GateServer:
    """One run's gate endpoint. Use as a context manager (or ``start`` /
    ``close``); ``close`` shuts the server down and joins its thread."""

    def __init__(
        self,
        gate: GatePort,
        tools: OrchestratorTools | None,
        *,
        plan: bool = False,
        on_pending: Callable[[], None] | None = None,
    ) -> None:
        self._gate = gate
        self._tools = tools
        self._plan_enabled = plan
        self._on_pending = on_pending
        self.key = secrets.token_hex(32)
        self._lock = threading.Lock()
        self._plan: tuple[tuple[PlanStep, ...], str] | None = None
        self._checked: set[str] = set()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle ----------------------------------------------------------------

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("gate server not started")
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> None:
        if self._server is not None:
            return
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="orchestra-gate-server",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        server, thread = self._server, self._thread
        if server is None:
            return
        try:
            server.shutdown()
        finally:
            server.server_close()
            if thread is not None:
                thread.join(timeout=10)
            self._thread = None

    def __enter__(self) -> GateServer:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- results ------------------------------------------------------------------

    def plan(self) -> tuple[tuple[PlanStep, ...], str] | None:
        """The last plan submitted (steps, risk notes), or None."""
        with self._lock:
            return self._plan

    def checked_ids(self) -> set[str]:
        with self._lock:
            return set(self._checked)

    # -- handling (called on handler threads) -------------------------------------

    def key_ok(self, presented: str | None) -> bool:
        if not presented:
            return False
        return hmac.compare_digest(
            presented.encode("utf-8", "replace"), self.key.encode("ascii")
        )

    def dispatch(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        if path == GATE_CHECK_PATH:
            return self._check(body)
        if path == GATE_PLAN_PATH:
            return self._submit_plan(body)
        if path == GATE_TOOL_PATH:
            return self._tool(body)
        raise _Reject(404, "unknown_path")

    def _check(self, body: Mapping[str, Any]) -> dict[str, Any]:
        tool, tool_input = body.get("tool_name"), body.get("tool_input")
        if not isinstance(tool, str) or not isinstance(tool_input, dict):
            raise _Reject(400, "bad_input")
        use_id = body.get("tool_use_id")
        if isinstance(use_id, str) and 0 < len(use_id) <= _MAX_TOOL_USE_ID:
            with self._lock:
                self._checked.add(use_id)
        verdict = self._gate.check(tool, tool_input)
        if verdict.pending != "none" and self._on_pending is not None:
            self._on_pending()
        allow = verdict.allow is True
        return {"allow": allow, "reason": str(verdict.reason)}

    def _submit_plan(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if not self._plan_enabled:
            raise _Reject(403, "plan_not_available")
        steps, notes = body.get("steps"), body.get("risk_notes")
        if (
            not isinstance(steps, list)
            or not all(isinstance(s, dict) for s in steps)
            or not isinstance(notes, str)
        ):
            raise _Reject(400, "bad_plan")
        parsed = parse_plan(steps, notes)
        if isinstance(parsed, str):
            raise _Reject(422, parsed.removeprefix("error: "))
        with self._lock:
            self._plan = (parsed, notes)
        return {"ok": True}

    def _tool(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if self._tools is None:
            raise _Reject(403, "tools_not_available")
        name = body.get("tool")
        args = relay_args(name, body.get("args")) if isinstance(name, str) else None
        if args is None or not isinstance(name, str):
            raise _Reject(400, "bad_tool_call")
        result = getattr(self._tools, name)(**args)
        if not isinstance(result, str):
            raise _Reject(500, "bad_tool_result")
        return {"result": result}


def _handler(owner: GateServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = _SOCKET_TIMEOUT
        server_version = "orchestra-gate"
        sys_version = ""

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            try:
                if not owner.key_ok(self.headers.get(GATE_KEY_HEADER)):
                    raise _Reject(401, "bad_key")
                self._reply(200, owner.dispatch(self.path, self._body()))
            except _Reject as rej:
                self._error(rej.status, rej.code)
            except Exception:  # noqa: BLE001 - fail closed, never echo content
                self._error(500, "gate_server_error")

        def do_GET(self) -> None:  # noqa: N802
            self._error(405, "method_not_allowed")

        do_PUT = do_DELETE = do_PATCH = do_HEAD = do_GET  # noqa: N815

        def _body(self) -> Mapping[str, Any]:
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else -1
            except ValueError:
                length = -1
            if length < 0:
                raise _Reject(411, "length_required")
            if length > MAX_BODY_BYTES:
                self.close_connection = True
                raise _Reject(413, "too_large")
            data = self.rfile.read(length)
            if len(data) != length:
                raise _Reject(400, "short_body")
            try:
                doc = json.loads(data)
            except (ValueError, UnicodeDecodeError):
                raise _Reject(400, "bad_json") from None
            if not isinstance(doc, dict):
                raise _Reject(400, "bad_json")
            return doc

        def _error(self, status: int, code: str) -> None:
            self._reply(status, {"error": code, "allow": False, "reason": code})

        def _reply(self, status: int, doc: Mapping[str, Any]) -> None:
            data = json.dumps(doc).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # never log (request lines, bodies, tool inputs)

    return Handler
