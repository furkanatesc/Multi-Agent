"""add projects.profile (target profile: mobile/web/desktop/cli)

Revision ID: 002_project_profile
Revises: 001_initial
Create Date: 2026-10-19

Nullable so existing rows (all mobile) need no backfill.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "002_project_profile"
down_revision: Union[str, None] = "001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the nullable ``projects.profile`` column."""
    op.add_column("projects", sa.Column("profile", sa.String(length=16), nullable=True))


def downgrade() -> None:
    """Drop ``projects.profile``."""
    op.drop_column("projects", "profile")
