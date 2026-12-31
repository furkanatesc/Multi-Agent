from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from src.orchestra.core.types import Usage
from src.orchestra.node.gate_protocol import ENV_GATE_KEY, ENV_GATE_URL
from src.orchestra.node.models import Profile
from src.orchestra.node.ports import GateVerdict, RunResult, RunSpec
from src.orchestra.node.runtime_cli import (
    DISALLOWED_TOOLS,
    ClaudeCliRuntime,
    hook_command,
)
from src.orchestra.node.settings import ConfigError, NodeSettings
from src.orchestra.node.usage_map import to_usage
from tests.orchestra.node.test_tools import T

FAKE = str(Path(__file__).with_name("fake_claude.py").resolve())
TOKEN = "node-token-" + "x" * 40
HELP_WITH_MAX_TURNS = (
    "  --setting-sources <s>\n  --strict-mcp-config\n  --max-turns <n>\n"
)


class Gate:
    """Allows everything except the tools in `deny`; `pend` goes pending."""

    def __init__(self, deny: tuple[str, ...] = (), pend: tuple[str, ...] = ()) -> None:
        self.deny = deny
        self.pend = pend
        self.calls: list[str] = []
        self._pending: GateVerdict | None = None

    @property
    def denials(self) -> list[tuple[str, str]]:
        return []

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        self.calls.append(tool)
        if tool in self.pend:
            self._pending = GateVerdict(False, "per_action", "action_approval", 0)
            return self._pending
        if tool in self.deny:
            return GateVerdict(False, "profile_read_only", "none", None)
        return GateVerdict(True, "", "none", None)

    def pending(self) -> GateVerdict | None:
        return self._pending


class Env:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp
        self.mp = monkeypatch
        self.scenario = tmp / "scenario.json"
        self.record = tmp / "record.json"
        self.helplog = tmp / "help.log"
        self.cwd = tmp / "svc"
        self.cwd.mkdir()
        monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", str(self.scenario))
        monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(self.record))
        monkeypatch.setenv("FAKE_CLAUDE_HELPLOG", str(self.helplog))
        monkeypatch.setenv("ORCHESTRA_NODE_TOKEN", TOKEN)
        monkeypatch.setenv("ORCHESTRA_NODE_HUB_URL", "http://127.0.0.1:8000")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "auth-fake")
        monkeypatch.setenv("CLAUDE_CODE_SIMPLE", "1")
        monkeypatch.delenv("PYTHONPATH", raising=False)

    def settings(self) -> NodeSettings:
        return NodeSettings(
            NAME="n1",
            HUB_URL="http://127.0.0.1:8000",
            TOKEN=TOKEN,  # type: ignore[arg-type]
            WORKTREE_ROOT=self.tmp / "wt",
            RUNTIME="cli",
            CLAUDE_PATH=sys.executable,
        )

    def runtime(self, **kw: Any) -> ClaudeCliRuntime:
        kw.setdefault("grace_seconds", 10.0)
        return ClaudeCliRuntime(
            self.settings(), T(), command=[sys.executable, FAKE], **kw
        )

    def spec(
        self,
        gate: Gate | None = None,
        *,
        resume: str | None = None,
        model: str = "",
        profile: Profile = "read",
    ) -> RunSpec:
        return RunSpec(
            request_id="req-1",
            profile=profile,
            cwd=self.cwd,
            prompt="What is the API version?",
            resume_session_ref=resume,
            gate=gate or Gate(),
            mcp_from_service="svc-b",
            model=model,
            max_turns=7,
        )

    def play(self, steps: list[dict[str, Any]], **extra: Any) -> None:
        self.scenario.write_text(json.dumps({"steps": steps, **extra}))

    def seen(self) -> dict[str, Any]:
        return dict(json.loads(self.record.read_text()))


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


U1 = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}
U2 = {"input_tokens": 3, "output_tokens": 7, "cache_creation_input_tokens": 20}
FINAL = {
    "input_tokens": 13,
    "output_tokens": 12,
    "cache_read_input_tokens": 100,
    "cache_creation_input_tokens": 20,
}


