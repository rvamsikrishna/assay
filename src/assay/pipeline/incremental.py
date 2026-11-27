"""Re-analysis of only what changed since the last finished analysis (Phase 4, step 2).

At ingest, a run queued as incremental compares its snapshot with the snapshot of the PR's
latest finished run (the baseline). Files whose change in the PR is the same as before keep
that run's results; only the others are reviewed again:

- an agent that finished cleanly at the same prompt version reviews just the changed files,
  and its earlier raw findings in the other files are carried into this run;
- if no reviewable file changed, it is not called at all and everything is carried;
- an agent that finished only part of the PR last time (the spending cap or the usage limit
  stopped some of its groups) keeps what it did review and reviews the changed files plus the
  files it never got to, instead of the whole PR again; a cross-check, which only asks the
  contract agent to compare the PRs again, carries such a result as it is, gaps and all;
- any other agent (new, edited, failed last time, or the contract agent, whose input is the
  other PRs in the change set) runs on the whole PR as usual.

Carried raw findings go through anchoring, merging and verification like new ones, so their
line numbers follow the new head.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.db.models import AgentRun, AgentRunStatus, AnalysisRun, PrSnapshot, RawFinding, RunStatus
from assay.pipeline.feature_context import LINKED_MODE
from assay.updates import changed_paths


@dataclass(frozen=True)
class IncrementalPlan:
    baseline_run_id: int
    # Files (by path in the new diff, or the old diff for dropped ones) to review again.
    changed: list[str]
    # Files in the new diff whose change is the same as at the baseline.
    unchanged: list[str]

    def to_json(self) -> dict[str, Any]:
        return {
            "baseline_run_id": self.baseline_run_id,
            "changed": self.changed,
            "unchanged": self.unchanged,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> IncrementalPlan | None:
        if not data:
            return None
        return cls(
            baseline_run_id=int(data["baseline_run_id"]),
            changed=[str(p) for p in data.get("changed", [])],
            unchanged=[str(p) for p in data.get("unchanged", [])],
        )

    @property
    def review_only(self) -> frozenset[str]:
        return frozenset(self.changed)


def plan_for(session: Session, run: AnalysisRun, snapshot: PrSnapshot) -> IncrementalPlan | None:
    """What to review again, or None for a full analysis.

    Full when there is no finished run to build on, or when it analysed this very diff (asking
    again for the same commits means "look again", after editing instructions, say), except for
    a cross-PR pass (LINKED_MODE): on the same diff it reviews nothing again, so only the
    contract agent, whose input is the other PRs, runs.
    """
    baseline = session.scalar(
        select(AnalysisRun)
        .where(
            AnalysisRun.pr_id == run.pr_id,
            AnalysisRun.id != run.id,
            AnalysisRun.status == RunStatus.DONE,
            AnalysisRun.snapshot_id.is_not(None),
        )
        .order_by(AnalysisRun.id.desc())
        .limit(1)
    )
    if baseline is None:
        return None
    if baseline.snapshot_id == snapshot.id:
        if run.config.get("mode") != LINKED_MODE:
            return None
        paths = [str(f.get("new_path") or f.get("old_path")) for f in snapshot.files]
        return IncrementalPlan(baseline_run_id=baseline.id, changed=[], unchanged=paths)
    before = session.get(PrSnapshot, baseline.snapshot_id)
    if before is None:  # pragma: no cover - foreign key
        return None
    changed = changed_paths(list(before.files), list(snapshot.files))
    paths = [str(f.get("new_path") or f.get("old_path")) for f in snapshot.files]
    return IncrementalPlan(
        baseline_run_id=baseline.id,
        changed=changed,
        unchanged=[p for p in paths if p not in set(changed)],
    )


def record_changes(session: Session, run: AnalysisRun, snapshot: PrSnapshot) -> None:
    """What changed since the last finished run, in the run's config.

    Findings are tracked against it in every run ("changes"); a run queued as incremental
    also reviews only those files again ("incremental").
    """
    changes = plan_for(session, run, snapshot)
    mode = run.config.get("mode")
    incremental = changes if mode in ("incremental", LINKED_MODE) else None
    if incremental is not None and mode == LINKED_MODE and not incremental.changed:
        run.kind = LINKED_MODE
    else:
        run.kind = "re-analysis" if incremental is not None else "assessment"
    run.config = {
        **run.config,
        "changes": changes.to_json() if changes else None,
        "incremental": incremental.to_json() if incremental else None,
    }


def reused_baseline(config: dict[str, Any]) -> int | None:
    """The run whose explanation and diagram a cross-check keeps: the diff is the same, so
    they would be written again from the same input. None for any other run."""
    plan = IncrementalPlan.from_json(config.get("incremental"))
    if config.get("mode") != LINKED_MODE or plan is None or plan.changed:
        return None
    return plan.baseline_run_id


@dataclass(frozen=True)
class EarlierResult:
    """An agent's result in the baseline run, to build on: clean, or partial (`complete` is
    False), when the files it did not review are left out of `files_examined`."""

    agent_run_id: int
    run_id: int
    version: int
    files_examined: list[str]
    categories_checked: list[str] | None
    payloads: list[dict[str, Any]]
    complete: bool = True
    # Why a partial result is partial, and the files it did not review with the reasons.
    error: str | None = None
    files_skipped: list[dict[str, str]] = field(default_factory=list)

    def missing(self, reviewable: list[str]) -> list[str]:
        """Reviewable files this result never reviewed (none for a clean result)."""
        if self.complete:
            return []
        examined = set(self.files_examined)
        return [path for path in reviewable if path not in examined]


@dataclass(frozen=True)
class Carry:
    """What an agent keeps from the baseline: raw findings and files outside the changes."""

    run_id: int
    payloads: list[dict[str, Any]]
    files: list[str]
    categories_checked: list[str] | None = None
    # A partial earlier result kept as it is (a cross-check): its status, reason and gaps.
    partial: EarlierResult | None = None


def earlier_results(session: Session, baseline_run_id: int) -> dict[str, EarlierResult]:
    """Agents that finished in the baseline run, cleanly or in part, by slug, with their raw
    findings. Failed, refused and skipped runs are left out: their agents review the whole PR.
    """
    results: dict[str, EarlierResult] = {}
    for agent_run in session.scalars(
        select(AgentRun).where(
            AgentRun.run_id == baseline_run_id,
            AgentRun.status.in_([AgentRunStatus.DONE, AgentRunStatus.PARTIAL]),
        )
    ):
        payloads = list(
            session.scalars(
                select(RawFinding.payload)
                .where(RawFinding.agent_run_id == agent_run.id)
                .order_by(RawFinding.id)
            )
        )
        results[agent_run.agent_slug] = EarlierResult(
            agent_run_id=agent_run.id,
            run_id=baseline_run_id,
            version=agent_run.agent_version,
            files_examined=[str(p) for p in agent_run.files_examined],
            categories_checked=(
                [str(c) for c in agent_run.categories_checked]
                if agent_run.categories_checked is not None
                else None
            ),
            payloads=payloads,
            complete=agent_run.status is AgentRunStatus.DONE,
            error=agent_run.error,
            files_skipped=[dict(item) for item in agent_run.files_skipped or []],
        )
    return results


def carried_payloads(
    payloads: list[dict[str, Any]], changed: frozenset[str]
) -> list[dict[str, Any]]:
    """Earlier raw findings outside the changed files: still valid, so kept."""
    return [p for p in payloads if str(p.get("path", "")) not in changed]


def carry_for(earlier: EarlierResult, review: frozenset[str], *, as_is: bool = False) -> Carry:
    """What an agent keeps when it reviews `review` again. `as_is` keeps a partial result
    whole, with its gaps, for a run that reviews nothing again (a cross-check)."""
    return Carry(
        run_id=earlier.run_id,
        payloads=carried_payloads(earlier.payloads, review),
        files=[f for f in earlier.files_examined if f not in review],
        categories_checked=earlier.categories_checked,
        partial=earlier if as_is and not earlier.complete else None,
    )
