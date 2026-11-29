"""why a finding was dismissed

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-29 19:00:00.000000

A dismissal can say why: wrong, not worth raising, a duplicate, or style. It is the cheapest
signal of what to flag less. Findings dismissed before this have no reason (empty).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | Sequence[str] | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("findings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("dismiss_reason", sa.String(length=32), server_default="", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("findings", schema=None) as batch_op:
        batch_op.drop_column("dismiss_reason")
