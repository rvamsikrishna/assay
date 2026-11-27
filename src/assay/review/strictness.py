"""Strictness per repository (PLAN.md section 6, "Additions, assessed").

A display threshold: the lowest severity and confidence shown, and whether nits are drafted. It
never stops an agent running, never removes a finding, and never changes the verdict: findings
below the threshold are counted and can be shown with one click.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from assay.db.models import ConfidenceTier, Severity

_CONFIDENCE_RANK: Final = {
    ConfidenceTier.SPECULATIVE: 0,
    ConfidenceTier.LIKELY: 1,
    ConfidenceTier.CONFIRMED: 2,
}


@dataclass(frozen=True)
class Strictness:
    name: str
    label: str
    description: str
    min_severity: Severity
    min_confidence: ConfidenceTier
    draft_nits: bool

    def shows(self, severity: Severity, confidence: ConfidenceTier) -> bool:
        return (
            severity.rank >= self.min_severity.rank
            and _CONFIDENCE_RANK[confidence] >= _CONFIDENCE_RANK[self.min_confidence]
        )

    def drafts(self, severity: Severity, confidence: ConfidenceTier) -> bool:
        """Whether a finding or remark of this kind gets a draft comment."""
        if severity is Severity.NIT and not self.draft_nits:
            return False
        return self.shows(severity, confidence)

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "min_severity": self.min_severity.value,
            "min_confidence": self.min_confidence.value,
            "draft_nits": self.draft_nits,
        }


LEVELS: Final[dict[str, Strictness]] = {
    level.name: level
    for level in (
        Strictness(
            "strict",
            "Strict",
            "Everything, nits included, and nits are drafted.",
            Severity.NIT,
            ConfidenceTier.SPECULATIVE,
            draft_nits=True,
        ),
        Strictness(
            "standard",
            "Standard",
            "Everything except nits; nits are not drafted.",
            Severity.LOW,
            ConfidenceTier.SPECULATIVE,
            draft_nits=False,
        ),
        Strictness(
            "relaxed",
            "Relaxed",
            "Medium severity and above, and only findings that are likely or confirmed.",
            Severity.MEDIUM,
            ConfidenceTier.LIKELY,
            draft_nits=False,
        ),
    )
}
DEFAULT_STRICTNESS: Final = "strict"


def strictness(name: str | None) -> Strictness:
    """The level stored on a repository; anything unknown reads as the default."""
    return LEVELS.get(name or "", LEVELS[DEFAULT_STRICTNESS])


def reviewer_note(level: Strictness) -> str:
    """What reviewers are told under this level, so they do not write findings it hides."""
    if level.min_severity.rank > Severity.LOW.rank:
        return (
            "This repository's reviews show only findings of medium severity or above: report "
            "nothing less severe."
        )
    if level.min_severity.rank > Severity.NIT.rank:
        return "This repository's reviews leave nits out: do not report any."
    return ""


def writer_note(level: Strictness) -> str:
    """What the review writer is told about extra remarks under this level."""
    if level.min_severity.rank > Severity.LOW.rank:
        return "This repository's strictness: do not add extra remarks."
    if not level.draft_nits:
        return "This repository's strictness: extra remarks must be severity low, never nit."
    return ""
