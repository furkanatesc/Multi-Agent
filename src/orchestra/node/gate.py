"""The node permission gate: decides every tool call of one agent run.

This is the node's security boundary, and it fails closed. :func:`classify`
turns a tool call into an :class:`Action`; :class:`Gate` decides it:

- ``Read`` (Read/Glob/Grep/LS inside cwd), ``Local`` (``TodoWrite``) and
  ``Orchestrator`` (exactly the names in ``ports.ORCHESTRATOR_TOOLS``;
  scope-checked by the hub itself) are allowed locally;
- a read-listed ``Command`` is allowed locally (P0 M2) and counted in
  ``local_allows``;
- every ``Edit`` and every other ``Command`` (COMMAND, RESTART, DEPLOY,
  SEND) goes to the hub's ``authorize``, so each attempt is traced. In the
  ``read`` and ``plan`` profiles the gate denies them even when the hub
  allowed (``profile_read_only``, defence in depth): only ``change`` can
  ever edit or run a non-read-listed command, and only on the hub's allow;
- ``Denied`` actions never reach the hub: ``outside_cwd``,
  ``protected_path``, ``device_name``, ``glob_braces``, ``bad_input``,
  ``unsafe_command_chars``, ``unknown_tool``, ``network_or_subagent``
  (WebFetch, WebSearch, Task, Agent in every profile).

Commands: a Bash/PowerShell command whose raw text holds anything but
printable characters, space and tab (line breaks, any C0/C1 control, U+0085,
U+2028/2029, format characters such as zero-width ones, NBSP and every other
non-ASCII space) is denied ``unsafe_command_chars`` before classification.
Otherwise normalisation could fold a line break into a space and the hub
would authorise a different command from the one the shell runs. Only a
printable-ASCII command without shell metacharacters can be read-listed.

A hub denial ``per_action_approval_required`` in the ``change`` profile is
pending: ``action_approval`` with a step index, ``escalate`` without one
(automatic policy). Once pending, that call and every later call of the run
is denied ``pending_approval`` without calling the hub; the runner is about
to interrupt. In the read-only profiles such a denial is a plain denial.
Any exception, including every hub error, denies ``gate_error:<Class>``.

Path containment: a backslash is a path separator on every OS (POSIX
included, where it would otherwise be a filename character). Every
path-bearing input (``file_path``, ``path``, ``notebook_path``, Glob's
``pattern`` and Grep's ``glob`` when they look like a path) must resolve,
with ``Path.resolve(strict=False)`` so symlinks are followed, inside cwd.
The comparison uses path parts (``os.path.normcase`` per part:
case-insensitive on Windows), never a string prefix. UNC and
device paths (any two leading separators, ``\\\\server``, ``/\\server``,
``\\\\?\\``, ``\\\\.\\``, or a UNC drive), other drives and ``~`` are denied
before any filesystem call, so no path ever makes an SMB/NTLM connection.
Windows device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9, CONIN$, CONOUT$,
with any extension) in any part are denied ``device_name``. Glob/Grep globs
may hold no ``..`` part and no part that can match ``..`` (``[.][.]``,
``.*``, ...): ``**/..`` can climb out where a lexical resolve would not.
They may also hold no ``{``/``}`` (``glob_braces``), because brace
alternatives (``{..,src}``) are not checked. Grep's ``pattern`` is a
regular expression over file contents, not a path, and is not checked.

Edits of the agent-control files ``.git``, ``.claude`` and ``.mcp.json``
(hooks, settings, MCP servers) are denied ``protected_path``. This covers
the Edit-class tools only and is defence in depth. A change-profile command
the hub allows can still write ``.git`` or ``.claude`` through the shell;
the hub's command authorisation is the boundary for those writes.

Logging carries the tool name, verdict, reason and counts, never tool input.
"""

from __future__ import annotations

import os
import re
import threading
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath

