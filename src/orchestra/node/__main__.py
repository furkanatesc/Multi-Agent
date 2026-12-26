"""``python -m src.orchestra.node``: start the node daemon.

Reads ``ORCHESTRA_NODE_*``; refuses to start (exit 2) on a ConfigError.
Ctrl+C (or Ctrl+Break on Windows) sets the stop event: the worker stops
claiming and exits once every run in progress has reported; a second Ctrl+C
aborts at once. Exit 1 if the hub refused the node's token.
"""

from __future__ import annotations

import signal
import sys
import threading
from collections.abc import Callable
from types import FrameType

from src.orchestra.node.ports import AgentRuntime, GateFactory, Worktrees
from src.orchestra.node.runner import Runner
from src.orchestra.node.settings import ConfigError, NodeSettings, load_settings
from src.orchestra.node.transport_http import HttpNodeTransport
from src.orchestra.node.worker import Worker

Components = tuple[Callable[[], AgentRuntime], Worktrees, GateFactory]


def components(settings: NodeSettings) -> Components:
    """The runtime factory, worktrees and gate factory for `settings`.

    The gate factory is ``src.orchestra.node.gate.make_gate``; this stays a
    placeholder until the CLI/SDK runtimes (Task 8) exist, and the node refuses
    to start without them. Worktrees are ``GitWorktrees(settings.WORKTREE_ROOT)``."""
    raise ConfigError(
        f"the {settings.RUNTIME} runtime and worktrees are not available in "
        "this build yet"
    )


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
        runtime_factory, worktrees, gate_factory = components(settings)
    except ConfigError as exc:
        print(f"orchestra node: {exc}", file=sys.stderr)
        return 2
    transport = HttpNodeTransport(settings)
    runner = Runner(
        transport,
        runtime_factory,
        worktrees,
        gate_factory,
        runtime_name=settings.RUNTIME,
        model=settings.MODEL,
        max_turns=settings.MAX_TURNS,
    )
    worker = Worker(settings, transport, runner, worktrees=worktrees)
    stop = threading.Event()
    install_stop_handler(stop)
    try:
        worker.run_forever(stop)
    finally:
        transport.close()
    return 1 if worker.fatal else 0


if __name__ == "__main__":
    sys.exit(main())
