"""orchestra_* tables (Orchestra P1 hub) + pgvector

Revision ID: 003_orchestra
Revises: 002_project_profile
Create Date: 2026-12-22

Mirrors ``src/orchestra/adapters/postgres/models.py``. ``downgrade`` does not
drop the ``vector`` extension (it may be shared).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "003_orchestra"
down_revision: Union[str, None] = "002_project_profile"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EMBED_DIM = 384  # must match HubSettings.EMBED_DIM

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")
_TS = sa.DateTime(timezone=True)

TABLES_REVERSE_FK_ORDER = (
    "orchestra_memory",
    "orchestra_usage",
    "orchestra_decisions",
    "orchestra_contracts",
    "orchestra_trace",
    "orchestra_queue",
    "orchestra_approvals",
    "orchestra_replies",
    "orchestra_requests",
    "orchestra_services",
    "orchestra_nodes",
)


def _sv() -> sa.Column[int]:
    return sa.Column("schema_version", sa.Integer(), nullable=False)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "orchestra_nodes",
        sa.Column("name", sa.String(128), primary_key=True),
        sa.Column("os", sa.String(64), nullable=False),
        sa.Column("billing", sa.String(32), nullable=False),
        sa.Column("last_heartbeat", _TS, nullable=True),
        _sv(),
    )
    op.create_table(
        "orchestra_services",
        sa.Column("name", sa.String(128), primary_key=True),
        sa.Column(
            "node",
            sa.String(128),
            sa.ForeignKey("orchestra_nodes.name"),
            nullable=False,
        ),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("docs", _JSON, nullable=False),
        sa.Column("policy", sa.String(32), nullable=False),
        sa.Column("memory", sa.String(32), nullable=False),
        sa.Column("tags", _JSON, nullable=False),
        _sv(),
    )
    op.create_table(
        "orchestra_requests",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("idempotency_key", sa.String(256), nullable=False),
        sa.Column("from_service", sa.String(128), nullable=False),
        sa.Column("to_service", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("policy_snapshot", sa.String(32), nullable=False),
        sa.Column("conversation_id", sa.String(64), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.Column("parent_id", sa.String(64), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("deadline", _TS, nullable=True),
        sa.Column("plan", _JSON, nullable=True),
        sa.Column("approved_actions", _JSON, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        _sv(),
        sa.UniqueConstraint(
            "from_service", "idempotency_key", name="uq_orchestra_requests_idem"
        ),
    )
    op.create_index("ix_orchestra_requests_status", "orchestra_requests", ["status"])
    op.create_index(
        "ix_orchestra_requests_conversation_id",
        "orchestra_requests",
        ["conversation_id"],
    )
    op.create_index(
        "ix_orchestra_requests_to_service", "orchestra_requests", ["to_service"]
    )
    op.create_index(
        "ix_orchestra_requests_created_at", "orchestra_requests", ["created_at"]
    )
    op.create_table(
        "orchestra_replies",
        sa.Column(
            "request_id",
            sa.String(64),
            sa.ForeignKey("orchestra_requests.id"),
            primary_key=True,
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("usage", _JSON, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("delivered_ref", sa.Text(), nullable=False),
        _sv(),
    )
    op.create_table(
        "orchestra_approvals",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("subject_id", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(32), nullable=False),
        sa.Column("verdict", sa.String(32), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("operator", sa.String(128), nullable=False),
        sa.Column("decided_at", _TS, nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=True),
        _sv(),
    )
    op.create_index(
        "ix_orchestra_approvals_subject_id", "orchestra_approvals", ["subject_id"]
    )
    op.create_table(
        "orchestra_queue",
        sa.Column("req_id", sa.String(64), primary_key=True),
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("node", sa.String(128), nullable=False),
        sa.Column("enqueued_at", _TS, nullable=False),
        sa.Column("claimed_at", _TS, nullable=True),
        sa.Column("lease_until", _TS, nullable=True),
    )
    op.create_index(
        "ix_orchestra_queue_node_seq",
        "orchestra_queue",
        ["node", "seq"],
    )
    op.create_table(
        "orchestra_trace",
        sa.Column(
            "seq",
            sa.BigInteger(),
            sa.Identity(start=0, minvalue=0),
            primary_key=True,
        ),
        sa.Column("ts", _TS, nullable=False),
        sa.Column("type", sa.String(128), nullable=False),
        sa.Column("subject_ids", JSONB(), nullable=False),
        sa.Column("payload", _JSON, nullable=False),
        sa.Column("usage", _JSON, nullable=True),
        _sv(),
    )
    op.create_index(
        "ix_orchestra_trace_subject_ids",
        "orchestra_trace",
        ["subject_ids"],
        postgresql_using="gin",
    )
    op.create_table(
        "orchestra_contracts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("parties", _JSON, nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("endorsed_by", _JSON, nullable=False),
        sa.Column("source_request_ids", _JSON, nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        _sv(),
    )
    op.create_table(
        "orchestra_decisions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("scope", sa.String(256), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        _sv(),
    )
    op.create_table(
        "orchestra_usage",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("service", sa.String(128), nullable=False),
        sa.Column("at", _TS, nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cache_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
    )
    op.create_index(
        "ix_orchestra_usage_service_day", "orchestra_usage", ["service", "day"]
    )
    op.create_table(
        "orchestra_memory",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("service", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("source_ref", sa.String(512), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(EMBED_DIM), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        _sv(),
        sa.UniqueConstraint(
            "service",
            "kind",
            "source_ref",
            "chunk_index",
            name="uq_orchestra_memory_chunk",
        ),
    )
    op.create_index(
        "ix_orchestra_memory_embedding",
        "orchestra_memory",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    """Drop the orchestra tables (reverse FK order); keep the vector extension."""
    for table in TABLES_REVERSE_FK_ORDER:
        op.drop_table(table)
