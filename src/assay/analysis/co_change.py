"""Files that usually change together with the PR's files, but not in this PR.

A migration without its model, a schema without its client: the edit a PR forgot is often in a
file that has changed alongside the touched ones many times before. History says which, with no
model call: the commits before the PR's base, read from the mirror (git log --name-only).

In a study of LLM code review on Go, similar code from co-changing files was the most useful
single kind of context added to the diff (arXiv 2606.01859). It goes to the reviewers as a short
list of names; they decide whether the missing companion matters.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any, Final

from assay.analysis.paths import generated_reason, is_secret_path

# Read this many commits back from the base; enough history to see habits, quick to read.
HISTORY_COMMITS: Final = 500
# Commits that touch more files than this are bulk changes (renames, formatting) and say little
# about which files belong together.
MAX_FILES_PER_COMMIT: Final = 30
MIN_TOGETHER: Final = 3
MIN_SHARE: Final = 0.3
MAX_LISTED: Final = 8


def companions(
    history: Iterable[Sequence[str]], changed: Sequence[str], limit: int = MAX_LISTED
) -> list[dict[str, Any]]:
    """For the PR's changed files, others that changed with them in at least MIN_TOGETHER
    commits and MIN_SHARE of the changed file's commits, and are not in the PR.

    Each entry: {"path", "with", "together", "of"}: `path` changed in `together` of the `of`
    commits that changed `with`. Strongest first.
    """
    in_pr = set(changed)
    touches: Counter[str] = Counter()
    pairs: Counter[tuple[str, str]] = Counter()
    for commit in history:
        files = set(commit)
        if not files or len(files) > MAX_FILES_PER_COMMIT:
            continue
        mine = files & in_pr
        for path in mine:
            touches[path] += 1
            for other in files - in_pr:
                pairs[(path, other)] += 1
    best: dict[str, dict[str, Any]] = {}
    for (path, other), together in pairs.items():
        share = together / touches[path]
        if together < MIN_TOGETHER or share < MIN_SHARE:
            continue
        if generated_reason(other) is not None or is_secret_path(other):
            continue
        entry = {"path": other, "with": path, "together": together, "of": touches[path]}
        current = best.get(other)
        if current is None or share > current["together"] / current["of"]:
            best[other] = entry
    ranked = sorted(
        best.values(), key=lambda e: (-e["together"] / e["of"], -e["together"], e["path"])
    )
    return ranked[:limit]


def render(entries: Sequence[dict[str, Any]]) -> str:
    """The pack's section text: one line per companion."""
    return "\n".join(
        f"- {e['path']}: changed in {e['together']} of the {e['of']} earlier commits that "
        f"changed {e['with']}; not changed in this PR"
        for e in entries
    )
