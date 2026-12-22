from __future__ import annotations

from typing import cast

import pytest

from src.orchestra.adapters.memory import (
    FixedClock,
    InMemoryApprovals,
    InMemoryKnowledge,
    InMemoryQueue,
    InMemoryRegistry,
    InMemoryRequests,
    InMemoryTrace,
    InMemoryUsageLedger,
    RecordingApprovalChannel,
    SequentialIds,
)
from src.orchestra.core import (
    ApprovalSubject,
    ContractStatus,
    InvalidTransition,
    KnowledgeService,
    ModelPrice,
    Node,
    OrchestraError,
    OrchestrationService,
    PriceTable,
    Service,
    UnknownService,
    Verdict,
)
from tests.orchestra import T0


class Env:
    def __init__(self) -> None:
        registry = InMemoryRegistry()
        for name in ("a", "b", "c"):
            registry.upsert(Service(name, node="n1", path=f"/{name}"))
        registry.upsert_node(Node("n1", os="linux"))
        self.requests = InMemoryRequests()
        self.approval_store = InMemoryApprovals()
        self.knowledge = InMemoryKnowledge()
        self.trace = InMemoryTrace()
        self.approvals = RecordingApprovalChannel()
        self.svc = OrchestrationService(
            registry=registry,
            requests=self.requests,
            approval_store=self.approval_store,
            queue=InMemoryQueue(),
            trace=self.trace,
            approvals=self.approvals,
            knowledge=self.knowledge,
            ledger=InMemoryUsageLedger(),
            prices=PriceTable(version="v1", models={"m": ModelPrice(3.0, 15.0, 0.3)}),
            budgets={},
            clock=FixedClock(T0),
            ids=SequentialIds(),
        )


@pytest.fixture
def env() -> Env:
    return Env()


def test_contract_needs_operator_approval_even_when_all_parties_endorse(
    env: Env,
) -> None:
    c = env.svc.propose_contract(
        name="api", parties=("a", "b"), text="v1", proposer="a"
    )
    assert c.status is ContractStatus.PROPOSED
    assert c.endorsed_by == {"a"}
    assert env.approvals.contracts == [c]
    done = env.svc.endorse_contract(c.id, "b")
    assert done.status is ContractStatus.PROPOSED
    assert done.endorsed_by == {"a", "b"}
    assert env.svc.binding_contracts("a") == []
    assert [e.type for e in env.trace.list(c.id)] == [
        "contract.proposed",
        "contract.endorsed",
    ]
    assert env.trace.list(c.id)[0].payload["parties"] == ("a", "b")  # immutable


def test_approve_agrees_and_supersedes_previous_version(env: Env) -> None:
    v1 = env.svc.propose_contract(
        name="api", parties=("a", "b"), text="v1", proposer="a"
    )
    env.svc.decide_contract(v1.id, Verdict.APPROVE, operator="op")
    v2 = env.svc.propose_contract(
        name="api",
        parties=("a", "b"),
        text="v2",
        proposer="b",
        source_request_ids=("req-1",),
    )
    other = env.svc.propose_contract(
        name="other", parties=("a", "c"), text="x", proposer="c"
    )
    env.svc.decide_contract(other.id, Verdict.APPROVE, operator="op")
    assert v1.version == 1 and v2.version == 2
    assert v2.source_request_ids == ("req-1",)
    agreed = env.svc.decide_contract(v2.id, Verdict.APPROVE, note="ok", operator="op")
    assert agreed.status is ContractStatus.AGREED
    assert [c.id for c in env.svc.binding_contracts("a")] == [agreed.id, other.id]
    assert env.svc.binding_contracts("b") == [agreed]
    old = env.knowledge.get_contract(v1.id)
    assert old is not None and old.status is ContractStatus.SUPERSEDED
    approval = env.approval_store.approvals_for(v2.id)[0]
    assert approval.subject is ApprovalSubject.CONTRACT
    assert approval.verdict is Verdict.APPROVE and approval.note == "ok"
    types = [e.type for e in env.trace.list(v1.id)]
    assert types == [
        "contract.proposed",
        "contract.decided",
        "contract.superseded",
    ]


def test_reject_supersedes_and_keeps_previous_agreed(env: Env) -> None:
    v1 = env.svc.propose_contract(name="n", parties=("a", "b"), text="1", proposer="a")
    env.svc.decide_contract(v1.id, Verdict.APPROVE, operator="op")
    v2 = env.svc.propose_contract(name="n", parties=("a", "b"), text="2", proposer="a")
    rejected = env.svc.decide_contract(v2.id, Verdict.REJECT, operator="op")
    assert rejected.status is ContractStatus.SUPERSEDED
    assert [c.id for c in env.svc.binding_contracts("b")] == [v1.id]


