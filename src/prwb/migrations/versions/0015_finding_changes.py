"""findings: fingerprints folded in by merging, and the change since the previous run

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-19 16:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("findings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("fingerprints", sa.JSON(), server_default="[]", nullable=False)
        )
        batch_op.add_column(sa.Column("change", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("change_reason", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("previous_finding_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_findings_previous_finding_id_findings",
            "findings",
            ["previous_finding_id"],
            ["id"],
        )
    # Findings from before this migration carry their own fingerprint only.
    op.execute("UPDATE findings SET fingerprints = json_array(fingerprint)")


def downgrade() -> None:
    with op.batch_alter_table("findings", schema=None) as batch_op:
        batch_op.drop_constraint("fk_findings_previous_finding_id_findings", type_="foreignkey")
        batch_op.drop_column("previous_finding_id")
        batch_op.drop_column("change_reason")
        batch_op.drop_column("change")
        batch_op.drop_column("fingerprints")
