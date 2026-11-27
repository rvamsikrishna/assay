"""Parser for `git diff` unified output (two trees; no combined diffs).

Hunk bodies are read by counting the line totals from each `@@` header, so content lines that look
like headers (a deleted line starting with "-- ", say) cannot be misread.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

_INDEX_RE = re.compile(r"^index ([0-9a-f]+)\.\.([0-9a-f]+)")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


class DiffParseError(ValueError):
    pass


class FileStatus(StrEnum):
    ADDED = "added"
    DELETED = "deleted"
    MODIFIED = "modified"
    RENAMED = "renamed"
    COPIED = "copied"


class LineKind(StrEnum):
    CONTEXT = "context"
    ADD = "add"
    DELETE = "del"


class DiffSide(StrEnum):
    LEFT = "LEFT"  # old file
    RIGHT = "RIGHT"  # new file


@dataclass(frozen=True, slots=True)
class DiffLine:
    kind: LineKind
    text: str
    old_no: int | None
    new_no: int | None
    no_newline: bool = False

    def number(self, side: DiffSide) -> int | None:
        return self.old_no if side is DiffSide.LEFT else self.new_no


@dataclass(slots=True)
class Hunk:
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    section: str
    lines: list[DiffLine] = field(default_factory=list)

    def numbers(self, side: DiffSide) -> set[int]:
        """Line numbers on `side` that appear in this hunk (context lines appear on both)."""
        return {n for line in self.lines if (n := line.number(side)) is not None}


@dataclass(slots=True)
class DiffFile:
    old_path: str | None
    new_path: str | None
    status: FileStatus = FileStatus.MODIFIED
    binary: bool = False
    similarity: int | None = None
    old_mode: str | None = None
    new_mode: str | None = None
    hunks: list[Hunk] = field(default_factory=list)
    # Blob ids from the "index" line (full with --full-index). None when git prints no index
    # line (pure renames, mode-only changes) or for diffs stored before they were recorded.
    old_blob: str | None = None
    new_blob: str | None = None
    # Why a run leaves this file out of review although it could read it (a test file, when
    # the repository's reviews skip them). Set when a run loads its files; never stored.
    excluded: str | None = field(default=None, compare=False)

    @property
    def path(self) -> str:
        path = self.new_path or self.old_path
        if path is None:  # pragma: no cover - the parser always sets one
            raise DiffParseError("file without a path")
        return path

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for line in h.lines if line.kind is LineKind.ADD)

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for line in h.lines if line.kind is LineKind.DELETE)

    def hunk_containing(self, side: DiffSide, start: int, end: int) -> Hunk | None:
        """The hunk that shows every line from start to end on `side`, if one does.

        GitHub only accepts review comments on lines visible in the diff, and a multi-line comment
        must stay inside one hunk.
        """
        if start > end:
            return None
        wanted = set(range(start, end + 1))
        for hunk in self.hunks:
            if wanted <= hunk.numbers(side):
                return hunk
        return None

    def to_json(self) -> dict[str, Any]:
        return {
            "old_path": self.old_path,
            "new_path": self.new_path,
            "status": self.status.value,
            "binary": self.binary,
            "similarity": self.similarity,
            "old_mode": self.old_mode,
            "new_mode": self.new_mode,
            "old_blob": self.old_blob,
            "new_blob": self.new_blob,
            "additions": self.additions,
            "deletions": self.deletions,
            "hunks": [
                {
                    "old_start": h.old_start,
                    "old_lines": h.old_lines,
                    "new_start": h.new_start,
                    "new_lines": h.new_lines,
                    "section": h.section,
                    "lines": [
                        [line.kind.value, line.text, line.old_no, line.new_no, line.no_newline]
                        for line in h.lines
                    ],
                }
                for h in self.hunks
            ],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DiffFile:
        return cls(
            old_path=data["old_path"],
            new_path=data["new_path"],
            status=FileStatus(data["status"]),
            binary=data["binary"],
            similarity=data["similarity"],
            old_mode=data["old_mode"],
            new_mode=data["new_mode"],
            old_blob=data.get("old_blob"),
            new_blob=data.get("new_blob"),
            hunks=[
                Hunk(
                    old_start=h["old_start"],
                    old_lines=h["old_lines"],
                    new_start=h["new_start"],
                    new_lines=h["new_lines"],
                    section=h["section"],
                    lines=[
                        DiffLine(LineKind(kind), text, old_no, new_no, no_newline)
                        for kind, text, old_no, new_no, no_newline in h["lines"]
                    ],
                )
                for h in data["hunks"]
            ],
        )


def unquote_c(text: str) -> str:
    """Decode a path that git printed in C-style quotes (with or without the quotes)."""
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    out = bytearray()
    i = 0
    while i < len(text):
        ch = text[i]
        if ch != "\\":
            out += ch.encode("utf-8")
            i += 1
            continue
        if i + 1 >= len(text):
            raise DiffParseError(f"dangling escape in {text!r}")
        nxt = text[i + 1]
        if nxt in _C_ESCAPES:
            out.append(_C_ESCAPES[nxt])
            i += 2
        elif nxt in "0123":
            digits = text[i + 1 : i + 4]
            if len(digits) != 3 or any(d not in "01234567" for d in digits):
                raise DiffParseError(f"bad octal escape in {text!r}")
            out.append(int(digits, 8))
            i += 4
        else:
            raise DiffParseError(f"unknown escape \\{nxt} in {text!r}")
    return out.decode("utf-8", errors="replace")


def _strip_prefix(path: str, prefix: str) -> str:
    if not path.startswith(prefix):
        raise DiffParseError(f"expected {prefix!r} prefix in {path!r}")
    return path[len(prefix) :]


def _marker_path(raw: str, prefix: str) -> str | None:
    """Path from a ---/+++ line body; None for /dev/null."""
    # Git appends a tab to names containing spaces, for GNU patch.
    raw = raw.removesuffix("\t")
    if raw == "/dev/null":
        return None
    return _strip_prefix(unquote_c(raw) if raw.startswith('"') else raw, prefix)


def _read_quoted(text: str, start: int) -> tuple[str, int]:
    """Read a C-quoted token starting at text[start] == '"'. Returns (token, index after it)."""
    i = start + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return text[start : i + 1], i + 1
        i += 1
    raise DiffParseError(f"unterminated quote in {text!r}")


def _header_paths(rest: str) -> tuple[str, str] | None:
    """Paths from `diff --git <a> <b>`. None when ambiguous; later headers then decide."""
    if rest.startswith('"'):
        a_token, pos = _read_quoted(rest, 0)
        b_token = rest[pos + 1 :]
        a = unquote_c(a_token)
        b = unquote_c(b_token) if b_token.startswith('"') else b_token
        return _strip_prefix(a, "a/"), _strip_prefix(b, "b/")
    quote_at = rest.find(' "b/')
    if quote_at != -1:
        return _strip_prefix(rest[:quote_at], "a/"), _strip_prefix(
            unquote_c(rest[quote_at + 1 :]), "b/"
        )
    # Unquoted on both sides: unambiguous only when old and new paths are equal.
    if (len(rest) - 5) % 2 == 0:
        half = (len(rest) - 5) // 2
        a, sep, b = rest[2 : 2 + half], rest[2 + half : 5 + half], rest[5 + half :]
        if rest.startswith("a/") and sep == " b/" and a == b:
            return a, b
    return None


def parse_diff(output: bytes | str) -> list[DiffFile]:
    text = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output
    # Split on \n only: content lines may contain \r or other characters str.splitlines splits on.
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    files: list[DiffFile] = []
    current: DiffFile | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            paths = _header_paths(line[len("diff --git ") :])
            current = DiffFile(
                old_path=paths[0] if paths else None, new_path=paths[1] if paths else None
            )
            files.append(current)
            i += 1
            continue
        if current is None:
            raise DiffParseError(f"content before the first file header: {line[:80]!r}")
        if line.startswith("@@"):
            i = _read_hunk(lines, i, current)
            continue
        _apply_header(line, current)
        i += 1

    for diff_file in files:
        if diff_file.old_path is None and diff_file.new_path is None:
            raise DiffParseError("could not determine a file path")
    return files


def _apply_header(line: str, current: DiffFile) -> None:  # noqa: PLR0912 - flat dispatch
    if line.startswith("new file mode "):
        current.status = FileStatus.ADDED
        current.new_mode = line.removeprefix("new file mode ")
        current.old_path = None
    elif line.startswith("deleted file mode "):
        current.status = FileStatus.DELETED
        current.old_mode = line.removeprefix("deleted file mode ")
        current.new_path = None
    elif line.startswith("old mode "):
        current.old_mode = line.removeprefix("old mode ")
    elif line.startswith("new mode "):
        current.new_mode = line.removeprefix("new mode ")
    elif line.startswith("similarity index "):
        current.similarity = int(line.removeprefix("similarity index ").rstrip("%"))
    elif line.startswith("rename from "):
        current.status = FileStatus.RENAMED
        current.old_path = unquote_c(line.removeprefix("rename from "))
    elif line.startswith("rename to "):
        current.new_path = unquote_c(line.removeprefix("rename to "))
    elif line.startswith("copy from "):
        current.status = FileStatus.COPIED
        current.old_path = unquote_c(line.removeprefix("copy from "))
    elif line.startswith("copy to "):
        current.new_path = unquote_c(line.removeprefix("copy to "))
    elif line.startswith("--- "):
        path = _marker_path(line[4:], "a/")
        if path is not None:
            current.old_path = path
    elif line.startswith("+++ "):
        path = _marker_path(line[4:], "b/")
        if path is not None:
            current.new_path = path
    elif line.startswith("Binary files ") or line == "GIT binary patch":
        current.binary = True
    elif line.startswith("index "):
        match = _INDEX_RE.match(line)
        if match:
            null = set("0")
            current.old_blob = None if set(match[1]) <= null else match[1]
            current.new_blob = None if set(match[2]) <= null else match[2]
    elif line.startswith("dissimilarity index "):
        pass
    else:
        raise DiffParseError(f"unexpected diff header line: {line[:80]!r}")


def _read_hunk(lines: list[str], start: int, current: DiffFile) -> int:
    match = _HUNK_RE.match(lines[start])
    if match is None:
        raise DiffParseError(f"bad hunk header: {lines[start][:80]!r}")
    old_start, new_start = int(match[1]), int(match[3])
    old_count = int(match[2]) if match[2] is not None else 1
    new_count = int(match[4]) if match[4] is not None else 1
    hunk = Hunk(old_start, old_count, new_start, new_count, match[5])
    current.hunks.append(hunk)

    old_no, new_no = old_start, new_start
    old_left, new_left = old_count, new_count
    i = start + 1
    while old_left > 0 or new_left > 0:
        if i >= len(lines):
            raise DiffParseError("diff ended inside a hunk")
        line = lines[i]
        tag, body = (line[:1], line[1:]) if line else (" ", "")
        if tag == " ":
            hunk.lines.append(DiffLine(LineKind.CONTEXT, body, old_no, new_no))
            old_no, new_no, old_left, new_left = old_no + 1, new_no + 1, old_left - 1, new_left - 1
        elif tag == "-":
            hunk.lines.append(DiffLine(LineKind.DELETE, body, old_no, None))
            old_no, old_left = old_no + 1, old_left - 1
        elif tag == "+":
            hunk.lines.append(DiffLine(LineKind.ADD, body, None, new_no))
            new_no, new_left = new_no + 1, new_left - 1
        elif tag == "\\":
            _mark_no_newline(hunk)
        else:
            raise DiffParseError(f"unexpected line in hunk: {line[:80]!r}")
        if old_left < 0 or new_left < 0:
            raise DiffParseError("hunk has more lines than its header declares")
        i += 1
    # A "\ No newline at end of file" marker can follow the last counted line.
    while i < len(lines) and lines[i].startswith("\\"):
        _mark_no_newline(hunk)
        i += 1
    return i


def _mark_no_newline(hunk: Hunk) -> None:
    if not hunk.lines:
        raise DiffParseError("no-newline marker before any line")
    last = hunk.lines[-1]
    hunk.lines[-1] = DiffLine(last.kind, last.text, last.old_no, last.new_no, no_newline=True)
