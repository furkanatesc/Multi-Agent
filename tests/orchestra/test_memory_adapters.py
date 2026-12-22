"""In-memory-specific tests; port behaviour lives in tests/orchestra/contract/.

Queue tests stay here until the queue contract suite exists (Task 5).
"""

from datetime import datetime, timedelta

import pytest

from src.orchestra.adapters.memory import (
    FixedClock,
    InMemoryQueue,
    InMemoryTrace,
    RecordingApprovalChannel,
    SequentialIds,
)
from src.orchestra.core import ports
from src.orchestra.core.types import Contract, ContractStatus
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


def test_memory_trace_seq_starts_at_zero() -> None:
    t = InMemoryTrace()
    assert [t.append(x, ("r1",), {}, T0).seq for x in "abc"] == [0, 1, 2]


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
    c = Contract(
        id="c1",
        name="api",
        parties=("a", "b"),
        text="t",
        version=1,
        status=ContractStatus.PROPOSED,
        endorsed_by=frozenset(),
        source_request_ids=(),
        created_at=T0,
    )
    ch.notify_pending(req)
    ch.notify_contract(c)
    assert ch.pending == [req]
    assert ch.contracts == [c]


def test_memory_only_adapters_satisfy_protocols() -> None:
    pairs = [
        (FixedClock(T0), ports.Clock),
        (SequentialIds(), ports.IdGenerator),
        (InMemoryQueue(), ports.MessageQueue),
        (RecordingApprovalChannel(), ports.ApprovalChannel),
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
