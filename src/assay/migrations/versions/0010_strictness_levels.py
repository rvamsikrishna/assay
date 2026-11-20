"""strictness levels

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-18 21:10:02.118342

Repositories carried "normal", which never meant anything; it behaved as showing everything,
which is now the "strict" level.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE repos SET strictness = 'strict' WHERE strictness = 'normal'")


def downgrade() -> None:
    op.execute("UPDATE repos SET strictness = 'normal' WHERE strictness = 'strict'")
