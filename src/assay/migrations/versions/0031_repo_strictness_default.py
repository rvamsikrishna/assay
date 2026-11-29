"""review defaults: a repository's strictness may be left to the default

Revision ID: 0031
Revises: 0030
Create Date: 2026-11-29 12:00:00.000000

Until now every repository started as "strict", so a stored "strict" cannot be told apart from
one never chosen. Both become "not set", which follows the default (Strict unless changed), so
no repository's reviews change.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | Sequence[str] | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("repos", schema=None) as batch_op:
        batch_op.alter_column("strictness", existing_type=sa.String(length=32), nullable=True)
    op.execute("UPDATE repos SET strictness = NULL WHERE strictness = 'strict'")


def downgrade() -> None:
    op.execute("UPDATE repos SET strictness = 'strict' WHERE strictness IS NULL")
    with op.batch_alter_table("repos", schema=None) as batch_op:
        batch_op.alter_column("strictness", existing_type=sa.String(length=32), nullable=False)
