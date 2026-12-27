"""SQLAlchemy models for the ``orchestra_*`` tables (Orchestra P1 hub).

They live on the shared :data:`src.db.models.Base`. Migrations ``003_orchestra``
and ``004_orchestra_node`` mirror this schema by hand; keep them in sync. Every
timestamp is timezone-aware UTC and every stored record carries ``schema_version``.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.models import Base, JsonType

EMBED_DIM = 384  # must match HubSettings.EMBED_DIM and migration 003_orchestra

_TS = DateTime(timezone=True)
# Vector on Postgres; JSON elsewhere so SQLite ``create_all`` unit tests still work.
_VECTOR = Vector(EMBED_DIM).with_variant(JSON(), "sqlite")


class NodeRow(Base):
    __tablename__ = "orchestra_nodes"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    os: Mapped[str] = mapped_column(String(64), nullable=False)
    billing: Mapped[str] = mapped_column(String(32), nullable=False)
    last_heartbeat: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    capabilities: Mapped[list[Any]] = mapped_column(
        JsonType, nullable=False, default=list, server_default="[]"
    )
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ServiceRow(Base):
    __tablename__ = "orchestra_services"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    node: Mapped[str] = mapped_column(
        String(128), ForeignKey("orchestra_nodes.name"), nullable=False
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    docs: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    policy: Mapped[str] = mapped_column(String(32), nullable=False)
    memory: Mapped[str] = mapped_column(String(32), nullable=False)
    tags: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class RequestRow(Base):
    __tablename__ = "orchestra_requests"
    __table_args__ = (
        UniqueConstraint(
            "from_service", "idempotency_key", name="uq_orchestra_requests_idem"
        ),
        Index("ix_orchestra_requests_status", "status"),
        Index("ix_orchestra_requests_conversation_id", "conversation_id"),
        Index("ix_orchestra_requests_to_service", "to_service"),
        Index("ix_orchestra_requests_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(256), nullable=False)
    from_service: Mapped[str] = mapped_column(String(128), nullable=False)
    to_service: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    conversation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    parent_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deadline: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    plan: Mapped[Optional[dict[str, Any]]] = mapped_column(JsonType, nullable=True)
    approved_actions: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ReplyRow(Base):
    __tablename__ = "orchestra_replies"

    request_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("orchestra_requests.id"), primary_key=True
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    delivered_ref: Mapped[str] = mapped_column(Text, nullable=False, default="")
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ApprovalRow(Base):
    __tablename__ = "orchestra_approvals"
    __table_args__ = (Index("ix_orchestra_approvals_subject_id", "subject_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(32), nullable=False)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    operator: Mapped[str] = mapped_column(String(128), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    step_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class QueueRow(Base):
    __tablename__ = "orchestra_queue"
    __table_args__ = (Index("ix_orchestra_queue_node_seq", "node", "seq"),)

    req_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Exact FIFO key: strictly increasing per enqueue, unlike any timestamp.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False)
    node: Mapped[str] = mapped_column(String(128), nullable=False)
    enqueued_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)


class TraceRow(Base):
    __tablename__ = "orchestra_trace"
    __table_args__ = (
        Index(
            "ix_orchestra_trace_subject_ids",
            "subject_ids",
            postgresql_using="gin",
        ),
    )

    seq: Mapped[int] = mapped_column(
        BigInteger,
        Identity(start=0, minvalue=0),
        primary_key=True,
    )
    ts: Mapped[datetime] = mapped_column(_TS, nullable=False)
    type: Mapped[str] = mapped_column(String(128), nullable=False)
    # JSONB on Postgres (JsonType variant), which the GIN index needs.
    subject_ids: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    usage: Mapped[Optional[dict[str, Any]]] = mapped_column(JsonType, nullable=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ContractRow(Base):
    __tablename__ = "orchestra_contracts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    parties: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    endorsed_by: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    source_request_ids: Mapped[list[Any]] = mapped_column(JsonType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    # Optimistic-concurrency counter, bumped by every update_contract.
    row_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DecisionRow(Base):
    __tablename__ = "orchestra_decisions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(256), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class UsageRow(Base):
    __tablename__ = "orchestra_usage"
    __table_args__ = (Index("ix_orchestra_usage_service_day", "service", "day"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    service: Mapped[str] = mapped_column(String(128), nullable=False)
    at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)  # UTC day of ``at``
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cache_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="")


class AgentSessionRow(Base):
    """One row per (service, request_id); ``''`` is "no request" (the
    service's current session), a request id holds that request's resume ref."""

    __tablename__ = "orchestra_agent_sessions"

    service: Mapped[str] = mapped_column(
        String(128), ForeignKey("orchestra_services.name"), primary_key=True
    )
    node: Mapped[str] = mapped_column(String(128), nullable=False)
    runtime: Mapped[str] = mapped_column(String(64), nullable=False)
    session_ref: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default="", server_default=""
    )
    started_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    last_used_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class MemoryRow(Base):
    __tablename__ = "orchestra_memory"
    __table_args__ = (
        UniqueConstraint(
            "service",
            "kind",
            "source_ref",
            "chunk_index",
            name="uq_orchestra_memory_chunk",
        ),
        Index(
            "ix_orchestra_memory_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any] = mapped_column(_VECTOR, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
