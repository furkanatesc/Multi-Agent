"""The node permission gate: classification, containment, profiles, fail-closed."""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

from src.orchestra.core.types import Policy, StepCategory
from src.orchestra.node.gate import (
    Command,
    Denied,
    Edit,
    Gate,
    Local,
    Orchestrator,
    Read,
    classify,
    make_gate,
)
from src.orchestra.node.models import Authorization, Profile, ServiceCommands
from src.orchestra.node.ports import (
    GatePort,
    GateVerdict,
    HubConflict,
    HubUnavailable,
    NodeAuthError,
    NodeTransport,
)
from tests.orchestra.node.fakes import FakeTransport, make_claim

WINDOWS = sys.platform == "win32"
win_only = pytest.mark.skipif(not WINDOWS, reason="Windows path semantics")

COMMANDS = ServiceCommands(
    read=("git status", "git log*", "pytest*"),
    actions={
        StepCategory.RESTART: ("systemctl restart api", "pytest --restart*"),
        StepCategory.DEPLOY: ("make deploy*",),
    },
    automatic=("pytest*",),
)


@dataclass
class HubStub:
    """Only ``authorize``: answers with `answer` or raises `error`."""

    answer: Authorization = Authorization(True, "", None)
    error: Exception | None = None
    calls: list[tuple[str, StepCategory, str]] = field(default_factory=list)

    def authorize(
        self, request_id: str, category: StepCategory, target: str
    ) -> Authorization:
        self.calls.append((request_id, category, target))
        if self.error is not None:
            raise self.error
        return self.answer


def _gate(
    hub: HubStub,
    cwd: Path,
    profile: Profile = "change",
    commands: ServiceCommands = COMMANDS,
) -> Gate:
    return Gate(
        cast(NodeTransport, hub), "req-1", profile, cwd, commands, Policy.APPROVED
    )


def _symlink_or_skip(link: Path, target: Path, *, directory: bool) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("os.symlink unavailable (Windows without developer mode)")


# -- classify ----------------------------------------------------------------------


@pytest.fixture
def svc(tmp_path: Path) -> Path:
    cwd = tmp_path / "svc"
    (cwd / "src").mkdir(parents=True)
    (cwd / "src" / "app.py").write_text("x", encoding="utf-8")
    (tmp_path / "svc-other").mkdir()
    return cwd


def test_classify_reads_inside_cwd(svc: Path) -> None:
    got = classify("Read", {"file_path": "src/app.py"}, svc, COMMANDS)
    assert isinstance(got, Read)
    assert got.path == (svc / "src" / "app.py").resolve()
    absolute = classify(
        "Read", {"file_path": str(svc / "src" / "app.py")}, svc, COMMANDS
    )
    assert isinstance(absolute, Read)
    assert isinstance(
        classify("Read", {"file_path": "src/../src/app.py"}, svc, COMMANDS), Read
    )
    assert isinstance(classify("Glob", {"pattern": "**/*.py"}, svc, COMMANDS), Read)
    assert isinstance(
        classify("Glob", {"pattern": "*.py", "path": "src"}, svc, COMMANDS), Read
    )
    assert isinstance(classify("Grep", {"pattern": r"\d+/x"}, svc, COMMANDS), Read)
    assert isinstance(
        classify("Grep", {"pattern": "a", "glob": "*.py"}, svc, COMMANDS), Read
    )
    assert isinstance(classify("LS", {}, svc, COMMANDS), Read)  # missing path = cwd
    assert isinstance(classify("LS", {"path": str(svc)}, svc, COMMANDS), Read)


def _outside_cases(svc: Path) -> list[tuple[str, dict[str, object]]]:
    other = svc.parent / "svc-other"
    return [
        ("Read", {"file_path": "../svc-other/x"}),
        ("Read", {"file_path": str(other / "x")}),  # string-prefix sibling
        ("Read", {"file_path": str(svc.parent)}),
        ("Read", {"file_path": "src/../../x"}),
        ("Read", {"file_path": "~/secrets.txt"}),
        ("Read", {"file_path": "~"}),
        ("Read", {"file_path": "/etc/passwd"}),
        ("Read", {"file_path": "\\\\server\\share\\x"}),
        ("Read", {"file_path": "//server/share/x"}),
        ("Read", {"file_path": "\\\\?\\" + str(svc / "src" / "app.py")}),
        ("Read", {"file_path": "\\\\.\\PhysicalDrive0"}),
        ("Read", {"file_path": "D:\\x"}),
        ("Read", {"file_path": "Z:x"}),
        ("Write", {"file_path": "../evil.py", "content": "x"}),
        (
            "Edit",
            {"file_path": str(other / "a.py"), "old_string": "", "new_string": ""},
        ),
        ("MultiEdit", {"file_path": "..\\a.py", "edits": []}),
        ("NotebookEdit", {"notebook_path": "../n.ipynb", "new_source": ""}),
        ("Glob", {"pattern": "../**/*.py"}),
        ("Glob", {"pattern": "**/../../*"}),
        ("Glob", {"pattern": "*.py", "path": ".."}),
        ("Glob", {"pattern": str(other / "*")}),
        ("Glob", {"pattern": "/etc/*"}),
        ("Grep", {"pattern": "x", "path": "../svc-other"}),
        ("Grep", {"pattern": "x", "glob": "../**/*.env"}),
        ("LS", {"path": ".."}),
    ]


