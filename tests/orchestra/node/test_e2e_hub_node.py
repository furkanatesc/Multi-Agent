"""End to end: the real hub node router (a real uvicorn server on loopback)
→ ``HttpNodeTransport`` → ``Runner`` → the real ``make_gate`` →
``ScriptedRuntime``.

Only the agent (scripted) and the worktrees (a directory per request) are
doubles; every verdict comes from the hub's own ``authorize`` on Postgres.

The hub runs in uvicorn on ``127.0.0.1:0`` and the node talks to it with a
plain ``httpx.Client``, as in production: a Starlette ``TestClient`` is not
an ``httpx.Client`` on every Starlette release (newer ones build it on
``httpx2``), so it must never be handed to ``HttpNodeTransport``.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine

from src.orchestra.adapters.memory import FixedClock
from src.orchestra.core.types import (
    PlanStep,
    Request,
    RequestStatus,
    StepCategory,
    Usage,
    Verdict,
)
from src.orchestra.hub.composition import Hub
from src.orchestra.node.gate import make_gate
from src.orchestra.node.models import Claim
from src.orchestra.node.ports import AgentRuntime
from src.orchestra.node.runner import Runner
from src.orchestra.node.scripted import Script, ScriptedRuntime, ToolCall
from src.orchestra.node.settings import NodeSettings
from src.orchestra.node.transport_http import HttpNodeTransport
from tests.orchestra import T0
from tests.orchestra.hub.api_support import make_hub
from tests.orchestra.hub.node_support import (
    N1,
    NODE_PREFIX,
    NODE_YAML,
    TOKEN_1,
    live_node_server,
    make_waiter,
)
from tests.orchestra.node.fakes import FakeWorktrees

pytestmark = pytest.mark.integration

P = NODE_PREFIX
RESTART = ToolCall("Bash", {"command": "systemctl restart svc-b"})
RESTART_PLAN = (PlanStep(StepCategory.RESTART, "systemctl restart svc-b", "r"),)


class _Worktrees(FakeWorktrees):
    """A directory per request; discard really removes it (as Task 6 does)."""

    def discard(self, path: Path, request_id: str) -> None:
        super().discard(path, request_id)
        shutil.rmtree(path, ignore_errors=True)


class _Agent:
    """The runtime factory: plays whichever ScriptedRuntime is current."""

    def __init__(self) -> None:
        self.rt = ScriptedRuntime([])

    def play(self, scripts: Sequence[Script]) -> ScriptedRuntime:
        self.rt = ScriptedRuntime(scripts)
        return self.rt

    def __call__(self) -> AgentRuntime:
        return self.rt


@pytest.fixture
def services(tmp_path: Path) -> dict[str, Path]:
    out = {}
    for name in ("svc-b", "svc-c"):
        path = tmp_path / "repos" / name
        (path / "src").mkdir(parents=True)
        (path / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
        out[name] = path
    return out


@pytest.fixture
def hub(pg_committing_engine: Engine, tmp_path: Path, services: dict[str, Path]) -> Hub:
    yaml = NODE_YAML
    for name, path in services.items():
        yaml = yaml.replace(f"path: /srv/{name}", f"path: {path.as_posix()}")
    config = tmp_path / "orchestra-e2e.yaml"
    config.write_text(yaml, encoding="utf-8")
    return make_hub(pg_committing_engine, tmp_path, FixedClock(T0), CONFIG_PATH=config)


@pytest.fixture
def hub_url(hub: Hub, pg_committing_engine: Engine) -> Iterator[str]:
    with live_node_server(hub, make_waiter(pg_committing_engine)) as url:
        yield url


@pytest.fixture
def client(hub_url: str) -> Iterator[httpx.Client]:
    """The operator side (``/submit``), over HTTP against the same server."""
    with httpx.Client(base_url=hub_url, trust_env=False, timeout=30) as c:
        yield c


@pytest.fixture
def transport(hub_url: str, tmp_path: Path) -> Iterator[HttpNodeTransport]:
    settings = NodeSettings(
        NAME="node-1",
        HUB_URL=hub_url,
        TOKEN=TOKEN_1,
        WORKTREE_ROOT=tmp_path,
        RUNTIME="cli",
    )
    t = HttpNodeTransport(settings)  # its own plain httpx.Client
    try:
        yield t
    finally:
        t.close()


@pytest.fixture
def worktrees(tmp_path: Path) -> _Worktrees:
    return _Worktrees(tmp_path / "wt")


@pytest.fixture
def agent() -> _Agent:
    return _Agent()


@pytest.fixture
def runner(
    transport: HttpNodeTransport, agent: _Agent, worktrees: _Worktrees
) -> Runner:
    return Runner(transport, agent, worktrees, make_gate, heartbeat_seconds=3600)


def _submit(client: httpx.Client, key: str, to: str, body: str = "do it") -> str:
    resp = client.post(
        f"{P}/submit",
        headers=N1,
        json={
            "from_service": "svc-a",
            "to_service": to,
            "kind": "change",
            "body": body,
            "idempotency_key": key,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["id"])


def _request(hub: Hub, rid: str) -> Request:
    with hub.read_only() as uow:
        req = uow.requests.get(rid)
    assert req is not None
    return req


def _approve(hub: Hub, rid: str, step_index: int | None = None) -> None:
    with hub.unit_of_work() as uow:
        uow.orchestration.decide(
            rid, Verdict.APPROVE, operator="op", step_index=step_index
        )


def _claim(transport: HttpNodeTransport, rid: str) -> Claim:
    claim = transport.claim(0)
    assert claim is not None and claim.request_id == rid
    return claim


# -- C1: plan targets as the gate authorises them ----------------------------------


def test_approved_plan_absolute_edit_and_spaced_command_are_allowed(
    hub: Hub,
    client: httpx.Client,
    transport: HttpNodeTransport,
    runner: Runner,
    agent: _Agent,
    worktrees: _Worktrees,
    services: dict[str, Path],
) -> None:
    rid = _submit(client, "c1", "svc-c")
    # What a planner in the service folder writes: an absolute path in the
    # service's working copy and a command with stray whitespace.
    absolute = str(services["svc-c"] / "src" / "x.py")
    agent.play(
        [
            Script(
                plan=(
                    PlanStep(StepCategory.EDIT, absolute, "edit x"),
                    PlanStep(StepCategory.COMMAND, "  pytest   -q  tests ", "test"),
                ),
                session_ref="plan",
            )
        ]
    )
    claim = _claim(transport, rid)
    assert claim.profile == "plan"
    runner.handle(claim)
    req = _request(hub, rid)
    assert req.status is RequestStatus.AWAITING_APPROVAL, req.reason
    assert req.plan is not None
    assert [s.target for s in req.plan.steps] == ["src/x.py", "pytest -q tests"]

    _approve(hub, rid)
    claim = _claim(transport, rid)
    assert claim.profile == "change"
    cwd = worktrees.root / services["svc-c"].name / rid
    rt = agent.play(
        [
            Script(
                calls=(
                    # the change agent uses its own worktree's absolute path
                    ToolCall("Edit", {"file_path": str(cwd / "src" / "x.py")}),
                    ToolCall("Bash", {"command": "pytest -q tests"}),
                    ToolCall("Write", {"file_path": "src/unplanned.py"}),
                ),
                session_ref="change",
            )
        ]
    )
    runner.handle(claim)

    assert worktrees.created == [cwd]
    allowed = [(v.allow, v.reason) for v in rt.verdicts]
    assert allowed == [(True, ""), (True, ""), (False, "not_in_plan")]
    assert _request(hub, rid).status is RequestStatus.ANSWERED  # empty diff


def test_plan_target_outside_the_service_fails_the_plan(
    hub: Hub,
    client: httpx.Client,
    transport: HttpNodeTransport,
    runner: Runner,
    agent: _Agent,
    tmp_path: Path,
) -> None:
    rid = _submit(client, "c2", "svc-c")
    outside = str(tmp_path / "elsewhere" / "x.py")
    agent.play(
        [Script(plan=(PlanStep(StepCategory.EDIT, outside, "x"),), session_ref="p")]
    )
    runner.handle(_claim(transport, rid))
    req = _request(hub, rid)
    assert req.status is RequestStatus.FAILED
    assert req.reason == "invalid_plan:target_outside_service: 0"


# -- I1: two pending action approvals on one service -------------------------------


def _to_action_pending(
    hub: Hub,
    transport: HttpNodeTransport,
    runner: Runner,
    agent: _Agent,
    rid: str,
    n: str,
) -> None:
    """automatic change → escalate → plan → approve → restart pending."""
    agent.play(
        [
            Script(calls=(RESTART,), usage=Usage(1, 1, model="m"), session_ref="e" + n),
            Script(plan=RESTART_PLAN, session_ref="p" + n),
            Script(calls=(RESTART,), session_ref="c" + n),
        ]
    )
    claim = _claim(transport, rid)
    assert claim.profile == "change"
    runner.handle(claim)
    assert _request(hub, rid).status is RequestStatus.PLANNING
    claim = _claim(transport, rid)
    assert claim.profile == "plan"
    runner.handle(claim)
    assert _request(hub, rid).status is RequestStatus.AWAITING_APPROVAL
    _approve(hub, rid)
    claim = _claim(transport, rid)
    assert claim.profile == "change" and claim.resume_session_ref is None
    runner.handle(claim)
    req = _request(hub, rid)
    assert req.status is RequestStatus.AWAITING_APPROVAL, req.reason


def _resume(
    hub: Hub,
    transport: HttpNodeTransport,
    runner: Runner,
    agent: _Agent,
    rid: str,
    expected_ref: str,
) -> ScriptedRuntime:
    _approve(hub, rid, step_index=0)
    claim = _claim(transport, rid)
    assert claim.resume_session_ref == expected_ref
    rt = agent.play([Script(calls=(RESTART,), session_ref=expected_ref, text="ok")])
    runner.handle(claim)
    return rt


def test_two_pending_action_approvals_on_one_service_both_resume(
    hub: Hub,
    client: httpx.Client,
    transport: HttpNodeTransport,
    runner: Runner,
    agent: _Agent,
    worktrees: _Worktrees,
) -> None:
    first = _submit(client, "a1", "svc-b", "restart one")
    _to_action_pending(hub, transport, runner, agent, first, "1")
    second = _submit(client, "a2", "svc-b", "restart two")
    _to_action_pending(hub, transport, runner, agent, second, "2")

    rt = _resume(hub, transport, runner, agent, second, "c2")
    assert [(v.allow, v.reason) for v in rt.verdicts] == [(True, "")]
    req = _request(hub, second)
    assert req.status is RequestStatus.ANSWERED, req.reason

    rt = _resume(hub, transport, runner, agent, first, "c1")
    assert [(v.allow, v.reason) for v in rt.verdicts] == [(True, "")]
    req = _request(hub, first)
    assert req.status is RequestStatus.ANSWERED, req.reason
    resumed = [p.name for p in worktrees.finished]
    assert resumed[-2:] == [second, first]
