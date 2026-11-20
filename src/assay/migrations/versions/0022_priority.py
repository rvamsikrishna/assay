"""pull_requests: your priority and the day you mean to review by

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-20 16:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("pull_requests", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "priority",
                sa.Enum(
                    "urgent",
                    "high",
                    "normal",
                    "low",
                    name="priority",
                    native_enum=False,
                    length=32,
                ),
                nullable=False,
                server_default="normal",
            )
        )
        batch_op.add_column(sa.Column("due_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("pull_requests", schema=None) as batch_op:
        batch_op.drop_column("due_on")
        batch_op.drop_column("priority")
