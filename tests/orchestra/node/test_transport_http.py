"""HttpNodeTransport against an httpx.MockTransport: auth, routes, bodies and
the status → exception mapping."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.orchestra.core.types import (
    PlanStep,
    Policy,
    RequestKind,
    RequestStatus,
    StepCategory,
    Usage,
)
from src.orchestra.node.gate_protocol import (
    AUTHORIZE_BUDGET_SECONDS,
    HOOK_TIMEOUT_SECONDS,
)
from src.orchestra.node.models import SessionReport
from src.orchestra.node.ports import (
    HubBadResponse,
    HubConflict,
    HubRefused,
    HubUnavailable,
    NodeAuthError,
)
from src.orchestra.node.settings import NodeSettings
from src.orchestra.node.transport_http import (
    CLAIM_TIMEOUT,
    DEFAULT_TIMEOUT,
    HttpNodeTransport,
)

TOKEN = "k" * 40
BASE = "http://127.0.0.1:8000/api/orchestra/node"
Handler = Callable[[httpx.Request], httpx.Response]

CLAIM_JSON: dict[str, Any] = {
    "request": {
        "id": "req-1",
        "from_service": "svc-a",
        "to_service": "svc-b",
        "kind": "change",
        "body": "fix the bug",
        "status": "running",
        "reason": "",
        "policy_snapshot": "approved",
        "conversation_id": "conv-1",
        "parent_id": "req-0",
        "depth": 1,
        "created_at": "2026-01-01T12:00:00Z",
        "updated_at": "2026-01-01T12:00:00Z",
        "deadline": None,
        "approved_actions": [],
    },
    "plan": {
        "steps": [{"category": "edit", "target": "app.py", "detail": "fix"}],
        "risk_notes": "low",
        "created_at": "2026-01-01T12:00:00Z",
    },
    "profile": "change",
    "service": {"name": "svc-b", "path": "C:/repos/svc-b", "policy": "approved"},
    "commands": {
        "read": ["git status"],
        "actions": {"restart": ["systemctl restart *"]},
        "automatic": [],
    },
    "cap": {"tokens": 5000, "usd": None},
    "context": {
        "thread": [{"from": "svc-x", "to": "svc-a", "body": "q", "reply": "a"}],
        "memory": [
            {
                "service": "svc-c",
                "kind": "reply",
                "source_ref": "r-9",
                "text": "hit",
                "score": 0.7,
            }
        ],
        "contracts": [{"name": "api", "text": "v1", "status": "agreed"}],
        "decisions": [{"scope": "svc-b", "text": "use utc"}],
    },
    "resume_session_ref": "sess-1",
}


class Recorder:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def _transport(
    handler: Handler, clock: Callable[[], float] | None = None
) -> tuple[HttpNodeTransport, Recorder]:
    rec = Recorder(handler)
    settings = NodeSettings(
        NAME="pc-1",
        HUB_URL="http://127.0.0.1:8000/",
        TOKEN=TOKEN,
        WORKTREE_ROOT=Path("C:/wt"),
        RUNTIME="cli",
    )
    client = httpx.Client(transport=httpx.MockTransport(rec))
    if clock is None:
        return HttpNodeTransport(settings, client=client), rec
    return HttpNodeTransport(settings, client=client, clock=clock), rec


def _ok(payload: Any = None, status: int = 200) -> Handler:
    return lambda _r: httpx.Response(
        status, json={"ok": True} if payload is None else payload
    )


def _body(req: httpx.Request) -> Any:
    return json.loads(req.content)


def test_bearer_token_is_sent_and_url_has_no_body() -> None:
    t, rec = _transport(_ok())
    t.complete("req-1", "secret reply", Usage(input_tokens=3, model="m"))
    req = rec.requests[0]
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert req.method == "POST"
    assert str(req.url) == f"{BASE}/requests/req-1/complete"
    assert "secret" not in str(req.url)
    assert _body(req) == {
        "body": "secret reply",
        "usage": {
            "input_tokens": 3,
            "output_tokens": 0,
            "cache_tokens": 0,
            "model": "m",
        },
        "delivered_ref": "",
    }


def test_token_not_in_transport_repr() -> None:
    t, _ = _transport(_ok())
    assert TOKEN not in repr(t)
    assert TOKEN not in repr(vars(t))


def test_401_maps_to_node_auth_error() -> None:
    t, _ = _transport(_ok({"error": "node_unauthorized"}, 401))
    with pytest.raises(NodeAuthError) as info:
        t.lease("req-1")
    assert TOKEN not in str(info.value)


def test_409_maps_to_hub_conflict_with_code() -> None:
    t, _ = _transport(_ok({"error": "lease_expired"}, 409))
    with pytest.raises(HubConflict) as info:
        t.complete("req-1", "x", Usage())
    assert info.value.error == "lease_expired"


def test_409_retry_is_retried_then_succeeds() -> None:
    answers = iter(
        [
            httpx.Response(409, json={"error": "retry"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    t, rec = _transport(lambda _r: next(answers))
    t.lease("req-1")
    assert len(rec.requests) == 2


def test_409_retry_gives_up_as_conflict() -> None:
    t, rec = _transport(_ok({"error": "retry"}, 409))
    with pytest.raises(HubConflict) as info:
        t.lease("req-1")
    assert info.value.error == "retry"
    assert len(rec.requests) == 3


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_authorize_budget_is_below_the_hook_budget() -> None:
    assert AUTHORIZE_BUDGET_SECONDS < HOOK_TIMEOUT_SECONDS
    clock = _Clock()
    timeouts: list[float] = []

    def slow(r: httpx.Request) -> httpx.Response:
        timeouts.append(r.extensions["timeout"]["read"])
        clock.now += 1.5
        return httpx.Response(409, json={"error": "retry"})

    t, rec = _transport(slow, clock)
    with pytest.raises(HubUnavailable):
        t.authorize("req-1", StepCategory.EDIT, "a.py")
    # attempt 1 at t=0 (4 s left), attempt 2 at 1.5 (2.5 s left), attempt 3
    # at 3.0 (1 s left) returns at 4.5 > budget: discarded as late
    assert timeouts == [AUTHORIZE_BUDGET_SECONDS, 2.5, 1.0]
    assert len(rec.requests) == 3


def test_late_authorize_verdict_is_discarded() -> None:
    clock = _Clock()

    def late_allow(_r: httpx.Request) -> httpx.Response:
        clock.now += AUTHORIZE_BUDGET_SECONDS + 0.1
        return httpx.Response(
            200, json={"allowed": True, "reason": "", "step_index": 0}
        )

    t, _ = _transport(late_allow, clock)
    with pytest.raises(HubUnavailable) as info:
        t.authorize("req-1", StepCategory.EDIT, "a.py")
    assert str(info.value) == "late_reply"


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("bad"),
        httpx.DecodingError("gzip"),
        httpx.TooManyRedirects("loop"),
    ],
)
def test_connection_errors_map_to_hub_unavailable(exc: Exception) -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise exc

    t, _ = _transport(boom)
    with pytest.raises(HubUnavailable):
        t.lease("req-1")


def test_5xx_is_unavailable_and_other_4xx_refused() -> None:
    t, _ = _transport(_ok({"detail": "x"}, 502))
    with pytest.raises(HubUnavailable):
        t.lease("req-1")
    t, _ = _transport(_ok({"error": "unknown_request"}, 404))
    with pytest.raises(HubRefused) as info:
        t.lease("req-1")
    assert (info.value.status, info.value.error) == (404, "unknown_request")
    t, _ = _transport(_ok({"detail": [{"input": "patient"}]}, 422))
    with pytest.raises(HubRefused) as info2:
        t.lease("req-1")
    assert "patient" not in str(info2.value)


def test_claim_204_is_none_and_uses_long_timeout() -> None:
    t, rec = _transport(lambda _r: httpx.Response(204))
    assert t.claim(20.0) is None
    req = rec.requests[0]
    assert _body(req) == {"wait_seconds": 20.0}
    assert req.extensions["timeout"]["read"] == CLAIM_TIMEOUT
    t.lease("r")
    assert rec.requests[1].extensions["timeout"]["read"] == DEFAULT_TIMEOUT


def test_claim_parses_everything() -> None:
    t, _ = _transport(_ok(CLAIM_JSON))
    claim = t.claim(1.0)
    assert claim is not None
    assert claim.request_id == "req-1"
    assert claim.request.kind is RequestKind.CHANGE
    assert claim.request.status is RequestStatus.RUNNING
    assert claim.request.parent_id == "req-0"
    assert claim.profile == "change"
    assert claim.service.policy is Policy.APPROVED
    assert claim.commands.actions == {StepCategory.RESTART: ("systemctl restart *",)}
    assert claim.commands.read == ("git status",)
    assert claim.cap.tokens == 5000 and claim.cap.usd is None
    assert claim.plan is not None
    assert claim.plan.steps == (PlanStep(StepCategory.EDIT, "app.py", "fix"),)
    assert claim.context.thread[0].from_service == "svc-x"
    assert claim.context.memory[0].text == "hit"
    assert claim.context.contracts[0].status == "agreed"
    assert claim.context.decisions[0].scope == "svc-b"
    assert claim.resume_session_ref == "sess-1"


def test_malformed_claim_is_bad_response() -> None:
    t, _ = _transport(_ok({"request": {}}))
    with pytest.raises(HubBadResponse):
        t.claim(1.0)


def test_report_routes_and_bodies() -> None:
    t, rec = _transport(_ok({"allowed": False, "reason": "r", "step_index": 2}))
    auth = t.authorize("req-1", StepCategory.RESTART, "systemctl restart api")
    assert (auth.allowed, auth.reason, auth.step_index) == (False, "r", 2)
    assert _body(rec.requests[-1]) == {
        "category": "restart",
        "target": "systemctl restart api",
    }
    t, rec = _transport(_ok({"id": "req-1"}))
    t.attach_plan(
        "req-1", [PlanStep(StepCategory.EDIT, "a.py", "d")], "risky", Usage(3)
    )
    t.request_action_approval("req-1", 0, "sess-9", Usage(output_tokens=4))
    t.escalate("req-1", "sess-9")
    t.fail("req-1", "request_budget_exceeded", Usage(output_tokens=7))
    t.fail("req-1", "no_plan_returned")
    paths = [r.url.path.removeprefix("/api/orchestra/node") for r in rec.requests]
    assert paths == [
        "/requests/req-1/plan",
        "/requests/req-1/action-approval",
        "/requests/req-1/escalate",
        "/requests/req-1/fail",
        "/requests/req-1/fail",
    ]
    bodies = [_body(r) for r in rec.requests]
    assert bodies[0] == {
        "steps": [{"category": "edit", "target": "a.py", "detail": "d"}],
        "risk_notes": "risky",
        "usage": {
            "input_tokens": 3,
            "output_tokens": 0,
            "cache_tokens": 0,
            "model": "",
        },
    }
    assert bodies[1]["usage"]["output_tokens"] == 4
    assert {k: v for k, v in bodies[1].items() if k != "usage"} == {
        "step_index": 0,
        "session_ref": "sess-9",
    }
    assert bodies[2] == {"session_ref": "sess-9", "usage": None}
    assert bodies[3]["error"] == "request_budget_exceeded"
    assert bodies[3]["usage"]["output_tokens"] == 7
    assert bodies[4] == {"error": "no_plan_returned", "usage": None}


def test_heartbeat_body() -> None:
    t, rec = _transport(_ok())
    t.heartbeat(
        ["runtime:cli", "os:win32"],
        [SessionReport("svc-b", "cli", "sess-1", "idle")],  # type: ignore[arg-type]
    )
    assert _body(rec.requests[0]) == {
        "capabilities": ["runtime:cli", "os:win32"],
        "sessions": [
            {
                "service": "svc-b",
                "runtime": "cli",
                "session_ref": "sess-1",
                "state": "idle",
            }
        ],
    }


REQUEST_OUT = CLAIM_JSON["request"]


def test_service_speaking_routes() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        path = r.url.path.removeprefix("/api/orchestra/node")
        if path == "/submit":
            return httpx.Response(200, json=REQUEST_OUT)
        if path.startswith("/requests/") and r.method == "GET":
            return httpx.Response(
                200,
                json={
                    "request": REQUEST_OUT,
                    "reply": {
                        "body": "answer",
                        "usage": {},
                        "created_at": "2026-01-01T12:00:00Z",
                        "delivered_ref": "",
                    },
                },
            )
        if path == "/services":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "svc-b",
                        "node": "pc-1",
                        "description": "d",
                        "policy": "automatic",
                        "path": "C:/repos/svc-b",
                        "docs": ["CLAUDE.md", "docs/*.md"],
                    }
                ],
            )
        if path == "/memory/search":
            return httpx.Response(
                200, json={"query": "q", "hits": [CLAIM_JSON["context"]["memory"][0]]}
            )
        if path == "/decisions":
            return httpx.Response(
                200,
                json={
                    "id": "d-1",
                    "scope": "svc-b",
                    "text": "t",
                    "source": "s",
                    "created_at": "2026-01-01T12:00:00Z",
                },
            )
        if path.startswith("/contracts"):
            return httpx.Response(
                200,
                json={
                    "id": "c-1",
                    "name": "api",
                    "parties": ["a", "b"],
                    "text": "t",
                    "version": 2,
                    "status": "proposed",
                    "endorsed_by": [],
                    "source_request_ids": [],
                    "created_at": "2026-01-01T12:00:00Z",
                },
            )
        if path == "/docs":
            return httpx.Response(200, json={"chunks": 3})
        return httpx.Response(200, json={"ok": True})

    t, rec = _transport(handler)
    info = t.submit("svc-a", "svc-b", RequestKind.ASK, "q?", "key-1", parent_id="req-0")
    assert info.id == "req-1" and info.kind is RequestKind.CHANGE
    assert _body(rec.requests[-1]) == {
        "from_service": "svc-a",
        "to_service": "svc-b",
        "kind": "ask",
        "body": "q?",
        "idempotency_key": "key-1",
        "parent_id": "req-0",
    }
    view = t.get_request("req-1")
    assert view.reply_body == "answer" and view.request.status is RequestStatus.RUNNING
    assert rec.requests[-1].method == "GET"
    svcs = t.services()
    assert svcs[0].policy is Policy.AUTOMATIC and svcs[0].path == "C:/repos/svc-b"
    assert svcs[0].docs == ("CLAUDE.md", "docs/*.md")
    hits = t.search_memory("patient name", service="svc-c", k=3)
    assert hits[0].score == 0.7
    assert _body(rec.requests[-1]) == {"q": "patient name", "service": "svc-c", "k": 3}
    assert "patient" not in str(rec.requests[-1].url)
    assert t.record_decision("svc-b", "svc-b", "t").id == "d-1"
    c = t.propose_contract("svc-a", "api", ["svc-a", "svc-b"], "text")
    assert (c.id, c.version, c.parties) == ("c-1", 2, ("a", "b"))
    t.endorse_contract("c-1", "svc-b")
    assert rec.requests[-1].url.path.endswith("/contracts/c-1/endorse")
    assert t.post_doc("svc-b", "docs/a.md", "hello") == 3
    assert _body(rec.requests[-1])["sha256"] == hashlib.sha256(b"hello").hexdigest()
    at = datetime(2026, 1, 1, tzinfo=UTC)
    t.post_external("svc-b", "team-lead", "out", at, 12, "a" * 64)
    assert _body(rec.requests[-1]) == {
        "service": "svc-b",
        "target_label": "team-lead",
        "direction": "out",
        "at": at.isoformat(),
        "length": 12,
        "sha256": "a" * 64,
    }
    t.post_worktree_notice("req-1", "warning")
    assert rec.requests[-1].url.path.endswith("/worktree-notice")
    assert _body(rec.requests[-1]) == {"request_id": "req-1", "kind": "warning"}


def test_request_id_is_path_quoted() -> None:
    t, rec = _transport(_ok())
    t.lease("a/../b")
    assert rec.requests[0].url.raw_path.endswith(b"/requests/a%2F..%2Fb/lease")
