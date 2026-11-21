"""Choosing a slice: a small, stable subset of the dataset's PRs to run.

A whole run of the dataset costs a lot of model usage and needs a full mirror of every
repository, and some are huge (FreeCAD, ClickHouse, elasticsearch). So a slice takes a few PRs
per language, smallest first, skipping repositories above a size limit. GitHub reports a
repository's size (in KB, roughly its packed git history) on GET /repos/{owner}/{repo}, one
cheap call per repository. When that fails the size is unknown, and the repository is left
out unless the slice allows unknown sizes (then it is tried after the ones of known size): a
mirror of a repository of unknown size could be many gigabytes.

The choice depends only on the dataset and the sizes, both recorded in the slice's manifest,
so a slice's PRs never change once chosen and runs can be resumed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any, Final

from assay.bench.dataset import BenchPr
from assay.bench.guard import BenchError

_NAME_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
DEFAULT_LANGUAGES: Final = ("python", "typescript", "go", "java")


@dataclass(frozen=True)
class SliceSpec:
    name: str
    languages: tuple[str, ...] = DEFAULT_LANGUAGES
    max_prs: int = 20
    # Changed lines per PR, as the dataset counts them; None for no limit.
    max_lines: int | None = None
    # Repository size limit in MB; None to skip the size lookups altogether.
    max_repo_mb: int | None = 500
    # Keep repositories whose size could not be read (only matters with a size limit).
    allow_unknown_size: bool = False

    def __post_init__(self) -> None:
        if not _NAME_RE.fullmatch(self.name):
            raise BenchError(f"slice names are letters, digits, - and _ (up to 64): {self.name!r}")
        if self.max_prs < 1:
            raise BenchError("--max-prs must be at least 1")
        if not self.languages:
            raise BenchError("choose at least one language")

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "languages": list(self.languages)}


def parse_languages(text: str) -> tuple[str, ...]:
    """`python, TypeScript,go` -> ("python", "typescript", "go"), without repeats."""
    seen: list[str] = []
    for part in text.split(","):
        name = part.strip().lower()
        if name and name not in seen:
            seen.append(name)
    return tuple(seen)


def candidates(prs: list[BenchPr], spec: SliceSpec) -> list[BenchPr]:
    """PRs in the chosen languages and under the line limit, before sizes are known."""
    return [
        pr
        for pr in prs
        if pr.language.lower() in spec.languages
        and (spec.max_lines is None or pr.change_lines <= spec.max_lines)
    ]


def select(prs: list[BenchPr], spec: SliceSpec, repo_kb: Mapping[str, int | None]) -> list[BenchPr]:
    """The slice: round-robin over the languages in the order given, smallest PRs first.

    Within a language PRs are ordered by changed lines, then repository size (unknown last),
    then URL, so ties never depend on the dataset's order.
    """
    limit_kb = None if spec.max_repo_mb is None else spec.max_repo_mb * 1024
    by_language: dict[str, list[BenchPr]] = {name: [] for name in spec.languages}
    for pr in candidates(prs, spec):
        size = repo_kb.get(pr.repo)
        if limit_kb is not None and (
            (size is None and not spec.allow_unknown_size) or (size is not None and size > limit_kb)
        ):
            continue
        by_language[pr.language.lower()].append(pr)
    for queue in by_language.values():
        queue.sort(
            key=lambda pr: (
                pr.change_lines,
                repo_kb.get(pr.repo) is None,
                repo_kb.get(pr.repo) or 0,
                pr.url.lower(),
            )
        )
    chosen: list[BenchPr] = []
    while len(chosen) < spec.max_prs and any(by_language.values()):
        for queue in by_language.values():
            if queue and len(chosen) < spec.max_prs:
                chosen.append(queue.pop(0))
    return chosen


def unknown_size_skipped(spec: SliceSpec, repo_kb: Mapping[str, int | None]) -> list[str]:
    """Repositories left out because their size could not be read."""
    if spec.max_repo_mb is None or spec.allow_unknown_size:
        return []
    return sorted(repo for repo, size in repo_kb.items() if size is None)


def repo_sizes(
    prs: list[BenchPr], spec: SliceSpec, lookup: Callable[[str], int | None]
) -> dict[str, int | None]:
    """Each candidate repository's size in KB, or None when unknown; nothing without a limit."""
    if spec.max_repo_mb is None:
        return {}
    return {repo: lookup(repo) for repo in sorted({pr.repo for pr in candidates(prs, spec)})}
