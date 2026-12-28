"""The pieces of one CLI run's command line: argv, the child environment,
the ``--settings`` / ``--mcp-config`` JSON files and the ``--help`` probe
(see ``runtime_cli`` for the rationale, ruling R8)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from src.orchestra.node import gate_hook, mcp_entry
from src.orchestra.node.gate_protocol import ENV_GATE_KEY, ENV_GATE_URL, ENV_MCP_PROFILE
from src.orchestra.node.ports import RunSpec
from src.orchestra.node.settings import ConfigError

DISALLOWED_TOOLS: tuple[str, ...] = (
    "WebFetch",
    "WebSearch",
    "Task",
    "Agent",
    "BashOutput",
    "KillShell",
    "NotebookRead",
)
HOOK_TIMEOUT_SECONDS = 30  # Claude Code's own limit; the hook stops at 5 s
_STRIPPED_ENV = frozenset(
    {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_SIMPLE", "CLAUDECODE"}
)
_UNSAFE_IN_COMMAND = re.compile(r"[\"$`%!\\\r\n\x00]")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_POSIX_HOOK_PREFIX = "trap '' INT; exec "


def child_env(
    environ: Mapping[str, str], *, keep_api_key: bool = False
) -> dict[str, str]:
    """`environ` minus every ``ORCHESTRA_*`` variable, the API credentials
    (unless `keep_api_key`) and the hook-skipping switches (case-insensitive,
    as Windows environment names are)."""
    out: dict[str, str] = {}
    for name, value in environ.items():
        upper = name.upper()
        if upper.startswith("ORCHESTRA_"):
            continue
        if upper in _STRIPPED_ENV and not (
            keep_api_key and upper == "ANTHROPIC_API_KEY"
        ):
            continue
        out[name] = value
    return out


def hook_command(python: str, script: str, *, posix: bool | None = None) -> str:
    """The PreToolUse hook command line; `posix` defaults to "not Windows".

    Windows: ``"<python>" -I "<script>"`` with forward slashes, the same
    under cmd and Git Bash.

    POSIX: ``trap '' INT; exec "<python>" -I "<script>"``. The runtime
    interrupts the whole process group with SIGINT, possibly while a hook is
    deciding. ``/bin/sh -c`` (dash) forks the interpreter instead of
    replacing itself, so the *shell* died of that SIGINT and the hook command
    exited -2, which Claude Code treats as a non-blocking error: the tool
    call would run ungated. ``exec`` leaves no shell between the signal and
    the hook; ``trap ''`` makes SIGINT ignored before the exec, and CPython
    keeps an inherited SIG_IGN, so even an interpreter still starting up
    cannot be killed by it (``gate_hook`` also ignores it first thing).

    A path holding a quote, ``$``, a backtick, ``%``, ``!``, a backslash
    (after conversion) or a line break is refused (ConfigError)."""
    if posix is None:
        posix = sys.platform != "win32"
    parts = []
    for raw in (python, script):
        windows = not posix or _DRIVE.match(raw) is not None
        path = raw.replace("\\", "/") if windows else raw
        if not path or _UNSAFE_IN_COMMAND.search(path):
            raise ConfigError("interpreter or hook path is not safe in a shell command")
        parts.append(f'"{path}"')
    command = f"{parts[0]} -I {parts[1]}"
    return f"{_POSIX_HOOK_PREFIX}{command}" if posix else command


@dataclass(frozen=True)
class CliFlags:
    max_turns: bool
    strict_mcp_config: bool
    setting_sources: bool


def parse_help(text: str) -> CliFlags:
    def has(flag: str) -> bool:
        return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", text) is not None

    return CliFlags(
        max_turns=has("--max-turns"),
        strict_mcp_config=has("--strict-mcp-config"),
        setting_sources=has("--setting-sources"),
    )


class RunConfigError(Exception):
    """This run cannot be configured; ``code`` becomes the run's error."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def write_run_files(
    tmp: Path, profile: str, url: str, key: str
) -> tuple[Path, Path, str]:
    """Write ``settings.json`` (the PreToolUse hook) and ``mcp.json`` (the
    ``orchestrator`` stdio server) into `tmp`; no secret but the gate key.
    Returns both paths and the hook command string."""
    python = sys.executable
    if not python or not Path(python).is_absolute():
        raise RunConfigError("no_python")
    try:
        hook = hook_command(python, str(Path(gate_hook.__file__).resolve()))
    except ConfigError:
        raise RunConfigError("unsafe_hook_path") from None
    settings = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook,
                            "timeout": HOOK_TIMEOUT_SECONDS,
                        }
                    ],
                }
            ]
        }
    }
    mcp = {
        "mcpServers": {
            "orchestrator": {
                "type": "stdio",
                "command": python,
                "args": ["-I", str(Path(mcp_entry.__file__).resolve())],
                "env": {ENV_MCP_PROFILE: profile, ENV_GATE_URL: url, ENV_GATE_KEY: key},
            }
        }
    }
    settings_path, mcp_path = tmp / "settings.json", tmp / "mcp.json"
    settings_path.write_text(json.dumps(settings), encoding="utf-8")
    mcp_path.write_text(json.dumps(mcp), encoding="utf-8")
    return settings_path, mcp_path, hook