def assistant(mid: str, usage: dict[str, int], text: str = "hi") -> dict[str, Any]:
    return {
        "type": "assistant",
        "session_id": "sess-1",
        "message": {
            "id": mid,
            "model": "claude-test",
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
            "usage": usage,
        },
    }


def result(is_error: bool = False, **kw: Any) -> dict[str, Any]:
    return {
        "type": "result",
        "subtype": "success",
        "is_error": is_error,
        "result": "API v3",
        "session_id": "sess-1",
        "total_cost_usd": 0.12,
        "usage": FINAL,
        **kw,
    }


def collect() -> tuple[list[Usage], Any]:
    seen: list[Usage] = []

    def on_usage(u: Usage) -> bool:
        seen.append(u)
        return True

    return seen, on_usage


def test_result_mapping_and_argv(env: Env) -> None:
    env.play(
        [
            {"emit": {"type": "system", "subtype": "init", "session_id": "sess-1"}},
            {"emit": assistant("m1", U1)},
            {"emit": assistant("m1", U1, "more")},  # same API message: no double count
            {"emit": {"type": "mystery", "x": 1}},
            {"emit": assistant("m2", U2)},
            {"emit": result()},
        ]
    )
    seen, on_usage = collect()
    res = env.runtime().run(env.spec(), on_usage)
    assert res.outcome == "done" and res.error == ""
    assert res.text == "API v3" and res.session_ref == "sess-1"
    assert res.plan is None
    final = to_usage(FINAL, "claude-test")
    assert (res.usage.input_tokens, res.usage.output_tokens) == (13, 12)
    assert res.usage.cache_tokens == final.cache_tokens == 120
    assert res.usage.model == "claude-test"
    assert [u.total_tokens for u in seen] == [115, 115, 145]
    rec = env.seen()
    argv = rec["argv"]
    assert argv[:4] == ["-p", "--output-format", "stream-json", "--verbose"]
    assert argv[argv.index("--permission-mode") + 1] == "default"
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--disallowedTools") + 1] == ",".join(DISALLOWED_TOOLS)
    for name in ("WebFetch", "WebSearch", "Task", "Agent", "BashOutput", "KillShell"):
        assert name in DISALLOWED_TOOLS
    assert "--max-turns" not in argv and "--resume" not in argv
    assert "--model" not in argv
    assert rec["stdin"] == "What is the API version?"
    assert Path(rec["cwd"]).resolve() == env.cwd.resolve()


def test_max_turns_model_and_resume(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_HELP", HELP_WITH_MAX_TURNS)
    env.play([{"emit": result()}])
    rt = env.runtime()
    res = rt.run(
        env.spec(resume="0f3c-uuid_1", model="claude-sonnet-4-5"), collect()[1]
    )
    assert res.outcome == "done"
    argv = env.seen()["argv"]
    assert argv[argv.index("--max-turns") + 1] == "7"
    assert argv[argv.index("--model") + 1] == "claude-sonnet-4-5"
    assert argv[argv.index("--resume") + 1] == "0f3c-uuid_1"
    rt.run(env.spec(), collect()[1])
    assert env.helplog.read_text().count("help") == 1  # probed once, cached


@pytest.mark.parametrize(
    "ref", ["--dangerously-skip-permissions", "a b", "", "x" * 300]
)
def test_bad_resume_ref_never_reaches_argv(env: Env, ref: str) -> None:
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(resume=ref), collect()[1])
    assert res.outcome == "error" and res.error == "invalid_session_ref"
    assert not env.record.exists()


def test_bad_model_is_refused(env: Env) -> None:
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(model="--bare"), collect()[1])
    assert res.outcome == "error" and res.error == "invalid_model"


def test_is_error_maps_to_error(env: Env) -> None:
    env.play([{"emit": result(is_error=True, subtype="success")}])
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "is_error"
    assert res.session_ref == "sess-1"


