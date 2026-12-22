"""Postgres fixtures for Orchestra integration tests (skip when unreachable)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from alembic import command
from src.core.config import settings
from src.db.session import to_sqlalchemy_url

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", to_sqlalchemy_url(settings.DATABASE_URL))
    return cfg


@pytest.fixture(scope="session")
def pg_engine(alembic_config: Config) -> Iterator[Engine]:
    """Engine on a migrated DB; skips the test when Postgres is unreachable."""
    engine = create_engine(to_sqlalchemy_url(settings.DATABASE_URL))
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # environment dependent
        engine.dispose()
        pytest.skip(f"PostgreSQL not available for integration test: {exc}")
    command.upgrade(alembic_config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def pg_session(pg_engine: Engine) -> Iterator[Session]:
    """Session inside an outer transaction that is rolled back on teardown."""
    conn = pg_engine.connect()
    outer = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        conn.close()


@pytest.fixture
def pg_committing_engine(pg_engine: Engine) -> Iterator[Engine]:
    """For concurrency/NOTIFY tests: commits for real, cleans orchestra_* after."""
    yield pg_engine
    with pg_engine.begin() as conn:
        tables = conn.scalars(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
                "AND tablename LIKE 'orchestra\\_%'"
            )
        ).all()
        if tables:
            conn.execute(text("TRUNCATE " + ", ".join(tables) + " CASCADE"))
