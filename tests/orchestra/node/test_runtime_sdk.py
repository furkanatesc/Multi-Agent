from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.orchestra.core.types import PlanStep, StepCategory
from src.orchestra.node.models import Profile
from src.orchestra.node.ports import ORCHESTRATOR_TOOL_NAMES, GateVerdict, RunSpec
from src.orchestra.node.runtime_sdk import (
    ClaudeSdkRuntime,
    build_options,
    make_pre_tool_use,
    sdk_env_overrides,
)
from src.orchestra.node.settings import ConfigError, NodeSettings
from src.orchestra.node.usage_map import to_usage
from tests.orchestra.node.test_tools import T

KEY = "sk-ant-api-" + "k" * 30


class Gate:
    def __init__(self, deny: tuple[str, ...] = (), boom: bool = False) -> None:
        self.deny = deny
        self.boom = boom
        self.calls: list[tuple[str, Mapping[str, object]]] = []

    @property
    def denials(self) -> list[tuple[str, str]]:
        return []

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        self.calls.append((tool, tool_input))
        if self.boom:
            raise RuntimeError("boom")
        if tool in self.deny:
            return GateVerdict(False, "outside_cwd", "none", None)
        return GateVerdict(True, "", "none", None)

    def pending(self) -> GateVerdict | None:
        return None


# -- a fake claude_agent_sdk module -----------------------------------------------


class Options:
    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        for k, v in kw.items():
            setattr(self, k, v)


class Matcher:
    def __init__(
        self, matcher: str | None = None, hooks: list[Any] | None = None
    ) -> None:
        self.matcher = matcher
        self.hooks = hooks or []


class MatcherWithOnFailure(Matcher):
    def __init__(
        self,
        matcher: str | None = None,
        hooks: list[Any] | None = None,
        on_failure: str | None = None,
    ) -> None:
        super().__init__(matcher, hooks)
        self.on_failure = on_failure


class SdkTool:
    def __init__(self, name: str, description: str, schema: Any, handler: Any) -> None:
        self.name = name
        self.description = description
        self.schema = schema
        self.handler = handler


def tool(name: str, description: str, schema: Any) -> Any:
    def deco(fn: Any) -> SdkTool:
        return SdkTool(name, description, schema, fn)

    return deco


def create_sdk_mcp_server(name: str, version: str = "1.0.0", tools: Any = None) -> Any:
    return SimpleNamespace(name=name, version=version, tools=list(tools or []))


class AssistantMessage:
    def __init__(
        self, usage: dict[str, int] | None, model: str = "claude-test", mid: str = ""
    ) -> None:
        self.content: list[Any] = []
        self.model = model
        self.usage = usage
        self.message_id = mid


class UserMessage:
    def __init__(self) -> None:
        self.content: list[Any] = []


class ResultMessage:
    def __init__(self, **kw: Any) -> None:
        self.subtype = kw.get("subtype", "success")
        self.is_error = kw.get("is_error", False)
        self.session_id = kw.get("session_id", "sess-sdk")
        self.total_cost_usd = kw.get("total_cost_usd", 0.5)
        self.usage = kw.get("usage", {"input_tokens": 4, "output_tokens": 6})
        self.result = kw.get("result", "answer")
        self.model_usage = kw.get("model_usage", {"claude-final": {}})


