"""TraceStore contract, plus the Postgres-only NOTIFY test."""

from __future__ import annotations

import threading
from datetime import timedelta

import psycopg
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.db.session import to_psycopg_url
from src.orchestra.core import ports
from src.orchestra.core.types import Usage
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.trace, ports.TraceStore)


def test_trace_seq_monotonic_and_filter(adapters: Adapters) -> None:
    t = adapters.trace
    e0 = t.append("a", ("r1",), {"k": 1}, T0)
    e1 = t.append("b", ("r2",), {}, T0)
    e2 = t.append("c", ("r1", "r2"), {}, T0, usage=Usage(input_tokens=1))
    assert e0.seq < e1.seq < e2.seq
    assert [e.type for e in t.list("r1")] == ["a", "c"]
    assert len(t.list()) == 3
    assert t.list() == [e0, e1, e2]
    assert e2.usage == Usage(input_tokens=1)
    assert t.list("r1")[1] == e2


def test_trace_roundtrips_fields(adapters: Adapters) -> None:
    t = adapters.trace
    payload: dict[str, object] = {
        "status": "running",
        "step_index": None,
        "nested": {"liste": [1, 2], "metin": "ğüşıöçĞÜŞİÖÇ"},
    }
    usage = Usage(1, 2, 3, "model-x", 0.125)
    e = t.append("x.y", ("r1", "conv-1"), payload, T0 + timedelta(seconds=1), usage)
    assert e.payload == payload
    assert t.list("conv-1") == [e]
    assert t.list("r") == []  # whole-id match, not a prefix


def test_trace_payload_is_copied_not_aliased(adapters: Adapters) -> None:
    t = adapters.trace
    payload: dict[str, object] = {"k": 1}
    event = t.append("a", ("r1",), payload, T0)
    payload["k"] = 2
    payload["new"] = True
    assert dict(event.payload) == {"k": 1}
    assert dict(t.list()[0].payload) == {"k": 1}


@pytest.mark.integration
def test_trace_since_pages_by_seq(pg_session: Session) -> None:
    from src.orchestra.adapters.postgres.trace import PgTrace

    t = PgTrace(pg_session)
    events = [t.append(f"e{i}", ("r1",), {}, T0) for i in range(4)]
    assert t.since(events[0].seq) == events[1:]
    assert t.since(events[0].seq, limit=2) == events[1:3]
    assert t.since(events[-1].seq) == []


@pytest.mark.integration
def test_trace_append_notifies(pg_committing_engine: Engine) -> None:
    from src.orchestra.adapters.postgres.trace import PgTrace

    url = pg_committing_engine.url.render_as_string(hide_password=False)
    with psycopg.connect(to_psycopg_url(url), autocommit=True) as listener:
        listener.execute("LISTEN orchestra_trace")
        with Session(pg_committing_engine) as session:
            event = PgTrace(session).append("a", ("r1",), {}, T0)
            # Nothing is delivered before commit.
            assert list(listener.notifies(timeout=0.2, stop_after=1)) == []
            session.commit()
        got = list(listener.notifies(timeout=5, stop_after=1))
    assert [(n.channel, n.payload) for n in got] == [
        ("orchestra_trace", str(event.seq))
    ]


@pytest.mark.integration
def test_trace_commit_order_is_seq_order(pg_committing_engine: Engine) -> None:
    """A later writer cannot commit a higher seq while an earlier one is open,
    so a poller resuming from the last seq it saw never skips an event."""
    from src.orchestra.adapters.postgres.trace import PgTrace

    with Session(pg_committing_engine) as reader:
        start = max((e.seq for e in PgTrace(reader).list()), default=-1)
    b_seq: list[int] = []

    def writer_b() -> None:
        with Session(pg_committing_engine) as s:
            b_seq.append(PgTrace(s).append("b", ("r1",), {}, T0).seq)
            s.commit()

    with Session(pg_committing_engine) as a:
        a_event = PgTrace(a).append("a", ("r1",), {}, T0)  # A stays open
        worker = threading.Thread(target=writer_b)
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive(), "B committed while A was still open"
        with Session(pg_committing_engine) as poller:
            assert PgTrace(poller).since(start) == []  # nothing committed yet
        a.commit()

    with Session(pg_committing_engine) as poller:
        first = PgTrace(poller).since(start)  # read right after A's commit
    assert first[0].seq == a_event.seq
    worker.join(timeout=10)
    assert not worker.is_alive()
    with Session(pg_committing_engine) as poller:
        after = PgTrace(poller).since(first[-1].seq)
        both = PgTrace(poller).since(start)
    assert [e.type for e in both] == ["a", "b"]
    assert b_seq[0] > a_event.seq
    assert [e.seq for e in first + after] == [e.seq for e in both]
