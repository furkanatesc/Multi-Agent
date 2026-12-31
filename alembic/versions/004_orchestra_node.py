"""Orchestra P2 node: agent sessions, node capabilities, contract row_version

Revision ID: 004_orchestra_node
Revises: 003_orchestra
Create Date: 2026-12-26

Mirrors ``src/orchestra/adapters/postgres/models.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "004_orchestra_node"
down_revision: Union[str, None] = "003_orchestra"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")
_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column(
        "orchestra_nodes",
        sa.Column("capabilities", _JSON, nullable=False, server_default="[]"),
    )
    op.add_column(
        "orchestra_contracts",
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "orchestra_agent_sessions",
        sa.Column(
            "service",
            sa.String(128),
            sa.ForeignKey("orchestra_services.name"),
            nullable=False,
        ),
        sa.Column("node", sa.String(128), nullable=False),
        sa.Column("runtime", sa.String(64), nullable=False),
        sa.Column("session_ref", sa.Text(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        # '' = the service's current session; a request id = that
        # request's resume ref (one pending approval per request)
        sa.Column("request_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("started_at", _TS, nullable=False),
        sa.Column("last_used_at", _TS, nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("service", "request_id"),
    )


def downgrade() -> None:
    op.drop_table("orchestra_agent_sessions")
    op.drop_column("orchestra_contracts", "row_version")
    op.drop_column("orchestra_nodes", "capabilities")