def test_non_party_cannot_endorse_and_proposer_must_be_party(env: Env) -> None:
    c = env.svc.propose_contract(name="n", parties=("a", "b"), text="t", proposer="a")
    with pytest.raises(OrchestraError, match="not_a_party"):
        env.svc.endorse_contract(c.id, "c")
    with pytest.raises(OrchestraError, match="not_a_party"):
        env.svc.propose_contract(name="n", parties=("a", "b"), text="t", proposer="c")
    with pytest.raises(UnknownService):
        env.svc.propose_contract(name="n", parties=("a", "zz"), text="t", proposer="a")


def test_decide_twice_raises(env: Env) -> None:
    c = env.svc.propose_contract(name="n", parties=("a", "b"), text="t", proposer="a")
    env.svc.decide_contract(c.id, Verdict.APPROVE, operator="op")
    with pytest.raises(InvalidTransition):
        env.svc.decide_contract(c.id, Verdict.REJECT, operator="op")
    assert len(env.approval_store.approvals_for(c.id)) == 1


def test_unknown_contract_raises(env: Env) -> None:
    with pytest.raises(OrchestraError, match="unknown_contract"):
        env.svc.decide_contract("nope", Verdict.APPROVE, operator="op")


def test_record_decision_traced(env: Env) -> None:
    d = env.svc.record_decision(scope="api", text="use REST", source="req-1")
    assert (d.scope, d.text, d.source, d.created_at) == ("api", "use REST", "req-1", T0)
    ev = env.trace.list(d.id)
    assert [e.type for e in ev] == ["decision.recorded"]
    assert ev[0].payload["scope"] == "api"


def test_endorse_after_decision_and_unknown_ids_raise(env: Env) -> None:
    c = env.svc.propose_contract(name="n", parties=("a", "b"), text="t", proposer="a")
    env.svc.decide_contract(c.id, Verdict.APPROVE, operator="op")
    with pytest.raises(InvalidTransition):
        env.svc.endorse_contract(c.id, "b")
    with pytest.raises(OrchestraError, match="unknown_contract"):
        env.svc.endorse_contract("nope", "a")


def test_parties_deduplicated_and_need_two(env: Env) -> None:
    c = env.svc.propose_contract(
        name="n", parties=("b", "a", "b"), text="t", proposer="a"
    )
    assert c.parties == ("b", "a")
    with pytest.raises(OrchestraError, match="contract_needs_two_parties"):
        env.svc.propose_contract(name="n", parties=("a", "a"), text="t", proposer="a")


def test_supersede_emits_event_before_decided(env: Env) -> None:
    v1 = env.svc.propose_contract(name="n", parties=("a", "b"), text="1", proposer="a")
    env.svc.decide_contract(v1.id, Verdict.APPROVE, operator="op")
    v2 = env.svc.propose_contract(name="n", parties=("a", "b"), text="2", proposer="a")
    env.svc.decide_contract(v2.id, Verdict.APPROVE, operator="op")
    events = [e for e in env.trace.list() if e.type.startswith("contract.")][2:]
    assert [(e.type, e.subject_ids) for e in events] == [
        ("contract.proposed", (v2.id,)),
        ("contract.superseded", (v1.id,)),
        ("contract.decided", (v2.id,)),
    ]


def test_unknown_verdict_fails_closed(env: Env) -> None:
    c = env.svc.propose_contract(name="n", parties=("a", "b"), text="t", proposer="a")
    with pytest.raises(OrchestraError, match="unknown_verdict"):
        env.svc.decide_contract(c.id, cast(Verdict, "maybe"), operator="op")
    assert env.knowledge.get_contract(c.id) == c
    assert env.approval_store.approvals_for(c.id) == []


def test_decide_contract_records_operator(env: Env) -> None:
    c = env.svc.propose_contract(name="api", parties=("a", "b"), text="v", proposer="a")
    env.svc.decide_contract(c.id, Verdict.APPROVE, operator="furkan")
    assert env.approval_store.approvals_for(c.id)[0].operator == "furkan"


@pytest.mark.parametrize("operator", ["", "  "])
def test_decide_contract_requires_operator(env: Env, operator: str) -> None:
    c = env.svc.propose_contract(name="api", parties=("a", "b"), text="v", proposer="a")
    with pytest.raises(OrchestraError, match="operator_required"):
        env.svc.decide_contract(c.id, Verdict.APPROVE, operator=operator)
    assert env.knowledge.get_contract(c.id) == c
    assert env.approval_store.approvals_for(c.id) == []


def test_knowledge_service_uses_approval_store(env: Env) -> None:
    registry = InMemoryRegistry()
    for name in ("a", "b"):
        registry.upsert(Service(name, node="n1", path=f"/{name}"))
    store = InMemoryApprovals()
    svc = KnowledgeService(
        registry=registry,
        knowledge=InMemoryKnowledge(),
        approval_store=store,
        trace=InMemoryTrace(),
        approvals=RecordingApprovalChannel(),
        clock=FixedClock(T0),
        ids=SequentialIds(),
    )
    c = svc.propose_contract(name="api", parties=("a", "b"), text="v", proposer="a")
    svc.decide_contract(c.id, Verdict.APPROVE, operator="op")
    assert len(store.approvals_for(c.id)) == 1