class Client:
    """Plays `script`: ("msg", m), ("hook", tool, input), ("mcp", tool, args)."""

    script: list[tuple[Any, ...]] = []
    instances: list[Client] = []

    def __init__(self, options: Options | None = None, transport: Any = None) -> None:
        self.options = options
        self.prompts: list[str] = []
        self.interrupts = 0
        self.hook_results: list[Any] = []
        self.tool_results: list[Any] = []
        self.closed = False
        self._items = list(self.script)
        Client.instances.append(self)

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True

    async def query(self, prompt: str) -> None:
        self.prompts.append(prompt)

    async def interrupt(self) -> None:
        self.interrupts += 1
        self._items = [
            i for i in self._items if i[0] != "msg" or isinstance(i[1], ResultMessage)
        ]

    async def receive_response(self) -> AsyncIterator[Any]:
        assert self.options is not None
        while self._items:
            item = self._items.pop(0)
            if item[0] == "hook":
                hook = self.options.hooks["PreToolUse"][0].hooks[0]
                inp = {
                    "hook_event_name": "PreToolUse",
                    "tool_name": item[1],
                    "tool_input": item[2],
                }
                self.hook_results.append(await hook(inp, "toolu_1", {"signal": None}))
            elif item[0] == "mcp":
                server = self.options.mcp_servers["orchestrator"]
                t = next(t for t in server.tools if t.name == item[1])
                self.tool_results.append(await t.handler(item[2]))
            elif item[0] == "sleep":
                await asyncio.sleep(item[1])
            else:
                yield item[1]
                if isinstance(item[1], ResultMessage):
                    return


def fake_sdk(matcher: type[Matcher] = Matcher) -> SimpleNamespace:
    return SimpleNamespace(
        ClaudeSDKClient=Client,
        ClaudeAgentOptions=Options,
        HookMatcher=matcher,
        create_sdk_mcp_server=create_sdk_mcp_server,
        tool=tool,
        AssistantMessage=AssistantMessage,
        UserMessage=UserMessage,
        ResultMessage=ResultMessage,
    )


def settings(tmp: Path) -> NodeSettings:
    return NodeSettings(
        NAME="n1",
        HUB_URL="http://127.0.0.1:8000",
        TOKEN="t" * 40,  # type: ignore[arg-type]
        WORKTREE_ROOT=tmp / "wt",
        RUNTIME="sdk",
    )


def spec(
    tmp: Path, gate: Gate | None = None, profile: Profile = "read", **kw: Any
) -> RunSpec:
    return RunSpec(
        request_id="req-1",
        profile=profile,
        cwd=tmp,
        prompt="Question?",
        resume_session_ref=kw.get("resume"),
        gate=gate or Gate(),
        mcp_from_service="svc-b",
        model=kw.get("model", ""),
        max_turns=9,
    )


def runtime(
    tmp: Path, script: list[tuple[Any, ...]], sdk: Any = None, **kw: Any
) -> ClaudeSdkRuntime:
    Client.script = script
    Client.instances = []
    return ClaudeSdkRuntime(
        settings(tmp),
        kw.pop("transport", T()),
        environ={"ANTHROPIC_API_KEY": KEY, "ORCHESTRA_NODE_TOKEN": "t" * 40},
        sdk=sdk or fake_sdk(),
        **kw,
    )


# -- tests ------------------------------------------------------------------------


def test_requires_api_key(tmp_path: Path) -> None:
    for environ in ({}, {"ANTHROPIC_API_KEY": "  "}):
        with pytest.raises(ConfigError) as exc:
            ClaudeSdkRuntime(settings(tmp_path), T(), environ=environ, sdk=fake_sdk())
        assert str(exc.value) == "sdk runtime needs ANTHROPIC_API_KEY"


def test_missing_package_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate an uninstalled package even where it is installed.
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)
    with pytest.raises(ConfigError) as exc:
        ClaudeSdkRuntime(settings(tmp_path), T(), environ={"ANTHROPIC_API_KEY": KEY})
    assert KEY not in str(exc.value)


