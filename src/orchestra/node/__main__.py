"""``python -m src.orchestra.node``: start the node daemon.

Reads ``ORCHESTRA_NODE_*``; refuses to start (exit 2) on a ConfigError.
Ctrl+C (or Ctrl+Break on Windows) sets the stop event: the worker stops
claiming and exits once every run in progress has reported; a second Ctrl+C
aborts at once. Exit 1 if the hub refused the node's token.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
from collections.abc import Callable, MutableMapping
from types import FrameType

from src.orchestra.node.doc_watch import DocWatcher
from src.orchestra.node.gate import make_gate
from src.orchestra.node.ports import AgentRuntime, GateFactory, NodeTransport, Worktrees
from src.orchestra.node.runner import Runner
from src.orchestra.node.runtime_cli import ClaudeCliRuntime
from src.orchestra.node.runtime_sdk import ClaudeSdkRuntime
from src.orchestra.node.settings import ConfigError, NodeSettings, load_settings
from src.orchestra.node.transport_http import HttpNodeTransport
from src.orchestra.node.worker import Worker
from src.orchestra.node.worktrees import GitWorktrees

Components = tuple[Callable[[], AgentRuntime], Worktrees, GateFactory]


def components(settings: NodeSettings, transport: NodeTransport) -> Components:
    """The runtime factory, worktrees and gate factory for `settings`.

    One runtime per node (``RUNTIME``: ``cli`` → :class:`ClaudeCliRuntime`,
    ``sdk`` → :class:`ClaudeSdkRuntime`), shared by every run; each run gets
    its own session. Worktrees are ``GitWorktrees(settings.WORKTREE_ROOT)``;
    the gate factory is :func:`make_gate`. ConfigError (the node refuses to
    start) if the runtime cannot work: no ``claude`` CLI, a CLI whose
    ``--help`` fails or lacks ``--setting-sources`` / ``--strict-mcp-config``,
    or for ``sdk`` no ``ANTHROPIC_API_KEY`` or no ``claude-agent-sdk``
    package."""
    runtime: AgentRuntime
    if settings.RUNTIME == "sdk":
        runtime = ClaudeSdkRuntime(settings, transport)
    else:
        cli = ClaudeCliRuntime(settings, transport)
        cli.check_cli()  # probe ``claude --help`` now, not on the first run
        runtime = cli

    def runtime_factory() -> AgentRuntime:
        return runtime

    return runtime_factory, GitWorktrees(settings.WORKTREE_ROOT), make_gate


_SCRUBBED_ALWAYS = frozenset({"ORCHESTRA_NODE_TOKEN"})
_SCRUBBED_FOR_CLI = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})


def scrub_environment(runtime: str, environ: MutableMapping[str, str]) -> None:
    """Remove secrets from the node's own environment once settings hold
    them. The agent's shell commands run as the same OS user and could read
    this process's environment (``/proc/<pid>/environ``, the PEB on Windows).

    Always: ``ORCHESTRA_NODE_TOKEN`` (any letter case). ``cli`` runtime also:
    ``ANTHROPIC_API_KEY`` / ``ANTHROPIC_AUTH_TOKEN`` (subscription billing
    never needs them). The ``sdk`` runtime keeps ``ANTHROPIC_API_KEY``: the
    Agent SDK hands the node's environment to the CLI it starts, which bills
    the API with that key."""
    names = _SCRUBBED_ALWAYS | (_SCRUBBED_FOR_CLI if runtime == "cli" else frozenset())
    for key in [k for k in environ if k.upper() in names]:
        environ.pop(key, None)


def install_stop_handler(stop: threading.Event) -> None:
    def on_signal(signum: int, frame: FrameType | None) -> None:
        if stop.is_set():
            raise KeyboardInterrupt
        print("orchestra node: stopping after current runs report", file=sys.stderr)
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    sigbreak = getattr(signal, "SIGBREAK", None)  # Windows only
    if sigbreak is not None:
        signal.signal(sigbreak, on_signal)


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"orchestra node: {exc}", file=sys.stderr)
        return 2
    scrub_environment(settings.RUNTIME, os.environ)
    transport = HttpNodeTransport(settings)
    try:
        runtime_factory, worktrees, gate_factory = components(settings, transport)
    except ConfigError as exc:
        transport.close()
        print(f"orchestra node: {exc}", file=sys.stderr)
        return 2
    runner = Runner(
        transport,
        runtime_factory,
        worktrees,
        gate_factory,
        runtime_name=settings.RUNTIME,
        model=settings.MODEL,
        max_turns=settings.MAX_TURNS,
    )
    worker = Worker(
        settings,
        transport,
        runner,
        worktrees=worktrees,
        doc_watcher=DocWatcher(transport, transport.services),
    )
    stop = threading.Event()
    install_stop_handler(stop)
    try:
        worker.run_forever(stop)
    finally:
        transport.close()
    return 1 if worker.fatal else 0


if __name__ == "__main__":
    sys.exit(main())