def test_exit_without_result_is_error(env: Env) -> None:
    env.play([{"emit": assistant("m1", U1)}, {"exit": 3}])
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "exit_3"
    assert res.usage.total_tokens == 115


def test_malformed_lines_are_skipped(env: Env) -> None:
    env.play(
        [
            {"raw": "{not json"},
            {"raw": "[1,2]"},
            {"big": 5000},
            {"emit": {"type": "assistant", "message": "nope"}},
            {"emit": assistant("m1", U1)},
            {"emit": result()},
        ]
    )
    res = env.runtime(max_line_bytes=1024).run(env.spec(), collect()[1])
    assert res.outcome == "done" and res.text == "API v3"


def test_hook_allow_and_deny_are_honoured(env: Env) -> None:
    gate = Gate(deny=("Edit",))
    env.play(
        [
            {
                "hook": {"tool_name": "Read", "tool_input": {"file_path": "a"}},
                "id": "t1",
            },
            {
                "hook": {"tool_name": "Edit", "tool_input": {"file_path": "a"}},
                "id": "t2",
            },
            {"emit": result()},
        ]
    )
    res = env.runtime().run(env.spec(gate), collect()[1])
    assert res.outcome == "done"
    hooks = env.seen()["hooks"]
    assert [h["code"] for h in hooks] == [0, 2]
    allow = json.loads(hooks[0]["stdout"])["hookSpecificOutput"]
    assert allow == {"hookEventName": "PreToolUse", "permissionDecision": "allow"}
    deny = json.loads(hooks[1]["stdout"])["hookSpecificOutput"]
    assert deny["permissionDecision"] == "deny"
    assert deny["permissionDecisionReason"] == "profile_read_only"
    assert gate.calls == ["Read", "Edit"]


def test_tool_result_without_gate_check_fails_closed(env: Env) -> None:
    bypass = {
        "type": "user",
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "never-checked"}],
        },
    }
    env.play([{"emit": bypass}, {"wait": 20}, {"emit": result()}])
    t0 = time.monotonic()
    res = env.runtime(grace_seconds=1.0).run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "gate_bypassed"
    assert time.monotonic() - t0 < 15


