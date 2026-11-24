"""features: a focus note on PRs and on change sets, and the change set's overview

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-23 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | Sequence[str] | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("pull_requests", schema=None) as batch_op:
        batch_op.add_column(sa.Column("review_note", sa.Text(), server_default="", nullable=False))
    with op.batch_alter_table("pr_groups", schema=None) as batch_op:
        batch_op.add_column(sa.Column("note", sa.Text(), server_default="", nullable=False))
        batch_op.add_column(sa.Column("overview", sa.JSON(), server_default="{}", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("pr_groups", schema=None) as batch_op:
        batch_op.drop_column("overview")
        batch_op.drop_column("note")
    with op.batch_alter_table("pull_requests", schema=None) as batch_op:
        batch_op.drop_column("review_note")
