"""draft_comments: why a draft became outdated

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-19 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("draft_comments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("outdated_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("draft_comments", schema=None) as batch_op:
        batch_op.drop_column("outdated_reason")
