"""The node permission gate: decides every tool call of one agent run.

This is the node's security boundary, and it fails closed. :func:`classify`
turns a tool call into an :class:`Action`; :class:`Gate` decides it:

- ``Read`` (Read/Glob/Grep/LS inside cwd), ``Local`` (``TodoWrite``) and
  ``Orchestrator`` (``mcp__orchestrator__*``, scope-checked by the hub
  itself) are allowed locally;
- a read-listed ``Command`` is allowed locally (P0 M2) and counted in
  ``local_allows``;
- every ``Edit`` and every other ``Command`` (COMMAND, RESTART, DEPLOY,
  SEND) goes to the hub's ``authorize``, so each attempt is traced. In the
  ``read`` and ``plan`` profiles the gate denies them even when the hub
  allowed (``profile_read_only``, defence in depth): only ``change`` can
  ever edit or run a non-read-listed command, and only on the hub's allow;
- ``Denied`` actions never reach the hub: ``outside_cwd``,
  ``protected_path``, ``bad_input``, ``unknown_tool``,
  ``network_or_subagent`` (WebFetch, WebSearch, Task, Agent in every
  profile).

A hub denial ``per_action_approval_required`` in the ``change`` profile is
pending: ``action_approval`` with a step index, ``escalate`` without one
(automatic policy). Once pending, that call and every later call of the run
is denied ``pending_approval`` without calling the hub; the runner is about
to interrupt. In the read-only profiles such a denial is a plain denial.
Any exception, including every hub error, denies ``gate_error:<Class>``.

Path containment: every path-bearing input (``file_path``, ``path``,
``notebook_path``, Glob's ``pattern`` and Grep's ``glob`` when they look
like a path) must resolve, with ``Path.resolve(strict=False)`` so symlinks
are followed, inside cwd. The comparison uses path parts (``os.path.normcase``
per part: case-insensitive on Windows), never a string prefix. UNC and
device paths (``\\\\server``, ``\\\\?\\``, ``\\\\.\\``), other drives and
``~`` are denied before resolving; Glob/Grep globs may not hold a ``..``
part (``**/..`` can climb out where a lexical resolve would not). Grep's
``pattern`` is a regular expression over file contents, not a path, and is
not checked. Edits of the agent-control files ``.git``, ``.claude`` and
``.mcp.json`` (hooks, settings, MCP servers: code execution outside the
gate) are denied ``protected_path``.

Logging carries the tool name, verdict, reason and counts, never tool input.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from src.core.logging import logger
from src.orchestra.core.commands import (
    has_shell_metachar,
    matches_any,
    normalize_command,
)
from src.orchestra.core.types import Policy, StepCategory
from src.orchestra.node.models import Claim, Profile, ServiceCommands
from src.orchestra.node.ports import GateVerdict, NodeTransport

OUTSIDE_CWD = "outside_cwd"
PROTECTED_PATH = "protected_path"
BAD_INPUT = "bad_input"
UNKNOWN_TOOL = "unknown_tool"
NETWORK_OR_SUBAGENT = "network_or_subagent"
PROFILE_READ_ONLY = "profile_read_only"
PENDING_APPROVAL = "pending_approval"
PER_ACTION = "per_action_approval_required"  # core DenyReason value
GATE_ERROR = "gate_error"
HUB_DENIED = "hub_denied"  # a hub denial that carried no reason

ORCHESTRATOR_PREFIX = "mcp__orchestrator__"
NETWORK_OR_SUBAGENT_TOOLS = frozenset({"WebFetch", "WebSearch", "Task", "Agent"})
LOCAL_TOOLS = frozenset({"TodoWrite"})
_EDIT_PATH_KEY = {
    "Edit": "file_path",
    "Write": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}
_COMMAND_TOOLS = frozenset({"Bash", "PowerShell"})
_PROTECTED_PARTS = frozenset({".git", ".claude", ".mcp.json"})
_CHANGE_PROFILE: Profile = "change"

_DRIVE = re.compile(r"^[A-Za-z]:")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")
_INVALID_NAME = "<invalid>"

# -- actions -------------------------------------------------------------------------


@dataclass(frozen=True)
class Read:
    path: Path


@dataclass(frozen=True)
class Edit:
    rel_path: str  # POSIX-style, relative to cwd


@dataclass(frozen=True)
class Command:
    """`text` is whitespace-normalised. `read_listed` commands (category
    COMMAND) are decided locally; every other command goes to the hub."""

    text: str
    category: StepCategory
    read_listed: bool = False


@dataclass(frozen=True)
class Orchestrator:
    tool: str


@dataclass(frozen=True)
class Local:
    tool: str


@dataclass(frozen=True)
class Denied:
    reason: str


Action = Read | Edit | Command | Orchestrator | Local | Denied


class _BadInput(Exception):  # noqa: N818
    pass


class _Outside(Exception):  # noqa: N818
    pass


# -- classification ------------------------------------------------------------------


def classify(
    tool: str,
    tool_input: Mapping[str, object],
    cwd: Path,
    commands: ServiceCommands,
) -> Action:
    """The action of one tool call; never allows anything by itself.

    Raises only on unexpected errors (the gate turns those into a denial)."""
    if not isinstance(tool, str):
        return Denied(UNKNOWN_TOOL)
    if tool in NETWORK_OR_SUBAGENT_TOOLS:
        return Denied(NETWORK_OR_SUBAGENT)
    known = (
        tool in _COMMAND_TOOLS
        or tool in _EDIT_PATH_KEY
        or tool in ("Read", "Glob", "Grep", "LS")
        or tool in LOCAL_TOOLS
        or _is_orchestrator(tool)
    )
    if not known:
        return Denied(UNKNOWN_TOOL)
    if not isinstance(tool_input, Mapping) or not all(
        isinstance(k, str) for k in tool_input
    ):
        return Denied(BAD_INPUT)
    if _is_orchestrator(tool):
        return Orchestrator(tool)
    if tool in LOCAL_TOOLS:
        return Local(tool)
    root = cwd.resolve(strict=False)
    try:
        if tool in _COMMAND_TOOLS:
            return _command(_required_str(tool_input, "command"), commands)
        if tool in _EDIT_PATH_KEY:
            return _edit(_required_str(tool_input, _EDIT_PATH_KEY[tool]), root)
        return _read(tool, tool_input, root)
    except _BadInput:
        return Denied(BAD_INPUT)
    except _Outside:
        return Denied(OUTSIDE_CWD)


def _is_orchestrator(tool: str) -> bool:
    return tool.startswith(ORCHESTRATOR_PREFIX) and len(tool) > len(ORCHESTRATOR_PREFIX)


def _required_str(tool_input: Mapping[str, object], key: str) -> str:
    value = tool_input.get(key)
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise _BadInput
    return value


def _optional_str(tool_input: Mapping[str, object], key: str) -> str | None:
    if key not in tool_input:
        return None
    return _required_str(tool_input, key)


def _command(raw: str, commands: ServiceCommands) -> Command:
    text = normalize_command(raw)
    for category, globs in commands.actions.items():
        if matches_any(globs, text):
            return Command(text, StepCategory(category))
    if not has_shell_metachar(raw) and matches_any(commands.read, text):
        return Command(text, StepCategory.COMMAND, read_listed=True)
    return Command(text, StepCategory.COMMAND)


def _edit(raw: str, root: Path) -> Action:
    resolved = _contained(raw, root)
    rel = resolved.parts[len(root.parts) :]
    if not rel:
        raise _BadInput  # the working directory itself
    if any(_canonical_part(p) in _PROTECTED_PARTS for p in rel):
        return Denied(PROTECTED_PATH)
    return Edit("/".join(rel))


def _read(tool: str, tool_input: Mapping[str, object], root: Path) -> Action:
    if tool == "Read":
        return Read(_contained(_required_str(tool_input, "file_path"), root))
    path = _optional_str(tool_input, "path")
    base = root if path is None else _contained(path, root)
    if tool == "Glob":
        _check_glob(_required_str(tool_input, "pattern"), root)
    elif tool == "Grep":
        _required_str(tool_input, "pattern")  # a regex over contents, not a path
        glob = _optional_str(tool_input, "glob")
        if glob is not None:
            _check_glob(glob, root)
    return Read(base)


def _check_glob(pattern: str, root: Path) -> None:
    """A glob that looks like a path must stay inside cwd; ``..`` never."""
    if ".." in re.split(r"[\\/]", pattern):
        raise _Outside
    looks_like_path = (
        "/" in pattern
        or "\\" in pattern
        or _DRIVE.match(pattern) is not None
        or pattern.startswith("~")
        or os.path.isabs(pattern)
    )
    if looks_like_path:
        _contained(pattern, root)


def _contained(raw: str, root: Path) -> Path:
    """`raw` resolved (symlinks followed); raises _Outside unless inside root."""
    if raw.startswith(("\\\\", "//", "~")):
        raise _Outside  # UNC, \\?\ and \\.\ device paths, home expansion
    drive = _DRIVE.match(raw)
    if drive is not None and os.path.normcase(drive.group(0)) != os.path.normcase(
        root.drive
    ):
        raise _Outside
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate  # a rooted "\\x" keeps root's drive only
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, ValueError, RuntimeError) as exc:
        raise _BadInput from exc
    if not _inside(resolved, root):
        raise _Outside
    return resolved


def _inside(path: Path, root: Path) -> bool:
    parts = [os.path.normcase(p) for p in path.parts]
    base = [os.path.normcase(p) for p in root.parts]
    return len(parts) >= len(base) and parts[: len(base)] == base


def _canonical_part(part: str) -> str:
    """Windows treats ``.git.``, ``.GIT`` and ``.git::$INDEX_ALLOCATION`` as
    ``.git``: drop a stream suffix and trailing dots/spaces, fold case."""
    return os.path.normcase(part.split(":", 1)[0].rstrip(" .") or part).lower()


# -- the gate ------------------------------------------------------------------------


class Gate:
    """``GatePort`` for one run; thread-safe (one decision at a time)."""

    def __init__(
        self,
        transport: NodeTransport,
        request_id: str,
        profile: Profile,
        cwd: Path,
        commands: ServiceCommands,
        policy: Policy,
    ) -> None:
        self._transport = transport
        self._request_id = request_id
        # Any profile other than "change" (unknown ones too) is read-only.
        self._may_change = profile == _CHANGE_PROFILE
        self._profile = profile
        self._cwd = cwd.resolve(strict=False)
        self._commands = commands
        self.policy = policy  # informational; the hub decides by its own copy
        self._lock = threading.Lock()
        self._pending: GateVerdict | None = None
        self.denials: list[tuple[str, str]] = []
        self.local_allows = 0

    def pending(self) -> GateVerdict | None:
        with self._lock:
            return self._pending

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        name = tool if isinstance(tool, str) and _SAFE_NAME.match(tool) else None
        with self._lock:
            try:
                if self._pending is not None:
                    verdict = _deny(PENDING_APPROVAL)
                else:
                    verdict = self._decide(tool, tool_input)
            except Exception as exc:  # noqa: BLE001 - fail closed on anything
                verdict = _deny(f"{GATE_ERROR}:{type(exc).__name__}")
            shown = name or _INVALID_NAME
            if not verdict.allow:
                self.denials.append((shown, verdict.reason))
            if verdict.pending != "none":
                self._pending = verdict
            denials = len(self.denials)
        if not verdict.allow:
            logger.info(
                "orchestra.gate_denied",
                request_id=self._request_id,
                tool=shown,
                reason=verdict.reason,
                pending=verdict.pending,
                denials=denials,
            )
        return verdict

    def _decide(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        action = classify(tool, tool_input, self._cwd, self._commands)
        if isinstance(action, Denied):
            return _deny(action.reason)
        if isinstance(action, Read | Local | Orchestrator):
            return GateVerdict(True, "", "none", None)
        if isinstance(action, Command) and action.read_listed:
            self.local_allows += 1
            return GateVerdict(True, "", "none", None)
        if isinstance(action, Edit):
            category, target = StepCategory.EDIT, action.rel_path
        elif isinstance(action, Command):
            category, target = action.category, action.text
        else:  # pragma: no cover - Action is closed; fail closed anyway
            return _deny(UNKNOWN_TOOL)
        return self._authorize(category, target)

    def _authorize(self, category: StepCategory, target: str) -> GateVerdict:
        auth = self._transport.authorize(self._request_id, category, target)
        allowed = auth.allowed
        if not isinstance(allowed, bool):
            raise TypeError("authorization.allowed")
        reason = str(auth.reason)
        step = auth.step_index
        if step is not None and (isinstance(step, bool) or not isinstance(step, int)):
            raise TypeError("authorization.step_index")
        if allowed:
            if not self._may_change:
                return _deny(PROFILE_READ_ONLY)
            return GateVerdict(True, reason, "none", step)
        if reason == PER_ACTION and self._may_change:
            if step is not None:
                return GateVerdict(False, reason, "action_approval", step)
            return GateVerdict(False, reason, "escalate", None)
        return _deny(reason or HUB_DENIED)


def _deny(reason: str) -> GateVerdict:
    return GateVerdict(False, reason, "none", None)


def make_gate(transport: NodeTransport, claim: Claim, cwd: Path) -> Gate:
    """The ``GateFactory`` of the node: profile, commands and policy come from
    the claim (never from request text)."""
    return Gate(
        transport,
        claim.request_id,
        claim.profile,
        cwd,
        claim.commands,
        claim.service.policy,
    )
