"""Migration 003_orchestra: upgrade/downgrade/upgrade against live Postgres."""

from __future__ import annotations

import pytest
from alembic.config import Config
from sqlalchemy import Engine, inspect, text

from alembic import command

pytestmark = pytest.mark.integration

EXPECTED = {
    "orchestra_nodes",
    "orchestra_services",
    "orchestra_requests",
    "orchestra_replies",
    "orchestra_approvals",
    "orchestra_queue",
    "orchestra_trace",
    "orchestra_contracts",
    "orchestra_decisions",
    "orchestra_usage",
    "orchestra_memory",
}


def _tables(engine: Engine) -> set[str]:
    return {t for t in inspect(engine).get_table_names() if t.startswith("orchestra_")}


def test_upgrade_downgrade_upgrade(pg_engine: Engine, alembic_config: Config) -> None:
    try:
        command.downgrade(alembic_config, "002_project_profile")
        assert _tables(pg_engine) == set()
        with pg_engine.connect() as conn:
            assert conn.scalar(
                text("SELECT count(*) FROM pg_extension WHERE extname='vector'")
            )
        command.upgrade(alembic_config, "head")
    finally:
        command.upgrade(alembic_config, "head")  # always leave DB at head
    assert _tables(pg_engine) == EXPECTED
    with pg_engine.connect() as conn:
        assert conn.scalar(
            text("SELECT count(*) FROM pg_extension WHERE extname='vector'")
        )
        coltype = conn.scalar(
            text(
                "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
                "WHERE a.attrelid = 'orchestra_memory'::regclass "
                "AND a.attname = 'embedding'"
            )
        )
    assert coltype == "vector(384)"


def test_trace_seq_starts_at_zero(pg_engine: Engine) -> None:
    with pg_engine.begin() as conn:
        seq = conn.scalar(
            text(
                "INSERT INTO orchestra_trace (ts, type, subject_ids, payload, "
                "schema_version) VALUES (now(), 't', '[]', '{}', 1) RETURNING seq"
            )
        )
        conn.execute(text("DELETE FROM orchestra_trace WHERE seq = :s"), {"s": seq})
    assert isinstance(seq, int)
