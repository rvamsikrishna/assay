""" "Try on a past PR" (PLAN.md section 4, "Editing prompts").

Before saving an edited prompt, run the agent with it on a PR already assessed and see which of
its findings appear, disappear or change. The trial reuses the assessment's snapshot and context
pack, makes one model call, and runs the anchor check, but not merging or verification: it
compares what this one agent says, before and after the edit.

The "before" side is the agent's own output in that assessment (raw findings, kept for audit),
anchored again the same way, so both sides are compared on equal terms.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.agent_registry import (
    AgentConfig,
    AgentError,
    agent_at_version,
    check_prompt,
    get_agent,
)
from assay.analysis.context_pack import ContextPack
from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AgentTrial,
    AnalysisRun,
    AnchorStatus,
    Finding,
    Job,
    PrSnapshot,
    RawFinding,
)
from assay.db.types import utcnow
from assay.git.mirror import Mirror
from assay.llm.gateway import LlmError
from assay.pipeline.analysis import anchor_agent_findings
from assay.pipeline.common import (
    LineReader,
    PipelineError,
    SnapshotView,
    context_pack_for,
    latest_run,
    load_snapshot_view,
    local_mirror,
)
from assay.pipeline.specialists import agent_request, extra_context_for, run_pr_agent
from assay.pragent import PR_AGENT_SLUG, PrAgentError
from assay.review.schema import ReviewOutput
from assay.services import Services

TRIAL_JOB = "agent_trial"
_COMPARED = ("severity", "category", "title")


class TrialError(ValueError):
    """A trial that cannot start; the message is shown to the user."""


def start_trial(session: Session, slug: str, pr_id: int, prompt: str) -> AgentTrial:
    agent = get_agent(session, slug)
    if agent is None:
        raise TrialError("agent not found")
    try:
        text = check_prompt(prompt)
    except AgentError as exc:
        raise TrialError(str(exc)) from exc
    run = latest_run(session, pr_id, done_only=True)
    if run is None or run.snapshot_id is None:
        raise TrialError("That PR has no finished assessment to compare with.")
    trial = AgentTrial(agent_slug=slug, pr_id=pr_id, run_id=run.id, prompt=text)
    session.add(trial)
    session.flush()
    session.add(Job(type=TRIAL_JOB, payload={"trial_id": trial.id}))
    session.flush()
    return trial


def item(finding: Finding) -> dict[str, Any]:
    """A finding as the comparison shows it."""
    return {
        "title": finding.title,
        "category": finding.category,
        "severity": finding.severity.value,
        "path": finding.path,
        "side": finding.side.value if finding.side else None,
        "start_line": finding.start_line,
        "end_line": finding.end_line,
        "anchored": finding.anchor_status is not AnchorStatus.UNANCHORED,
        "why_it_matters": finding.why_it_matters,
        "fingerprint": finding.fingerprint,
    }


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if (a["path"], a["side"], a["category"]) != (b["path"], b["side"], b["category"]):
        return False
    if None in (a["start_line"], a["end_line"], b["start_line"], b["end_line"]):
        return False
    return bool(a["start_line"] <= b["end_line"] and b["start_line"] <= a["end_line"])


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """Pair findings by the code they quote, then by overlapping lines under the same heading."""
    left = list(before)
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    appeared: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    for new in after:
        match = next((old for old in left if old["fingerprint"] == new["fingerprint"]), None)
        if match is None:
            unmatched.append(new)
        else:
            left.remove(match)
            pairs.append((match, new))
    for new in unmatched:
        match = next((old for old in left if _overlap(old, new)), None)
        if match is None:
            appeared.append(new)
        else:
            left.remove(match)
            pairs.append((match, new))

    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    for old, new in pairs:
        differences = [
            f"{key}: {old[key]} → {new[key]}" for key in _COMPARED if old[key] != new[key]
        ]
        if differences:
            changed.append({"before": old, "after": new, "differences": differences})
        else:
            unchanged.append(new)
    return {"appeared": appeared, "disappeared": left, "changed": changed, "unchanged": unchanged}


def _finish(services: Services, trial_id: int, **fields: Any) -> None:  # noqa: ANN401 - columns
    with session_scope(services.sessions) as session:
        trial = session.get(AgentTrial, trial_id)
        if trial is not None:
            for name, value in fields.items():
                setattr(trial, name, value)
            trial.finished_at = utcnow()
    services.events.bump()


def run_trial(services: Services, trial_id: int) -> None:
    with session_scope(services.sessions) as session:
        trial = session.get(AgentTrial, trial_id)
        if trial is None:
            raise PipelineError(f"trial {trial_id} not found")
        if trial.status in ("done", "failed"):
            return
        trial.status = "running"
        slug, prompt, run_id = trial.agent_slug, trial.prompt, trial.run_id
        agent = get_agent(session, slug)
        config = agent_at_version(session, slug, agent.current_version) if agent else None
        baseline = session.scalar(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == slug)
        )
        ran = baseline is not None and baseline.status in (
            AgentRunStatus.DONE,
            AgentRunStatus.PARTIAL,
        )
        before_raw = (
            list(
                session.scalars(
                    select(RawFinding.payload)
                    .where(RawFinding.agent_run_id == baseline.id)
                    .order_by(RawFinding.id)
                )
            )
            if baseline is not None
            else []
        )
        baseline_version = baseline.agent_version if baseline is not None and ran else None
        run = session.get(AnalysisRun, run_id)
        snapshot_id = run.snapshot_id if run is not None else None
        if snapshot_id is None:
            raise PipelineError("the assessment has no snapshot")
        view = load_snapshot_view(session, snapshot_id)
        snapshot = session.get(PrSnapshot, snapshot_id)
        signals = dict(snapshot.signals) if snapshot is not None else {}
    services.events.bump()

    if config is None:
        _finish(services, trial_id, status="failed", error="the agent no longer exists")
        return
    config = dataclasses.replace(config, prompt=prompt)
    pack = context_pack_for(services, view)
    mirror = local_mirror(services, view)
    if slug == PR_AGENT_SLUG:
        answer = _pr_agent_findings(services, config, view, pack.files_included)
    else:
        answer = _model_findings(services, config, pack, mirror, view, signals)
    if answer.error is not None:
        _finish(services, trial_id, status="failed", error=answer.error, cost_usd=answer.cost)
        return

    read_lines = LineReader(mirror, view)
    source = {"agent": slug}
    before, _ = anchor_agent_findings(view, before_raw, read_lines, source)
    after, dropped = anchor_agent_findings(view, answer.findings, read_lines, source)
    outcome = compare([item(f) for f in before], [item(f) for f in after])
    _finish(
        services,
        trial_id,
        status="done",
        cost_usd=answer.cost,
        result={
            **outcome,
            "baseline_ran": ran,
            "baseline_version": baseline_version,
            "dropped": dropped,
        },
    )


@dataclasses.dataclass(frozen=True)
class _Answer:
    """What the trial's agent returned, what it cost, and why it failed if it did."""

    findings: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    cost: float = 0.0
    error: str | None = None


def _model_findings(
    services: Services,
    config: AgentConfig,
    pack: ContextPack,
    mirror: Mirror,
    view: SnapshotView,
    signals: dict[str, Any],
) -> _Answer:
    request = agent_request(
        services,
        config,
        pack,
        extra_context_for(services, config, mirror, view, signals),
        run_id=None,
        purpose=f"trial:{config.slug}",
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        return _Answer(error=str(exc))
    if result.refused or result.data is None:
        return _Answer(cost=result.cost_usd, error="the model declined")
    try:
        output = ReviewOutput.model_validate(result.data)
    except ValidationError:
        return _Answer(cost=result.cost_usd, error="the response did not match the schema")
    return _Answer(output.findings, result.cost_usd)


def _pr_agent_findings(
    services: Services, config: AgentConfig, view: SnapshotView, included: list[str]
) -> _Answer:
    try:
        result, cost, _model = run_pr_agent(services, config, view, included)
    except PrAgentError as exc:
        return _Answer(error=str(exc))
    return _Answer(result.findings, cost)