def test_classify_denies_paths_outside_cwd(svc: Path) -> None:
    for tool, tool_input in _outside_cases(svc):
        got = classify(tool, tool_input, svc, COMMANDS)
        assert got == Denied("outside_cwd"), (tool, tool_input)


@pytest.mark.parametrize(
    "tool, key",
    [
        ("Read", "file_path"),
        ("Edit", "file_path"),
        ("Write", "file_path"),
        ("MultiEdit", "file_path"),
        ("NotebookEdit", "notebook_path"),
        ("LS", "path"),
        ("Glob", "path"),
        ("Grep", "path"),
    ],
)
def test_backslash_is_a_separator_on_every_os(svc: Path, tool: str, key: str) -> None:
    """On POSIX a backslash would be a filename character: ``sub\\..\\..\\x``
    would name one odd file inside cwd. The gate treats it as a separator on
    every OS, so this runs (and must hold) on Linux CI as well."""
    extra: dict[str, object] = {"pattern": "*"} if tool in ("Glob", "Grep") else {}
    for raw in ("sub\\..\\..\\x", "..\\a.py", "src\\..\\..\\svc-other\\x"):
        got = classify(tool, {key: raw, **extra}, svc, COMMANDS)
        assert got == Denied("outside_cwd"), (tool, raw)
    inside = classify(tool, {key: "src\\a.py", **extra}, svc, COMMANDS)
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        assert inside == Edit("src/a.py")
    else:
        assert inside == Read(svc.resolve() / "src" / "a.py")


def test_backslash_glob_patterns_are_checked_on_every_os(svc: Path) -> None:
    for pattern in ("..\\*.py", "src\\..\\..\\*", "**\\..\\x"):
        assert classify("Glob", {"pattern": pattern}, svc, COMMANDS) == Denied(
            "outside_cwd"
        ), pattern
    assert isinstance(classify("Glob", {"pattern": "src\\*.py"}, svc, COMMANDS), Read)


def test_plan_targets_treat_backslash_as_a_separator_on_every_os(svc: Path) -> None:
    from src.orchestra.core.types import PlanStep
    from src.orchestra.node.gate import normalize_plan
    from src.orchestra.node.tools import PlanRejected

    steps = (PlanStep(StepCategory.EDIT, "src\\a.py", "d"),)
    assert normalize_plan(steps, svc) == (PlanStep(StepCategory.EDIT, "src/a.py", "d"),)
    for raw in ("sub\\..\\..\\x", "..\\a.py"):
        with pytest.raises(PlanRejected) as rejected:
            normalize_plan((PlanStep(StepCategory.EDIT, raw, "d"),), svc)
        assert rejected.value.code == "target_outside_service: 0", raw


@win_only
def test_classify_windows_case_and_drives(svc: Path) -> None:
    upper = str(svc / "src" / "app.py").upper()
    assert isinstance(classify("Read", {"file_path": upper}, svc, COMMANDS), Read)
    other_drive = "D:" if svc.drive.upper() != "D:" else "E:"
    for raw in (other_drive + "\\x", other_drive + "x", "\\x", "\\Windows\\win.ini"):
        got = classify("Read", {"file_path": raw}, svc, COMMANDS)
        assert got == Denied("outside_cwd"), raw
    mixed = str(svc).swapcase() + "\\src\\app.py"
    assert isinstance(classify("Read", {"file_path": mixed}, svc, COMMANDS), Read)


