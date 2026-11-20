"""pull_requests: change tracking (remote head, last check, what changed)

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-19 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from assay.db.types import UTCDateTime

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("pull_requests", schema=None) as batch_op:
        batch_op.add_column(sa.Column("remote_head_sha", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("checked_at", UTCDateTime(), nullable=True))
        batch_op.add_column(sa.Column("check_error", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("update_info", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("pull_requests", schema=None) as batch_op:
        batch_op.drop_column("update_info")
        batch_op.drop_column("check_error")
        batch_op.drop_column("checked_at")
        batch_op.drop_column("remote_head_sha")
