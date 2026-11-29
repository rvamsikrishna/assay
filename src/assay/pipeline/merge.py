"""Merge of findings that describe one problem (PLAN.md section 4, stage 5).

Several agents often report the same problem. Code first merges findings that quote the same
code under the same heading (same fingerprint). It then groups the anchored findings of each
file, and a small model decides, per group, which describe the same problem and writes the
merged text. Different problems stay separate. Grouping by file rather than by overlapping lines
also catches one mistake reported at two places, which the benchmark counted as a duplicate.

Then the testing agent's smaller points (below high, raised by no other agent) are listed in one
"Test gaps" finding instead of standing alone: on the benchmark they almost never matched what a
reviewer wrote, and leaving them out raised F1 on every slice (fold_test_gaps).

A merged finding keeps every source agent and starts from the highest severity; verification
can revise it later. This runs after the anchor check, so grouping uses corrected lines.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    Severity,
)
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.budget import OVER_CAP, over_cap
from assay.review.prompts import MERGE
from assay.review.schema import MERGE_SCHEMA, MergeCluster, MergeGroup, MergeOutput, parse_items
from assay.services import Services

MAX_GROUPS_PER_CALL = 40
_DETAIL_CHARS = 1500


@dataclass(frozen=True)
class FindingData:
    """What merging needs from a finding, detached from the session."""

    id: int
    path: str | None
    side: str | None
    start_line: int | None
    end_line: int | None
    anchored: bool
    fingerprint: str
    agents: tuple[str, ...]
    category: str
    severity: Severity
    title: str
    why_it_matters: str
    detail: str

    @classmethod
    def of(cls, finding: Finding) -> FindingData:
        return cls(
            id=finding.id,
            path=finding.path,
            side=finding.side.value if finding.side else None,
            start_line=finding.start_line,
            end_line=finding.end_line,
            anchored=finding.anchor_status is not AnchorStatus.UNANCHORED,
            fingerprint=finding.fingerprint,
            agents=tuple(str(s.get("agent", "")) for s in finding.sources),
            category=finding.category,
            severity=finding.severity,
            title=finding.title,
            why_it_matters=finding.why_it_matters,
            detail=finding.detail,
        )


@dataclass(frozen=True)
class Cluster:
    """Findings to merge into one, with the merged text when a model wrote it."""

    ids: tuple[int, ...]
    title: str = ""
    why_it_matters: str = ""
    detail: str = ""


def same_fingerprint(findings: Iterable[FindingData]) -> list[list[FindingData]]:
    """Findings bucketed by fingerprint, in order of first appearance."""
    buckets: dict[str, list[FindingData]] = {}
    for finding in findings:
        buckets.setdefault(finding.fingerprint, []).append(finding)
    return list(buckets.values())


def overlap_groups(findings: Iterable[FindingData]) -> list[list[FindingData]]:
    """Groups of two or more anchored findings in the same file, in line order."""
    by_file: dict[str, list[FindingData]] = {}
    for finding in findings:
        if (
            finding.anchored
            and finding.path
            and finding.side
            and finding.start_line is not None
            and finding.end_line is not None
        ):
            by_file.setdefault(finding.path, []).append(finding)
    return [
        sorted(items, key=lambda f: (f.start_line or 0, f.end_line or 0, f.id))
        for _, items in sorted(by_file.items())
        if len(items) > 1
    ]


def merge_payload(groups: list[list[FindingData]]) -> dict[str, Any]:
    return {
        "groups": [
            {
                "group": index,
                "path": group[0].path,
                "findings": [
                    {
                        "id": f.id,
                        "agent": ", ".join(f.agents),
                        "category": f.category,
                        "severity": f.severity.value,
                        "lines": f"{f.start_line}-{f.end_line}",
                        "title": f.title,
                        "why_it_matters": f.why_it_matters,
                        "detail": f.detail[:_DETAIL_CHARS],
                    }
                    for f in group
                ],
            }
            for index, group in enumerate(groups)
        ]
    }


def clusters_from_output(output: MergeOutput, groups: list[list[FindingData]]) -> list[Cluster]:
    """Keep only clusters of two or more ids from the same group, each id used once."""
    clusters: list[Cluster] = []
    parsed_groups, _ = parse_items(MergeGroup, output.groups)
    used: set[int] = set()
    for group_out in parsed_groups:
        if not 0 <= group_out.group < len(groups):
            continue
        members = {f.id for f in groups[group_out.group]}
        parsed_clusters, _ = parse_items(MergeCluster, group_out.clusters)
        for cluster in parsed_clusters:
            ids = tuple(
                dict.fromkeys(i for i in cluster.finding_ids if i in members and i not in used)
            )
            if len(ids) < 2:
                continue
            used.update(ids)
            clusters.append(
                Cluster(
                    ids,
                    cluster.title.strip(),
                    cluster.why_it_matters.strip(),
                    cluster.detail.strip(),
                )
            )
    return clusters


def _base(members: list[Finding]) -> Finding:
    """The member the merged finding is built on: a deterministic finding, else the most severe."""
    return min(
        members,
        key=lambda f: (
            f.verification.get("status") != "deterministic",
            -f.severity.rank,
            f.id,
        ),
    )


def _union_sources(findings: list[Finding]) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for finding in findings:
        for source in finding.sources:
            if all(s.get("agent") != source.get("agent") for s in sources):
                sources.append(dict(source))
    return sources


def combine(members: list[Finding], cluster: Cluster) -> tuple[Finding, list[Finding]]:
    """Fold the members into one finding. Returns it and the members to delete."""
    base = _base(members)
    others = [f for f in members if f is not base]
    base.severity = max((f.severity for f in members), key=lambda s: s.rank)
    if cluster.title:
        base.title = cluster.title[:500]
    if cluster.why_it_matters:
        base.why_it_matters = cluster.why_it_matters
    if cluster.detail:
        base.detail = cluster.detail

    sources = _union_sources([base, *others])
    base.sources = sources
    base.fingerprints = list(
        dict.fromkeys(
            fp for f in [base, *others] for fp in [f.fingerprint, *(f.fingerprints or [])]
        )
    )
    base.assumptions = list(
        dict.fromkeys([*base.assumptions, *(a for f in others for a in f.assumptions)])
    )
    evidence: list[dict[str, Any]] = []
    for item in (e for f in [base, *others] for e in f.evidence):
        if item not in evidence:
            evidence.append(item)
    base.evidence = evidence
    if base.suggested_fix is None:
        same_lines = [
            f
            for f in others
            if f.suggested_fix is not None
            and (f.start_line, f.end_line) == (base.start_line, base.end_line)
        ]
        if same_lines:
            base.suggested_fix = same_lines[0].suggested_fix
    agents = [str(s.get("agent")) for s in sources]
    if len(agents) > 1:
        base.confidence_basis = (
            f"{base.confidence_basis}; raised independently by {len(agents)} checks "
            f"({', '.join(agents)})"
        )
    if base.related is None:
        base.related = next((f.related for f in others if f.related), None)
    if any(f.state is FindingState.DISMISSED for f in members):
        base.state = FindingState.DISMISSED
    if any(f.shortlisted for f in members):
        base.shortlisted = True
    return base, others


def plan_clusters(
    services: Services, run_id: int, findings: list[FindingData]
) -> tuple[list[Cluster], dict[str, Any]]:
    """Every merge to make, and a record of how merging went."""
    clusters: list[Cluster] = []
    representatives: list[FindingData] = []
    members_of: dict[int, tuple[int, ...]] = {}
    for bucket in same_fingerprint(findings):
        ids = tuple(f.id for f in bucket)
        representatives.append(bucket[0])
        members_of[bucket[0].id] = ids
        if len(ids) > 1:
            clusters.append(Cluster(ids))

    groups = overlap_groups(representatives)
    record: dict[str, Any] = {
        "same_code": len(clusters),
        "groups": len(groups),
        "merged": 0,
        "error": None,
    }
    if not groups:
        return clusters, record
    if over_cap(services, run_id):
        record["error"] = f"overlapping findings were not compared: {OVER_CAP}"
        return clusters, record
    if len(groups) > MAX_GROUPS_PER_CALL:
        record["error"] = f"only the first {MAX_GROUPS_PER_CALL} overlapping groups were compared"
        groups = groups[:MAX_GROUPS_PER_CALL]
    request = LlmRequest(
        purpose="merge",
        model=services.model("small"),
        system=[SystemBlock(MERGE)],
        user=json.dumps(merge_payload(groups), indent=1),
        schema=MERGE_SCHEMA,
        max_tokens=16000,
        effort="low",
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        record["error"] = f"overlapping findings were not compared: {exc}"
        return clusters, record
    if result.refused or result.data is None:
        record["error"] = "overlapping findings were not compared: the model declined"
        return clusters, record

    model_clusters = clusters_from_output(MergeOutput.model_validate(result.data), groups)
    record["merged"] = len(model_clusters)
    # A model cluster joins representatives; it absorbs what code already merged into each.
    for cluster in model_clusters:
        clusters = [c for c in clusters if c.ids[0] not in cluster.ids]
        ids = tuple(i for rep in cluster.ids for i in members_of[rep])
        clusters.append(Cluster(ids, cluster.title, cluster.why_it_matters, cluster.detail))
    return clusters, record


def stage_merge(services: Services, run_id: int) -> None:
    with session_scope(services.sessions) as session:
        rows = session.scalars(select(Finding).where(Finding.run_id == run_id).order_by(Finding.id))
        findings = [FindingData.of(f) for f in rows]

    clusters, record = plan_clusters(services, run_id, findings)

    with session_scope(services.sessions) as session:
        for cluster in clusters:
            members = list(session.scalars(select(Finding).where(Finding.id.in_(cluster.ids))))
            if len(members) < 2:
                continue
            _base_finding, removed = combine(members, cluster)
            for finding in removed:
                session.delete(finding)
        run = session.get(AnalysisRun, run_id)
        if run is not None:
            record["test_gaps"] = fold_test_gaps(session, run)
            run.config = {**run.config, "merge": record}


TESTING_AGENT = "testing"
TEST_GAPS_TITLE = "Test gaps"
_FOLD_BELOW = Severity.HIGH


def _foldable(finding: Finding) -> bool:
    agents = {str(s.get("agent", "")) for s in finding.sources}
    return (
        finding.state is FindingState.OPEN
        # A point in a file: never the summary itself, which has none.
        and finding.path is not None
        and agents == {TESTING_AGENT}
        and finding.severity.rank < _FOLD_BELOW.rank
    )


def fold_test_gaps(session: Session, run: AnalysisRun) -> int:
    """List the testing agent's smaller points in one finding; return how many were folded.

    Each point keeps its own row, in the folded state, so it can still be opened; the summary
    names every file and line. Points another agent also raised, or high and critical ones,
    stand alone as before. A resumed run folds what is left, into the same summary.
    """
    findings = list(session.scalars(select(Finding).where(Finding.run_id == run.id)))
    points = [f for f in findings if _foldable(f)]
    if not points:
        return 0
    summary = next(
        (f for f in findings if f.path is None and f.title.startswith(TEST_GAPS_TITLE)), None
    )
    folded = [f for f in findings if f.state is FindingState.FOLDED] + points
    for point in points:
        point.state = FindingState.FOLDED
    severity = max((f.severity for f in folded), key=lambda s: s.rank)
    lines = [
        f"- `{f.path}:{f.start_line}`: {f.title}" if f.path and f.start_line else f"- {f.title}"
        for f in sorted(folded, key=lambda f: (f.path or "", f.start_line or 0))
    ]
    detail = (
        "The testing reviewer's smaller points, listed together so they do not crowd the diff. "
        "Each is under Set aside, where it can be opened on its own.\n\n" + "\n".join(lines)
    )
    if summary is None:
        summary = Finding(
            run_id=run.id,
            pr_id=run.pr_id,
            category="tests",
            confidence_tier=ConfidenceTier.LIKELY,
            confidence_basis="a list of the testing reviewer's points; each is unverified",
            path=None,
            head_sha=folded[0].head_sha,
            anchor_status=AnchorStatus.EXACT,
            sources=[{"agent": TESTING_AGENT}],
            # Made by code from the points it lists, so there is nothing to verify.
            verification={"status": "deterministic"},
            fingerprint=hashlib.sha256(f"test-gaps\x00{run.pr_id}".encode()).hexdigest()[:32],
            severity=severity,
            title=TEST_GAPS_TITLE,
        )
        session.add(summary)
    summary.severity = severity
    summary.title = f"{TEST_GAPS_TITLE}: {len(folded)} point{'' if len(folded) == 1 else 's'}"
    summary.why_it_matters = "Changed behaviour that no test checks can break unnoticed later."
    summary.detail = detail
    return len(points)