def test_classify_denies_symlink_out(svc: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    _symlink_or_skip(svc / "link", outside, directory=True)
    for tool, tool_input in (
        ("Read", {"file_path": "link/secret.txt"}),
        ("Write", {"file_path": "link/new.txt", "content": "x"}),
        ("Glob", {"pattern": "*", "path": "link"}),
        ("Glob", {"pattern": "link/*"}),
    ):
        assert classify(tool, tool_input, svc, COMMANDS) == Denied("outside_cwd")


@win_only
def test_classify_denies_junction_out(svc: Path, tmp_path: Path) -> None:
    """A directory junction needs no privilege, so this runs on every Windows."""
    import _winapi  # type: ignore[import-not-found,unused-ignore]

    outside = tmp_path / "outside-j"
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(svc / "junction"))
    for tool, tool_input in (
        ("Read", {"file_path": "junction/secret.txt"}),
        ("Write", {"file_path": "junction\\new.txt", "content": "x"}),
        ("Grep", {"pattern": "x", "path": "junction"}),
        ("Glob", {"pattern": "junction/**"}),
    ):
        assert classify(tool, tool_input, svc, COMMANDS) == Denied("outside_cwd")


def test_classify_edits_are_posix_relative(svc: Path) -> None:
    got = classify(
        "Edit",
        {
            "file_path": str(svc / "src" / "app.py"),
            "old_string": "a",
            "new_string": "b",
        },
        svc,
        COMMANDS,
    )
    assert got == Edit("src/app.py")
    assert classify(
        "Write", {"file_path": "src\\new\\b.py", "content": ""}, svc, COMMANDS
    ) == (Edit("src/new/b.py") if WINDOWS else Edit("src\\new\\b.py"))
    assert classify(
        "NotebookEdit", {"notebook_path": "n.ipynb"}, svc, COMMANDS
    ) == Edit("n.ipynb")
    assert classify(
        "MultiEdit", {"file_path": "src/app.py", "edits": []}, svc, COMMANDS
    ) == (Edit("src/app.py"))


@pytest.mark.parametrize(
    "path",
    [
        ".git/hooks/pre-commit",
        ".git",
        ".claude/settings.json",
        ".mcp.json",
        "sub/.git/config",
    ]
    + (
        [".GIT/hooks/x", ".git./hooks/x", ".git::$INDEX_ALLOCATION/x"]
        if WINDOWS
        else []
    ),
)
def test_classify_denies_edits_of_agent_control_files(svc: Path, path: str) -> None:
    got = classify("Write", {"file_path": path, "content": "x"}, svc, COMMANDS)
    assert got == Denied("protected_path")


def test_classify_edit_of_cwd_itself_is_bad_input(svc: Path) -> None:
    assert classify(
        "Write", {"file_path": ".", "content": ""}, svc, COMMANDS
    ) == Denied("bad_input")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git status", Command("git status", StepCategory.COMMAND, read_listed=True)),
        (
            "  git   status  ",
            Command("git status", StepCategory.COMMAND, read_listed=True),
        ),
        (
            "git log --oneline -5",
            Command("git log --oneline -5", StepCategory.COMMAND, True),
        ),
        ("git\tlog", Command("git log", StepCategory.COMMAND, read_listed=True)),
        ("Git Status", Command("Git Status", StepCategory.COMMAND)),  # case-sensitive
        ("rm -rf .", Command("rm -rf .", StepCategory.COMMAND)),
        (
            "systemctl  restart   api",
            Command("systemctl restart api", StepCategory.RESTART),
        ),
        ("make deploy prod", Command("make deploy prod", StepCategory.DEPLOY)),
        # action globs win over read globs ("pytest*" is read-listed too)
        ("pytest --restart now", Command("pytest --restart now", StepCategory.RESTART)),
        ("pytest -q", Command("pytest -q", StepCategory.COMMAND, read_listed=True)),
        # shell metacharacters are never read-listed
        ("git log; rm -rf .", Command("git log; rm -rf .", StepCategory.COMMAND)),
        ("git log && rm x", Command("git log && rm x", StepCategory.COMMAND)),
        ("git log | sh", Command("git log | sh", StepCategory.COMMAND)),
        ("git log > out.txt", Command("git log > out.txt", StepCategory.COMMAND)),
        ("git log < in", Command("git log < in", StepCategory.COMMAND)),
        ("git log $(rm x)", Command("git log $(rm x)", StepCategory.COMMAND)),
        ("git log `rm x`", Command("git log `rm x`", StepCategory.COMMAND)),
        (
            "git log (Remove-Item x)",
            Command("git log (Remove-Item x)", StepCategory.COMMAND),
        ),
        ("git log @(rm x)", Command("git log @(rm x)", StepCategory.COMMAND)),
        ("git log $env:X", Command("git log $env:X", StepCategory.COMMAND)),
        ("git log {x}", Command("git log {x}", StepCategory.COMMAND)),
        # metacharacters do not hide an action category
        (
            "systemctl restart api",
            Command("systemctl restart api", StepCategory.RESTART),
        ),
        ("make deploy x; rm y", Command("make deploy x; rm y", StepCategory.DEPLOY)),
    ],
)
def test_classify_commands(svc: Path, command: str, expected: Command) -> None:
    for tool in ("Bash", "PowerShell"):
        assert classify(tool, {"command": command}, svc, COMMANDS) == expected


