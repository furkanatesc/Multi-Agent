"""Postgres fixtures for Orchestra integration tests.

WARNING: the target database is DESTROYED by these fixtures/tests (migrations are
downgraded, orchestra_* tables truncated). They therefore read ONLY the explicit
opt-in env var ``ORCHESTRA_TEST_DATABASE_URL`` and never ``settings.DATABASE_URL``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from alembic import command
from src.db.session import to_sqlalchemy_url

ALEMBIC_DIR = Path(__file__).resolve().parents[2] / "alembic"
_ENV = "ORCHESTRA_TEST_DATABASE_URL"
_SKIP_UNSET = f"set {_ENV} to a disposable database"
_unreachable: str | None = None  # cached so later tests skip instantly


def _test_url() -> str:
    url = os.environ.get(_ENV, "")
    if not url:
        pytest.skip(_SKIP_UNSET)
    return to_sqlalchemy_url(url)


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    cfg = Config()  # no ini file: env.py must not call fileConfig under pytest
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", _test_url())
    return cfg


@pytest.fixture(scope="session")
def pg_engine(alembic_config: Config) -> Iterator[Engine]:
    """Engine on a migrated DB; skips when not opted in or unreachable."""
    global _unreachable
    url = _test_url()
    if _unreachable is not None:
        pytest.skip(_unreachable)
    engine = create_engine(url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # environment dependent
        engine.dispose()
        _unreachable = f"PostgreSQL not available for integration test: {exc}"
        pytest.skip(_unreachable)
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
