"""Deterministic signals about a PR (PLAN.md section 4, stage 1)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from assay.analysis.paths import (
    generated_reason,
    is_secret_path,
    is_test_path,
    is_test_support_path,
    language,
    sensitive_areas,
)
from assay.analysis.secret_scan import looks_made_up, scan_text
from assay.git.diff_parse import DiffFile, LineKind

_SIZE_BUCKETS = ((10, "XS"), (100, "S"), (400, "M"), (1500, "L"))


@dataclass(frozen=True)
class CommittedSecret:
    path: str
    line: int
    kind: str
    generic: bool


def size_bucket(changed_lines: int) -> str:
    for limit, label in _SIZE_BUCKETS:
        if changed_lines <= limit:
            return label
    return "XL"


def find_committed_secrets(files: list[DiffFile]) -> list[CommittedSecret]:
    """Secrets on added lines only: removing a secret is not a new leak.

    A generic hit (a value assigned to a name like password or token) in a test, fixture or
    mock file, or whose value is plainly made up, is not reported: tests are full of fake
    credentials. A real token format (a GitHub or AWS key, say) is reported wherever it is.
    """
    found: list[CommittedSecret] = []
    for diff_file in files:
        in_tests = is_test_support_path(diff_file.path)
        for hunk in diff_file.hunks:
            for line in hunk.lines:
                if line.kind is not LineKind.ADD or line.new_no is None:
                    continue
                for hit in scan_text(line.text):
                    if hit.generic and (in_tests or looks_made_up(line.text[hit.start : hit.end])):
                        continue
                    found.append(
                        CommittedSecret(diff_file.path, line.new_no, hit.kind, hit.generic)
                    )
    return found


def compute_signals(files: list[DiffFile], ci_status: str | None) -> dict[str, Any]:
    languages: Counter[str] = Counter()
    sensitive: dict[str, list[str]] = {}
    generated: dict[str, str] = {}
    secret_files: list[str] = []
    test_files: list[str] = []
    additions = deletions = 0
    for diff_file in files:
        path = diff_file.path
        additions += diff_file.additions
        deletions += diff_file.deletions
        if lang := language(path):
            languages[lang] += diff_file.additions + diff_file.deletions or 1
        if reason := generated_reason(path):
            generated[path] = reason
        if is_secret_path(path):
            secret_files.append(path)
        if is_test_path(path):
            # A test named after a sensitive area (test_login.py) is not itself a risk.
            test_files.append(path)
            continue
        for area in sensitive_areas(path):
            sensitive.setdefault(area, []).append(path)

    secrets = find_committed_secrets(files)
    return {
        "languages": [name for name, _ in languages.most_common()],
        "sensitive": sensitive,
        "generated": generated,
        "secret_files": secret_files,
        "test_files": test_files,
        "files": len(files),
        "additions": additions,
        "deletions": deletions,
        "size": size_bucket(additions + deletions),
        "ci_status": ci_status,
        "committed_secrets": [
            {"path": s.path, "line": s.line, "kind": s.kind, "generic": s.generic} for s in secrets
        ],
    }
