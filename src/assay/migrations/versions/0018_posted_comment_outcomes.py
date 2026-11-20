"""posted_comments: reply count and when the outcome was last read

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-19 22:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from assay.db.types import UTCDateTime

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("posted_comments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("replies", sa.Integer(), server_default="0", nullable=False))
        batch_op.add_column(sa.Column("outcome_checked_at", UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("posted_comments", schema=None) as batch_op:
        batch_op.drop_column("outcome_checked_at")
        batch_op.drop_column("replies")
