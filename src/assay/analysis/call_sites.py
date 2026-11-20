"""Call sites of changed symbols (PLAN.md section 4, stage 2).

A changed signature whose callers were not touched is invisible in the diff. So the names of
functions and classes the PR changes are searched for in the repository at the head, and the
references outside the diff go into the context pack.

The search is by name, so it is noisy and misses dynamic calls: results are capped per symbol,
and a name with very many references is reported as too common rather than listed. Done once,
at ingest, and stored with the snapshot so every context pack built from it is byte-identical.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from assay.analysis.paths import generated_reason, is_secret_path, is_test_path, language
from assay.git.diff_parse import DiffFile, FileStatus, LineKind
from assay.git.mirror import GrepHit, MirrorError

MAX_SYMBOLS = 25
HITS_PER_SYMBOL = 8
# Above this many references a name is too common for the list to mean anything.
TOO_COMMON = 40
MAX_TEXT_CHARS = 200
MAX_RENDERED_CHARS = 20_000
_SCAN_UP_LINES = 400
_MIN_NAME = 3

_NOT_CODE = {"Markdown", "JSON", "YAML", "TOML", "CSS", "HTML", "SQL"}
_COMMON_NAMES = {
    "main",
    "init",
    "setup",
    "teardown",
    "get",
    "set",
    "run",
    "call",
    "apply",
    "render",
    "constructor",
    "tostring",
    "equals",
    "hashcode",
    "create",
    "update",
    "delete",
    "handle",
    "handler",
    "index",
    "show",
    "new",
    "default",
}
_DEFINITIONS = [
    re.compile(p)
    for p in (
        # Python, Ruby
        r"^\s*(?:async\s+)?def\s+(?:self\.)?([A-Za-z_]\w*)",
        # Most class-based languages
        r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+|final\s+|public\s+|data\s+|sealed\s+)*"
        r"(?:class|interface|struct|trait|enum|type)\s+([A-Za-z_$][\w$]*)",
        # JavaScript, TypeScript, PHP
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)",
        r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
        r"(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)",
        # Go
        r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)",
        # Rust
        r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)",
        # Kotlin
        r"^\s*(?:(?:public|private|protected|internal|override|suspend|open)\s+)*fun\s+"
        r"(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)\s*\(",
        # Methods in Java and C#, recognised by their modifiers
        r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|override|virtual|"
        r"async|synchronized)\s+)+(?:[\w<>\[\],.?]+\s+)?([A-Za-z_]\w*)\s*\(",
    )
]
_IMPORT = re.compile(r"^\s*(?:from\s+\S+\s+import\b|import\b|require\b|use\b|using\b|#include\b)")


@dataclass(frozen=True)
class Symbol:
    name: str
    path: str


def definition_name(text: str) -> str | None:
    """The name a line defines, when it is a function, method or class definition."""
    for pattern in _DEFINITIONS:
        if match := pattern.match(text):
            return match.group(1)
    return None


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip(" \t"))


def _is_code(path: str) -> bool:
    lang = language(path)
    return (
        lang is not None
        and lang not in _NOT_CODE
        and not is_test_path(path)
        and generated_reason(path) is None
        and not is_secret_path(path)
    )


def _wanted(name: str) -> bool:
    return (
        len(name) >= _MIN_NAME
        and name.lower() not in _COMMON_NAMES
        and not name.startswith("__")
        and not name.lower().startswith("test")
    )


def _enclosing(lines: list[str], line_no: int) -> str | None:
    """The nearest definition above a line that encloses it, judged by indentation."""
    if not 1 <= line_no <= len(lines):
        return None
    text = lines[line_no - 1]
    if name := definition_name(text):
        return name
    # A blank line has no indentation of its own; treat it as inside whatever is above.
    limit = _indent(text) if text.strip() else 10**6
    for index in range(line_no - 2, max(-1, line_no - 2 - _SCAN_UP_LINES), -1):
        candidate = lines[index]
        if not candidate.strip():
            continue
        if _indent(candidate) < limit:
            if name := definition_name(candidate):
                return name
            limit = _indent(candidate)
            if limit == 0:
                return None
    return None


def changed_symbols(
    files: list[DiffFile], read_head: Callable[[str], list[str] | None]
) -> list[Symbol]:
    """Functions and classes the PR defines, removes, or changes the body of, in diff order."""
    found: dict[str, Symbol] = {}

    def add(name: str | None, path: str) -> None:
        if name and _wanted(name) and name not in found and len(found) < MAX_SYMBOLS:
            found[name] = Symbol(name, path)

    for diff_file in files:
        path = diff_file.path
        if diff_file.binary or not _is_code(path):
            continue
        head = read_head(path) if diff_file.status is not FileStatus.DELETED else None
        for hunk in diff_file.hunks:
            # The head line a removed line sat next to, for finding what encloses it.
            last_new = max(1, hunk.new_start)
            for line in hunk.lines:
                if line.kind is LineKind.CONTEXT:
                    last_new = line.new_no or last_new
                    continue
                add(definition_name(line.text), path)
                if head is None:
                    continue
                if line.kind is LineKind.ADD and line.new_no is not None:
                    last_new = line.new_no
                    add(_enclosing(head, line.new_no), path)
                else:
                    add(_enclosing(head, last_new), path)
    return list(found.values())


def _added_lines(files: list[DiffFile]) -> set[tuple[str, int]]:
    return {
        (f.path, line.new_no)
        for f in files
        for hunk in f.hunks
        for line in hunk.lines
        if line.kind is LineKind.ADD and line.new_no is not None
    }


Grep = Callable[[str], list[GrepHit]]


def find_call_sites(
    files: list[DiffFile],
    read_head: Callable[[str], list[str] | None],
    grep: Grep,
) -> list[dict[str, Any]]:
    """For each changed symbol, its references outside the diff (stored with the snapshot)."""
    in_diff = _added_lines(files)
    results: list[dict[str, Any]] = []
    for symbol in changed_symbols(files, read_head):
        try:
            hits = grep(symbol.name)
        except MirrorError:
            continue
        relevant = [
            hit
            for hit in hits
            if (hit.path, hit.line) not in in_diff
            and generated_reason(hit.path) is None
            and not is_secret_path(hit.path)
            and definition_name(hit.text) != symbol.name
        ]
        entry: dict[str, Any] = {
            "symbol": symbol.name,
            "defined_in": symbol.path,
            "total": len(relevant),
            "too_common": len(relevant) > TOO_COMMON,
            "hits": [],
        }
        if not entry["too_common"]:
            # Imports say little about how a symbol is used; real uses first.
            ordered = sorted(relevant, key=lambda h: (bool(_IMPORT.match(h.text)), h.path, h.line))
            entry["hits"] = [
                {"path": h.path, "line": h.line, "text": h.text.strip()[:MAX_TEXT_CHARS]}
                for h in ordered[:HITS_PER_SYMBOL]
            ]
        results.append(entry)
    return results


def render(call_sites: list[dict[str, Any]]) -> str:
    """The <call_sites> section body for the context pack."""
    out = [
        "References outside the diff to functions and classes this PR changes, at the PR's "
        "head. Found by name: some may be unrelated, and dynamic calls are missed.",
    ]
    used = len(out[0])
    for entry in call_sites:
        name, where, total = entry["symbol"], entry["defined_in"], int(entry["total"])
        if entry["too_common"]:
            block = [f"### {name} (changed in {where}): {total} references; too common to list"]
        elif total == 0:
            block = [f"### {name} (changed in {where}): no references outside the diff"]
        else:
            shown = entry["hits"]
            more = f", first {len(shown)} shown" if total > len(shown) else ""
            block = [f"### {name} (changed in {where}): {total} reference(s){more}"]
            block += [f"{h['path']}:{h['line']}: {h['text']}" for h in shown]
        size = sum(len(line) + 1 for line in block)
        if used + size > MAX_RENDERED_CHARS:
            out.append("(more symbols left out: over the size limit for this section)")
            break
        out += block
        used += size
    return "\n".join(out)