def build_argv(
    command: Sequence[str],
    flags: CliFlags,
    spec: RunSpec,
    settings_path: Path,
    mcp_path: Path,
) -> list[str]:
    """The ``claude -p`` argv (prompt on stdin, no positional argument)."""
    argv = [
        *command,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        "default",
        "--settings",
        str(settings_path),
        "--mcp-config",
        str(mcp_path),
        "--setting-sources",
        "",
        "--disallowedTools",
        ",".join(DISALLOWED_TOOLS),
    ]
    if flags.strict_mcp_config:
        argv.append("--strict-mcp-config")
    if flags.max_turns:
        argv += ["--max-turns", str(spec.max_turns)]
    if spec.model:
        argv += ["--model", spec.model]
    if spec.resume_session_ref is not None:
        argv += ["--resume", spec.resume_session_ref]
    return argv


REQUIRED_FLAGS = ("--setting-sources", "--strict-mcp-config")


def missing_flags(flags: CliFlags) -> list[str]:
    """Required isolation flags the CLI's ``--help`` does not list: without
    ``--setting-sources`` the service repo's ``.claude`` settings could switch
    hooks off, without ``--strict-mcp-config`` its ``.mcp.json`` servers would
    load."""
    present = {
        "--setting-sources": flags.setting_sources,
        "--strict-mcp-config": flags.strict_mcp_config,
    }
    return [f for f in REQUIRED_FLAGS if not present[f]]


PREFLIGHT_TIMEOUT = 30.0


def _git_bash() -> str | None:
    """Git for Windows' bash, which Claude Code on Windows runs commands with
    (``CLAUDE_CODE_GIT_BASH_PATH`` or ``<git>\\..\\..\\bin\\bash.exe``)."""
    configured = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if configured and Path(configured).is_file():
        return configured
    git = shutil.which("git")
    if git:
        candidate = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def hook_shells(command: str) -> list[str | list[str]]:
    """Every shell the hook command may run under: ``/bin/sh -c`` on POSIX;
    ``cmd /d /s /c`` and (if present) Git Bash on Windows."""
    if sys.platform != "win32":
        return [["/bin/sh", "-c", command]]
    comspec = os.environ.get("COMSPEC") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"
    )
    shells: list[str | list[str]] = [f'"{comspec}" /d /s /c "{command}"']
    bash = _git_bash()
    if bash:
        shells.append([bash, "-c", command])
    return shells


def preflight_hook(
    command: str, env: Mapping[str, str], cwd: str, preflight_id: str
) -> None:
    """Run the exact hook command once per shell with a probe the gate server
    always denies; anything but exit 2 with the ``preflight`` deny (e.g. exit
    127 for a missing interpreter, which Claude Code would treat as a
    non-blocking error and run the tool) → ``hook_preflight_failed``."""
    payload = json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "OrchestraPreflight",
            "tool_input": {},
            "tool_use_id": preflight_id,
        }
    ).encode("utf-8")
    for shell in hook_shells(command):
        try:
            proc = subprocess.run(
                shell,
                input=payload,
                capture_output=True,
                env=dict(env),
                cwd=cwd,
                timeout=PREFLIGHT_TIMEOUT,
                check=False,
            )
            doc = json.loads(proc.stdout.decode("utf-8"))
            reason = doc["hookSpecificOutput"]["permissionDecisionReason"]
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            raise RunConfigError("hook_preflight_failed") from None
        if proc.returncode != 2 or reason != "preflight":
            raise RunConfigError("hook_preflight_failed")
