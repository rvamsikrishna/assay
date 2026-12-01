"""How much work a review does, set per repository: low, medium or high.

Two extras cost more and find more on larger PRs (after alibaba/open-code-review, Apache-2.0):

- a plan: one call before the reviewers start writes the risk points of each file, given to
  every reviewer as a guide. Medium writes one only for a large change (thresholds below);
  high always does.
- a second round: the reviewer is asked again, with its first-round findings listed as already
  raised, to look only for what it missed. A round that adds nothing ends the rounds. Medium
  gives security and correctness a second round; high gives one to every reviewer.

It also sets how many calls the reviewers make. Each agent asked on its own costs a call with
the whole pack, a model of its own and its own answer, so at low and medium the agents are
asked together, in one combined call (pipeline.specialists): low asks every agent at once;
medium keeps security and correctness on their own and asks the rest together; high asks each
agent on its own.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

from assay.git.diff_parse import DiffFile, LineKind
from assay.review.agents import REQUIRED_SLUGS

LEVELS: Final = ("low", "medium", "high")
DEFAULT_LEVEL: Final = "medium"
# A change is large when one file changes this many lines, or when at least PLAN_MIN_FILES
# files change this many lines together.
PLAN_FILE_LINES: Final = 50
PLAN_TOTAL_LINES: Final = 100
PLAN_MIN_FILES: Final = 2
MAX_ROUNDS: Final = 2


@dataclass(frozen=True)
class Preset:
    name: str
    label: str
    description: str
    plan: Literal["never", "large", "always"]
    second_round: Literal["none", "required", "all"]
    # Which agents are asked together in one call: all, all but the required ones, or none.
    combine: Literal["all", "optional", "none"]

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


PRESETS: Final = {
    "low": Preset(
        "low",
        "Low",
        "All reviewers in one call, one pass, no plan. The cheapest.",
        plan="never",
        second_round="none",
        combine="all",
    ),
    "medium": Preset(
        "medium",
        "Medium",
        "Security and correctness each review on their own and look a second time for what "
        "they missed; the other reviewers share one call. Large PRs get a short plan of risky "
        "spots first.",
        plan="large",
        second_round="required",
        combine="optional",
    ),
    "high": Preset(
        "high",
        "High",
        "Every reviewer reviews on its own with its own model and looks a second time, and "
        "every PR gets a plan first. Costs the most.",
        plan="always",
        second_round="all",
        combine="none",
    ),
}


# Auto: the level each PR's size and areas call for (after Qodo's review-depth router):
# a small change, or one to documentation only, gets low; a change small enough to check
# closely that touches a sensitive area (auth, payments, ...) gets high; the rest medium.
AUTO: Final = "auto"
AUTO_OPTION: Final = {
    "name": AUTO,
    "label": "Auto",
    "description": "Chosen for each PR: low for small changes and documentation, high for small "
    "changes to sensitive code such as auth or payments, medium for the rest.",
}
AUTO_LOW_LINES: Final = 50
AUTO_HIGH_LINES: Final = 400
_DOCUMENTATION = re.compile(r"\.(md|mdx|rst|txt|adoc)$", re.IGNORECASE)


def auto_level(files: list[DiffFile], sensitive: Iterable[str]) -> tuple[str, str]:
    """The level Auto picks for these reviewable files, and why, in words."""
    if not files:
        return "low", "nothing reviewable changed"
    if all(_DOCUMENTATION.search(f.path) for f in files):
        return "low", "only documentation changed"
    lines = sum(changed_lines(f) for f in files)
    areas = sorted(set(sensitive))
    risks = risk_signals(files)
    # A sensitive path, or added lines that show several kinds of risk (a refund in a locked
    # transaction, say), call for a closer look.
    what = [f"touches {', '.join(areas)}"] if areas else []
    if len(risks) >= DEEP_MIN_SIGNALS:
        what.append(f"involves {', '.join(risks)}")
    if what and lines <= AUTO_HIGH_LINES:
        return "high", f"it changes {lines} lines and {' and '.join(what)}"
    if what:
        return "medium", f"it {' and '.join(what)} but changes {lines} lines, too many for high"
    if lines <= AUTO_LOW_LINES:
        return "low", f"a small change ({lines} lines) to no sensitive area"
    return "medium", f"it changes {lines} lines and touches no sensitive area"


# Auto also picks the model of the reviewers that always run on their own (security and
# correctness): the deep-review model (Settings > Models; the reviewers' own unless chosen)
# when the PR is risky, the reviewers' model otherwise. Risky: it touches an area where
# mistakes are costly, or its added lines show at least two kinds of risk, each on at least
# two lines.
DEEP_AREAS: Final = ("auth", "migrations")
RISK_SIGNALS: Final = {
    "transactions": re.compile(r"\b(transaction\w*|rollback|savepoint)\b", re.IGNORECASE),
    "locking": re.compile(
        r"\b(lock|locks|locked|locking|mutex|semaphore|for update|race|atomic\w*)\b",
        re.IGNORECASE,
    ),
    "retries": re.compile(r"\b(retry|retries|retried|idempoten\w*|backoff)\b", re.IGNORECASE),
    "money": re.compile(
        r"\b(payments?|refunds?|amounts?|currency|currencies|balances?|invoices?)\b", re.IGNORECASE
    ),
    "credentials": re.compile(
        r"\b(tokens?|secrets?|credentials?|encrypt\w*|decrypt\w*|hmac|signatures?)\b",
        re.IGNORECASE,
    ),
}
RISK_MIN_LINES: Final = 2
DEEP_MIN_SIGNALS: Final = 2


def risk_signals(files: list[DiffFile]) -> list[str]:
    """The kinds of risk the added lines show, each on at least RISK_MIN_LINES lines."""
    counts: Counter[str] = Counter()
    for diff_file in files:
        for hunk in diff_file.hunks:
            for line in hunk.lines:
                if line.kind is not LineKind.ADD:
                    continue
                counts.update(
                    name for name, pattern in RISK_SIGNALS.items() if pattern.search(line.text)
                )
    return [name for name in RISK_SIGNALS if counts[name] >= RISK_MIN_LINES]


def deep_review(level: str, files: list[DiffFile], sensitive: Iterable[str]) -> str | None:
    """Why Auto puts security and correctness on the deep-review model, or None. Never for a
    PR Auto reviews at low effort: there every reviewer is asked together, on one model."""
    if level == "low":
        return None
    areas = sorted(set(sensitive) & set(DEEP_AREAS))
    if areas:
        return f"it touches {', '.join(areas)}"
    signals = risk_signals(files)
    if len(signals) >= DEEP_MIN_SIGNALS:
        return f"its changes involve {', '.join(signals)}"
    return None


# A PR too large for one pack is reviewed in groups (pipeline.grouping). At low and medium
# effort each group then gets one reviewer call that asks every agent at once, on the
# reviewers' model, in one pass, and no plan (pipeline.specialists, pipeline.planning). At
# medium the agents asked on their own cost a
# call per group each, their second rounds another, and the plan a third: a 559-file PR made
# 385 calls and used up a 5-hour Claude limit, while research on review agents finds one
# generalist call as good as a panel of specialists (docs/research-2026-12-01-review-cost.md).
# An agent that still reviews on its own (the database reviewer, which has the schema)
# reviews only the groups its rules match. High effort keeps every agent on its own.
LEAN_GROUP_LEVELS: Final = ("low", "medium")


def lean_groups(level: str) -> bool:
    """Whether a PR reviewed in groups at this effort gets one combined call per group."""
    return level in LEAN_GROUP_LEVELS


def preset(level: str | None) -> Preset:
    return PRESETS.get(level or DEFAULT_LEVEL, PRESETS[DEFAULT_LEVEL])


def rounds_for(level: str | None, slug: str) -> int:
    """How many rounds an agent gets at this level: one, or two."""
    second = preset(level).second_round
    if second == "all" or (second == "required" and slug in REQUIRED_SLUGS):
        return MAX_ROUNDS
    return 1


def changed_lines(diff_file: DiffFile) -> int:
    return diff_file.additions + diff_file.deletions


def is_large(files: list[DiffFile]) -> bool:
    """Whether the reviewable change passes the plan thresholds."""
    sizes = [changed_lines(f) for f in files]
    if not sizes:
        return False
    if max(sizes) >= PLAN_FILE_LINES:
        return True
    return len(sizes) >= PLAN_MIN_FILES and sum(sizes) >= PLAN_TOTAL_LINES


def plan_decision(level: str | None, files: list[DiffFile]) -> tuple[bool, str]:
    """Whether to write a plan for these reviewable files, and why, in words."""
    rule = preset(level).plan
    if not files:
        return False, "nothing reviewable changed"
    if rule == "never":
        return False, "review effort is low, which writes no plan"
    if rule == "always":
        return True, "review effort is high, which plans every PR"
    if is_large(files):
        return True, "the change is above the size threshold"
    return False, "the change is below the size threshold for a plan"