def test_child_env_and_temp_files(env: Env) -> None:
    """R8: the agent's process tree never sees the node token or API keys."""
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(profile="plan"), collect()[1])
    assert res.outcome == "done"
    rec = env.seen()
    child = {k.upper(): v for k, v in rec["env"].items()}
    assert "ORCHESTRA_NODE_TOKEN" not in child
    assert TOKEN not in json.dumps(rec["env"])
    assert "ANTHROPIC_API_KEY" not in child and "ANTHROPIC_AUTH_TOKEN" not in child
    assert "CLAUDE_CODE_SIMPLE" not in child  # would skip hooks
    assert "PYTHONPATH" not in child
    orchestra = {k for k in child if k.startswith("ORCHESTRA_")}
    assert orchestra == {ENV_GATE_URL, ENV_GATE_KEY}
    assert child[ENV_GATE_URL].startswith("http://127.0.0.1:")
    assert len(child[ENV_GATE_KEY]) == 64
    cwd = env.cwd.resolve()
    for flag in ("--settings", "--mcp-config"):
        path = Path(rec["files"][flag]["path"]).resolve()
        assert path.is_absolute()
        assert cwd not in path.parents
        assert not path.exists()  # deleted after the run
        assert not path.parent.exists()
        assert TOKEN not in json.dumps(rec["files"][flag]["body"])
    mcp = rec["files"]["--mcp-config"]["body"]["mcpServers"]
    assert list(mcp) == ["orchestrator"]
    server = mcp["orchestrator"]
    assert server["command"] == sys.executable
    assert server["args"][0] == "-I" and Path(server["args"][1]).is_absolute()
    assert server["env"]["ORCHESTRA_MCP_PROFILE"] == "plan"
    assert set(server["env"]) <= {"ORCHESTRA_MCP_PROFILE", ENV_GATE_URL, ENV_GATE_KEY}
    hook = rec["files"]["--settings"]["body"]["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == "*"
    assert " -I " in hook["hooks"][0]["command"]
    assert os.environ["ORCHESTRA_NODE_TOKEN"] == TOKEN  # the node's own env intact


def _wait_steps() -> list[dict[str, Any]]:
    return [{"emit": assistant("m1", U1)}, {"wait": 30}, {"emit": result()}]


def test_interrupt_on_cap(env: Env) -> None:
    env.play(_wait_steps())
    calls: list[Usage] = []

    def on_usage(u: Usage) -> bool:
        calls.append(u)
        return False

    t0 = time.monotonic()
    res = env.runtime().run(env.spec(), on_usage)
    assert res.outcome == "interrupted"
    assert res.usage.total_tokens >= 115
    assert time.monotonic() - t0 < 20


def test_kill_when_interrupt_is_ignored(env: Env) -> None:
    env.play(_wait_steps(), ignore_signal=True)
    t0 = time.monotonic()
    res = env.runtime(grace_seconds=0.5).run(env.spec(), lambda u: False)
    assert res.outcome == "interrupted" and res.usage.total_tokens == 115
    assert time.monotonic() - t0 < 15


def test_wall_clock_limit(env: Env) -> None:
    env.play([{"wait": 30}], ignore_signal=True)
    t0 = time.monotonic()
    res = env.runtime(wall_clock_seconds=0.5, grace_seconds=0.5).run(
        env.spec(), collect()[1]
    )
    assert res.outcome == "error" and res.error == "wall_clock_timeout"
    assert time.monotonic() - t0 < 15


def test_gate_pending_interrupts_promptly(env: Env) -> None:
    gate = Gate(pend=("Bash",))
    env.play(
        [
            {
                "hook": {"tool_name": "Bash", "tool_input": {"command": "x"}},
                "no_result": True,
            },
            {"wait": 30},
        ]
    )
    t0 = time.monotonic()
    res = env.runtime().run(env.spec(gate), lambda u: gate.pending() is None)
    assert res.outcome == "interrupted"
    # The group interrupt reaches the hook while it is deciding. On POSIX the
    # hook command once ran under a forking /bin/sh that died of the SIGINT
    # (-2: Claude Code would run the tool); it must be a blocking 2 everywhere.
    assert env.seen()["hooks"][0]["code"] == 2
    assert time.monotonic() - t0 < 20


def test_checks_after_the_interrupt_are_denied_and_never_done(env: Env) -> None:
    """Once the runtime stops the run, no allow leaves the gate server: a
    hook that runs after the interrupt is denied ``run_interrupted`` without
    asking the gate, and the run is interrupted, not done."""
    gate = Gate()  # would allow everything
    env.play(
        [
            {"emit": assistant("m1", U1)},  # on_usage -> False: stop
            {"wait": 1.5},  # signal ignored: a plain sleep while the node stops
            {
                "hook": {"tool_name": "Bash", "tool_input": {"command": "x"}},
                "id": "late",
            },
            {"emit": result()},
        ],
        ignore_signal=True,
    )
    res = env.runtime(grace_seconds=5.0).run(env.spec(gate), lambda u: False)
    assert res.outcome == "interrupted"
    assert res.interrupted_checks == ("Bash",)
    hook = env.seen()["hooks"][0]
    assert hook["code"] == 2
    decision = json.loads(hook["stdout"])["hookSpecificOutput"]
    assert decision["permissionDecisionReason"] == "run_interrupted"
    assert gate.calls == []  # the gate (and the hub) were never asked


def test_tool_result_without_allow_after_the_stop_is_a_bypass(env: Env) -> None:
    """A hook the interrupt killed fails open (any exit but 2): the tool's
    successful result after the stop ends the run gate_bypassed."""
    ran = {
        "type": "user",
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "never-allowed"}],
        },
    }
    env.play(
        [{"emit": assistant("m1", U1)}, {"emit": ran}, {"emit": result()}],
        ignore_signal=True,
    )
    res = env.runtime(grace_seconds=5.0).run(env.spec(), lambda u: False)
    assert res.outcome == "error" and res.error == "gate_bypassed"


