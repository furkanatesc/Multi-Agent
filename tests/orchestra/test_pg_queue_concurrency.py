"""PgQueue under two concurrent claimers (FOR UPDATE SKIP LOCKED)."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tests.orchestra import T0

pytestmark = pytest.mark.integration


def test_skip_locked_two_claimers(pg_committing_engine: Engine) -> None:
    from src.orchestra.adapters.postgres.queue import PgQueue

    with Session(pg_committing_engine) as setup:
        q = PgQueue(setup)
        q.enqueue("r1", "n1")
        q.enqueue("r2", "n1")
        setup.commit()

    with (
        Session(pg_committing_engine) as s1,
        Session(pg_committing_engine) as s2,
    ):
        # s1 claims and keeps its transaction (and row lock) open; s2 must not
        # block on, nor return, the row s1 holds.
        first = PgQueue(s1).claim("n1", T0)
        s2.connection().exec_driver_sql("SET LOCAL lock_timeout = '2s'")
        second = PgQueue(s2).claim("n1", T0)
        third = PgQueue(s2).claim("n1", T0)
        s1.commit()
        s2.commit()

    assert (first, second) == ("r1", "r2")
    assert third is None
    with Session(pg_committing_engine) as check:
        assert PgQueue(check).claim("n1", T0) is None