@pytest.mark.parametrize(
    ("tool", "tool_input", "expected"),
    [
        (
            "mcp__orchestrator__ask",
            {"to": "x"},
            Orchestrator("mcp__orchestrator__ask"),
        ),
        ("TodoWrite", {"todos": []}, Local("TodoWrite")),
        ("WebFetch", {"url": "https://x"}, Denied("network_or_subagent")),
        ("WebSearch", {"query": "x"}, Denied("network_or_subagent")),
        ("Task", {"prompt": "x"}, Denied("network_or_subagent")),
        ("Agent", {"prompt": "x"}, Denied("network_or_subagent")),
        ("mcp__orchestrator__", {}, Denied("unknown_tool")),
        ("mcp__other__run", {}, Denied("unknown_tool")),
        ("mcp__orchestrator_x__run", {}, Denied("unknown_tool")),
        ("NotebookRead", {"notebook_path": "n.ipynb"}, Denied("unknown_tool")),
        ("BashOutput", {"bash_id": "1"}, Denied("unknown_tool")),
        ("KillShell", {"shell_id": "1"}, Denied("unknown_tool")),
        ("bash", {"command": "git status"}, Denied("unknown_tool")),  # case-sensitive
        ("read", {"file_path": "a"}, Denied("unknown_tool")),
        ("", {}, Denied("unknown_tool")),
    ],
)
def test_classify_tools(
    svc: Path, tool: str, tool_input: dict[str, object], expected: object
) -> None:
    assert classify(tool, tool_input, svc, COMMANDS) == expected


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Bash", {}),
        ("Bash", {"command": 5}),
        ("Bash", {"command": "   "}),
        ("PowerShell", {"command": None}),
        ("Read", {}),
        ("Read", {"file_path": ""}),
        ("Read", {"file_path": ["a"]}),
        ("Read", {"file_path": "a\x00b"}),
        ("Edit", {"old_string": "a"}),
        ("Write", {"file_path": 3}),
        ("NotebookEdit", {"file_path": "n.ipynb"}),
        ("Glob", {}),
        ("Glob", {"pattern": "*", "path": 1}),
        ("Grep", {"pattern": 1}),
        ("Grep", {"pattern": "x", "glob": 2}),
        ("LS", {"path": None}),
    ],
)
def test_classify_bad_input(
    svc: Path, tool: str, tool_input: dict[str, object]
) -> None:
    assert classify(tool, tool_input, svc, COMMANDS) == Denied("bad_input")


def test_classify_non_mapping_input_is_bad_input(svc: Path) -> None:
    bad = cast(Mapping[str, object], ["file_path", "x"])
    assert classify("Read", bad, svc, COMMANDS) == Denied("bad_input")


# -- the gate ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "tool_input", "reason", "via_hub"),
    [
        (
            "Edit",
            {"file_path": "src/app.py", "old_string": "a", "new_string": "b"},
            "read_only_request",
            True,
        ),
        ("Bash", {"command": "rm -rf ."}, "read_only_request", True),
        ("WebFetch", {"url": "https://example.com"}, "network_or_subagent", False),
        (
            "Task",
            {"prompt": "do it", "subagent_type": "x"},
            "network_or_subagent",
            False,
        ),
        ("Read", {"file_path": "../svc-other/x"}, "outside_cwd", False),
        ("Write", {"file_path": "C:\\Windows\\x", "content": ""}, "outside_cwd", False),
        ("Mystery", {}, "unknown_tool", False),
    ],
)
def test_gate_denies_escapes(
    svc: Path,
    tool: str,
    tool_input: dict[str, object],
    reason: str,
    via_hub: bool,
) -> None:
    hub = HubStub(answer=Authorization(False, "read_only_request", None))
    gate = _gate(hub, svc, profile="read")

    verdict = gate.check(tool, tool_input)

    assert verdict == GateVerdict(False, reason, "none", None)
    assert gate.denials == [(tool, reason)]
    assert len(hub.calls) == (1 if via_hub else 0)
    assert gate.pending() is None


