"""Tests for the core ports and their in-memory adapters."""

from datetime import date, datetime, timedelta

import pytest

from src.orchestra.adapters.memory import (
    FixedClock,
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
from src.orchestra.core.types import RequestStatus, Usage
from tests.orchestra import T0, make_request


def test_queue_fifo_per_node_and_claim_once() -> None:
    q = InMemoryQueue()
    q.enqueue("r1", "n1")
    q.enqueue("r2", "n1")
    q.enqueue("r3", "n2")
    assert q.claim("n1") == "r1"
    assert q.claim("n1") == "r2"
    assert q.claim("n1") is None
    assert q.claim("n2") == "r3"
    q.ack("r1")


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
    assert repo.by_idempotency_key("key-1") == req
    assert repo.by_idempotency_key("nope") is None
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
    ch.notify_pending(req)
    assert ch.pending == [req]
    assert ch.contracts == []


def test_adapters_satisfy_protocols() -> None:
    pairs = [
        (FixedClock(T0), ports.Clock),
        (SequentialIds(), ports.IdGenerator),
        (InMemoryRegistry(), ports.ServiceRegistry),
        (InMemoryRequests(), ports.RequestRepository),
        (InMemoryQueue(), ports.MessageQueue),
        (InMemoryTrace(), ports.TraceStore),
        (RecordingApprovalChannel(), ports.ApprovalChannel),
        (InMemoryKnowledge(), ports.KnowledgeRepository),
        (InMemoryUsageLedger(), ports.UsageLedger),
    ]
    for adapter, port in pairs:
        assert isinstance(adapter, port), port.__name__
