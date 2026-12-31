from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from src.orchestra.core.types import Policy, RequestKind, RequestStatus
from src.orchestra.node.models import (
    ContractInfo,
    DecisionInfo,
    MemoryHit,
    RequestInfo,
    RequestView,
    ServiceInfo,
)
from src.orchestra.node.ports import HubRefused, HubUnavailable
from src.orchestra.node.tools import (
    NOT_A_SERVICE,
    OrchestratorTools,
    resolve_service,
)


def svc(name: str, path: str | None) -> ServiceInfo:
    return ServiceInfo(name, "n1", f"{name} desc", Policy.APPROVED, path)


class T:
    def __init__(self, replies: list[RequestStatus] | None = None) -> None:
        self.submits: list[dict[str, Any]] = []
        self.polls = 0
        self.statuses = replies or []
        self.reply = "the answer"
        self.err: Exception | None = None
        self.decisions: list[tuple[str, str, str]] = []

    def services(self) -> list[ServiceInfo]:
        return [svc("a", "C:/a"), svc("b", None)]

    def submit(
        self,
        from_service: str,
        to_service: str,
        kind: RequestKind,
        body: str,
        idempotency_key: str,
        parent_id: str | None = None,
    ) -> RequestInfo:
        if self.err:
            raise self.err
        self.submits.append(
            {
                "f": from_service,
                "to": to_service,
                "kind": kind,
                "body": body,
                "key": idempotency_key,
                "parent": parent_id,
            }
        )
        return RequestInfo(
            "r1", from_service, to_service, kind, RequestStatus.QUEUED, ""
        )

    def get_request(self, request_id: str) -> RequestView:
        st = (
            self.statuses[min(self.polls, len(self.statuses) - 1)]
            if self.statuses
            else RequestStatus.QUEUED
        )
        self.polls += 1
        info = RequestInfo(request_id, "a", "b", RequestKind.ASK, st, "")
        return RequestView(
            info, self.reply if st == RequestStatus.ANSWERED else None, ""
        )

    def search_memory(
        self,
        query: str,
        service: str | None = None,
        kind: str | None = None,
        k: int = 5,
    ) -> list[MemoryHit]:
        return [MemoryHit("b", "doc", "x.md", "hit text", 0.9)]

    def record_decision(self, service: str, scope: str, text: str) -> DecisionInfo:
        self.decisions.append((service, scope, text))
        return DecisionInfo("d1", scope)

    def propose_contract(
        self, proposer: str, name: str, parties: Any, text: str
    ) -> ContractInfo:
        return ContractInfo("c1", name, tuple(parties), 1, "proposed")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s


def mk(
    t: T, parent: str | None = "p1", sink: Any = None, from_service: str | None = "a"
) -> tuple[OrchestratorTools, Clock]:
    c = Clock()
    return OrchestratorTools(t, from_service, parent, sink, clock=c, sleep=c.sleep), c


def test_kind_fixed_per_method() -> None:
    t = T([RequestStatus.ANSWERED])
    tools, _ = mk(t)
    tools.ask("b", "q?")
    tools.request_change("b", "do", "why")
    tools.notify("b", "hi")
    tools.handoff("b", "task", "sum")
    assert [s["kind"] for s in t.submits] == [
        RequestKind.ASK,
        RequestKind.CHANGE,
        RequestKind.NOTIFY,
        RequestKind.HANDOFF,
    ]
    assert all(s["f"] == "a" and s["parent"] == "p1" for s in t.submits)


def test_ask_idempotency_key_deterministic() -> None:
    t = T([RequestStatus.ANSWERED])
    tools, _ = mk(t)
    tools.ask("b", "q?")
    tools.ask("b", "q?")
    raw = json.dumps(["ask", "a", "b", "q?", "parent:p1"]).encode()
    want = hashlib.sha256(raw).hexdigest()
    assert [s["key"] for s in t.submits] == [want, want]


def test_keys_without_parent_are_salted_per_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.orchestra.node import tools as tools_mod

    t = T([RequestStatus.ANSWERED])
    standalone, _ = mk(t, parent=None)
    standalone.ask("b", "q?")
    standalone.ask("b", "q?")  # a retry in the same process dedupes
    standalone.notify("b", "hi")
    first = [s["key"] for s in t.submits]
    assert first[0] == first[1] != first[2]
    monkeypatch.setattr(tools_mod, "_PROCESS_NONCE", "a-later-session")
    later, _ = mk(t, parent=None)
    later.ask("b", "q?")
    later.notify("b", "hi")
    assert t.submits[3]["key"] not in first and t.submits[4]["key"] not in first