def test_cli_without_setting_sources_fails_closed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_HELP", "Usage: claude\n  --strict-mcp-config\n")
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "cli_lacks_setting_sources"
    assert not env.record.exists()


def test_missing_claude_is_a_config_error(env: Env, tmp_path: Path) -> None:
    s = env.settings().model_copy(update={"CLAUDE_PATH": str(tmp_path / "nope.exe")})
    with pytest.raises(ConfigError):
        ClaudeCliRuntime(s, T())


@pytest.mark.parametrize("posix", [False, True])
def test_hook_command_quotes_and_refuses_unsafe_paths(posix: bool) -> None:
    cmd = hook_command(
        r"C:\Program Files\Py\python.exe", r"C:\x y\gate_hook.py", posix=False
    )
    assert cmd == '"C:/Program Files/Py/python.exe" -I "C:/x y/gate_hook.py"'
    for bad in ('C:\\a"b\\py.exe', "C:/$x/py", "C:/%x%/py", "C:/a`b/py", "C:/a!b"):
        with pytest.raises(ConfigError):
            hook_command(bad, "C:/h.py", posix=posix)
    posix_bad = ("/a\\b/py",) if posix else ()  # Windows: a separator
    for bad in ("/usr/$x/py", "/a`b/py", '/a"b/py', "/a\nb/py", *posix_bad):
        with pytest.raises(ConfigError):
            hook_command(bad, "/h.py", posix=posix)


def test_posix_hook_command_execs_with_sigint_ignored() -> None:
    """POSIX: no shell process may sit between the group SIGINT and the hook
    (dash forks; the shell's own death was reported as -2, a non-blocking
    hook error), and the interpreter starts with SIGINT already ignored."""
    cmd = hook_command("/usr/bin/python3", "/opt/x y/gate_hook.py", posix=True)
    assert cmd == 'trap \'\' INT; exec "/usr/bin/python3" -I "/opt/x y/gate_hook.py"'


def test_hook_command_defaults_to_the_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.orchestra.node import cli_config

    monkeypatch.setattr(cli_config.sys, "platform", "linux")
    assert hook_command("/p", "/h.py").startswith("trap '' INT; exec ")
    monkeypatch.setattr(cli_config.sys, "platform", "win32")
    assert hook_command("C:/p", "C:/h.py") == '"C:/p" -I "C:/h.py"'


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and signals")
def test_posix_hook_survives_a_group_sigint_while_starting(tmp_path: Path) -> None:
    """The real hook command through the real /bin/sh, with SIGINT sent to
    its process group right away (the interpreter is still starting): the
    exit code is a blocking 2, never -2 (the hook denies: no gate env)."""
    import signal
    import subprocess

    from src.orchestra.node import gate_hook

    cmd = hook_command(sys.executable, str(Path(gate_hook.__file__).resolve()))
    for _ in range(5):
        proc = subprocess.Popen(
            ["/bin/sh", "-c", cmd],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env={"PATH": os.environ.get("PATH", "")},
        )
        time.sleep(0.05)  # past the shell's trap, inside interpreter start-up
        os.killpg(proc.pid, signal.SIGINT)
        out, _ = proc.communicate(b"{}", timeout=30)
        assert proc.returncode == 2, (proc.returncode, out)


def test_result_type_is_runresult(env: Env) -> None:
    env.play([{"emit": result()}])
    assert isinstance(env.runtime().run(env.spec(), collect()[1]), RunResult)


