"""Observe hook for the user's own Claude Code sessions (N6): reports the
*existence* of cross-session messages to the hub, never their text.

Registered at user scope (see ``docs/orchestra-node-setup.md``) and run as
``<python> -I <absolute path of this file>``:

- ``PostToolUse`` / matcher ``SendMessage`` → direction ``out``, target label
  ``tool_input.to``, body ``tool_input.message``;
- ``UserPromptSubmit`` → for every ``<cross-session-message ...>`` tag in the
  prompt: direction ``in``, target label the tag's ``from`` attribute, body
  the text **inside** the tag (between the opening tag's ``>`` and
  ``</cross-session-message>``, or to the end of the prompt if the closing
  tag is missing; the tag itself is not part of it). Attribute order and
  single/double quotes do not matter; a tag with no (or an empty) ``from`` is
  skipped.

Sent to the hub (``POST /external``): the sender service (resolved from the
hook's ``cwd`` through the hub's service list; unresolvable → nothing is
sent), target label, direction, timestamp, the body's UTF-8 byte length and
its SHA-256. The body itself is never sent, stored or logged.

It always exits 0, prints nothing to stdout, has a 3 s total budget, and
swallows every exception (stderr only ever gets an exception class name).
It reads the node token from ``ORCHESTRA_NODE_*`` like the standalone MCP
server; without valid settings it exits 0 silently. Stdin is read as UTF-8
bytes (under ``python -I`` the text streams use the locale code page).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Protocol

TOTAL_TIMEOUT_SECONDS = 3.0
MAX_LABEL = 200
MAX_TAGS = 10
_TAG = re.compile(
    r"<cross-session-message\b((?:\"[^\"]*\"|'[^']*'|[^>\"'])*)>", re.IGNORECASE
)
_ATTR = re.compile(r"([\w:.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_CLOSE = re.compile(r"</cross-session-message\s*>", re.IGNORECASE)


class ObserveTransport(Protocol):
    def services(self) -> list[Any]: ...

    def post_external(
        self,
        service: str,
        target_label: str,
        direction: str,
        at: datetime,
        length: int,
        sha256: str,
    ) -> None: ...

    def close(self) -> None: ...


def default_transport(env: Mapping[str, str]) -> ObserveTransport | None:
    """The hub transport from ``ORCHESTRA_NODE_*``; None without valid
    settings."""
    try:
        from src.orchestra.node.settings import PREFIX, NodeSettings
        from src.orchestra.node.transport_http import HttpNodeTransport

        values = {k[len(PREFIX) :]: v for k, v in env.items() if k.startswith(PREFIX)}
        settings = NodeSettings(**values)  # type: ignore[arg-type]
        return HttpNodeTransport(settings)
    except Exception:  # noqa: BLE001 - missing/invalid settings: stay silent
        return None


def _digest(body: str) -> tuple[int, str]:
    raw = body.encode("utf-8", errors="replace")
    return len(raw), hashlib.sha256(raw).hexdigest()


def parse_in_messages(prompt: str) -> list[tuple[str, str]]:
    """``(from label, body)`` of each well-formed cross-session tag."""
    found: list[tuple[str, str]] = []
    for tag in _TAG.finditer(prompt):
        if len(found) >= MAX_TAGS:
            break
        attrs: dict[str, str] = {}
        for m in _ATTR.finditer(tag.group(1)):
            name = m.group(1).lower()
            if name not in attrs:
                attrs[name] = m.group(2) if m.group(2) is not None else m.group(3)
        sender = attrs.get("from", "").strip()
        if not sender:
            continue
        rest = prompt[tag.end() :]
        close = _CLOSE.search(rest)
        body = rest[: close.start()] if close else rest
        found.append((sender[:MAX_LABEL], body))
    return found


def _events(event: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """``(direction, label, body)`` to report for one hook event."""
    kind = event.get("hook_event_name")
    tool_input = event.get("tool_input")
    if (kind == "PostToolUse" or (kind is None and tool_input is not None)) and (
        event.get("tool_name") == "SendMessage"
    ):
        if not isinstance(tool_input, dict):
            return []
        to, message = tool_input.get("to"), tool_input.get("message")
        if isinstance(to, str) and to.strip() and isinstance(message, str):
            return [("out", to.strip()[:MAX_LABEL], message)]
        return []
    prompt = event.get("prompt")
    if kind in ("UserPromptSubmit", None) and isinstance(prompt, str):
        return [("in", label, body) for label, body in parse_in_messages(prompt)]
    return []


def _report(
    stdin_bytes: bytes,
    factory: Callable[[], ObserveTransport | None],
    clock: Callable[[], datetime],
) -> None:
    event = json.loads(stdin_bytes.decode("utf-8"))
    if not isinstance(event, dict):
        return
    todo = _events(event)
    if not todo:
        return
    transport = factory()
    if transport is None:
        return
    try:
        from src.orchestra.node.tools import resolve_service

        cwd = event.get("cwd")
        service = resolve_service(
            cwd if isinstance(cwd, str) and cwd else os.getcwd(), transport.services()
        )
        if service is None:
            return
        for direction, label, body in todo:
            length, sha = _digest(body)
            transport.post_external(
                service=service,
                target_label=label,
                direction=direction,
                at=clock(),
                length=length,
                sha256=sha,
            )
    finally:
        transport.close()


def main(
    *,
    stdin: IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
    stderr: IO[bytes] | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = TOTAL_TIMEOUT_SECONDS,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    transport_factory: Callable[[], ObserveTransport | None] | None = None,
) -> int:
    """Always 0; stdout is never written (`stdout` exists only for symmetry
    with the gate hook and tests). With the process's own streams (`stdout`
    None: the real hook) the worker first disables logging and points
    ``sys.stdout`` at devnull, before any lazy import, so no imported module
    can configure logging onto (or print to) the session's stdout."""
    real_streams = stdout is None
    del stdout
    err = stderr if stderr is not None else sys.stderr.buffer
    environ = env if env is not None else os.environ
    factory = transport_factory or (lambda: default_transport(environ))

    def work() -> None:
        try:
            if real_streams:
                logging.disable(logging.CRITICAL)
                sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
            src = stdin if stdin is not None else sys.stdin.buffer
            _report(src.read(), factory, clock)
        except BaseException as exc:  # noqa: BLE001 - never block the session
            try:
                err.write(f"orchestra observe: {type(exc).__name__}\n".encode())
                err.flush()
            except Exception:  # noqa: BLE001
                pass

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout)
    return 0


if __name__ == "__main__":
    # Run as a script with ``python -I``: put the repository root (three
    # levels above ``src/orchestra/node``) on sys.path; no PYTHONPATH needed.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    try:
        main()
    except BaseException:  # noqa: BLE001 - exit 0 whatever happens
        pass
    sys.stdout = None  # nothing may reach stdout
    os._exit(0)  # a daemon thread stuck in a socket must not delay the exit
