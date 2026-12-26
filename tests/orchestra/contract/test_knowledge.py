"""KnowledgeRepository contract."""

from __future__ import annotations

from dataclasses import replace

import pytest

from src.orchestra.core import ports
from src.orchestra.core.types import (
    ConcurrentUpdate,
    Contract,
    ContractStatus,
    DecisionRecord,
)
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters


def _contract(id: str = "c1", name: str = "api", **kw: object) -> Contract:  # noqa: A002
    fields: dict[str, object] = {
        "id": id,
        "name": name,
        "parties": ("a", "b"),
        "text": "t",
        "version": 1,
        "status": ContractStatus.PROPOSED,
        "endorsed_by": frozenset[str](),
        "source_request_ids": (),
        "created_at": T0,
    }
    fields.update(kw)
    return Contract(**fields)  # type: ignore[arg-type]


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.knowledge, ports.KnowledgeRepository)


def test_knowledge_contracts_and_decisions(adapters: Adapters) -> None:
    k = adapters.knowledge
    k.add_contract(_contract())
    k.add_contract(_contract("c2", "other"))
    assert k.get_contract("c1") == _contract()
    assert k.get_contract("zz") is None
    assert [c.id for c in k.contracts("api")] == ["c1"]
    assert len(k.contracts()) == 2
    agreed = _contract(status=ContractStatus.AGREED)
    k.update_contract(agreed, expected_version=0)
    stored = k.get_contract("c1")
    assert stored is not None and stored.row_version == 1
    assert replace(stored, row_version=0) == agreed
    with pytest.raises(KeyError):
        k.update_contract(_contract("missing"), expected_version=0)
    d1 = DecisionRecord("d1", "scope-a", "x", "src", T0)
    d2 = DecisionRecord("d2", "scope-b", "y", "src", T0)
    k.add_decision(d1)
    k.add_decision(d2)
    assert k.decisions("scope-a") == [d1]
    assert k.decisions() == [d1, d2]


def test_contract_roundtrips_collections_and_turkish_text(adapters: Adapters) -> None:
    k = adapters.knowledge
    c = _contract(
        text="Randevu API sözleşmesi: ğüşıöçĞÜŞİÖÇ",
        parties=("lab", "kayıt"),
        endorsed_by=frozenset({"lab", "kayıt"}),
        source_request_ids=("req-2", "req-1"),
        version=3,
    )
    k.add_contract(c)
    assert k.get_contract("c1") == c
    d = DecisionRecord("d1", "şube", "Karar: ğüş", "req-1", T0)
    k.add_decision(d)
    assert k.decisions("şube") == [d]


def test_contract_cas(adapters: Adapters) -> None:
    k = adapters.knowledge
    k.add_contract(_contract())
    k.update_contract(_contract(text="v1"), expected_version=0)
    stored = k.get_contract("c1")
    assert stored is not None and stored.row_version == 1
    with pytest.raises(ConcurrentUpdate):
        k.update_contract(_contract(text="stale"), expected_version=0)
    again = k.get_contract("c1")
    assert again is not None and again.text == "v1" and again.row_version == 1
    k.update_contract(_contract(text="v2"), expected_version=1)
    final = k.get_contract("c1")
    assert final is not None and final.text == "v2" and final.row_version == 2