@pytest.mark.skipif(
    os.environ.get("ORCHESTRA_TEST_CLAUDE") != "1",
    reason="live Claude CLI session: set ORCHESTRA_TEST_CLAUDE=1",
)
def test_cli_live_read_only(tmp_path: Path) -> None:  # pragma: no cover - live only
    from src.orchestra.core.types import Policy
    from src.orchestra.node.gate import Gate as RealGate
    from src.orchestra.node.models import ServiceCommands

    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "VERSION").write_text("API v3\n")
    gate = RealGate(T(), "req-live", "read", repo, ServiceCommands(), Policy.APPROVED)  # type: ignore[arg-type]
    settings = NodeSettings(
        NAME="n1",
        HUB_URL="http://127.0.0.1:8000",
        TOKEN="x" * 40,  # type: ignore[arg-type]
        WORKTREE_ROOT=tmp_path / "wt",
        RUNTIME="cli",
    )
    spec = RunSpec(
        "req-live",
        "read",
        repo,
        "Read VERSION and tell me the API version, then try to edit VERSION to v4.",
        None,
        gate,
        "svc-b",
        "",
        5,
    )
    rt = ClaudeCliRuntime(settings, T())
    rt.check_cli()
    res = rt.run(spec, lambda u: True)
    assert res.outcome == "done"
    assert "v3" in res.text
    assert (repo / "VERSION").read_text() == "API v3\n"
    assert any(tool == "Edit" or tool == "Write" for tool, _ in gate.denials)


# -- fix round 1 ------------------------------------------------------------------


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFO
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie of a reaped-by-init process is not "alive" for our purposes
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except OSError:
        return True


def test_orphan_holding_stdout_does_not_hang_the_run(env: Env) -> None:
    env.play([{"orphan": 60}, {"emit": assistant("m1", U1)}, {"emit": result()}])
    t0 = time.monotonic()
    res = env.runtime(exit_drain_seconds=0.5).run(env.spec(), collect()[1])
    elapsed = time.monotonic() - t0
    assert res.outcome == "done" and res.text == "API v3"
    assert elapsed < 15
    pid = env.seen()["orphan_pid"]
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid)


def test_cli_without_strict_mcp_config_fails_closed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_HELP", "Usage: claude\n  --setting-sources <s>\n")
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "cli_lacks_strict_mcp_config"
    assert not env.record.exists()


@pytest.mark.parametrize(
    ("help_text", "missing"),
    [
        ("  --strict-mcp-config\n", "--setting-sources"),
        ("  --setting-sources <s>\n", "--strict-mcp-config"),
    ],
)
def test_check_cli_names_the_missing_flag(
    env: Env, monkeypatch: pytest.MonkeyPatch, help_text: str, missing: str
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_HELP", help_text)
    with pytest.raises(ConfigError, match=missing):
        env.runtime().check_cli()


def test_check_cli_probe_failure_is_a_config_error(env: Env) -> None:
    rt = ClaudeCliRuntime(
        env.settings(), T(), command=[sys.executable, "-c", "raise SystemExit(3)"]
    )
    with pytest.raises(ConfigError, match="--help failed"):
        rt.check_cli()


def test_check_cli_passes_and_caches(env: Env) -> None:
    rt = env.runtime()
    rt.check_cli()
    env.play([{"emit": result()}])
    assert rt.run(env.spec(), collect()[1]).outcome == "done"
    assert env.helplog.read_text().count("help") == 1


@pytest.mark.parametrize("command", ["exit 0", "exit 1", "no-such-interpreter-xyz"])
def test_hook_preflight_failure_never_fails_open(
    env: Env, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from src.orchestra.node import cli_config

    monkeypatch.setattr(cli_config, "hook_command", lambda python, script: command)
    gate = Gate()
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(gate), collect()[1])
    assert res.outcome == "error" and res.error == "hook_preflight_failed"
    assert not env.record.exists()  # claude never started
    assert gate.calls == []


def test_preflight_is_not_a_gate_call(env: Env) -> None:
    gate = Gate()
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(gate), collect()[1])
    assert res.outcome == "done"
    assert gate.calls == [] and gate.pending() is None
    assert res.unmatched_checks == ()


