"""Tests for the core ports and their in-memory adapters."""

from datetime import date, datetime, timedelta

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
from src.orchestra.core import ports
from src.orchestra.core.types import (
    Approval,
    ApprovalSubject,
    Contract,
    ContractStatus,
    DecisionRecord,
    Node,
    Reply,
    RequestStatus,
    Service,
    Usage,
    Verdict,
)
from tests.orchestra import T0, make_request


def test_queue_fifo_per_node_and_claim_once() -> None:
    q = InMemoryQueue()
    q.enqueue("r1", "n1")
    q.enqueue("r2", "n1")
    q.enqueue("r3", "n2")
    assert q.claim("n1", T0) == "r1"
    assert q.claim("n1", T0) == "r2"
    assert q.claim("n1", T0) is None
    assert q.claim("n2", T0) == "r3"


def test_trace_seq_monotonic_from_zero_and_filter_by_subject() -> None:
    t = InMemoryTrace()
    e0 = t.append("a", ("r1",), {"k": 1}, T0)
    e1 = t.append("b", ("r2",), {}, T0)
    e2 = t.append("c", ("r1", "r2"), {}, T0, usage=Usage(input_tokens=1))
    assert [e0.seq, e1.seq, e2.seq] == [0, 1, 2]
    assert [e.type for e in t.list("r1")] == ["a", "c"]
    assert len(t.list()) == 3
    assert e2.usage == Usage(input_tokens=1)


def test_requests_by_idempotency_key_and_update_missing_raises() -> None:
    repo = InMemoryRequests()
    req = make_request()
    repo.add(req)
    assert repo.get("req-1") == req
    assert repo.by_idempotency_key("svc-a", "key-1") == req
    assert repo.by_idempotency_key("svc-a", "nope") is None
    assert repo.by_idempotency_key("svc-z", "key-1") is None  # scoped per sender
    done = make_request(status=RequestStatus.FAILED)
    repo.update(done)
    assert repo.list(RequestStatus.FAILED) == [done]
    assert repo.list(RequestStatus.QUEUED) == []
    with pytest.raises(KeyError):
        repo.update(make_request(id="missing"))


def test_usage_ledger_sums_per_service_per_day() -> None:
    ledger = InMemoryUsageLedger()
    ledger.record("svc", Usage(input_tokens=10, cost_usd=0.5), T0)
    ledger.record("svc", Usage(input_tokens=5, cost_usd=0.25), T0 + timedelta(hours=1))
    ledger.record("svc", Usage(input_tokens=7), T0 + timedelta(days=1))
    assert ledger.total_for_day("svc", date(2026, 1, 1)) == Usage(
        input_tokens=15, cost_usd=0.75
    )
    assert ledger.total_for_day("svc", date(2026, 1, 2)).input_tokens == 7
    assert ledger.total_for_day("other", date(2026, 1, 1)) == Usage()


def test_sequential_ids() -> None:
    ids = SequentialIds()
    assert ids.new_id("req") == "req-1"
    assert ids.new_id("req") == "req-2"


def test_fixed_clock_advances_and_requires_aware() -> None:
    clock = FixedClock(T0)
    clock.advance(timedelta(minutes=5))
    assert clock.now() == T0 + timedelta(minutes=5)
    with pytest.raises(ValueError):
        FixedClock(datetime(2026, 1, 1))  # noqa: DTZ001


def test_recording_channel_records() -> None:
    ch = RecordingApprovalChannel()
    req = make_request()
    c = _contract()
    ch.notify_pending(req)
    ch.notify_contract(c)
    assert ch.pending == [req]
    assert ch.contracts == [c]


