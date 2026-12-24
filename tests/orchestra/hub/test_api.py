"""Operator and dashboard API under /api/orchestra."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from src.orchestra.adapters.memory import FixedClock
from src.orchestra.adapters.postgres.approvals import PgApprovals
from src.orchestra.core.memory import MemoryKind
from src.orchestra.core.types import (
    Node,
    PlanStep,
    RequestKind,
    Service,
    StepCategory,
    Usage,
)
from src.orchestra.hub.api import group_by_node
from src.orchestra.hub.auth import token_configured, token_matches
from src.orchestra.hub.composition import Hub
from tests.orchestra import T0
from tests.orchestra.hub.api_support import (
    AUTH,
    OPERATOR,
    PREFIX,
    TOKEN,
    make_client,
    make_hub,
)

integration = pytest.mark.integration

_NO_DB = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/none")


def _submit(
    hub: Hub,
    key: str,
    *,
    to: str = "svc-b",
    kind: RequestKind = RequestKind.ASK,
    body: str = "merhaba",
) -> str:
    with hub.unit_of_work() as uow:
        return uow.orchestration.submit(
            from_service="svc-a",
            to_service=to,
            kind=kind,
            body=body,
            idempotency_key=key,
        ).id


def _awaiting(hub: Hub, key: str) -> str:
    """A change to the approval-policy service, planned and awaiting approval."""
    req_id = _submit(hub, key, to="svc-c", kind=RequestKind.CHANGE)
    with hub.unit_of_work() as uow:
        claimed = uow.orchestration.claim("node-1")
        assert claimed is not None and claimed.id == req_id
        uow.orchestration.attach_plan(
            req_id, [PlanStep(StepCategory.EDIT, "app.py")], "low"
        )
    return req_id


def _completed(hub: Hub, key: str, usage: Usage) -> str:
    req_id = _submit(hub, key)
    with hub.unit_of_work() as uow:
        claimed = uow.orchestration.claim("node-1")
        assert claimed is not None and claimed.id == req_id
        uow.orchestration.complete(req_id, "cevap", usage)
    return req_id


def _failed(hub: Hub, key: str) -> str:
    req_id = _submit(hub, key)
    with hub.unit_of_work() as uow:
        claimed = uow.orchestration.claim("node-1")
        assert claimed is not None and claimed.id == req_id
        uow.orchestration.fail(req_id, "boom")
    return req_id


# 1000 input + 500 output tokens of model "m": (3000 + 7500) / 1e6 USD
_USAGE = Usage(input_tokens=1000, output_tokens=500, model="m")
_COST = 0.0105


@dataclass
class _Scenario:
    old: str
    awaiting: str
    failed: str
    done: str


def _scenario(hub: Hub, clock: FixedClock) -> _Scenario:
    """One completed request two days ago, then three today."""
    clock.advance(timedelta(days=-2))
    old = _completed(hub, "old", _USAGE)
    clock.advance(timedelta(days=2))
    return _Scenario(
        old=old,
        awaiting=_awaiting(hub, "aw"),
        failed=_failed(hub, "fail"),
        done=_completed(hub, "done", _USAGE),
    )


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def hub(pg_committing_engine: Engine, tmp_path: Path, clock: FixedClock) -> Hub:
    return make_hub(pg_committing_engine, tmp_path, clock)


@pytest.fixture
def client(hub: Hub) -> TestClient:
    return make_client(hub)


# -- auth (no database: auth fails before any query) ------------------------------


def test_requires_token(tmp_path: Path) -> None:
    client = make_client(make_hub(_NO_DB, tmp_path, seed=False))
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
        resp = client.get(f"{PREFIX}/services", headers=headers)
        assert resp.status_code == 401
        assert resp.json() == {"error": "unauthorized"}
        assert resp.headers["www-authenticate"] == "Bearer"

    open_client = make_client(make_hub(_NO_DB, tmp_path, seed=False, OPERATOR_TOKEN=""))
    for headers in ({}, {"Authorization": "Bearer "}, AUTH):
        resp = open_client.get(f"{PREFIX}/services", headers=headers)
        assert resp.status_code == 503
        assert resp.json() == {"error": "operator_token_not_configured"}


@pytest.mark.parametrize("blank", ["   ", "\t\n"])
def test_whitespace_token_counts_as_unconfigured(tmp_path: Path, blank: str) -> None:
    hub = make_hub(_NO_DB, tmp_path, seed=False, OPERATOR_TOKEN=blank)
    assert not token_configured(hub.settings)
    assert not token_matches(hub.settings, blank)
    resp = make_client(hub).get(
        f"{PREFIX}/services", headers={"Authorization": f"Bearer {blank}"}
    )
    assert resp.status_code == 503
    assert resp.json() == {"error": "operator_token_not_configured"}


def test_configured_token_is_stripped(tmp_path: Path) -> None:
    hub = make_hub(_NO_DB, tmp_path, seed=False, OPERATOR_TOKEN=f"  {TOKEN}\n")
    assert token_matches(hub.settings, TOKEN)
    assert not token_matches(hub.settings, f"  {TOKEN}\n")


@pytest.mark.parametrize("token", ["s3cr3t", "  " + "y" * 15 + "  "])
def test_enabled_hub_refuses_short_token(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    from src.orchestra.hub.config import ConfigError
    from src.orchestra.hub.settings import startup_settings

    monkeypatch.setenv("ORCHESTRA_ENABLED", "true")
    monkeypatch.setenv("ORCHESTRA_OPERATOR_NAME", OPERATOR)
    monkeypatch.setenv("ORCHESTRA_OPERATOR_TOKEN", token)
    with pytest.raises(ConfigError, match="ORCHESTRA_OPERATOR_TOKEN") as exc:
        startup_settings()
    assert token.strip() not in str(exc.value)  # never echo the secret


@pytest.mark.parametrize(
    ("enabled", "token"),
    [("true", ""), ("true", "   "), ("true", "x" * 16), ("false", "short")],
)
def test_token_length_rule_applies_only_to_a_set_token_when_enabled(
    monkeypatch: pytest.MonkeyPatch, enabled: str, token: str
) -> None:
    from src.orchestra.hub.settings import startup_settings

    monkeypatch.setenv("ORCHESTRA_ENABLED", enabled)
    monkeypatch.setenv("ORCHESTRA_OPERATOR_NAME", OPERATOR)
    monkeypatch.setenv("ORCHESTRA_OPERATOR_TOKEN", token)
    startup_settings()  # blank stays "unconfigured" (503), not a startup error


def test_every_route_requires_token(tmp_path: Path) -> None:
    client = make_client(make_hub(_NO_DB, tmp_path, seed=False))
    calls = [
        ("GET", "/services"),
        ("GET", "/nodes"),
        ("PATCH", "/services/svc-a"),
        ("GET", "/requests"),
        ("GET", "/requests/r1"),
        ("POST", "/requests/r1/decision"),
        ("POST", "/requests/r1/cancel"),
        ("GET", "/contracts"),
        ("POST", "/contracts/c1/decision"),
        ("GET", "/decisions"),
        ("GET", "/usage"),
        ("POST", "/memory/search"),
        ("GET", "/overview"),
    ]
    for method, path in calls:
        resp = client.request(method, PREFIX + path, json={"verdict": "approve"})
        assert resp.status_code == 401, (method, path)


# -- requests and approvals -------------------------------------------------------


@integration
def test_decision_approves_and_records_operator(hub: Hub, client: TestClient) -> None:
    req_id = _awaiting(hub, "k1")
    url = f"{PREFIX}/requests/{req_id}/decision"

    forged = client.post(
        url, headers=AUTH, json={"verdict": "approve", "operator": "x"}
    )
    assert forged.status_code == 422
    assert (
        client.get(f"{PREFIX}/requests/{req_id}", headers=AUTH).json()["request"][
            "status"
        ]
        == "awaiting_approval"
    )

    resp = client.post(url, headers=AUTH, json={"verdict": "approve", "note": "tamam"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "queued"

    detail = client.get(f"{PREFIX}/requests/{req_id}", headers=AUTH).json()
    assert [(a["operator"], a["verdict"], a["note"]) for a in detail["approvals"]] == [
        (OPERATOR, "approve", "tamam")
    ]
    assert detail["plan"]["steps"] == [
        {"category": "edit", "target": "app.py", "detail": ""}
    ]
    assert detail["reply"] is None
    assert [e["event_type"] for e in detail["trace"]] == [
        "request.submitted",
        "request.planning",
        "plan.attached",
        "approval.decided",
    ]


@integration
def test_decision_rejects_unknown_verdict(hub: Hub, client: TestClient) -> None:
    req_id = _awaiting(hub, "k1")
    resp = client.post(
        f"{PREFIX}/requests/{req_id}/decision", headers=AUTH, json={"verdict": "maybe"}
    )
    assert resp.status_code == 422


@integration
def test_double_decision_second_gets_409(hub: Hub, client: TestClient) -> None:
    req_id = _awaiting(hub, "k1")
    url = f"{PREFIX}/requests/{req_id}/decision"
    assert (
        client.post(url, headers=AUTH, json={"verdict": "approve"}).status_code == 200
    )

    second = client.post(url, headers=AUTH, json={"verdict": "reject"})
    assert second.status_code == 409
    assert second.json() == {"error": "queued -> decide"}

    detail = client.get(f"{PREFIX}/requests/{req_id}", headers=AUTH).json()
    assert [e["event_type"] for e in detail["trace"]].count("approval.decided") == 1
    assert len(detail["approvals"]) == 1


@integration
def test_cancel(hub: Hub, client: TestClient) -> None:
    req_id = _submit(hub, "k1")
    url = f"{PREFIX}/requests/{req_id}/cancel"

    resp = client.post(url, headers=AUTH, json={"note": "gerek kalmadı"})
    assert resp.status_code == 200
    assert (resp.json()["status"], resp.json()["reason"]) == ("rejected", "cancelled")

    detail = client.get(f"{PREFIX}/requests/{req_id}", headers=AUTH).json()
    assert detail["approvals"][0]["operator"] == OPERATOR
    assert detail["approvals"][0]["note"] == "gerek kalmadı"
    cancelled = [e for e in detail["trace"] if e["event_type"] == "request.cancelled"]
    assert cancelled[0]["payload"]["operator"] == OPERATOR

    again = client.post(url, headers=AUTH, json={"note": ""})
    assert again.status_code == 409


@integration
def test_unknown_request_404(client: TestClient) -> None:
    for method, path, body in (
        ("GET", "/requests/nope", None),
        ("POST", "/requests/nope/decision", {"verdict": "approve"}),
        ("POST", "/requests/nope/cancel", {"note": ""}),
    ):
        resp = client.request(method, PREFIX + path, headers=AUTH, json=body)
        assert resp.status_code == 404, path
        assert resp.json() == {"error": "unknown_request"}

    resp = client.post(
        f"{PREFIX}/contracts/nope/decision", headers=AUTH, json={"verdict": "approve"}
    )
    assert resp.status_code == 404
    assert resp.json() == {"error": "unknown_contract"}

    resp = client.patch(
        f"{PREFIX}/services/nope", headers=AUTH, json={"policy": "approved"}
    )
    assert resp.status_code == 404
    assert resp.json() == {"error": "unknown_service"}


@integration
def test_request_list_filters_newest_first(
    hub: Hub, client: TestClient, clock: FixedClock
) -> None:
    first = _submit(hub, "k1")
    clock.advance(timedelta(minutes=1))
    second = _submit(hub, "k2", to="svc-c")
    clock.advance(timedelta(minutes=1))
    with hub.unit_of_work() as uow:
        child = uow.orchestration.submit(
            from_service="svc-b",
            to_service="svc-c",
            kind=RequestKind.ASK,
            body="alt",
            idempotency_key="k3",
            parent_id=first,
        )

    def ids(query: str) -> list[str]:
        resp = client.get(f"{PREFIX}/requests{query}", headers=AUTH)
        assert resp.status_code == 200
        return [r["id"] for r in resp.json()]

    assert ids("") == [child.id, second, first]
    assert ids("?limit=1") == [child.id]
    assert ids("?service=svc-b") == [child.id, first]
    assert ids("?service=svc-c&status=queued") == [child.id, second]
    assert ids(f"?conversation_id={child.conversation_id}") == [child.id, first]
    assert client.get(f"{PREFIX}/requests?limit=0", headers=AUTH).status_code == 422
    assert (
        client.get(f"{PREFIX}/requests?status=bogus", headers=AUTH).status_code == 422
    )


@integration
def test_request_detail_includes_reply(hub: Hub, client: TestClient) -> None:
    req_id = _completed(hub, "k1", _USAGE)
    detail = client.get(f"{PREFIX}/requests/{req_id}", headers=AUTH).json()
    assert detail["request"]["status"] == "answered"
    assert detail["reply"]["body"] == "cevap"
    assert detail["reply"]["usage"]["cost_usd"] == pytest.approx(_COST)
    completed = [e for e in detail["trace"] if e["event_type"] == "request.completed"]
    assert completed[0]["usage"]["input_tokens"] == 1000


# -- contracts and decisions --------------------------------------------------------


@integration
def test_contract_decision_requires_operator_token(
    hub: Hub, client: TestClient, pg_committing_engine: Engine
) -> None:
    with hub.unit_of_work() as uow:
        contract = uow.orchestration.propose_contract(
            name="api-v1", parties=["svc-a", "svc-b"], text="GET /x", proposer="svc-a"
        )
    url = f"{PREFIX}/contracts/{contract.id}/decision"

    denied = client.post(url, json={"verdict": "approve"})
    assert denied.status_code == 401
    assert client.get(f"{PREFIX}/contracts", headers=AUTH).json()[0]["status"] == (
        "proposed"
    )

    forged = client.post(
        url, headers=AUTH, json={"verdict": "approve", "operator": "x"}
    )
    assert forged.status_code == 422

    resp = client.post(url, headers=AUTH, json={"verdict": "approve", "note": "ok"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "agreed"
    with Session(pg_committing_engine) as s:
        approvals = PgApprovals(s).approvals_for(contract.id)
    assert [(a.operator, a.note) for a in approvals] == [(OPERATOR, "ok")]

    again = client.post(url, headers=AUTH, json={"verdict": "reject"})
    assert again.status_code == 409


@integration
def test_contracts_and_decisions_lists(hub: Hub, client: TestClient) -> None:
    with hub.unit_of_work() as uow:
        uow.orchestration.propose_contract(
            name="api-v1", parties=["svc-a", "svc-b"], text="t", proposer="svc-a"
        )
        uow.orchestration.propose_contract(
            name="other", parties=["svc-a", "svc-c"], text="t", proposer="svc-c"
        )
        uow.orchestration.record_decision(scope="svc-a", text="ğüş", source="op")
        uow.orchestration.record_decision(scope="global", text="x", source="op")

    named = client.get(f"{PREFIX}/contracts?name=api-v1", headers=AUTH).json()
    assert [(c["name"], c["parties"], c["endorsed_by"]) for c in named] == [
        ("api-v1", ["svc-a", "svc-b"], ["svc-a"])
    ]
    assert len(client.get(f"{PREFIX}/contracts", headers=AUTH).json()) == 2

    scoped = client.get(f"{PREFIX}/decisions?scope=svc-a", headers=AUTH).json()
    assert [(d["scope"], d["text"]) for d in scoped] == [("svc-a", "ğüş")]
    assert len(client.get(f"{PREFIX}/decisions", headers=AUTH).json()) == 2


# -- services ---------------------------------------------------------------------


@integration
def test_services_and_nodes(client: TestClient) -> None:
    services = client.get(f"{PREFIX}/services", headers=AUTH).json()
    assert [(s["name"], s["node"], s["policy"]) for s in services] == [
        ("svc-a", "node-1", "automatic"),
        ("svc-b", "node-1", "automatic"),
        ("svc-c", "node-1", "approved"),
    ]
    nodes = client.get(f"{PREFIX}/nodes", headers=AUTH).json()
    assert nodes == [
        {
            "name": "node-1",
            "os": "linux",
            "billing": "subscription",
            "last_heartbeat": None,
        }
    ]


@integration
def test_patch_policy_traced(hub: Hub, client: TestClient) -> None:
    resp = client.patch(
        f"{PREFIX}/services/svc-a", headers=AUTH, json={"policy": "approved"}
    )
    assert resp.status_code == 200
    assert (resp.json()["policy"], resp.json()["memory"]) == ("approved", "include")

    with hub.unit_of_work() as uow:
        events = uow.trace.list("svc-a")
    assert [(e.type, dict(e.payload), e.ts) for e in events] == [
        (
            "service.updated",
            {
                "name": "svc-a",
                "policy": "approved",
                "memory": "include",
                "operator": OPERATOR,
            },
            T0,
        )
    ]

    for body in ({}, {"policy": "approved", "operator": "x"}, {"policy": "sometimes"}):
        bad = client.patch(f"{PREFIX}/services/svc-a", headers=AUTH, json=body)
        assert bad.status_code == 422, body


@integration
def test_patch_memory_exclude_purges(hub: Hub, client: TestClient) -> None:
    with hub.unit_of_work() as uow:
        uow.memory.ingest("svc-a", MemoryKind.DOC, "README.md", "randevu sistemi")

    resp = client.patch(
        f"{PREFIX}/services/svc-a", headers=AUTH, json={"memory": "exclude"}
    )
    assert resp.status_code == 200
    assert resp.json()["memory"] == "exclude"

    with hub.unit_of_work() as uow:
        assert uow.memory.search("randevu", service="svc-a") == []
        types = [e.type for e in uow.trace.list("svc-a")]
    assert types[-2:] == ["service.updated", "memory.purged"]

    # Already excluded: no second purge.
    client.patch(f"{PREFIX}/services/svc-a", headers=AUTH, json={"memory": "exclude"})
    with hub.unit_of_work() as uow:
        types = [e.type for e in uow.trace.list("svc-a")]
    assert types.count("memory.purged") == 1


# -- dashboard aggregates -----------------------------------------------------------


@integration
def test_overview_counts(hub: Hub, client: TestClient, clock: FixedClock) -> None:
    _scenario(hub, clock)

    body = client.get(f"{PREFIX}/overview", headers=AUTH).json()
    tiles = body["tiles"]
    assert (
        tiles["requests_today"],
        tiles["awaiting_approval"],
        tiles["failed_today"],
    ) == (3, 1, 1)
    assert tiles["cost_today_usd"] == pytest.approx(_COST)
    assert body["edges"] == [
        {"from": "svc-a", "to": "svc-b", "count_24h": 2},
        {"from": "svc-a", "to": "svc-c", "count_24h": 1},
    ]
    assert [
        (n["name"], n["status"], [s["name"] for s in n["services"]])
        for n in body["nodes"]
    ] == [("node-1", "registered", ["svc-a", "svc-b", "svc-c"])]


@integration
def test_usage_by_service_and_pair(
    hub: Hub, client: TestClient, clock: FixedClock
) -> None:
    _scenario(hub, clock)
    today, old_day = T0.date(), (T0 - timedelta(days=2)).date()

    week = client.get(f"{PREFIX}/usage?days=7", headers=AUTH).json()
    assert week["days"] == 7
    assert [
        (r["service"], r["day"], r["total_tokens"], r["cost_usd"])
        for r in week["by_service"]
    ] == [
        ("svc-b", old_day.isoformat(), 1500, pytest.approx(_COST)),
        ("svc-b", today.isoformat(), 1500, pytest.approx(_COST)),
    ]
    assert [
        (p["from"], p["to"], p["requests"], p["total_tokens"], p["cost_usd"])
        for p in week["by_pair"]
    ] == [("svc-a", "svc-b", 2, 3000, pytest.approx(2 * _COST))]

    day = client.get(f"{PREFIX}/usage?days=1", headers=AUTH).json()
    assert [r["day"] for r in day["by_service"]] == [today.isoformat()]
    assert [p["requests"] for p in day["by_pair"]] == [1]

    assert client.get(f"{PREFIX}/usage?days=0", headers=AUTH).status_code == 422


@integration
def test_memory_search_redacts_query(hub: Hub, client: TestClient) -> None:
    with hub.unit_of_work() as uow:
        uow.memory.ingest("svc-a", MemoryKind.DOC, "README.md", "randevu sistemi")
        uow.memory.ingest("svc-a", MemoryKind.DECISION, "dec-1", "randevu kuralı")

    url = f"{PREFIX}/memory/search"
    query = "randevu 10000000146"
    resp = client.post(
        url, headers=AUTH, json={"q": query, "service": "svc-a", "kind": "doc"}
    )
    assert resp.status_code == 200
    assert "10000000146" not in str(resp.request.url)  # body, not query string
    assert "10000000146" not in resp.text
    body = resp.json()
    assert body["query"] == "randevu [TCKN]"
    assert [
        (h["service"], h["kind"], h["source_ref"], h["text"]) for h in body["hits"]
    ] == [("svc-a", "doc", "README.md", "randevu sistemi")]
    assert isinstance(body["hits"][0]["score"], float)

    unfiltered = client.post(url, headers=AUTH, json={"q": "randevu"}).json()
    assert len(unfiltered["hits"]) == 2

    # The query-string form is gone.
    assert client.get(url, headers=AUTH, params={"q": query}).status_code == 405
    for bad_body in (
        {"q": "x", "k": 0},
        {"q": "x", "k": 21},
        {"q": "x", "kind": "secret"},
        {"q": "x", "extra": 1},
        {},
    ):
        bad = client.post(url, headers=AUTH, json=bad_body)
        assert bad.status_code == 422, bad_body


def test_overview_groups_services_of_unknown_nodes() -> None:
    nodes = [Node(name="node-1", os="linux")]
    services = [
        Service(name="svc-a", node="node-1", path="/a"),
        Service(name="svc-z", node="ghost", path="/z"),
    ]
    groups = group_by_node(nodes, services)
    assert [
        (g.name, g.status, g.os, g.billing, [s.name for s in g.services])
        for g in groups
    ] == [
        ("node-1", "registered", "linux", "subscription", ["svc-a"]),
        ("ghost", "unknown", None, None, ["svc-z"]),
    ]


# -- create_app wiring ----------------------------------------------------------------


def test_create_app_without_orchestra_has_no_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.api.main import create_app

    monkeypatch.setenv("ORCHESTRA_ENABLED", "false")
    paths = {getattr(r, "path", "") for r in create_app().routes}
    assert not any(p.startswith(PREFIX) for p in paths)


def test_app_builds_the_hub_on_an_engine_that_hides_parameters() -> None:
    """The hub never shares the app's default engine: its DB errors must not
    carry SQL parameters (request bodies) into logs."""
    from src.api import main
    from src.db.session import get_engine

    engine = main.get_hub_engine()
    try:
        assert engine.hide_parameters
        assert engine is not get_engine()
    finally:
        engine.dispose()


def test_developer_env_file_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.orchestra.hub.settings import HubSettings

    (tmp_path / ".env").write_text("ORCHESTRA_ENABLED=true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert HubSettings().ENABLED is False


def test_create_app_refuses_bad_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.api import main
    from src.orchestra.hub.config import ConfigError

    monkeypatch.setenv("ORCHESTRA_ENABLED", "true")
    monkeypatch.setenv("ORCHESTRA_OPERATOR_NAME", OPERATOR)
    monkeypatch.setenv("ORCHESTRA_CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(main, "get_hub_engine", lambda: _NO_DB)
    with pytest.raises(ConfigError, match="missing.yaml"):
        main.create_app()


@pytest.mark.parametrize("value", ["", "   "])
def test_create_app_refuses_blank_operator_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    from src.api import main
    from src.orchestra.hub.config import ConfigError

    make_hub(_NO_DB, tmp_path, seed=False)  # writes a valid YAML
    monkeypatch.setenv("ORCHESTRA_ENABLED", "true")
    monkeypatch.setenv("ORCHESTRA_CONFIG_PATH", str(tmp_path / "orchestra.yaml"))
    monkeypatch.setenv("ORCHESTRA_OPERATOR_TOKEN", TOKEN)
    monkeypatch.setenv("ORCHESTRA_OPERATOR_NAME", value)
    monkeypatch.setattr(main, "get_hub_engine", lambda: _NO_DB)
    with pytest.raises(ConfigError, match="ORCHESTRA_OPERATOR_NAME"):
        main.create_app()


@pytest.mark.parametrize(
    ("name", "value"),
    [("ORCHESTRA_ENABLED", "maybe"), ("ORCHESTRA_SWEEP_SECONDS", "often")],
)
def test_create_app_refuses_malformed_env_var(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    """Fail closed even with the hub off; the message names the variable."""
    from src.api import main
    from src.orchestra.hub.config import ConfigError

    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        main.create_app()


@integration
def test_create_app_mounts_hub_and_sweeps(
    pg_committing_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.api import main

    config = tmp_path / "orchestra.yaml"
    make_hub(pg_committing_engine, tmp_path, seed=False)  # writes the YAML
    for name, value in {
        "ORCHESTRA_ENABLED": "true",
        "ORCHESTRA_CONFIG_PATH": str(config),
        "ORCHESTRA_EMBEDDER": "hash",
        "ORCHESTRA_OPERATOR_NAME": OPERATOR,
        "ORCHESTRA_OPERATOR_TOKEN": TOKEN,
        "ORCHESTRA_SWEEP_SECONDS": "0.01",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(main, "get_hub_engine", lambda: pg_committing_engine)
    sweeps: list[int] = []
    original = Hub.sweep

    def counting_sweep(self: Hub) -> object:
        sweeps.append(1)
        return original(self)

    monkeypatch.setattr(Hub, "sweep", counting_sweep)

    app = main.create_app()
    with TestClient(app) as client:
        services = client.get(f"{PREFIX}/services", headers=AUTH)
        assert services.status_code == 200
        assert [s["name"] for s in services.json()] == ["svc-a", "svc-b", "svc-c"]
        assert client.get("/health").status_code == 200
        deadline = time.monotonic() + 5
        while len(sweeps) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert len(sweeps) >= 2
    stopped = len(sweeps)
    time.sleep(0.05)
    assert len(sweeps) == stopped  # the sweeper stopped with the app
