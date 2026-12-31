"""``AgentRuntime`` over the headless Claude Code CLI (subscription billing).

One run = one ``claude -p`` process in ``spec.cwd``:

``[claude, "-p", "--output-format", "stream-json", "--verbose",
"--permission-mode", "default", "--settings", <tmp>, "--mcp-config", <tmp>,
"--strict-mcp-config", "--setting-sources", "", "--disallowedTools", <list>]``
plus ``--max-turns`` when ``claude --help`` lists it, ``--model`` when set and
``--resume <ref>`` when resuming. ``--help`` is probed once, at node start
(``check_cli``, called by ``components``), and cached; a CLI without
``--setting-sources`` or ``--strict-mcp-config`` is refused (the service
repo's own ``.claude`` settings / ``.mcp.json`` could otherwise switch hooks
off or add servers). The prompt goes on stdin.

Before ``claude`` starts, the exact hook command is run once through every
shell it may run under against this run's gate server with a probe that must
be denied (exit 2); anything else fails the run ``hook_preflight_failed``, so
a hook that cannot run (exit 127, ...) never fails open.

Gate: the ``--settings`` JSON registers ``gate_hook.py`` as the PreToolUse
command hook (matcher ``*``); it asks this run's :class:`GateServer`. A tool
result whose call never reached the gate (a broken or skipped hook) stops the
run as ``error: gate_bypassed``. ``--disallowedTools`` is defence in depth.

Ruling R8: the child's environment is the node's minus every ``ORCHESTRA_*``
variable (the node token above all), ``ANTHROPIC_API_KEY`` /
``ANTHROPIC_AUTH_TOKEN`` (subscription billing must not silently become API
billing) and ``CLAUDE_CODE_SIMPLE`` / ``CLAUDECODE``, plus only this run's
``ORCHESTRA_GATE_URL`` / ``ORCHESTRA_GATE_KEY``. The stdio MCP server relays
its tool calls to the gate server (``relay.py``). The two temp JSON files
live in a private temp directory outside the worktree, hold no secret but the
per-run gate key, and are deleted after the run. Hook and MCP commands are
``sys.executable -I <absolute script>``; no ``PYTHONPATH``.

Interrupts: ``on_usage`` is called after every assistant message, tool round
and gate pending verdict; on False (or the wall-clock limit) the gate server
is sealed (no allow leaves it any more: every later check, and one still
being decided, is denied ``run_interrupted``), then the process group gets
CTRL_BREAK / SIGINT, then after ``grace_seconds`` the whole tree is killed.
A stopped run is never ``done`` when a check was denied that way, and a
successful tool result after the stop for a call the gate never allowed
(a hook the interrupt killed: Claude Code runs the tool on any hook exit but
2) ends the run ``error: gate_bypassed``. The tree is a Windows Job Object
(kill-on-close) or a POSIX process group, so orphans die with it. Once
``claude`` itself has exited, the stream is drained for
``exit_drain_seconds`` (an orphan may keep stdout open), then the tree is
killed and the run ends; a ``result`` already read decides it.
Pipes are never closed under the reader thread. Gate checks that match no
tool call of the stream are reported as ``unmatched_checks``. Nothing from
the stream, the prompt or tool inputs is ever logged.
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO

from src.core.logging import logger
from src.orchestra.node.cli_config import (
    DISALLOWED_TOOLS,
    CliFlags,
    RunConfigError,
    build_argv,
    child_env,
    hook_command,
    missing_flags,
    parse_help,
    preflight_hook,
    write_run_files,
)
from src.orchestra.node.cli_stream import (
    MAX_LINE_BYTES,
    StreamState,
    read_lines,
    valid_model,
    valid_session_ref,
)
from src.orchestra.node.gate_protocol import ENV_GATE_KEY, ENV_GATE_URL
from src.orchestra.node.gate_server import GateServer
from src.orchestra.node.ports import (
    NodeTransport,
    Outcome,
    RunResult,
    RunSpec,
    UsageSoFar,
)
from src.orchestra.node.proc_tree import ProcessTree
from src.orchestra.node.settings import ConfigError, NodeSettings
from src.orchestra.node.tools import OrchestratorTools

WALL_CLOCK_SECONDS = 60 * 60.0
GRACE_SECONDS = 10.0
EXIT_DRAIN_SECONDS = 2.0
_PROBE_TIMEOUT = 30.0
_PENDING = object()


class _RunError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ClaudeCliRuntime:
    """Reusable and thread-safe: every ``run`` has its own process tree, gate
    server and temp files. `command` replaces ``[CLAUDE_PATH]`` (tests)."""

    def __init__(
        self,
        settings: NodeSettings,
        transport: NodeTransport,
        *,
        command: Sequence[str] | None = None,
        environ: Mapping[str, str] | None = None,
        wall_clock_seconds: float = WALL_CLOCK_SECONDS,
        grace_seconds: float = GRACE_SECONDS,
        exit_drain_seconds: float = EXIT_DRAIN_SECONDS,
        max_line_bytes: int = MAX_LINE_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if command is None:
            found = shutil.which(settings.CLAUDE_PATH)
            if found is None:
                raise ConfigError("claude CLI not found (ORCHESTRA_NODE_CLAUDE_PATH)")
            command = [str(Path(found).resolve())]
        self._command = list(command)
        self._transport = transport
        self._environ = environ
        self._wall = wall_clock_seconds
        self._grace = grace_seconds
        self._exit_drain = exit_drain_seconds
        self._max_line = max_line_bytes
        self._clock = clock
        self._flags: CliFlags | None = None
        self._flags_lock = threading.Lock()

    def _env(self) -> Mapping[str, str]:
        return self._environ if self._environ is not None else os.environ

    def flags(self) -> CliFlags:
        """``claude --help`` probed once and cached."""
        with self._flags_lock:
            if self._flags is None:
                try:
                    proc = subprocess.run(
                        [*self._command, "--help"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        env=child_env(self._env()),
                        timeout=_PROBE_TIMEOUT,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    raise _RunError("cli_probe_failed") from None
                if proc.returncode != 0:
                    raise _RunError("cli_probe_failed")
                self._flags = parse_help(proc.stdout.decode("utf-8", "replace"))
            return self._flags

    def check_cli(self) -> None:
        """Probe the CLI at node start: ConfigError (the node refuses to start)
        if ``claude --help`` fails or lacks a required isolation flag."""
        try:
            flags = self.flags()
        except _RunError:
            raise ConfigError(
                "claude --help failed (ORCHESTRA_NODE_CLAUDE_PATH)"
            ) from None
        missing = missing_flags(flags)
        if missing:
            raise ConfigError(
                f"claude CLI lacks {', '.join(missing)} (required to isolate the gate)"
            )

    # -- one run ----------------------------------------------------------------

    def run(self, spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]) -> RunResult:
        try:
            return self._run(spec, on_usage)
        except (_RunError, RunConfigError) as exc:
            return _result(StreamState(), "error", exc.code)

    def _run(self, spec: RunSpec, on_usage: Callable[[UsageSoFar], bool]) -> RunResult:
        ref = spec.resume_session_ref
        if ref is not None and not valid_session_ref(ref):
            raise _RunError("invalid_session_ref")
        if spec.model and not valid_model(spec.model):
            raise _RunError("invalid_model")
        flags = self.flags()
        missing = missing_flags(flags)
        if missing:
            raise _RunError("cli_lacks_" + missing[0].lstrip("-").replace("-", "_"))
        events: queue.Queue[object] = queue.Queue()
        tools = OrchestratorTools(
            self._transport, spec.mcp_from_service, spec.request_id
        )
        server = GateServer(
            spec.gate,
            tools,
            plan=spec.profile == "plan",
            on_pending=lambda: events.put(_PENDING),
            cwd=spec.cwd,
        )
        tmp: Path | None = None
        try:
            server.start()
            try:
                tmp = Path(tempfile.mkdtemp(prefix="orchestra-run-"))
                cwd = spec.cwd.resolve()
                if tmp.resolve() == cwd or cwd in tmp.resolve().parents:
                    raise _RunError("temp_inside_cwd")
                settings_path, mcp_path, hook = write_run_files(
                    tmp, spec.profile, server.url, server.key
                )
            except OSError:
                # the runner prefixes runtime_error: → "runtime_error:OSError"
                return _result(StreamState(), "error", "OSError")
            argv = build_argv(self._command, flags, spec, settings_path, mcp_path)
            env = child_env(self._env())
            env[ENV_GATE_URL] = server.url
            env[ENV_GATE_KEY] = server.key
            preflight_hook(hook, env, str(spec.cwd), server.preflight_id)
            return self._drive(argv, env, spec, server, events, on_usage)
        finally:
            server.close()
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)

    def _drive(
        self,
        argv: list[str],
        env: dict[str, str],
        spec: RunSpec,
        server: GateServer,
        events: queue.Queue[object],
        on_usage: Callable[[UsageSoFar], bool],
    ) -> RunResult:
        state = StreamState()
        try:
            tree = ProcessTree(argv, cwd=str(spec.cwd), env=env)
        except OSError as exc:
            return _result(state, "error", f"spawn_failed:{type(exc).__name__}")
        proc = tree.proc
        assert proc.stdin is not None and proc.stdout is not None
        writer = threading.Thread(
            target=_write_prompt, args=(proc.stdin, spec.prompt), daemon=True
        )
        # The reader thread owns stdout: it is never closed under it. It ends
        # at EOF, which comes at the latest when the tree is killed.
        reader = threading.Thread(
            target=read_lines,
            args=(proc.stdout, events.put, self._max_line),
            daemon=True,
        )
        writer.start()
        reader.start()
        stopped: str | None = None  # "interrupt" | "wall_clock" | "gate_bypassed"
        late_bypass = False  # a tool ran without an allow after the stop
        stop_at = 0.0
        killed = False
        exited_at: float | None = None
        deadline = self._clock() + self._wall
        try:
            while True:
                now = self._clock()
                if stopped is None and now >= deadline:
                    stopped, stop_at = "wall_clock", now
                    _stop(server, tree)
                if stopped is not None and not killed and now >= stop_at + self._grace:
                    tree.kill()
                    killed = True
                if exited_at is None and proc.poll() is not None:
                    exited_at = now
                if exited_at is not None and now >= exited_at + self._exit_drain:
                    break  # claude is gone; an orphan may hold stdout open
                if killed and now >= stop_at + self._grace + 5.0:
                    break  # the pipe never closed; give up on it
                try:
                    item = events.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    break
                if item is _PENDING:
                    kind: str | None = "pending"
                else:
                    assert isinstance(item, bytes)
                    kind = state.feed(item)
                if stopped is not None:
                    if kind == "user" and _ran_unallowed(state, server):
                        late_bypass = True
                    continue
                if kind == "user" and _bypassed(state, server):
                    stopped, stop_at = "gate_bypassed", self._clock()
                    _stop(server, tree)
                elif kind in ("assistant", "user", "pending") and not on_usage(
                    state.cumulative()
                ):
                    stopped, stop_at = "interrupt", self._clock()
                    _stop(server, tree)
            try:
                rc = proc.wait(timeout=max(0.5, self._grace))
            except subprocess.TimeoutExpired:
                tree.kill()
                rc = proc.wait(timeout=10)
        finally:
            tree.close()  # kills what is left of the tree, orphans included
            writer.join(timeout=5)
            reader.join(timeout=2)
        if late_bypass:
            stopped = "gate_bypassed"
        return self._outcome(spec, server, state, stopped, rc)

    def _outcome(
        self,
        spec: RunSpec,
        server: GateServer,
        state: StreamState,
        stopped: str | None,
        rc: int,
    ) -> RunResult:
        if state.malformed:
            logger.info(
                "orchestra.cli_stream_malformed",
                request_id=spec.request_id,
                lines=state.malformed,
            )
        unmatched = tuple(
            tool
            for use_id, tool in server.check_records()
            if not use_id or use_id not in state.tool_ids
        )
        if unmatched:
            logger.warning(
                "orchestra.cli_unmatched_checks",
                request_id=spec.request_id,
                count=len(unmatched),
            )
        interrupted = server.interrupted_checks()
        if interrupted:
            logger.warning(
                "orchestra.cli_interrupted_checks",
                request_id=spec.request_id,
                count=len(interrupted),
            )
        plan = server.plan()
        if stopped == "gate_bypassed":
            return _result(state, "error", "gate_bypassed", unmatched, interrupted)
        if stopped == "wall_clock" and state.result is None:
            return _result(state, "error", "wall_clock_timeout", unmatched, interrupted)
        if stopped == "interrupt" or interrupted:
            # a call denied because the run was stopping: never "done"
            return _result(state, "interrupted", "", unmatched, interrupted)
        if state.result is None:
            return _result(
                state, "error", f"exit_{rc}" if rc else "no_result", unmatched
            )
        if state.result_is_error():
            return _result(state, "error", "is_error", unmatched)
        return RunResult(
            text=state.result_text(),
            usage=state.final_usage(),
            session_ref=state.session_id,
            outcome="done",
            plan=plan[0] if plan else None,
            risk_notes=plan[1] if plan else "",
            unmatched_checks=unmatched,
        )


def _bypassed(state: StreamState, server: GateServer) -> bool:
    """A successful tool result for a call the gate never checked."""
    checked = server.checked_ids()
    return any(
        not is_error and use_id not in checked
        for use_id, is_error in state.take_tool_results()
    )


def _stop(server: GateServer, tree: ProcessTree) -> None:
    """Seal the gate server first, then interrupt the process group: a hook
    the interrupt reaches can then only ever have been told "deny"."""
    server.seal()
    tree.interrupt()


def _ran_unallowed(state: StreamState, server: GateServer) -> bool:
    """After the stop: a successful tool result for a call the gate never
    allowed (denied, interrupted or never checked): its hook failed open."""
    allowed = server.allowed_ids()
    return any(
        not is_error and use_id not in allowed
        for use_id, is_error in state.take_tool_results()
    )


def _write_prompt(stdin: IO[bytes], prompt: str) -> None:
    try:
        stdin.write(prompt.encode("utf-8"))
    except OSError:
        pass
    finally:
        try:
            stdin.close()
        except OSError:
            pass


def _result(
    state: StreamState,
    outcome: Outcome,
    error: str,
    unmatched: tuple[str, ...] = (),
    interrupted: tuple[str, ...] = (),
) -> RunResult:
    return RunResult(
        text="",
        usage=state.final_usage(),
        session_ref=state.session_id,
        outcome=outcome,
        plan=None,
        risk_notes="",
        error=error,
        unmatched_checks=unmatched,
        interrupted_checks=interrupted,
    )


__all__ = ["DISALLOWED_TOOLS", "ClaudeCliRuntime", "hook_command"]