@pytest.mark.parametrize("profile", ["read", "plan"])
def test_gate_read_profiles_deny_changes_even_if_hub_allows(
    svc: Path, profile: Profile
) -> None:
    hub = HubStub(answer=Authorization(True, "", None))
    gate = _gate(hub, svc, profile=profile)

    edit = gate.check("Write", {"file_path": "src/new.py", "content": "x"})
    bash = gate.check("Bash", {"command": "rm -rf ."})
    restart = gate.check("Bash", {"command": "systemctl restart api"})

    for verdict in (edit, bash, restart):
        assert verdict == GateVerdict(False, "profile_read_only", "none", None)
    assert [c[1] for c in hub.calls] == [
        StepCategory.EDIT,
        StepCategory.COMMAND,
        StepCategory.RESTART,
    ]  # each attempt still traced by the hub
    assert gate.pending() is None


def test_gate_read_profile_never_goes_pending(svc: Path) -> None:
    hub = HubStub(answer=Authorization(False, "per_action_approval_required", 2))
    gate = _gate(hub, svc, profile="read")
    verdict = gate.check("Bash", {"command": "systemctl restart api"})
    assert verdict == GateVerdict(False, "per_action_approval_required", "none", None)
    assert gate.pending() is None


def test_gate_unknown_profile_is_read_only(svc: Path) -> None:
    hub = HubStub(answer=Authorization(True, "", None))
    gate = _gate(hub, svc, profile=cast(Profile, "admin"))
    verdict = gate.check("Write", {"file_path": "a.py", "content": ""})
    assert verdict.allow is False and verdict.reason == "profile_read_only"


def test_gate_change_profile_allows_on_hub_allow(svc: Path) -> None:
    hub = HubStub(answer=Authorization(True, "", 0))
    gate = _gate(hub, svc, profile="change")

    verdict = gate.check("Edit", {"file_path": str(svc / "src" / "app.py")})

    assert verdict == GateVerdict(True, "", "none", 0)
    assert hub.calls == [("req-1", StepCategory.EDIT, "src/app.py")]
    assert gate.denials == []


def test_gate_sends_normalised_command_and_category(svc: Path) -> None:
    hub = HubStub(answer=Authorization(True, "", None))
    gate = _gate(hub, svc)
    gate.check("PowerShell", {"command": "  make   deploy  prod "})
    assert hub.calls == [("req-1", StepCategory.DEPLOY, "make deploy prod")]


def test_gate_change_profile_denies_with_hub_reason(svc: Path) -> None:
    hub = HubStub(answer=Authorization(False, "not_in_plan", None))
    gate = _gate(hub, svc)
    verdict = gate.check("Bash", {"command": "rm -rf build"})
    assert verdict == GateVerdict(False, "not_in_plan", "none", None)
    assert gate.denials == [("Bash", "not_in_plan")]
    assert gate.pending() is None
    # a plain denial is not sticky
    hub.answer = Authorization(True, "", None)
    assert gate.check("Bash", {"command": "make"}).allow is True


@pytest.mark.parametrize(
    "error",
    [
        HubUnavailable("down"),
        HubConflict("lease_expired"),
        NodeAuthError(),
        RuntimeError(),
    ],
)
def test_gate_fails_closed_when_hub_unreachable(svc: Path, error: Exception) -> None:
    hub = HubStub(error=error)
    gate = _gate(hub, svc)

    verdict = gate.check("Bash", {"command": "make build"})

    reason = f"gate_error:{type(error).__name__}"
    assert verdict == GateVerdict(False, reason, "none", None)
    assert gate.denials == [("Bash", reason)]
    assert gate.pending() is None


def test_gate_fails_closed_on_a_malformed_hub_answer(svc: Path) -> None:
    hub = HubStub(answer=cast(Authorization, object()))
    gate = _gate(hub, svc)
    verdict = gate.check("Bash", {"command": "make build"})
    assert verdict.allow is False and verdict.reason == "gate_error:AttributeError"
    truthy = HubStub(answer=Authorization(cast(bool, "yes"), "", None))
    assert _gate(truthy, svc).check("Bash", {"command": "make"}).allow is False