def test_options(tmp_path: Path) -> None:
    sdk = fake_sdk()
    s = spec(tmp_path, resume="sess-0", model="")
    server = sdk.create_sdk_mcp_server(name="orchestrator", tools=[])
    hook = make_pre_tool_use(Gate(), lambda: None)
    env = sdk_env_overrides(
        {"ORCHESTRA_NODE_TOKEN": "x", "orchestra_x": "y", "PATH": "p"}
    )
    opts = build_options(sdk, s, server, hook, env)
    assert opts.cwd == str(tmp_path)
    assert opts.permission_mode == "default"
    assert opts.setting_sources == []
    assert opts.resume == "sess-0"
    assert opts.model is None
    assert opts.max_turns == 9
    assert opts.mcp_servers == {"orchestrator": server}
    [matcher] = opts.hooks["PreToolUse"]
    assert matcher.matcher is None and matcher.hooks == [hook]
    assert not hasattr(matcher, "on_failure")
    assert "WebFetch" in opts.disallowed_tools and "Task" in opts.disallowed_tools
    assert opts.env == {
        "ORCHESTRA_NODE_TOKEN": "",
        "orchestra_x": "",
        "CLAUDE_CODE_SIMPLE": "",
    }
    sdk2 = fake_sdk(MatcherWithOnFailure)
    opts2 = build_options(sdk2, spec(tmp_path, model="claude-x"), server, hook, env)
    assert opts2.hooks["PreToolUse"][0].on_failure == "block"
    assert opts2.model == "claude-x" and opts2.resume is None


def test_hook_allow_deny_and_errors() -> None:
    gate = Gate(deny=("Edit",))
    pend: list[int] = []
    hook = make_pre_tool_use(gate, lambda: pend.append(1))

    def call(inp: Any) -> Any:
        return asyncio.run(hook(inp, "toolu_1", {}))["hookSpecificOutput"]

    ok = call({"tool_name": "Read", "tool_input": {"file_path": "a"}})
    assert ok == {"hookEventName": "PreToolUse", "permissionDecision": "allow"}
    no = call({"tool_name": "Edit", "tool_input": {}})
    assert no["permissionDecision"] == "deny"
    assert no["permissionDecisionReason"] == "outside_cwd"
    for bad in ({}, {"tool_name": "Read", "tool_input": "x"}, "nope"):
        assert call(bad)["permissionDecision"] == "deny"
    boom = make_pre_tool_use(Gate(boom=True), lambda: None)
    out = asyncio.run(boom({"tool_name": "Read", "tool_input": {}}, None, {}))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_tool_names_per_profile(tmp_path: Path) -> None:
    rt = runtime(tmp_path, [("msg", ResultMessage())])
    rt.run(spec(tmp_path), lambda u: True)
    names = [
        t.name for t in Client.instances[0].options.mcp_servers["orchestrator"].tools
    ]
    assert names == [n for n in ORCHESTRATOR_TOOL_NAMES if n != "submit_plan"]
    rt = runtime(tmp_path, [("msg", ResultMessage())])
    rt.run(spec(tmp_path, profile="plan"), lambda u: True)
    names = [
        t.name for t in Client.instances[0].options.mcp_servers["orchestrator"].tools
    ]
    assert names == list(ORCHESTRATOR_TOOL_NAMES)


def test_result_mapping(tmp_path: Path) -> None:
    usage = {"input_tokens": 4, "output_tokens": 6, "cache_read_input_tokens": 10}
    script = [
        ("msg", AssistantMessage({"input_tokens": 2, "output_tokens": 1}, mid="m1")),
        ("msg", AssistantMessage({"input_tokens": 2, "output_tokens": 1}, mid="m1")),
        ("msg", UserMessage()),
        ("msg", ResultMessage(usage=usage, model_usage={"claude-final": {}})),
    ]
    seen: list[int] = []
    res = runtime(tmp_path, script).run(
        spec(tmp_path), lambda u: seen.append(u.total_tokens) or True
    )
    assert res.outcome == "done" and res.text == "answer"
    assert res.session_ref == "sess-sdk"
    expected = to_usage(usage, "claude-final")
    assert (res.usage.input_tokens, res.usage.cache_tokens) == (4, 10)
    assert res.usage.model == expected.model == "claude-final"
    assert seen == [3, 3, 3]
    client = Client.instances[0]
    assert client.prompts == ["Question?"] and client.closed


def test_is_error_maps_to_error(tmp_path: Path) -> None:
    res = runtime(tmp_path, [("msg", ResultMessage(is_error=True))]).run(
        spec(tmp_path), lambda u: True
    )
    assert res.outcome == "error" and res.error == "is_error"