from src.core.logging import logger
from src.orchestra.core.commands import (
    has_shell_metachar,
    matches_any,
    normalize_command,
)
from src.orchestra.core.types import PlanStep, Policy, StepCategory
from src.orchestra.node.models import Claim, Profile, ServiceCommands
from src.orchestra.node.ports import ORCHESTRATOR_TOOLS, GateVerdict, NodeTransport
from src.orchestra.node.tools import PlanRejected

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
UNSAFE_COMMAND_CHARS = "unsafe_command_chars"
GLOB_BRACES = "glob_braces"
DEVICE_NAME = "device_name"
TARGET_OUTSIDE_SERVICE = "target_outside_service"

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
_SEPARATORS = "\\/"
_PART_SPLIT = re.compile(r"[\\/]")
_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{base}{n}" for base in ("COM", "LPT") for n in "123456789\u00b9\u00b2\u00b3"}
)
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


class _Refused(Exception):  # noqa: N818
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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
        or tool in ORCHESTRATOR_TOOLS
    )
    if not known:
        return Denied(UNKNOWN_TOOL)
    if not isinstance(tool_input, Mapping) or not all(
        isinstance(k, str) for k in tool_input
    ):
        return Denied(BAD_INPUT)
    if tool in ORCHESTRATOR_TOOLS:
        return Orchestrator(tool)
    if tool in LOCAL_TOOLS:
        return Local(tool)
    root = cwd.resolve(strict=False)
    try:
        if tool in _COMMAND_TOOLS:
            raw = tool_input.get("command")
            if isinstance(raw, str) and not _safe_command_text(raw):
                return Denied(UNSAFE_COMMAND_CHARS)
            return _command(_required_str(tool_input, "command"), commands)
        if tool in _EDIT_PATH_KEY:
            return _edit(_required_str(tool_input, _EDIT_PATH_KEY[tool]), root)
        return _read(tool, tool_input, root)
    except _BadInput:
        return Denied(BAD_INPUT)
    except _Outside:
        return Denied(OUTSIDE_CWD)
    except _Refused as refused:
        return Denied(refused.reason)


def _safe_command_text(raw: str) -> bool:
    """Only printable characters, space and tab. ``str.isprintable`` is False
    for every Cc/Cf/Zl/Zp/Zs character except the ASCII space; the category
    check is belt and braces for format characters."""
    return all(
        ch == "\t" or (ch.isprintable() and unicodedata.category(ch) != "Cf")
        for ch in raw
    )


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
    if (
        raw.isascii()
        and not has_shell_metachar(raw)
        and matches_any(commands.read, text)
    ):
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
    """A glob that looks like a path must stay inside cwd; no part may match
    ``..`` and no brace alternatives (they are not checked)."""
    if "{" in pattern or "}" in pattern:
        raise _Refused(GLOB_BRACES)
    _precheck(pattern)
    for part in _PART_SPLIT.split(pattern):
        if part == ".." or (part.strip("*") and fnmatchcase("..", part)):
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


def _precheck(raw: str) -> None:
    """String-only checks that must run before any filesystem call."""
    if len(raw) >= 2 and raw[0] in _SEPARATORS and raw[1] in _SEPARATORS:
        raise _Outside  # UNC (any separator mix), \\?\ and \\.\ device paths
    drive = PureWindowsPath(raw).drive
    if len(drive) >= 2 and drive[0] in _SEPARATORS and drive[1] in _SEPARATORS:
        raise _Outside
    if raw.startswith("~"):
        raise _Outside  # home expansion
    for part in _PART_SPLIT.split(raw):
        stem = part.split(":", 1)[0].split(".", 1)[0].rstrip(" ").upper()
        if stem in _DEVICE_NAMES:
            raise _Refused(DEVICE_NAME)