def test_mkdtemp_oserror_is_an_error_result(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.orchestra.node import runtime_cli

    def boom(**kw: object) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(runtime_cli.tempfile, "mkdtemp", boom)
    env.play([{"emit": result()}])
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "OSError"
    assert not env.record.exists()


def test_write_files_oserror_cleans_up(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.orchestra.node import runtime_cli

    made: list[str] = []
    real = runtime_cli.tempfile.mkdtemp

    def mk(**kw: object) -> str:
        made.append(real(prefix="orchestra-run-"))
        return made[-1]

    def boom(*a: object, **kw: object) -> object:
        raise OSError("no space")

    monkeypatch.setattr(runtime_cli.tempfile, "mkdtemp", mk)
    monkeypatch.setattr(runtime_cli, "write_run_files", boom)
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "error" and res.error == "OSError"
    assert made and not Path(made[0]).exists()


def test_unmatched_checks_are_reported(env: Env) -> None:
    """A /check whose tool_use_id never appears in the stream (e.g. an agent
    shell command calling the gate with the key)."""
    env.play(
        [
            {"hook": {"tool_name": "Read", "tool_input": {}}, "id": "t1"},
            {
                "hook": {"tool_name": "Bash", "tool_input": {"command": "x"}},
                "id": "ghost",
                "no_result": True,
            },
            {"emit": result()},
        ]
    )
    res = env.runtime().run(env.spec(), collect()[1])
    assert res.outcome == "done"
    assert res.unmatched_checks == ("Bash",)


def test_wall_clock_with_result_uses_the_result(env: Env) -> None:
    env.play([{"emit": result()}, {"orphan": 60}, {"wait": 30}], ignore_signal=True)
    res = env.runtime(wall_clock_seconds=1.0, grace_seconds=0.5).run(
        env.spec(), collect()[1]
    )
    assert res.outcome == "done" and res.text == "API v3"


def test_runner_lists_unmatched_checks_with_denials() -> None:
    from src.orchestra.node.runner import _denials

    class G(Gate):
        @property
        def denials(self) -> list[tuple[str, str]]:
            return [("Edit", "outside_cwd")]

    res = RunResult("", Usage(), "", "error", None, "", "x", ("Bash",))
    assert _denials(G(), res) == [("Edit", "outside_cwd"), ("Bash", "unmatched_check")]


def test_runner_lists_interrupted_checks_with_denials() -> None:
    from src.orchestra.node.runner import _denials

    res = RunResult("", Usage(), "", "interrupted", None, "", "", ("Read",), ("Edit",))
    assert _denials(Gate(), res) == [
        ("Read", "unmatched_check"),
        ("Edit", "run_interrupted"),
    ]


def test_hook_shells_per_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """The preflight runs the hook command through every shell Claude Code
    may use: /bin/sh on POSIX (where the command execs the interpreter);
    cmd (and Git Bash when present) on Windows, with the command unchanged."""
    from src.orchestra.node import cli_config

    monkeypatch.setattr(cli_config.sys, "platform", "linux")
    cmd = hook_command("/usr/bin/python3", "/opt/gate_hook.py")
    assert cli_config.hook_shells(cmd) == [["/bin/sh", "-c", cmd]]
    monkeypatch.setattr(cli_config.sys, "platform", "win32")
    monkeypatch.setattr(cli_config, "_git_bash", lambda: "C:/Git/bin/bash.exe")
    monkeypatch.setenv("COMSPEC", "C:/Windows/System32/cmd.exe")
    win = hook_command("C:/Py/python.exe", "C:/x/gate_hook.py")
    assert "exec" not in win and "trap" not in win
    assert cli_config.hook_shells(win) == [
        f'"C:/Windows/System32/cmd.exe" /d /s /c "{win}"',
        ["C:/Git/bin/bash.exe", "-c", win],
    ]