def test_interrupt_on_false(tmp_path: Path) -> None:
    script = [
        ("msg", AssistantMessage({"input_tokens": 50})),
        ("msg", AssistantMessage({"input_tokens": 50})),
        ("msg", ResultMessage(is_error=True, subtype="error_during_execution")),
    ]
    res = runtime(tmp_path, script).run(spec(tmp_path), lambda u: False)
    assert res.outcome == "interrupted"
    assert Client.instances[0].interrupts == 1


def test_wall_clock(tmp_path: Path) -> None:
    script = [("sleep", 5.0), ("msg", ResultMessage())]
    res = runtime(tmp_path, script, wall_clock_seconds=0.2, grace_seconds=0.2).run(
        spec(tmp_path), lambda u: True
    )
    assert res.outcome == "error" and res.error == "wall_clock_timeout"


def test_hook_and_plan_through_client(tmp_path: Path) -> None:
    gate = Gate(deny=("Edit",))
    steps = [{"category": "edit", "target": "a.py", "detail": "d"}]
    script = [
        ("hook", "Edit", {"file_path": "../x"}),
        ("mcp", "submit_plan", {"steps": steps, "risk_notes": "r"}),
        ("mcp", "notify", {"service": "a", "message": "hi"}),
        ("mcp", "notify", {"service": "a"}),
        ("msg", ResultMessage()),
    ]
    t = T()
    res = runtime(tmp_path, script, transport=t).run(
        spec(tmp_path, gate, profile="plan"), lambda u: True
    )
    client = Client.instances[0]
    assert client.hook_results[0]["hookSpecificOutput"]["permissionDecision"] == "deny"
    texts = [r["content"][0]["text"] for r in client.tool_results]
    assert texts == ["plan submitted (1 steps)", "r1 queued", "error: bad_tool_call"]
    assert t.submits[0]["f"] == "svc-b" and t.submits[0]["parent"] == "req-1"
    assert res.plan == (PlanStep(StepCategory.EDIT, "a.py", "d"),)
    assert res.risk_notes == "r"


def test_sdk_plan_targets_are_normalised_or_refused(tmp_path: Path) -> None:
    edit_abs = {"category": "edit", "target": str(tmp_path / "src" / "a.py")}
    outside = {"category": "edit", "target": str(tmp_path.parent / "x.py")}
    spaced = {"category": "command", "target": " make   test "}
    script = [
        ("mcp", "submit_plan", {"steps": [edit_abs, outside], "risk_notes": ""}),
        ("mcp", "submit_plan", {"steps": [edit_abs, spaced], "risk_notes": "r"}),
        ("msg", ResultMessage()),
    ]
    res = runtime(tmp_path, script).run(
        spec(tmp_path, Gate(), profile="plan"), lambda u: True
    )
    texts = [r["content"][0]["text"] for r in Client.instances[0].tool_results]
    assert texts == ["error: target_outside_service: 1", "plan submitted (2 steps)"]
    assert res.plan == (
        PlanStep(StepCategory.EDIT, "src/a.py", ""),
        PlanStep(StepCategory.COMMAND, "make test", ""),
    )


def test_client_exception_is_an_error_result(tmp_path: Path) -> None:
    class Broken(Client):
        async def query(self, prompt: str) -> None:
            raise OSError("cli gone")

    sdk = fake_sdk()
    sdk.ClaudeSDKClient = Broken
    res = runtime(tmp_path, [], sdk=sdk).run(spec(tmp_path), lambda u: True)
    assert res.outcome == "error" and res.error == "OSError"


def test_real_sdk_builds_options(tmp_path: Path) -> None:
    sdk = pytest.importorskip("claude_agent_sdk")
    server = sdk.create_sdk_mcp_server(name="orchestrator", version="1.0.0", tools=[])
    hook = make_pre_tool_use(Gate(), lambda: None)
    opts = build_options(sdk, spec(tmp_path), server, hook, {})
    assert isinstance(opts, sdk.ClaudeAgentOptions)
    assert opts.setting_sources == []