def _contained(raw: str, root: Path) -> Path:
    """`raw` resolved (symlinks followed); raises _Outside unless inside root."""
    _precheck(raw)
    drive = _DRIVE.match(raw)
    if drive is not None and os.path.normcase(drive.group(0)) != os.path.normcase(
        root.drive
    ):
        raise _Outside
    candidate = Path(_with_slashes(raw))
    if not candidate.is_absolute():
        candidate = root / candidate  # a rooted "\\x" keeps root's drive only
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, ValueError, RuntimeError) as exc:
        raise _BadInput from exc
    if not _inside(resolved, root):
        raise _Outside
    return resolved


def _with_slashes(raw: str) -> str:
    """`raw` with every backslash turned into ``/``: a separator on every OS.

    On POSIX a backslash is an ordinary filename character, so ``..\\a.py``
    would name a file inside cwd while the same input means the parent's
    ``a.py`` on Windows. The gate must not depend on the OS it runs on, and
    an agent-supplied backslash is never meant as part of a name, so it is a
    separator everywhere. Windows already treats both alike: no change there."""
    return raw.replace("\\", "/")


def _inside(path: Path, root: Path) -> bool:
    parts = [os.path.normcase(p) for p in path.parts]
    base = [os.path.normcase(p) for p in root.parts]
    return len(parts) >= len(base) and parts[: len(base)] == base


def _canonical_part(part: str) -> str:
    """Windows treats ``.git.``, ``.GIT`` and ``.git::$INDEX_ALLOCATION`` as
    ``.git``: drop a stream suffix and trailing dots/spaces, fold case."""
    return os.path.normcase(part.split(":", 1)[0].rstrip(" .") or part).lower()


# -- plan targets --------------------------------------------------------------------


def normalize_plan(steps: Sequence[PlanStep], cwd: Path) -> tuple[PlanStep, ...]:
    """`steps` with every target in the form the gate sends to ``authorize``.

    The hub matches a plan step by exact ``(category, target)``, so a plan
    must say what the gate will say in the change run:

    - EDIT: the path resolved with the gate's own containment rules against
      the planning cwd (the service folder) and written POSIX-relative to it
      (``src/x.py``); the change run's worktree gives the same relative path.
      Outside cwd, a UNC/device/``~`` path, a Windows device name, unsafe
      characters or cwd itself → ``target_outside_service: <i>``; an
      agent-control file → ``protected_path: <i>``.
    - every other category: :func:`normalize_command`; a command with
      characters the gate refuses → ``unsafe_command_chars: <i>``.

    Raises :class:`PlanRejected` (code with the step index, never content).
    Idempotent on its own output."""
    root = cwd.resolve(strict=False)
    out: list[PlanStep] = []
    for i, step in enumerate(steps):
        category = StepCategory(step.category)
        target = _plan_target(category, step.target, root, i)
        out.append(PlanStep(category, target, step.detail))
    return tuple(out)


def _plan_target(category: StepCategory, raw: str, root: Path, i: int) -> str:
    if category is not StepCategory.EDIT:
        if not _safe_command_text(raw):
            raise PlanRejected(f"{UNSAFE_COMMAND_CHARS}: {i}")
        return normalize_command(raw)
    path = raw.strip()
    if not path or not _safe_command_text(path):
        raise PlanRejected(f"{TARGET_OUTSIDE_SERVICE}: {i}")
    try:
        action = _edit(path, root)
    except (_BadInput, _Outside, _Refused):
        raise PlanRejected(f"{TARGET_OUTSIDE_SERVICE}: {i}") from None
    if isinstance(action, Denied):
        raise PlanRejected(f"{action.reason}: {i}")
    if not isinstance(action, Edit):  # pragma: no cover - _edit returns these two
        raise PlanRejected(f"{TARGET_OUTSIDE_SERVICE}: {i}")
    return action.rel_path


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
        self._denials: list[tuple[str, str]] = []
        self.local_allows = 0

    @property
    def denials(self) -> list[tuple[str, str]]:
        """A snapshot copy of ``(tool, reason)`` per denied call, in order."""
        with self._lock:
            return list(self._denials)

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
                self._denials.append((shown, verdict.reason))
            if verdict.pending != "none":
                self._pending = verdict
            denials = len(self._denials)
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
