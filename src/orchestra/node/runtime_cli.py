"""``AgentRuntime`` over the headless Claude Code CLI (subscription billing).

One run = one ``claude -p`` process in ``spec.cwd``:

``[claude, "-p", "--output-format", "stream-json", "--verbose",
"--permission-mode", "default", "--settings", <tmp>, "--mcp-config", <tmp>,
"--strict-mcp-config", "--setting-sources", "", "--disallowedTools", <list>]``
plus ``--max-turns`` when ``claude --help`` lists it, ``--model`` when set and
``--resume <ref>`` when resuming. ``--help`` is probed once per runtime and
cached; a CLI without ``--setting-sources`` is refused (the service repo's
own ``.claude`` settings could otherwise switch hooks off). The prompt goes
on stdin.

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
and gate pending verdict; on False (or the wall-clock limit) the process
group gets CTRL_BREAK / SIGINT, then after ``grace_seconds`` the whole tree is
killed. Nothing from the stream, the prompt or tool inputs is ever logged.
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
    parse_help,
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
from src.orchestra.node.proc_tree import interrupt, kill_tree, spawn_kwargs
from src.orchestra.node.settings import ConfigError, NodeSettings
from src.orchestra.node.tools import OrchestratorTools

WALL_CLOCK_SECONDS = 60 * 60.0
GRACE_SECONDS = 10.0
_PROBE_TIMEOUT = 30.0
_PENDING = object()


class _RunError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ClaudeCliRuntime:
    """Reusable and thread-safe: every ``run`` has its own process, gate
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
        self._max_line = max_line_bytes
        self._clock = clock
        self._flags: CliFlags | None = None
        self._flags_lock = threading.Lock()

    def _env(self) -> Mapping[str, str]:
        return self._environ if self._environ is not None else os.environ

    def flags(self) -> CliFlags:
        """``claude --help`` probed once (first run) and cached."""
        with self._flags_lock:
            if self._flags is None:
                proc = subprocess.run(
                    [*self._command, "--help"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    env=child_env(self._env()),
                    timeout=_PROBE_TIMEOUT,
                    check=False,
                )
                if proc.returncode != 0:
                    raise _RunError("cli_probe_failed")
                self._flags = parse_help(proc.stdout.decode("utf-8", "replace"))
            return self._flags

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
        try:
            flags = self.flags()
        except (OSError, subprocess.SubprocessError):
            raise _RunError("cli_probe_failed") from None
        if not flags.setting_sources:
            raise _RunError("cli_lacks_setting_sources")
        events: queue.Queue[object] = queue.Queue()
        tools = OrchestratorTools(
            self._transport, spec.mcp_from_service, spec.request_id
        )
        server = GateServer(
            spec.gate,
            tools,
            plan=spec.profile == "plan",
            on_pending=lambda: events.put(_PENDING),
        )
        tmp: Path | None = None
        try:
            server.start()
            tmp = Path(tempfile.mkdtemp(prefix="orchestra-run-"))
            cwd = spec.cwd.resolve()
            if tmp.resolve() == cwd or cwd in tmp.resolve().parents:
                raise _RunError("temp_inside_cwd")
            settings_path, mcp_path = write_run_files(
                tmp, spec.profile, server.url, server.key
            )
            argv = build_argv(self._command, flags, spec, settings_path, mcp_path)
            env = child_env(self._env())
            env[ENV_GATE_URL] = server.url
            env[ENV_GATE_KEY] = server.key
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
            proc = subprocess.Popen(
                argv,
                cwd=str(spec.cwd),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                **spawn_kwargs(),
            )
        except OSError as exc:
            return _result(state, "error", f"spawn_failed:{type(exc).__name__}")
        assert proc.stdin is not None and proc.stdout is not None
        stdout = proc.stdout
        writer = threading.Thread(
            target=_write_prompt, args=(proc.stdin, spec.prompt), daemon=True
        )
        reader = threading.Thread(
            target=read_lines,
            args=(stdout, events.put, self._max_line),
            daemon=True,
        )
        writer.start()
        reader.start()
        stopped: str | None = None  # "interrupt" | "wall_clock" | "gate_bypassed"
        stop_at = 0.0
        killed = False
        deadline = self._clock() + self._wall
        try:
            while True:
                now = self._clock()
                if stopped is None and now >= deadline:
                    stopped, stop_at = "wall_clock", now
                    interrupt(proc)
                if stopped is not None and not killed and now >= stop_at + self._grace:
                    kill_tree(proc)
                    killed = True
                limit = stop_at + self._grace + 5.0 if stopped else deadline
                try:
                    item = events.get(timeout=max(0.01, min(0.25, limit - now)))
                except queue.Empty:
                    if killed and now >= limit:
                        break  # the pipe never closed; give up on it
                    continue
                if item is None:
                    break
                if item is _PENDING:
                    kind: str | None = "pending"
                else:
                    assert isinstance(item, bytes)
                    kind = state.feed(item)
                if stopped is not None:
                    continue
                if kind == "user" and _bypassed(state, server):
                    stopped, stop_at = "gate_bypassed", self._clock()
                    interrupt(proc)
                elif kind in ("assistant", "user", "pending") and not on_usage(
                    state.cumulative()
                ):
                    stopped, stop_at = "interrupt", self._clock()
                    interrupt(proc)
            try:
                rc = proc.wait(timeout=max(0.5, self._grace))
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                rc = proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                kill_tree(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            writer.join(timeout=5)
            reader.join(timeout=5)
            try:
                stdout.close()
            except OSError:
                pass
        if state.malformed:
            logger.info(
                "orchestra.cli_stream_malformed",
                request_id=spec.request_id,
                lines=state.malformed,
            )
        plan = server.plan()
        if stopped == "gate_bypassed":
            return _result(state, "error", "gate_bypassed")
        if stopped == "wall_clock":
            return _result(state, "error", "wall_clock_timeout")
        if stopped == "interrupt":
            return _result(state, "interrupted", "")
        if state.result is None:
            return _result(state, "error", f"exit_{rc}" if rc else "no_result")
        if state.result_is_error():
            return _result(state, "error", "is_error")
        return RunResult(
            text=state.result_text(),
            usage=state.final_usage(),
            session_ref=state.session_id,
            outcome="done",
            plan=plan[0] if plan else None,
            risk_notes=plan[1] if plan else "",
        )


def _bypassed(state: StreamState, server: GateServer) -> bool:
    """A successful tool result for a call the gate never checked."""
    checked = server.checked_ids()
    return any(
        not is_error and use_id not in checked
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


def _result(state: StreamState, outcome: Outcome, error: str) -> RunResult:
    return RunResult(
        text="",
        usage=state.final_usage(),
        session_ref=state.session_id,
        outcome=outcome,
        plan=None,
        risk_notes="",
        error=error,
    )


__all__ = ["DISALLOWED_TOOLS", "ClaudeCliRuntime", "hook_command"]