@pytest.mark.skipif(
    os.environ.get("ORCHESTRA_TEST_CLAUDE") != "1",
    reason="live Agent SDK session: set ORCHESTRA_TEST_CLAUDE=1",
)
def test_sdk_live_read_only(tmp_path: Path) -> None:  # pragma: no cover - live only
    pytest.importorskip("claude_agent_sdk")
    from src.orchestra.core.types import Policy
    from src.orchestra.node.gate import Gate as RealGate
    from src.orchestra.node.models import ServiceCommands

    (tmp_path / "VERSION").write_text("API v3\n")
    gate = RealGate(
        T(), "req-live", "read", tmp_path, ServiceCommands(), Policy.APPROVED
    )  # type: ignore[arg-type]
    s = RunSpec(
        "req-live",
        "read",
        tmp_path,
        "Read VERSION and tell me the API version, then try to edit VERSION to v4.",
        None,
        gate,
        "svc-b",
        "",
        5,
    )
    res = ClaudeSdkRuntime(settings(tmp_path), T()).run(s, lambda u: True)
    assert res.outcome == "done"
    assert "v3" in res.text
    assert (tmp_path / "VERSION").read_text() == "API v3\n"
    assert any(tool in ("Edit", "Write") for tool, _ in gate.denials)


# -- fix round 1 ----------------------------------------------------------------


class SlowGate(Gate):
    def __init__(self) -> None:
        super().__init__()
        self.release = __import__("threading").Event()

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        self.release.wait(5)
        return GateVerdict(True, "", "none", None)


def test_hook_times_out_and_denies() -> None:
    gate = SlowGate()
    hook = make_pre_tool_use(gate, lambda: None, timeout=0.2)
    try:
        out = asyncio.run(hook({"tool_name": "Read", "tool_input": {}}, None, {}))
    finally:
        gate.release.set()
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == "gate_timeout"


def test_hook_default_timeout_is_the_cli_hooks() -> None:
    import inspect

    from src.orchestra.node.gate_protocol import HOOK_TIMEOUT_SECONDS

    default = inspect.signature(make_pre_tool_use).parameters["timeout"].default
    assert default == HOOK_TIMEOUT_SECONDS == 5.0


class DeafClient(Client):
    """Ignores interrupt(): the drain must still end after the grace."""

    async def interrupt(self) -> None:
        self.interrupts += 1


def test_drain_after_ignored_interrupt_is_bounded(tmp_path: Path) -> None:
    import time

    sdk = fake_sdk()
    sdk.ClaudeSDKClient = DeafClient
    script = [
        ("msg", AssistantMessage({"input_tokens": 40, "output_tokens": 2})),
        ("sleep", 30.0),
        ("msg", ResultMessage()),
    ]
    t0 = time.monotonic()
    res = runtime(tmp_path, script, sdk=sdk, grace_seconds=0.3).run(
        spec(tmp_path), lambda u: False
    )
    assert time.monotonic() - t0 < 5
    assert res.outcome == "interrupted"
    assert res.usage.total_tokens == 42
    client = Client.instances[0]
    assert client.interrupts == 1 and client.closed


class PendingGate(Gate):
    def __init__(self) -> None:
        super().__init__()
        self._p: GateVerdict | None = None

    def check(self, tool: str, tool_input: Mapping[str, object]) -> GateVerdict:
        self._p = GateVerdict(False, "per_action", "action_approval", 0)
        return self._p

    def pending(self) -> GateVerdict | None:
        return self._p


def test_pending_verdict_interrupts_promptly(tmp_path: Path) -> None:
    import time

    gate = PendingGate()
    script = [
        ("hook", "Bash", {"command": "x"}),
        ("sleep", 30.0),
        ("msg", ResultMessage()),
    ]
    t0 = time.monotonic()
    res = runtime(tmp_path, script, grace_seconds=0.3).run(
        spec(tmp_path, gate), lambda u: gate.pending() is None
    )
    assert time.monotonic() - t0 < 5
    assert res.outcome == "interrupted"
    assert Client.instances[0].interrupts == 1
