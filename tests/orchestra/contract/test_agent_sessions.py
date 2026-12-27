"""AgentSessionStore contract."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from src.orchestra.core import ports
from src.orchestra.core.types import AgentSession, AgentSessionState, Node, Service
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters


def _session(service: str = "svc", node: str = "n1", **kw: object) -> AgentSession:
    fields: dict[str, object] = {
        "service": service,
        "node": node,
        "runtime": "claude-code",
        "session_ref": "ref-1",
        "state": AgentSessionState.IDLE,
        "started_at": T0,
        "last_used_at": T0,
    }
    fields.update(kw)
    return AgentSession(**fields)  # type: ignore[arg-type]


@pytest.fixture
def store(adapters: Adapters) -> ports.AgentSessionStore:
    # Persistent backends enforce service -> orchestra_services (FK).
    for node in ("n1", "n2"):
        adapters.registry.upsert_node(Node(name=node, os="linux"))
    for name, node in (("svc", "n1"), ("a", "n1"), ("b", "n2"), ("c", "n1")):
        adapters.registry.upsert(Service(name=name, node=node, path="/x"))
    return adapters.sessions


def test_satisfies_port(store: ports.AgentSessionStore) -> None:
    assert isinstance(store, ports.AgentSessionStore)


def test_upsert_get_roundtrip_and_replace(store: ports.AgentSessionStore) -> None:
    s = store
    assert s.get("svc") is None
    first = _session(request_id="req-1")
    s.upsert(first)
    assert s.get("svc", "req-1") == first
    assert s.get("svc") is None  # another key
    second = replace(
        first,
        state=AgentSessionState.BUSY,
        session_ref="ref-2",
        last_used_at=T0 + timedelta(minutes=1),
    )
    s.upsert(second)
    assert s.get("svc", "req-1") == second


def test_sessions_are_keyed_by_service_and_request(
    store: ports.AgentSessionStore,
) -> None:
    s = store
    current = _session(session_ref="ref-now")
    one = _session(session_ref="ref-1", request_id="req-1")
    two = _session(session_ref="ref-2", request_id="req-2")
    for x in (current, one, two):
        s.upsert(x)
    assert s.get("svc") == current
    assert s.get("svc", None) == current
    assert s.get("svc", "req-1") == one
    assert s.get("svc", "req-2") == two
    assert s.get("svc", "req-3") is None
    assert s.get("a", "req-1") is None
    s.upsert(replace(one, session_ref="ref-1b"))  # replaces only req-1's row
    assert s.get("svc", "req-1") == replace(one, session_ref="ref-1b")
    assert s.get("svc", "req-2") == two and s.get("svc") == current
    assert sorted(x.session_ref for x in s.for_node("n1")) == [
        "ref-1b",
        "ref-2",
        "ref-now",
    ]


def test_for_node_filters(store: ports.AgentSessionStore) -> None:
    s = store
    s.upsert(_session("a", "n1"))
    s.upsert(_session("b", "n2"))
    s.upsert(_session("c", "n1"))
    assert sorted(x.service for x in s.for_node("n1")) == ["a", "c"]
    assert [x.service for x in s.for_node("n2")] == ["b"]
    assert s.for_node("nx") == []