def test_gate_fails_closed_on_classify_error(
    svc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.orchestra.node.gate as gate_mod

    def boom(*_a: Any, **_k: Any) -> Any:
        raise ValueError("x")

    monkeypatch.setattr(gate_mod, "classify", boom)
    gate = _gate(HubStub(), svc)
    verdict = gate.check("Read", {"file_path": "src/app.py"})
    assert verdict == GateVerdict(False, "gate_error:ValueError", "none", None)


def test_gate_pending_action_approval(svc: Path) -> None:
    hub = HubStub(answer=Authorization(False, "per_action_approval_required", 1))
    gate = _gate(hub, svc)

    verdict = gate.check("Bash", {"command": "systemctl restart api"})

    expected = GateVerdict(False, "per_action_approval_required", "action_approval", 1)
    assert verdict == expected
    assert gate.pending() == expected
    # G2: every later call is denied without the hub, reads included
    hub.answer = Authorization(True, "", None)
    later = gate.check("Read", {"file_path": "src/app.py"})
    assert later == GateVerdict(False, "pending_approval", "none", None)
    assert gate.check("mcp__orchestrator__ask", {}).allow is False
    assert len(hub.calls) == 1
    assert gate.pending() == expected
    assert gate.denials == [
        ("Bash", "per_action_approval_required"),
        ("Read", "pending_approval"),
        ("mcp__orchestrator__ask", "pending_approval"),
    ]


def test_gate_pending_escalate(svc: Path) -> None:
    hub = HubStub(answer=Authorization(False, "per_action_approval_required", None))
    gate = _gate(hub, svc)

    verdict = gate.check("Bash", {"command": "make deploy prod"})

    expected = GateVerdict(False, "per_action_approval_required", "escalate", None)
    assert verdict == expected
    assert gate.pending() == expected
    assert gate.check("Bash", {"command": "git status"}).reason == "pending_approval"
    assert len(hub.calls) == 1


def test_read_listed_command_skips_hub(svc: Path) -> None:
    hub = HubStub(error=HubUnavailable("down"))
    for profile in ("read", "plan", "change"):
        gate = _gate(hub, svc, profile=cast(Profile, profile))
        first = gate.check("Bash", {"command": "git   status"})
        second = gate.check("PowerShell", {"command": "git log -3"})
        assert first.allow and second.allow
        assert gate.local_allows == 2
    assert hub.calls == []
    # a metacharacter makes it a hub-decided COMMAND
    gate = _gate(hub, svc, profile="change")
    assert gate.check("Bash", {"command": "git log; rm -rf ."}).allow is False
    assert gate.local_allows == 0
    assert hub.calls == [("req-1", StepCategory.COMMAND, "git log; rm -rf .")]


def test_gate_local_allows(svc: Path) -> None:
    hub = HubStub(error=HubUnavailable("down"))
    gate = _gate(hub, svc, profile="read")
    assert gate.check("Read", {"file_path": "src/app.py"}).allow
    assert gate.check("Glob", {"pattern": "**/*.py"}).allow
    assert gate.check("Grep", {"pattern": "def "}).allow
    assert gate.check("TodoWrite", {"todos": []}).allow
    assert gate.check("mcp__orchestrator__search_memory", {"query": "x"}).allow
    assert hub.calls == [] and gate.denials == []


def test_gate_never_raises_on_hostile_input(svc: Path) -> None:
    gate = _gate(HubStub(), svc)
    for tool, tool_input in (
        (cast(str, None), {}),
        (cast(str, 5), {}),
        ("Read", cast(Mapping[str, object], None)),
        ("Bash", cast(Mapping[str, object], "rm -rf .")),
        ("Bash", {"command": "git status", 1: "x"}),
    ):
        verdict = gate.check(tool, tool_input)
        assert verdict.allow is False, (tool, tool_input)
    assert isinstance(gate.check("Read", {"file_path": "x" * 100_000}), GateVerdict)


def test_gate_records_only_safe_tool_names(svc: Path) -> None:
    gate = _gate(HubStub(), svc)
    gate.check("evil\nname; secret=abc", {})
    gate.check(cast(str, None), {})
    assert gate.denials == [
        ("<invalid>", "unknown_tool"),
        ("<invalid>", "unknown_tool"),
    ]


def test_gate_is_thread_safe(svc: Path) -> None:
    hub = HubStub(answer=Authorization(False, "not_in_plan", None))
    gate = _gate(hub, svc)
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        for _ in range(50):
            gate.check("Bash", {"command": "make"})
            gate.check("Bash", {"command": "git status"})

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(gate.denials) == 400
    assert gate.local_allows == 400


def test_make_gate_matches_the_factory_port(tmp_path: Path) -> None:
    claim = make_claim(profile="plan", path=str(tmp_path))
    transport = FakeTransport()
    gate: GatePort = make_gate(transport, claim, tmp_path)
    assert isinstance(gate, Gate)
    assert gate.check("Write", {"file_path": "a.py", "content": ""}).reason == (
        "profile_read_only"
    )
    assert transport.last("authorize")["request_id"] == "req-1"


# -- fix round 1 ---------------------------------------------------------------------

UNSAFE_CHARS = [
    "\n",
    "\r",
    "\v",
    "\f",
    "\x00",
    "\x1b",
    "\x7f",
    "\x85",  # C1 NEL
    "\x9b",  # C1 CSI
    "\u2028",
    "\u2029",
    "\u200b",  # zero-width space (Cf)
    "\u200d",  # zero-width joiner (Cf)
    "\u2066",  # bidi isolate (Cf)
    "\ufeff",  # BOM (Cf)
    "\u00a0",  # NBSP
    "\u2003",  # em space
    "\u3000",  # ideographic space
]


@pytest.mark.parametrize("char", UNSAFE_CHARS)
@pytest.mark.parametrize("policy", [Policy.APPROVED, Policy.AUTOMATIC])
def test_unsafe_command_chars_denied_without_hub(
    svc: Path, char: str, policy: Policy
) -> None:
    """C1: a line break folded into a space would authorise another command:
    plan step ``make deploy --dry-run`` vs a shell running ``make deploy``, or
    the automatic glob ``systemctl restart api*`` vs a second restart."""
    hub = HubStub(answer=Authorization(True, "", 0))
    gate = Gate(cast(NodeTransport, hub), "req-1", "change", svc, COMMANDS, policy)
    for tool in ("Bash", "PowerShell"):
        for command in (
            f"make deploy{char}--dry-run",
            f"systemctl restart api{char}systemctl restart db",
            f"git status{char}",
            char,
        ):
            assert classify(tool, {"command": command}, svc, COMMANDS) == Denied(
                "unsafe_command_chars"
            ), repr(command)
            verdict = gate.check(tool, {"command": command})
            assert verdict == GateVerdict(False, "unsafe_command_chars", "none", None)
    assert hub.calls == []
    assert gate.pending() is None


def test_tab_and_printable_unicode_still_reach_the_hub(svc: Path) -> None:
    hub = HubStub(answer=Authorization(True, "", None))
    gate = _gate(hub, svc)
    assert gate.check("Bash", {"command": "git\tstatus"}).allow  # read-listed
    assert gate.check("Bash", {"command": "echo çağrı"}).allow
    assert hub.calls == [("req-1", StepCategory.COMMAND, "echo çağrı")]


def test_non_ascii_command_is_never_read_listed(svc: Path) -> None:
    # "git log*" would match; a lookalike/non-ASCII command goes to the hub
    for command in ("git log ü", "git log \u0430", "git log\u00b7x"):
        got = classify("Bash", {"command": command}, svc, COMMANDS)
        assert got == Command(command, StepCategory.COMMAND), command


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "/\\127.0.0.1\\share\\x"}),
        ("Read", {"file_path": "\\/127.0.0.1/share/x"}),
        ("Read", {"file_path": "\\\\127.0.0.1\\share\\x"}),
        ("Read", {"file_path": "//127.0.0.1/share/x"}),
        ("Write", {"file_path": "/\\host\\share\\x", "content": ""}),
        ("Glob", {"pattern": "/\\host\\share\\*"}),
        ("Glob", {"pattern": "*", "path": "\\/host/share"}),
        ("Grep", {"pattern": "x", "path": "/\\host\\share"}),
        ("Grep", {"pattern": "x", "glob": "\\/host/share/*"}),
        ("LS", {"path": "//host/share"}),
    ],
)
def test_unc_paths_denied_before_any_filesystem_call(
    svc: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    tool_input: dict[str, object],
) -> None:
    """I1: resolving a UNC path can open an SMB/NTLM connection."""
    real_resolve = Path.resolve
    real_realpath = os.path.realpath
    touched: list[str] = []

    def guarded_resolve(self: Path, strict: bool = False) -> Path:
        if "host" in str(self) or "127.0.0.1" in str(self):
            touched.append(str(self))
            raise AssertionError("resolve called on a UNC path")
        return real_resolve(self, strict=strict)

    def guarded_realpath(path: Any, *args: Any, **kwargs: Any) -> Any:
        if "host" in str(path) or "127.0.0.1" in str(path):
            touched.append(str(path))
            raise AssertionError("realpath called on a UNC path")
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", guarded_resolve)
    monkeypatch.setattr(os.path, "realpath", guarded_realpath)

    assert classify(tool, tool_input, svc, COMMANDS) == Denied("outside_cwd")
    assert touched == []


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Glob", {"pattern": "{..,src}/*"}),
        ("Glob", {"pattern": "{/etc,src}/*"}),
        ("Glob", {"pattern": "{C:/Windows,src}/*"}),
        ("Glob", {"pattern": "*.{py,txt}"}),
        ("Glob", {"pattern": "src}"}),
        ("Grep", {"pattern": "x", "glob": "{..,a}/**"}),
        ("Grep", {"pattern": "x", "glob": "*.{ts,tsx}"}),
    ],
)
def test_glob_braces_denied(
    svc: Path, tool: str, tool_input: dict[str, object]
) -> None:
    assert classify(tool, tool_input, svc, COMMANDS) == Denied("glob_braces")


def test_grep_pattern_may_hold_braces(svc: Path) -> None:
    got = classify("Grep", {"pattern": r"\d{3}"}, svc, COMMANDS)
    assert isinstance(got, Read)


@pytest.mark.parametrize("pattern", ["[.][.]/*", ".?/*", "src/.*/x", "?*/x", "[.]./x"])
def test_glob_parts_that_match_dotdot_are_denied(svc: Path, pattern: str) -> None:
    assert classify("Glob", {"pattern": pattern}, svc, COMMANDS) == Denied(
        "outside_cwd"
    )


