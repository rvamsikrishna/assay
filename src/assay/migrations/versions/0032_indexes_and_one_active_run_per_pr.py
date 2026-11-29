"""indexes on hot foreign keys, and at most one active analysis per PR

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-29 17:09:55.925566

SQLite does not index foreign keys on its own, so lookups such as a run's model calls or a PR's
latest run scanned whole tables, which grow with every call and run.

The partial unique index keeps two requests at once (the update poller and a click) from both
queueing a run for the same PR. A PR that already has more than one active run keeps its newest;
the older ones fail, as they would never have been resumed.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | Sequence[str] | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE = "status IN ('queued', 'running', 'waiting')"

_INDEXES: list[tuple[str, str, list[str]]] = [
    ("ix_agent_runs_run", "agent_runs", ["run_id"]),
    ("ix_analysis_runs_pr", "analysis_runs", ["pr_id", "status", "id"]),
    ("ix_chat_messages_conversation", "chat_messages", ["conversation_id"]),
    ("ix_comment_replies_comment", "comment_replies", ["posted_comment_id"]),
    ("ix_conversations_pr", "conversations", ["pr_id"]),
    ("ix_draft_comments_pr", "draft_comments", ["pr_id", "snapshot_id"]),
    ("ix_llm_calls_agent_run", "llm_calls", ["agent_run_id"]),
    ("ix_llm_calls_run", "llm_calls", ["run_id"]),
    ("ix_posted_comments_review", "posted_comments", ["posted_review_id"]),
    ("ix_posted_reviews_pr", "posted_reviews", ["pr_id"]),
    ("ix_raw_findings_agent_run", "raw_findings", ["agent_run_id"]),
]


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns, unique=False)
    op.execute(
        f"""
        UPDATE analysis_runs
        SET status = 'failed',
            error = 'replaced by a newer analysis of the same PR',
            finished_at = CURRENT_TIMESTAMP
        WHERE {_ACTIVE}
          AND id < (
            SELECT MAX(newer.id) FROM analysis_runs AS newer
            WHERE newer.pr_id = analysis_runs.pr_id AND newer.{_ACTIVE}
          )
        """  # noqa: S608 - fixed text, no input
    )
    op.create_index(
        "uq_analysis_runs_one_active",
        "analysis_runs",
        ["pr_id"],
        unique=True,
        sqlite_where=sa.text(_ACTIVE),
    )


def downgrade() -> None:
    op.drop_index("uq_analysis_runs_one_active", table_name="analysis_runs")
    for name, table, _columns in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
