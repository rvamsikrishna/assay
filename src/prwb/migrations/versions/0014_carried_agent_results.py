"""agent_runs: results carried from an earlier run on re-analysis

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-19 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("carried_from_run_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("files_carried", sa.JSON(), server_default="[]", nullable=False)
        )
        batch_op.create_foreign_key(
            "fk_agent_runs_carried_from_run_id_analysis_runs",
            "analysis_runs",
            ["carried_from_run_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_agent_runs_carried_from_run_id_analysis_runs", type_="foreignkey"
        )
        batch_op.drop_column("files_carried")
        batch_op.drop_column("carried_from_run_id")
