"""Anchor check (PLAN.md section 4, stage 6).

Each finding quotes the code it refers to. The quote is checked against the file: if it is at the
claimed lines the anchor is exact; if it is elsewhere the anchor moves to the nearest occurrence;
if it is nowhere the finding is unanchored and demoted. This is the cheapest strong filter
against invented findings.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass

from assay.db.models import AnchorStatus
from assay.git.diff_parse import DiffFile, DiffSide

_LINE_NUMBER_PREFIX = re.compile(r"^\s*\d+\s*\|\s?")
_DIFF_MARKER_PREFIX = re.compile(r"^[+-](?=\s|\S)")
_MIN_QUOTE_CHARS = 3
_REDACTED_RE = re.compile(r"\[REDACTED [^\]]*\]")

# side, path -> lines of that file version, or None when unavailable
ReadLines = Callable[[DiffSide, str], list[str] | None]


@dataclass(frozen=True)
class Anchor:
    status: AnchorStatus
    path: str
    side: DiffSide
    start_line: int | None
    end_line: int | None
    in_diff: bool

    @property
    def anchored(self) -> bool:
        return self.status is not AnchorStatus.UNANCHORED


def split_lines(content: bytes) -> list[str]:
    text = content.decode("utf-8", errors="replace")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.rstrip("\r") for line in lines]


def _quote_variants(quote: str) -> list[list[str]]:
    """The quote as given, then with line-number columns or diff markers removed."""
    base = [line.rstrip("\r") for line in quote.split("\n")]
    while base and not base[0].strip():
        base.pop(0)
    while base and not base[-1].strip():
        base.pop()
    variants = [base]
    for pattern in (_LINE_NUMBER_PREFIX, _DIFF_MARKER_PREFIX):
        if base and all(pattern.match(line) or not line.strip() for line in base):
            variants.append([pattern.sub("", line, count=1) for line in base])
    return [[line.strip() for line in v] for v in variants if v]


def _line_matches(quote_line: str, file_line: str) -> bool:
    """Substring match, where a masking placeholder in the quote matches any text.

    Secrets are masked before the model sees the code, so a finding about a secret quotes
    "[REDACTED ...]" where the file holds the real value.
    """
    if "[REDACTED " not in quote_line:
        return quote_line in file_line
    parts = _REDACTED_RE.split(quote_line)
    pattern = ".+?".join(re.escape(part) for part in parts)
    return re.search(pattern, file_line) is not None


def _matches_at(file_lines: list[str], quote: list[str], position: int) -> bool:
    if position < 0 or position + len(quote) > len(file_lines):
        return False
    return all(_line_matches(q, file_lines[position + i].strip()) for i, q in enumerate(quote) if q)


def locate(file_lines: list[str], quote: str, start: int, end: int) -> tuple[int, int, bool] | None:
    """Find the quote. Returns (start, end, exact) as 1-based lines, or None."""
    for variant in _quote_variants(quote):
        if sum(len(q) for q in variant) < _MIN_QUOTE_CHARS:
            continue
        size = len(variant)
        # Exact: the quote sits inside the claimed range. The claimed range is kept.
        for position in range(start - 1, max(start - 1, end - size) + 1):
            if _matches_at(file_lines, variant, position):
                if end - start + 1 >= size and end <= len(file_lines):
                    return start, end, True
                return position + 1, position + size, True
        hits = [p for p in range(len(file_lines) - size + 1) if _matches_at(file_lines, variant, p)]
        if hits:
            best = min(hits, key=lambda p: (abs(p + 1 - start), p))
            return best + 1, best + size, False
    return None


def check_anchor(
    *,
    path: str,
    side: DiffSide,
    start_line: int,
    end_line: int,
    quote: str,
    diff_files: dict[str, DiffFile],
    read_lines: ReadLines,
) -> Anchor:
    diff_file = diff_files.get(path)
    lookup_path = path
    if side is DiffSide.LEFT and diff_file is not None and diff_file.old_path is not None:
        lookup_path = diff_file.old_path
    # A path a model wrote with ".." or a leading slash is not a repository path; the mirror
    # would refuse it, so it is unanchored without being read.
    plain = ".." not in lookup_path.split("/") and not lookup_path.startswith("/")
    lines = read_lines(side, lookup_path) if plain else None
    found = locate(lines, quote, start_line, end_line) if lines is not None else None
    if found is None:
        return Anchor(AnchorStatus.UNANCHORED, path, side, start_line, end_line, in_diff=False)
    start, end, exact = found
    in_diff = diff_file is not None and diff_file.hunk_containing(side, start, end) is not None
    status = AnchorStatus.EXACT if exact else AnchorStatus.RELOCATED
    return Anchor(status, path, side, start, end, in_diff)


def fingerprint(repo: str, path: str, quote: str, category: str) -> str:
    """Identity that survives line shifts: built from the quoted code, not line numbers."""
    normalised = "\n".join(line.strip() for line in quote.strip().split("\n") if line.strip())
    digest = hashlib.sha256(f"{repo.lower()}\x00{path}\x00{normalised}\x00{category}".encode())
    return digest.hexdigest()[:32]
