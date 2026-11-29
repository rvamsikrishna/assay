"""does the PR do what it says

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-29 20:00:00.000000

The explanation now also checks each thing the PR's description or linked issue says it does
against the diff, and lists changes neither mentions. Explanations from before have none ({}).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | Sequence[str] | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("explanations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("intent", sa.JSON(), server_default="{}", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("explanations", schema=None) as batch_op:
        batch_op.drop_column("intent")