def test_ask_polls_then_returns_reply() -> None:
    t = T([RequestStatus.QUEUED, RequestStatus.RUNNING, RequestStatus.ANSWERED])
    tools, c = mk(t)
    assert tools.ask("b", "q?") == "the answer"
    assert c.sleeps == [2.0, 2.0]


def test_ask_timeout_pending() -> None:
    t = T([RequestStatus.QUEUED])
    tools, c = mk(t)
    assert tools.ask("b", "q?") == "pending: r1"
    assert sum(c.sleeps) == 120.0


def test_ask_rejected_is_error() -> None:
    tools, _ = mk(T([RequestStatus.REJECTED]))
    assert tools.ask("b", "q?") == "error: request_rejected"


def test_unknown_service_and_too_long_and_empty() -> None:
    t = T()
    tools, _ = mk(t)
    assert tools.notify("zzz", "x") == "error: unknown_service"
    assert tools.notify("b", "x" * 20_001) == "error: too_long"
    assert tools.notify("b", "  ") == "error: empty"
    assert tools.propose_contract(["a", "zzz"], "n", "t") == "error: unknown_service"
    assert tools.search_memory("q", "zzz") == "error: unknown_service"
    assert t.submits == []


def test_hub_errors_are_codes_only() -> None:
    t = T()
    tools, _ = mk(t)
    t.err = HubRefused(403, "foreign_service")
    assert tools.notify("b", "x") == "error: foreign_service"
    t.err = HubUnavailable("secret-token http://x")
    out = tools.notify("b", "x")
    assert out == "error: hub_unavailable" and "secret" not in out


def test_other_tools() -> None:
    t = T()
    tools, _ = mk(t)
    assert "b/doc" in tools.search_memory("q")
    assert "d1" in tools.record_decision("scope", "text")
    assert t.decisions == [("a", "scope", "text")]
    assert "c1" in tools.propose_contract(["a", "b"], "n", "t")
    assert "a (n1)" in tools.list_services()
    assert tools.request_change("b", "t", "r") == "r1 queued"


def test_not_a_service_folder() -> None:
    t = T()
    tools, _ = mk(t, from_service=None)
    for out in (
        tools.list_services(),
        tools.ask("b", "q"),
        tools.notify("b", "x"),
        tools.search_memory("q"),
        tools.record_decision("s", "t"),
        tools.propose_contract(["a"], "n", "t"),
    ):
        assert out == NOT_A_SERVICE
    assert t.submits == []


def test_submit_plan() -> None:
    got: list[Any] = []
    tools, _ = mk(T(), sink=lambda steps, notes: got.append((steps, notes)))
    assert tools.plan_enabled
    bad = tools.submit_plan([{"category": "format-disk", "target": "x"}], "n")
    assert bad == "error: unknown_category"
    assert (
        tools.submit_plan([{"category": "edit", "target": " "}], "n")
        == "error: empty_target"
    )
    assert got == []
    ok = tools.submit_plan([{"category": "edit", "target": "a.py", "detail": "d"}], "n")
    assert ok.startswith("plan submitted")
    steps, notes = got[0]
    assert steps[0].target == "a.py" and notes == "n"
    # no sink -> never available
    assert (
        mk(T())[0].submit_plan([{"category": "edit", "target": "a"}], "n")
        == "error: plan_not_available"
    )


def test_submit_plan_sink_failure_names_class_only() -> None:
    def boom(steps: Any, notes: str) -> None:
        raise RuntimeError("secret body")

    tools, _ = mk(T(), sink=boom)
    out = tools.submit_plan([{"category": "edit", "target": "a"}], "n")
    assert out == "error: plan_failed_RuntimeError"


