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
    "orchestra_agent_sessions",
}


def _tables(engine: Engine) -> set[str]:
    return {t for t in inspect(engine).get_table_names() if t.startswith("orchestra_")}


def _columns(engine: Engine) -> set[tuple[str, str]]:
    insp = inspect(engine)
    return {
        (t, c["name"])
        for t in ("orchestra_nodes", "orchestra_contracts")
        for c in insp.get_columns(t)
    }


def test_upgrade_downgrade_upgrade(pg_engine: Engine, alembic_config: Config) -> None:
    try:
        command.downgrade(alembic_config, "003_orchestra")  # undo 004 only
        assert "orchestra_agent_sessions" not in _tables(pg_engine)
        assert ("orchestra_nodes", "capabilities") not in _columns(pg_engine)
        assert ("orchestra_contracts", "row_version") not in _columns(pg_engine)
        command.upgrade(alembic_config, "head")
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


def test_004_columns_and_down_revision(pg_engine: Engine) -> None:
    from alembic.script import ScriptDirectory

    from tests.orchestra.conftest import ALEMBIC_DIR

    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    rev = ScriptDirectory.from_config(cfg).get_revision("004_orchestra_node")
    assert rev is not None and rev.down_revision == "003_orchestra"
    cols = {
        (t, c["name"])
        for t in ("orchestra_nodes", "orchestra_contracts", "orchestra_agent_sessions")
        for c in inspect(pg_engine).get_columns(t)
    }
    assert ("orchestra_nodes", "capabilities") in cols
    assert ("orchestra_contracts", "row_version") in cols
    assert ("orchestra_agent_sessions", "session_ref") in cols


def test_trace_seq_starts_at_zero(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT s.seqstart, s.seqmin FROM pg_sequence s "
                "WHERE s.seqrelid = pg_get_serial_sequence("
                "'orchestra_trace', 'seq')::regclass"
            )
        ).one()
    assert (row.seqstart, row.seqmin) == (0, 0)


def test_models_match_migration(pg_engine: Engine) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from src.db.models import Base
    from src.orchestra.adapters.postgres import models  # noqa: F401

    def only_orchestra(obj: object, name: str | None, type_: str, *_: object) -> bool:
        return type_ != "table" or (name or "").startswith("orchestra_")

    with pg_engine.connect() as conn:
        ctx = MigrationContext.configure(
            conn,
            opts={"compare_type": True, "include_object": only_orchestra},
        )
        diffs = compare_metadata(ctx, Base.metadata)
    assert diffs == []
