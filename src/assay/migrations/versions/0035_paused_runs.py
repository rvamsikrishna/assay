"""analyses paused by the usage limit, and jobs that wait for a time

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-01 10:00:00.000000

An analysis stopped by the plan's usage limit (through the user's Claude Code) is paused and its
job queued again for after the reset. `jobs.not_before` holds that time; jobs from before have
none (NULL), so they can be taken at once. A paused run is still active, so the index that lets
a PR have one active run at a time now counts it too.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from assay.db.types import UTCDateTime

revision: str = "0035"
down_revision: str | Sequence[str] | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_analysis_runs_one_active"
_ACTIVE = "status IN ('queued', 'running', 'waiting', 'paused')"
_ACTIVE_BEFORE = "status IN ('queued', 'running', 'waiting')"


def upgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("not_before", UTCDateTime(), nullable=True))
    op.drop_index(_INDEX, table_name="analysis_runs")
    op.create_index(_INDEX, "analysis_runs", ["pr_id"], unique=True, sqlite_where=sa.text(_ACTIVE))


def downgrade() -> None:
    # Paused runs would not be carried on by the older version: they fail instead.
    op.execute(
        "UPDATE analysis_runs SET status = 'failed', "
        "error = 'paused by the usage limit; analyse it again' WHERE status = 'paused'"
    )
    op.drop_index(_INDEX, table_name="analysis_runs")
    op.create_index(
        _INDEX, "analysis_runs", ["pr_id"], unique=True, sqlite_where=sa.text(_ACTIVE_BEFORE)
    )
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_column("not_before")
