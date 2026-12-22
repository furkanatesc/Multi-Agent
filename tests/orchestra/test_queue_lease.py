"""Queue lease contract; Task 5 re-runs these against Postgres."""

from datetime import timedelta

import pytest

from src.orchestra.adapters.memory import InMemoryQueue
from src.orchestra.core import QUEUE_LEASE
from tests.orchestra import T0

SEC = timedelta(seconds=1)


def _claimed() -> InMemoryQueue:
    q = InMemoryQueue()
    q.enqueue("r1", "n1")
    assert q.claim("n1", T0) == "r1"
    return q


def test_reap_returns_only_expired_leases() -> None:
    q = _claimed()
    assert q.reap(T0 + QUEUE_LEASE - SEC) == []
    assert q.reap(T0 + QUEUE_LEASE) == ["r1"]
    assert q.reap(T0 + QUEUE_LEASE) == []  # removed


def test_extend_moves_the_lease() -> None:
    q = _claimed()
    q.extend("r1", T0 + timedelta(minutes=9))
    assert q.reap(T0 + timedelta(minutes=10)) == []
    assert q.reap(T0 + timedelta(minutes=19)) == ["r1"]


def test_extend_and_ack_unclaimed_raise() -> None:
    q = InMemoryQueue()
    q.enqueue("r1", "n1")
    with pytest.raises(KeyError):
        q.extend("r1", T0)
    with pytest.raises(KeyError):
        q.ack("r1", T0)


def test_reaped_id_is_not_claimable_again() -> None:
    q = _claimed()
    q.reap(T0 + QUEUE_LEASE)
    assert q.claim("n1", T0 + QUEUE_LEASE) is None
    with pytest.raises(KeyError):
        q.ack("r1", T0)


def test_custom_lease() -> None:
    q = InMemoryQueue(lease=timedelta(minutes=1))
    q.enqueue("r1", "n1")
    q.claim("n1", T0)
    assert q.reap(T0 + timedelta(minutes=1)) == ["r1"]


def test_extend_after_lease_end_raises_but_reap_still_returns_it() -> None:
    q = _claimed()
    with pytest.raises(KeyError):
        q.extend("r1", T0 + QUEUE_LEASE)
    assert q.reap(T0 + QUEUE_LEASE) == ["r1"]


def test_ack_after_lease_end_raises_but_reap_still_returns_it() -> None:
    q = _claimed()
    with pytest.raises(KeyError):
        q.ack("r1", T0 + QUEUE_LEASE)
    assert q.reap(T0 + QUEUE_LEASE) == ["r1"]