def test_adapters_satisfy_protocols() -> None:
    pairs = [
        (FixedClock(T0), ports.Clock),
        (SequentialIds(), ports.IdGenerator),
        (InMemoryRegistry(), ports.ServiceRegistry),
        (InMemoryRequests(), ports.RequestRepository),
        (InMemoryApprovals(), ports.ApprovalStore),
        (InMemoryQueue(), ports.MessageQueue),
        (InMemoryTrace(), ports.TraceStore),
        (RecordingApprovalChannel(), ports.ApprovalChannel),
        (InMemoryKnowledge(), ports.KnowledgeRepository),
        (InMemoryUsageLedger(), ports.UsageLedger),
    ]
    for adapter, port in pairs:
        assert isinstance(adapter, port), port.__name__


def test_queue_ack_claimed_then_unclaimed_raises() -> None:
    q = InMemoryQueue()
    q.enqueue("r1", "n1")
    q.enqueue("r2", "n1")
    assert q.claim("n1", T0) == "r1"
    q.ack("r1", T0)
    with pytest.raises(KeyError):
        q.ack("r1", T0)
    with pytest.raises(KeyError):
        q.ack("r2", T0)  # queued but never claimed


def test_requests_reject_duplicate_id_and_key() -> None:
    repo = InMemoryRequests()
    repo.add(make_request())
    with pytest.raises(ValueError):
        repo.add(make_request(idempotency_key="other"))
    with pytest.raises(ValueError):
        repo.add(make_request(id="req-2"))


def test_requests_allow_same_key_from_different_senders() -> None:
    repo = InMemoryRequests()
    repo.add(make_request())
    repo.add(make_request(id="req-2", from_service="svc-z"))
    assert repo.by_idempotency_key("svc-z", "key-1") is not None


def test_requests_replies_and_approvals() -> None:
    repo = InMemoryRequests()
    store = InMemoryApprovals()
    reply = Reply(request_id="req-1", body="ok", usage=Usage(), created_at=T0)
    assert repo.get_reply("req-1") is None
    repo.add_reply(reply)
    assert repo.get_reply("req-1") == reply
    a = Approval("req-1", ApprovalSubject.PLAN, Verdict.APPROVE, "", T0, "op")
    store.add_approval(a)
    assert store.approvals_for("req-1") == [a]
    assert store.approvals_for("nope") == []


def test_registry_services_and_nodes() -> None:
    reg = InMemoryRegistry()
    assert reg.get("s") is None
    svc = Service(name="s", node="n1", path="/s")
    reg.upsert(svc)
    reg.upsert(Service(name="t", node="n1", path="/t"))
    assert reg.get("s") == svc
    assert [x.name for x in reg.list()] == ["s", "t"]
    node = Node(name="n1", os="linux")
    assert reg.get_node("n1") is None
    reg.upsert_node(node)
    assert reg.get_node("n1") == node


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


def test_knowledge_contracts_and_decisions() -> None:
    k = InMemoryKnowledge()
    k.add_contract(_contract())
    k.add_contract(_contract("c2", "other"))
    assert k.get_contract("c1") == _contract()
    assert k.get_contract("zz") is None
    assert [c.id for c in k.contracts("api")] == ["c1"]
    assert len(k.contracts()) == 2
    agreed = _contract(status=ContractStatus.AGREED)
    k.update_contract(agreed)
    assert k.get_contract("c1") == agreed
    with pytest.raises(KeyError):
        k.update_contract(_contract("missing"))
    d1 = DecisionRecord("d1", "scope-a", "x", "src", T0)
    d2 = DecisionRecord("d2", "scope-b", "y", "src", T0)
    k.add_decision(d1)
    k.add_decision(d2)
    assert k.decisions("scope-a") == [d1]
    assert k.decisions() == [d1, d2]


def test_trace_payload_is_copied_not_aliased() -> None:
    t = InMemoryTrace()
    payload: dict[str, object] = {"k": 1}
    event = t.append("a", ("r1",), payload, T0)
    payload["k"] = 2
    payload["new"] = True
    assert dict(event.payload) == {"k": 1}
    assert dict(t.list()[0].payload) == {"k": 1}
