"""MessageQueue contract (FIFO, isolation, leases), plus the Postgres NOTIFY test."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.db.session import to_psycopg_url
from src.orchestra.core import QUEUE_LEASE, ports
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters

SEC = timedelta(seconds=1)


def _claimed(adapters: Adapters) -> ports.MessageQueue:
    q = adapters.queue
    q.enqueue("r1", "n1")
    assert q.claim("n1", T0) == "r1"
    return q


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.queue, ports.MessageQueue)


def test_fifo_per_node(adapters: Adapters) -> None:
    q = adapters.queue
    for req_id in ("r3", "r1", "r2"):  # FIFO is enqueue order, not id order
        q.enqueue(req_id, "n1")
    assert [q.claim("n1", T0) for _ in range(4)] == ["r3", "r1", "r2", None]


def test_nodes_are_isolated(adapters: Adapters) -> None:
    q = adapters.queue
    q.enqueue("r1", "n1")
    q.enqueue("r2", "n2")
    assert q.claim("n3", T0) is None
    assert q.claim("n2", T0) == "r2"
    assert q.claim("n2", T0) is None
    assert q.claim("n1", T0) == "r1"


def test_claimed_id_is_not_returned_twice(adapters: Adapters) -> None:
    q = _claimed(adapters)
    assert q.claim("n1", T0) is None
    assert q.claim("n1", T0 + 2 * QUEUE_LEASE) is None  # not even after expiry


def test_ack_releases_claim_once(adapters: Adapters) -> None:
    q = _claimed(adapters)
    q.enqueue("r2", "n1")
    q.ack("r1", T0)
    with pytest.raises(KeyError):
        q.ack("r1", T0)
    with pytest.raises(KeyError):
        q.ack("r2", T0)  # queued but never claimed
    assert q.reap(T0 + QUEUE_LEASE) == []
    assert q.claim("n1", T0) == "r2"


def test_reenqueue_of_a_present_id_raises(adapters: Adapters) -> None:
    q = adapters.queue
    q.enqueue("r1", "n1")
    with pytest.raises(ValueError):
        q.enqueue("r1", "n1")  # pending
    with pytest.raises(ValueError):
        q.enqueue("r1", "n2")  # pending on another node
    assert q.claim("n2", T0) is None
    assert q.claim("n1", T0) == "r1"
    with pytest.raises(ValueError):
        q.enqueue("r1", "n1")  # claimed
    with pytest.raises(ValueError):
        q.enqueue("r1", "n2")  # claimed, lease ended but not yet reaped
    assert q.claim("n1", T0) is None
    q.extend("r1", T0 + SEC)  # the claim survived; the queue is still usable
    q.ack("r1", T0 + SEC)


def test_reap_order_is_unspecified(adapters: Adapters) -> None:
    q = adapters.queue
    for req_id in ("r2", "r1", "r3"):
        q.enqueue(req_id, "n1")
    assert [q.claim("n1", T0) for _ in range(2)] == ["r2", "r1"]
    q.claim("n1", T0 + QUEUE_LEASE)
    assert set(q.reap(T0 + QUEUE_LEASE)) == {"r1", "r2"}
    assert q.reap(T0 + 2 * QUEUE_LEASE) == ["r3"]


def test_reap_returns_only_expired_leases(adapters: Adapters) -> None:
    q = _claimed(adapters)
    assert q.reap(T0 + QUEUE_LEASE - SEC) == []
    assert q.reap(T0 + QUEUE_LEASE) == ["r1"]
    assert q.reap(T0 + QUEUE_LEASE) == []  # removed


def test_extend_moves_the_lease(adapters: Adapters) -> None:
    q = _claimed(adapters)
    q.extend("r1", T0 + timedelta(minutes=9))
    assert q.reap(T0 + timedelta(minutes=10)) == []
    assert q.reap(T0 + timedelta(minutes=19)) == ["r1"]


def test_extend_and_ack_unclaimed_raise(adapters: Adapters) -> None:
    q = adapters.queue
    q.enqueue("r1", "n1")
    with pytest.raises(KeyError):
        q.extend("r1", T0)
    with pytest.raises(KeyError):
        q.ack("r1", T0)
    with pytest.raises(KeyError):
        q.ack("never-enqueued", T0)


def test_reaped_id_is_not_claimable_again(adapters: Adapters) -> None:
    q = _claimed(adapters)
    q.reap(T0 + QUEUE_LEASE)
    assert q.claim("n1", T0 + QUEUE_LEASE) is None
    with pytest.raises(KeyError):
        q.ack("r1", T0)
    with pytest.raises(KeyError):
        q.extend("r1", T0)


def test_custom_lease(adapters: Adapters) -> None:
    q = adapters.make_queue(timedelta(minutes=1))
    q.enqueue("r1", "n1")
    q.claim("n1", T0)
    assert q.reap(T0 + timedelta(minutes=1) - SEC) == []
    q.extend("r1", T0 + timedelta(seconds=30))  # custom lease applies to extend too
    assert q.reap(T0 + timedelta(minutes=1, seconds=29)) == []
    assert q.reap(T0 + timedelta(minutes=1, seconds=30)) == ["r1"]


def test_extend_after_lease_end_raises_but_reap_still_returns_it(
    adapters: Adapters,
) -> None:
    q = _claimed(adapters)
    with pytest.raises(KeyError):
        q.extend("r1", T0 + QUEUE_LEASE)
    assert q.reap(T0 + QUEUE_LEASE) == ["r1"]


def test_ack_after_lease_end_raises_but_reap_still_returns_it(
    adapters: Adapters,
) -> None:
    q = _claimed(adapters)
    with pytest.raises(KeyError):
        q.ack("r1", T0 + QUEUE_LEASE)
    assert q.reap(T0 + QUEUE_LEASE) == ["r1"]


@pytest.mark.integration
def test_enqueue_notifies_node(pg_committing_engine: Engine) -> None:
    from src.orchestra.adapters.postgres.queue import PgQueue

    url = pg_committing_engine.url.render_as_string(hide_password=False)
    with psycopg.connect(to_psycopg_url(url), autocommit=True) as listener:
        listener.execute("LISTEN orchestra_queue")
        with Session(pg_committing_engine) as session:
            PgQueue(session).enqueue("r1", "düğüm-1")
            # Nothing is delivered before commit.
            assert list(listener.notifies(timeout=0.2, stop_after=1)) == []
            session.commit()
        got = list(listener.notifies(timeout=5, stop_after=1))
    assert [(n.channel, n.payload) for n in got] == [("orchestra_queue", "düğüm-1")]
