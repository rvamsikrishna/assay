"""What the model calls cost: overall, per PR, per agent, per kind of call and per model.

Every call is logged in llm_calls with its cost. Calls made for an analysis carry its run, so
they belong to its PR; chat answers are attributed through their conversation's messages, and
prompt trials through the trial record.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from assay.db.models import (
    AgentRun,
    AgentTrial,
    AnalysisRun,
    ChatMessage,
    Conversation,
    LlmCall,
    PullRequest,
)
from assay.db.types import utcnow

DAYS_SHOWN = 30
PRS_SHOWN = 50

# The four token counts every call logs, as they appear in the report.
_TOKEN_COLUMNS = {
    "input": LlmCall.input_tokens,
    "output": LlmCall.output_tokens,
    "cache_read": LlmCall.cache_read_tokens,
    "cache_write": LlmCall.cache_write_tokens,
}

# Purposes as a person reads them; review:<agent> and trial:<agent> are grouped.
_PURPOSES = {
    "triage": "Triage",
    "plan": "Review plans",
    "review": "Specialist reviews",
    "explain": "Explanations",
    "diagram": "Flow diagrams",
    "merge": "Merging findings",
    "recheck": "Re-checks after new commits",
    "relocate": "Anchor recovery",
    "connection_test": "Connection tests",
    "verify": "Verification",
    "verdict_reason": "Verdict sentences",
    "write_review": "Review drafts",
    "chat": "Chat",
    "trial": "Prompt trials",
    "bench_judge": "Benchmark judging",
}


def purpose_label(purpose: str) -> str:
    return _PURPOSES.get(purpose.split(":", 1)[0], purpose)


def _total(session: Session, since: datetime | None = None) -> float:
    query = select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
    if since is not None:
        query = query.where(LlmCall.created_at >= since)
    return round(float(session.scalar(query) or 0.0), 4)


def _per_pr(session: Session) -> list[dict[str, Any]]:
    analysis: dict[int, float] = {}
    analysis_tokens: dict[int, int] = {}
    for pr_id, cost, tokens in session.execute(
        select(
            AnalysisRun.pr_id,
            func.sum(LlmCall.cost_usd),
            func.sum(
                LlmCall.input_tokens
                + LlmCall.output_tokens
                + LlmCall.cache_read_tokens
                + LlmCall.cache_write_tokens
            ),
        )
        .join(LlmCall, LlmCall.run_id == AnalysisRun.id)
        .group_by(AnalysisRun.pr_id)
    ):
        analysis[pr_id] = float(cost or 0.0)
        analysis_tokens[pr_id] = int(tokens or 0)
    runs = {
        row[0]: int(row[1])
        for row in session.execute(
            select(AnalysisRun.pr_id, func.count(AnalysisRun.id)).group_by(AnalysisRun.pr_id)
        )
    }
    chat = {
        row[0]: float(row[1] or 0.0)
        for row in session.execute(
            select(Conversation.pr_id, func.sum(ChatMessage.cost_usd))
            .join(ChatMessage, ChatMessage.conversation_id == Conversation.id)
            .group_by(Conversation.pr_id)
        )
    }
    trials = {
        row[0]: float(row[1] or 0.0)
        for row in session.execute(
            select(AgentTrial.pr_id, func.sum(AgentTrial.cost_usd)).group_by(AgentTrial.pr_id)
        )
    }
    rows: list[dict[str, Any]] = []
    for pr in session.scalars(select(PullRequest)):
        parts = {
            "analyses": analysis.get(pr.id, 0.0),
            "chat": chat.get(pr.id, 0.0),
            "trials": trials.get(pr.id, 0.0),
        }
        total = sum(parts.values())
        if total <= 0:
            continue
        rows.append(
            {
                "pr_id": pr.id,
                "label": f"{pr.repo.full_name}#{pr.number}",
                "title": pr.title,
                "runs": runs.get(pr.id, 0),
                **{key: round(value, 4) for key, value in parts.items()},
                # Chat and trial calls are not tied to a run, so only analyses have tokens here.
                "analysis_tokens": analysis_tokens.get(pr.id, 0),
                "total": round(total, 4),
            }
        )
    rows.sort(key=lambda r: -r["total"])
    return rows[:PRS_SHOWN]


def _per_agent(session: Session) -> list[dict[str, Any]]:
    runs: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for slug, cost in session.execute(select(AgentRun.agent_slug, AgentRun.cost_usd)):
        runs[slug] += float(cost or 0.0)
        counts[slug] += 1 if cost else 0
    trials: dict[str, float] = defaultdict(float)
    for slug, cost in session.execute(select(AgentTrial.agent_slug, AgentTrial.cost_usd)):
        trials[slug] += float(cost or 0.0)
    slugs = sorted(
        (s for s in set(runs) | set(trials) if runs[s] + trials[s] > 0),
        key=lambda s: -(runs[s] + trials[s]),
    )
    return [
        {
            "agent": slug,
            "runs": counts[slug],
            "reviews": round(runs[slug], 4),
            "trials": round(trials[slug], 4),
            "average": round(runs[slug] / counts[slug], 4) if counts[slug] else None,
            "total": round(runs[slug] + trials[slug], 4),
        }
        for slug in slugs
    ]


def _grouped(session: Session, key: Any) -> dict[str, dict[str, float]]:  # noqa: ANN401 - a column
    out: dict[str, dict[str, float]] = {}
    for name, cost, calls, *tokens in session.execute(
        select(
            key,
            func.sum(LlmCall.cost_usd),
            func.count(LlmCall.id),
            *(func.sum(column) for column in _TOKEN_COLUMNS.values()),
        ).group_by(key)
    ):
        out[str(name)] = {
            "cost": float(cost or 0.0),
            "calls": int(calls),
            **{field: int(n or 0) for field, n in zip(_TOKEN_COLUMNS, tokens, strict=True)},
        }
    return out


def _row(values: dict[str, float]) -> dict[str, Any]:
    """A purpose's or model's cost, calls and tokens as the report shows them."""
    tokens = {field: int(values.get(field, 0)) for field in _TOKEN_COLUMNS}
    return {
        "cost": round(values["cost"], 4),
        "calls": int(values["calls"]),
        "tokens": {**tokens, "total": sum(tokens.values())},
    }


def cost_report(session: Session, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)

    purposes: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for purpose, values in _grouped(session, LlmCall.purpose).items():
        entry = purposes[purpose_label(purpose)]
        for field, value in values.items():
            entry[field] += value

    first_day = today - timedelta(days=DAYS_SHOWN - 1)
    daily: dict[str, float] = {
        (first_day + timedelta(days=n)).date().isoformat(): 0.0 for n in range(DAYS_SHOWN)
    }
    for created, cost in session.execute(
        select(LlmCall.created_at, LlmCall.cost_usd).where(LlmCall.created_at >= first_day)
    ):
        day = created.date().isoformat()
        if day in daily:
            daily[day] += float(cost or 0.0)

    return {
        "totals": {
            "today": _total(session, today),
            "last_7_days": _total(session, now - timedelta(days=7)),
            "last_30_days": _total(session, now - timedelta(days=30)),
            "all_time": _total(session),
        },
        "by_purpose": sorted(
            ({"purpose": name, **_row(v)} for name, v in purposes.items()),
            key=lambda r: -r["cost"],
        ),
        # Calls through the user's Claude Code are Claude Code's estimate of plan usage.
        "by_source": {
            name: {"cost": round(v["cost"], 4), "calls": int(v["calls"])}
            for name, v in _grouped(session, LlmCall.source).items()
        },
        "by_model": sorted(
            ({"model": name, **_row(v)} for name, v in _grouped(session, LlmCall.model).items()),
            key=lambda r: -r["cost"],
        ),
        "by_agent": _per_agent(session),
        "by_pr": _per_pr(session),
        "daily": [{"day": day, "cost": round(cost, 4)} for day, cost in daily.items()],
    }
