"""Mechanical hunks: changes a reviewer can skim (PLAN.md section 4, stage 1).

Rules only, never a model, so a real change cannot be labelled skim-safe by mistake:

- whitespace: the removed and added lines are the same once all whitespace and blank lines are
  ignored (what `git diff -w --ignore-blank-lines` would hide);
- moved: every changed line belongs to a block of at least MIN_MOVED_LINES consecutive lines
  that was removed in one place and added, identical apart from indentation, in another.

A hunk counts only if all of its changed lines are mechanical. Reformatting that changes line
breaks is not detected, so some skim-safe hunks stay unmarked; that is the safe direction.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

from assay.git.diff_parse import DiffFile, Hunk, LineKind

MIN_MOVED_LINES = 3
# A moved block must carry some substance, not just braces or blank lines.
_MIN_MOVED_CHARS = 20
_SPACE = re.compile(r"\s+")

Mechanical = Literal["whitespace", "moved"]


def _squash(text: str) -> str:
    return _SPACE.sub("", text)


def _is_whitespace_only(hunk: Hunk) -> bool:
    removed = [_squash(line.text) for line in hunk.lines if line.kind is LineKind.DELETE]
    added = [_squash(line.text) for line in hunk.lines if line.kind is LineKind.ADD]
    if not removed and not added:
        return False
    return [r for r in removed if r] == [a for a in added if a]


def _runs(files: Iterable[DiffFile], kind: LineKind) -> list[list[tuple[int, int, str]]]:
    """Consecutive runs of removed or added lines: (file index, line index in hunk list, text)."""
    runs: list[list[tuple[int, int, str]]] = []
    for file_index, diff_file in enumerate(files):
        for hunk_index, hunk in enumerate(diff_file.hunks):
            current: list[tuple[int, int, str]] = []
            for line_index, line in enumerate(hunk.lines):
                if line.kind is kind:
                    current.append(
                        (file_index, hunk_index * 100_000 + line_index, line.text.strip())
                    )
                else:
                    if current:
                        runs.append(current)
                    current = []
            if current:
                runs.append(current)
    return runs


def _moved_lines(files: list[DiffFile]) -> set[tuple[int, int]]:
    """(file index, encoded line position) of lines that are part of a moved block."""
    added_windows: set[tuple[str, ...]] = set()
    added_runs = _runs(files, LineKind.ADD)
    removed_runs = _runs(files, LineKind.DELETE)
    for run in added_runs:
        texts = [t for _, _, t in run]
        for start in range(len(texts) - MIN_MOVED_LINES + 1):
            added_windows.add(tuple(texts[start : start + MIN_MOVED_LINES]))
    removed_windows: set[tuple[str, ...]] = set()
    for run in removed_runs:
        texts = [t for _, _, t in run]
        for start in range(len(texts) - MIN_MOVED_LINES + 1):
            removed_windows.add(tuple(texts[start : start + MIN_MOVED_LINES]))

    moved: set[tuple[int, int]] = set()
    for runs, other in ((removed_runs, added_windows), (added_runs, removed_windows)):
        for run in runs:
            texts = [t for _, _, t in run]
            for start in range(len(texts) - MIN_MOVED_LINES + 1):
                window = tuple(texts[start : start + MIN_MOVED_LINES])
                if window in other and sum(len(t) for t in window) >= _MIN_MOVED_CHARS:
                    moved.update((f, pos) for f, pos, _ in run[start : start + MIN_MOVED_LINES])
    return moved


def classify(files: list[DiffFile]) -> list[list[Mechanical | None]]:
    """For each file, for each hunk: "whitespace", "moved" or None."""
    moved = _moved_lines(files)
    result: list[list[Mechanical | None]] = []
    for file_index, diff_file in enumerate(files):
        labels: list[Mechanical | None] = []
        for hunk_index, hunk in enumerate(diff_file.hunks):
            changed = [
                (file_index, hunk_index * 100_000 + line_index)
                for line_index, line in enumerate(hunk.lines)
                if line.kind is not LineKind.CONTEXT
            ]
            if _is_whitespace_only(hunk):
                labels.append("whitespace")
            elif changed and all(position in moved for position in changed):
                labels.append("moved")
            else:
                labels.append(None)
        result.append(labels)
    return result