@pytest.mark.parametrize("pattern", ["*/x", "**/*.py", "src/*.py", ".env*", "*.?s"])
def test_glob_parts_that_cannot_match_dotdot_are_allowed(
    svc: Path, pattern: str
) -> None:
    assert isinstance(classify("Glob", {"pattern": pattern}, svc, COMMANDS), Read)


def test_orchestrator_tools_are_an_exact_list(svc: Path) -> None:
    from src.orchestra.node.ports import ORCHESTRATOR_TOOL_NAMES, ORCHESTRATOR_TOOLS

    assert set(ORCHESTRATOR_TOOL_NAMES) == {
        "list_services",
        "ask",
        "request_change",
        "notify",
        "handoff",
        "search_memory",
        "record_decision",
        "propose_contract",
        "submit_plan",
    }
    for tool in sorted(ORCHESTRATOR_TOOLS):
        assert classify(tool, {}, svc, COMMANDS) == Orchestrator(tool)
    for tool in (
        "mcp__orchestrator__submit",
        "mcp__orchestrator__../",
        "mcp__orchestrator__x__evil",
        "mcp__orchestrator__ask ",
        "mcp__orchestrator__ASK",
        "mcp__orchestrator__post_doc",
    ):
        assert classify(tool, {}, svc, COMMANDS) == Denied("unknown_tool"), tool


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "NUL"}),
        ("Read", {"file_path": "CON"}),
        ("Read", {"file_path": "src/con"}),
        ("Read", {"file_path": "src/Aux.txt"}),
        ("Read", {"file_path": "prn.tar.gz"}),
        ("Read", {"file_path": "COM1"}),
        ("Read", {"file_path": "lpt9.log"}),
        ("Read", {"file_path": "COM\u00b9"}),
        ("Read", {"file_path": "CONIN$"}),
        ("Read", {"file_path": "nul:stream"}),
        ("Read", {"file_path": "CON .txt"}),
        ("Write", {"file_path": "src/nul", "content": ""}),
        ("Glob", {"pattern": "*", "path": "src/AUX"}),
        ("Grep", {"pattern": "x", "path": "CON"}),
        ("Glob", {"pattern": "sub/lpt1/*"}),
        ("LS", {"path": "prn"}),
    ],
)
def test_device_names_denied(
    svc: Path, tool: str, tool_input: dict[str, object]
) -> None:
    assert classify(tool, tool_input, svc, COMMANDS) == Denied("device_name")


@pytest.mark.parametrize(
    "path", ["console.log", "src/com10.py", "auxiliary/x", "nullable.py"]
)
def test_device_lookalikes_are_allowed(svc: Path, path: str) -> None:
    assert isinstance(classify("Read", {"file_path": path}, svc, COMMANDS), Read)


def test_denials_is_a_snapshot(svc: Path) -> None:
    gate = _gate(HubStub(), svc)
    gate.check("Mystery", {})
    snapshot = gate.denials
    snapshot.append(("forged", "x"))
    snapshot.clear()
    assert gate.denials == [("Mystery", "unknown_tool")]
    assert gate.denials is not gate.denials