def test_resolve_longest_and_part_based() -> None:
    s = [
        svc("root", "C:\\repos"),
        svc("svc", "C:\\repos\\svc"),
        svc("other", "C:\\repos\\svc-other"),
        svc("remote", None),
    ]
    assert resolve_service("C:\\repos\\svc\\src", s, windows=True) == "svc"
    assert resolve_service("C:\\repos\\svc-other", s, windows=True) == "other"
    assert resolve_service("C:\\repos\\svcx", s, windows=True) == "root"
    assert resolve_service("D:\\x", s, windows=True) is None


def test_resolve_case_rules() -> None:
    s = [svc("svc", "C:\\Repos\\Svc")]
    assert resolve_service("c:\\repos\\SVC\\x", s, windows=True) == "svc"
    p = [svc("svc", "/srv/Svc")]
    assert resolve_service("/srv/svc", p, windows=False) is None
    assert resolve_service("/srv/Svc/sub", p, windows=False) == "svc"


def test_ask_empty_question_with_context() -> None:
    t = T()
    tools, _ = mk(t)
    assert tools.ask("b", "  ", "lots of context") == "error: empty"
    assert t.submits == []


def test_ask_key_includes_context() -> None:
    t = T([RequestStatus.ANSWERED])
    tools, _ = mk(t)
    tools.ask("b", "q?", "ctx one")
    tools.ask("b", "q?", "ctx two")
    tools.ask("b", "q?", "ctx two")
    keys = [s["key"] for s in t.submits]
    assert keys[0] != keys[1] == keys[2]


def test_fire_keys_differ_by_kind_and_are_unambiguous() -> None:
    t = T()
    tools, _ = mk(t)
    tools.notify("b", "same")
    tools.request_change("b", "same", "same")
    tools.handoff("b", "same", "same")
    keys = [s["key"] for s in t.submits]
    assert len(set(keys)) == 3
    from src.orchestra.node.tools import _fire_key

    assert _fire_key("notify", "a|b", "c", "x", "") != _fire_key(
        "notify", "a", "b|c", "x", ""
    )


def test_hub_error_while_polling_is_pending() -> None:
    class Flaky(T):
        def get_request(self, request_id: str) -> RequestView:
            raise HubUnavailable("down")

    tools, _ = mk(Flaky())
    assert tools.ask("b", "q?") == "pending: r1"


def test_answered_without_body_is_error_immediately() -> None:
    class NoBody(T):
        def get_request(self, request_id: str) -> RequestView:
            self.polls += 1
            info = RequestInfo(
                request_id, "a", "b", RequestKind.ASK, RequestStatus.ANSWERED, ""
            )
            return RequestView(info, None, "")

    t = NoBody()
    tools, c = mk(t)
    assert tools.ask("b", "q?") == "error: no_reply"
    assert t.polls == 1 and c.sleeps == []


def test_too_many_plan_steps() -> None:
    tools, _ = mk(T(), sink=lambda s, n: None)
    steps = [{"category": "edit", "target": "a"}] * 51
    assert tools.submit_plan(steps, "n") == "error: too_many_steps"


def test_services_cached_for_30s() -> None:
    class Counting(T):
        n = 0

        def services(self) -> list[ServiceInfo]:
            self.n += 1
            return super().services()

    t = Counting()
    tools, c = mk(t)
    tools.notify("b", "1")
    tools.notify("b", "2")
    assert t.n == 1
    c.now += 31
    tools.notify("b", "3")
    assert t.n == 2


def test_lazy_resolution_hub_down_then_ok_then_no_match() -> None:
    state: dict[str, Any] = {"exc": HubUnavailable("x"), "result": "a", "calls": 0}

    def resolver() -> str | None:
        state["calls"] += 1
        if state["exc"]:
            raise state["exc"]
        return state["result"]

    t = T()
    c = Clock()
    tools = OrchestratorTools(t, resolver, None, None, clock=c, sleep=c.sleep)
    assert tools.notify("b", "x") == "error: hub_unavailable"
    assert tools.list_services() == "error: hub_unavailable"
    state["exc"] = None
    assert tools.notify("b", "x") == "r1 queued"
    n = state["calls"]
    tools.notify("b", "y")
    assert state["calls"] == n  # resolved once, cached


def test_lazy_resolution_no_match() -> None:
    c = Clock()
    tools = OrchestratorTools(T(), lambda: None, None, None, clock=c, sleep=c.sleep)
    assert tools.notify("b", "x") == NOT_A_SERVICE
