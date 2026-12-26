"""ServiceRegistry contract."""

from __future__ import annotations

from src.orchestra.core import ports
from src.orchestra.core.types import (
    BillingMode,
    MemoryScope,
    Node,
    Policy,
    Service,
)
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.registry, ports.ServiceRegistry)


def test_registry_services_and_nodes(adapters: Adapters) -> None:
    reg = adapters.registry
    assert reg.get("s") is None
    node = Node(name="n1", os="linux")
    assert reg.get_node("n1") is None
    reg.upsert_node(node)  # services reference their node
    assert reg.get_node("n1") == node
    svc = Service(name="s", node="n1", path="/s")
    reg.upsert(svc)
    reg.upsert(Service(name="t", node="n1", path="/t"))
    assert reg.get("s") == svc
    assert [x.name for x in reg.list()] == ["s", "t"]


def test_registry_upsert_replaces_and_roundtrips_all_fields(
    adapters: Adapters,
) -> None:
    reg = adapters.registry
    reg.upsert_node(Node(name="n1", os="linux"))
    beat = Node("n1", "windows", BillingMode.API, last_heartbeat=T0)
    reg.upsert_node(beat)
    assert reg.get_node("n1") == beat
    reg.upsert(Service(name="s", node="n1", path="/s"))
    full = Service(
        name="s",
        node="n1",
        path="C:/servisler/şube",
        description="Hasta kayıt servisi ğüşıöçĞÜŞİÖÇ",
        docs=("CLAUDE.md", "docs/api.md"),
        policy=Policy.AUTOMATIC,
        memory=MemoryScope.EXCLUDE,
        tags=("lab", "ön-büro"),
    )
    reg.upsert(full)
    assert reg.get("s") == full
    assert reg.list() == [full]


def test_node_capabilities_roundtrip(adapters: Adapters) -> None:
    reg = adapters.registry
    node = Node(name="n1", os="linux", capabilities=("claude-code", "shell"))
    reg.upsert_node(node)
    assert reg.get_node("n1") == node
    reg.upsert_node(Node(name="n1", os="linux"))
    got = reg.get_node("n1")
    assert got is not None and got.capabilities == ()
