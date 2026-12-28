"""PreToolUse command hook of the CLI runtime: asks the run's loopback gate
server about every tool call.

Run as ``<python> -I <absolute path of this file>`` (the ``--settings`` JSON
of the run registers it with matcher ``*``). Reads the hook JSON
(``tool_name``, ``tool_input``, ``tool_use_id``) from stdin and POSTs it to
``ORCHESTRA_GATE_URL`` + ``/check`` with ``ORCHESTRA_GATE_KEY``.

- allow → prints the allow decision, exit 0;
- deny → prints the deny decision with ``permissionDecisionReason`` (and the
  reason on stderr, which Claude Code shows the model on exit 2), exit 2;
- **anything else** (missing env, a gate URL that is not an ``http://``
  loopback IP with no path, bad hook input, a connection error, a non-200 or
  non-JSON or unexpected answer, the 5 s total timeout, any exception) →
  deny, exit 2.

stdout carries only the decision JSON. Only the stdlib is imported at module
level; ``http.client`` is used directly, so no proxy from the environment ever
sees the key.
"""

from __future__ import annotations

if __name__ == "__main__":
    # First statements of the script, before any other import: the runtime
    # interrupts the whole process group (CTRL_BREAK / SIGINT), possibly
    # while this hook is starting or deciding. A hook killed by it would exit
    # with a code other than 2, which Claude Code treats as a non-blocking
    # error (the tool call would run ungated). So the hook ignores both and
    # always finishes (within 5 s). On POSIX the hook command also execs the
    # interpreter with SIGINT already ignored (``cli_config.hook_command``).
    import signal as _signal

    for _name in ("SIGINT", "SIGBREAK"):
        _sig = getattr(_signal, _name, None)
        if _sig is not None:
            _signal.signal(_sig, _signal.SIG_IGN)

import http.client
import json
import os
import sys
import threading
from collections.abc import Mapping
from typing import IO, Any
from urllib.parse import urlsplit

_HOOK_EVENT = "PreToolUse"


def _decision(allow: bool, reason: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "hookEventName": _HOOK_EVENT,
        "permissionDecision": "allow" if allow else "deny",
    }
    if not allow:
        out["permissionDecisionReason"] = reason
    return {"hookSpecificOutput": out}


class _Deny(Exception):  # noqa: N818
    pass


def _gate_target(url: str) -> tuple[str, int]:
    from src.orchestra.node.gate_protocol import is_loopback_ip

    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise _Deny("gate_url_invalid") from None
    if (
        parts.scheme != "http"
        or port is None
        or not is_loopback_ip(host)
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.username is not None
        or parts.password is not None
    ):
        raise _Deny("gate_url_invalid")
    return host, port


def _ask_gate(
    host: str, port: int, key: str, body: bytes, timeout: float
) -> tuple[bool, str]:
    from src.orchestra.node.gate_protocol import GATE_CHECK_PATH, GATE_KEY_HEADER

    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(
            "POST",
            GATE_CHECK_PATH,
            body=body,
            headers={"Content-Type": "application/json", GATE_KEY_HEADER: key},
        )
        resp = conn.getresponse()
        data = resp.read(64 * 1024)
        status = resp.status
    finally:
        conn.close()
    if status != 200:
        raise _Deny(f"gate_status_{status}")
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise _Deny("gate_bad_response")
    allow, reason = doc.get("allow"), doc.get("reason")
    if not isinstance(allow, bool) or not isinstance(reason, str):
        raise _Deny("gate_bad_response")
    return allow, reason


def _decide(
    stdin_bytes: bytes, env: Mapping[str, str], timeout: float
) -> tuple[bool, str]:
    from src.orchestra.node.gate_protocol import ENV_GATE_KEY, ENV_GATE_URL

    try:
        stdin_text = stdin_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise _Deny("hook_input_invalid") from None

    url, key = env.get(ENV_GATE_URL, ""), env.get(ENV_GATE_KEY, "")
    if not url or not key:
        raise _Deny("gate_env_missing")
    host, port = _gate_target(url)
    try:
        event = json.loads(stdin_text)
    except ValueError:
        raise _Deny("hook_input_invalid") from None
    if not isinstance(event, dict):
        raise _Deny("hook_input_invalid")
    tool, tool_input = event.get("tool_name"), event.get("tool_input")
    if not isinstance(tool, str) or not tool or not isinstance(tool_input, dict):
        raise _Deny("hook_input_invalid")
    body: dict[str, Any] = {"tool_name": tool, "tool_input": tool_input}
    use_id = event.get("tool_use_id")
    if isinstance(use_id, str):
        body["tool_use_id"] = use_id
    return _ask_gate(host, port, key, json.dumps(body).encode("utf-8"), timeout)


def main(
    *,
    stdin: IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
    stderr: IO[bytes] | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> int:
    """0 on allow, 2 on deny (every failure is a deny).

    Byte streams on purpose: the hook input is UTF-8 JSON, and under
    ``python -I`` the text streams use the locale code page (cp1254 on a
    Turkish Windows; ``PYTHONUTF8`` is ignored), which would garble or reject
    Turkish tool input."""
    out = stdout if stdout is not None else sys.stdout.buffer
    err = stderr if stderr is not None else sys.stderr.buffer
    if timeout is None:
        from src.orchestra.node.gate_protocol import HOOK_TIMEOUT_SECONDS

        timeout = HOOK_TIMEOUT_SECONDS
    answer: list[tuple[bool, str]] = []

    def work() -> None:
        try:
            src = stdin if stdin is not None else sys.stdin.buffer
            answer.append(
                _decide(src.read(), env if env is not None else os.environ, timeout)
            )
        except _Deny as deny:
            answer.append((False, str(deny)))
        except TimeoutError:
            answer.append((False, "gate_timeout"))
        except Exception as exc:  # noqa: BLE001 - fail closed; class name only
            answer.append((False, f"gate_error:{type(exc).__name__}"))

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout)
    allow, reason = answer[0] if answer else (False, "gate_timeout")
    if not allow and not reason:
        reason = "denied"
    try:
        out.write((json.dumps(_decision(allow, reason)) + "\n").encode("utf-8"))
        out.flush()
        if not allow:
            err.write(f"orchestra gate denied: {reason}\n".encode("utf-8"))
            err.flush()
    except Exception:  # noqa: BLE001 - a broken pipe must still deny
        return 2
    return 0 if allow else 2


if __name__ == "__main__":
    # Run as a script with ``python -I``: put the repository root (three
    # levels above ``src/orchestra/node``) on sys.path; no PYTHONPATH needed.
    # SIGINT / SIGBREAK are already ignored (top of the file).
    try:
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        code = main()
    except BaseException:  # noqa: BLE001 - never exit 0 by accident
        code = 2
    sys.exit(code)
