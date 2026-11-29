"""The verdict rules and heading states (PLAN.md section 4, stage 8).

The verdict is computed here, by rules. The model only writes the sentence explaining it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from assay.db.models import (
    LIVE_FINDING_STATES,
    AgentRunStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    Severity,
    Verdict,
)
from assay.review.categories import CATEGORY_SLUGS


@dataclass(frozen=True)
class FindingFacts:
    category: str
    severity: Severity
    confidence: ConfidenceTier
    state: FindingState
    title: str = ""


@dataclass(frozen=True)
class AgentFacts:
    slug: str
    required: bool
    status: AgentRunStatus
    categories: list[str]
    categories_checked: list[str] | None
    files_examined: list[str] = field(default_factory=list)
    files_skipped: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    # Why the agent was or was not selected; shown when it was skipped.
    reason: str = ""

    @property
    def full_coverage(self) -> bool:
        return self.status is AgentRunStatus.DONE and not self.files_skipped


_SERIOUS = (Severity.CRITICAL, Severity.HIGH)


def compute_verdict(
    findings: Iterable[FindingFacts], agents: Iterable[AgentFacts]
) -> tuple[Verdict, list[str]]:
    """Returns the verdict and the facts that decided it, most important first."""
    # A finding posted as a comment still counts: the problem is in the code until it is fixed,
    # so a run that finishes after the review was posted must not read as safer.
    open_findings = [f for f in findings if f.state in LIVE_FINDING_STATES]
    confirmed_serious = [
        f
        for f in open_findings
        if f.severity in _SERIOUS and f.confidence is ConfidenceTier.CONFIRMED
    ]
    if confirmed_serious:
        return Verdict.NEEDS_CHANGES, [
            f"confirmed {f.severity.value} finding: {f.title}" for f in confirmed_serious
        ]

    reasons: list[str] = [
        f"confirmed medium finding: {f.title}"
        for f in open_findings
        if f.severity is Severity.MEDIUM and f.confidence is ConfidenceTier.CONFIRMED
    ]
    reasons += [
        f"unverified {f.severity.value} finding: {f.title}"
        for f in open_findings
        if f.severity in _SERIOUS and f.confidence is not ConfidenceTier.CONFIRMED
    ]
    for agent in agents:
        if not agent.required:
            continue
        if agent.status is AgentRunStatus.PARTIAL and agent.error:
            # Say why, such as an answer cut off at the output limit.
            reasons.append(f"required check '{agent.slug}' partial: {agent.error}")
        elif agent.status is not AgentRunStatus.DONE:
            reasons.append(f"required check '{agent.slug}' {agent.status.value}")
        elif agent.files_skipped:
            reasons.append(f"required check '{agent.slug}' covered only part of the PR")
    if reasons:
        return Verdict.CAREFUL_LOOK, reasons
    return Verdict.SAFE, [
        "every required check completed with full coverage and found nothing serious"
    ]


@dataclass(frozen=True)
class HeadingState:
    state: str  # findings, clean, not_checked, partial
    reason: str
    finding_count: int
    files_examined: list[str]


# Set aside: dismissed, refuted, fixed since, or hidden by a dismissal rule.
_NOT_COUNTED = (
    FindingState.DISMISSED,
    FindingState.REJECTED,
    FindingState.FIXED,
    FindingState.SUPPRESSED,
    FindingState.FOLDED,
)


def risk_severities(findings: Iterable[Finding]) -> list[str]:
    """The severities the risk score and the severity counts add up: findings still in the code
    (open or posted) that the PR page shows by default, so not speculative ones."""
    return [
        f.severity.value
        for f in findings
        if f.state in LIVE_FINDING_STATES and f.confidence_tier is not ConfidenceTier.SPECULATIVE
    ]


def heading_states(
    findings: Iterable[FindingFacts], agents: Iterable[AgentFacts]
) -> dict[str, HeadingState]:
    """One of four states per heading: findings, checked and clean, not checked, partly checked."""
    agent_list = list(agents)
    counts: dict[str, int] = {}
    for finding in findings:
        if finding.state not in _NOT_COUNTED:
            counts[finding.category] = counts.get(finding.category, 0) + 1

    states: dict[str, HeadingState] = {}
    for slug in CATEGORY_SLUGS:
        covering = [a for a in agent_list if slug in a.categories]
        checked = [
            a
            for a in covering
            if a.status in (AgentRunStatus.DONE, AgentRunStatus.PARTIAL)
            and (a.categories_checked is None or slug in a.categories_checked)
        ]
        files = sorted({path for a in checked for path in a.files_examined})
        count = counts.get(slug, 0)
        if not checked:
            reason = _not_checked_reason(covering, slug)
            state = "findings" if count else "not_checked"
            states[slug] = HeadingState(state, reason, count, files)
        elif count:
            partial = any(not a.full_coverage for a in checked)
            states[slug] = HeadingState(
                "findings", "partly checked" if partial else "", count, files
            )
        elif any(not a.full_coverage for a in checked):
            states[slug] = HeadingState("partial", "some files were not examined", 0, files)
        else:
            states[slug] = HeadingState("clean", "checked, nothing found", 0, files)
    return states


def _not_checked_reason(covering: list[AgentFacts], slug: str) -> str:
    if not covering:
        return "no agent covers this heading"
    for agent in covering:
        if agent.status is AgentRunStatus.DONE and agent.categories_checked is not None:
            if slug not in agent.categories_checked:
                return f"'{agent.slug}' did not report assessing it"
        elif agent.status is AgentRunStatus.SKIPPED:
            detail = f": {agent.reason}" if agent.reason else ""
            return f"'{agent.slug}' skipped{detail}"
        elif agent.status is not AgentRunStatus.DONE:
            detail = f": {agent.error}" if agent.error else ""
            return f"'{agent.slug}' {agent.status.value}{detail}"
    return "not checked"
