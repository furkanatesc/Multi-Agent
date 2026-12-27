"""The pieces of one CLI run's command line: argv, the child environment,
the ``--settings`` / ``--mcp-config`` JSON files and the ``--help`` probe
(see ``runtime_cli`` for the rationale, ruling R8)."""

from __future__ import annotations

import json
import re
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


def hook_command(python: str, script: str) -> str:
    """``"<python>" -I "<script>"`` with forward slashes, the same under sh,
    bash and cmd. A path holding a quote, ``$``, a backtick, ``%``, ``!``, a
    backslash (after conversion) or a line break is refused (ConfigError)."""
    parts = []
    for raw in (python, script):
        windows = sys.platform == "win32" or _DRIVE.match(raw) is not None
        path = raw.replace("\\", "/") if windows else raw
        if not path or _UNSAFE_IN_COMMAND.search(path):
            raise ConfigError("interpreter or hook path is not safe in a shell command")
        parts.append(f'"{path}"')
    return f"{parts[0]} -I {parts[1]}"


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


def write_run_files(tmp: Path, profile: str, url: str, key: str) -> tuple[Path, Path]:
    """Write ``settings.json`` (the PreToolUse hook) and ``mcp.json`` (the
    ``orchestrator`` stdio server) into `tmp`; no secret but the gate key."""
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
    return settings_path, mcp_path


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
