"""Where lines of one version of a file are in another, through the diff between them.

Used to carry drafts to a new snapshot (pipeline.draft_carry) and to tell whether a posted
comment's lines changed later (outcomes).
"""

from __future__ import annotations

from assay.git.diff_parse import DiffFile, FileStatus, LineKind


def _map_line(diff_file: DiffFile, line: int) -> int | None:
    """Where an old line is in the new version, or None when it was changed or removed."""
    delta = 0
    for hunk in diff_file.hunks:
        last = hunk.old_start + hunk.old_lines - 1 if hunk.old_lines else hunk.old_start
        if hunk.old_lines and hunk.old_start <= line <= last:
            for diff_line in hunk.lines:
                if diff_line.old_no == line:
                    return diff_line.new_no if diff_line.kind is LineKind.CONTEXT else None
            return None  # pragma: no cover - every old line in a hunk's range is listed
        if last < line:
            delta += hunk.new_lines - hunk.old_lines
    return line + delta


def map_range(
    diff_file: DiffFile | None, path: str, start: int, end: int
) -> tuple[str, int, int] | None:
    """The same lines in the new version (path, start, end), or None if any of them changed.

    Lines inserted inside the range count as a change: the comment was about other code.
    """
    if diff_file is None:
        return path, start, end
    if diff_file.status is FileStatus.DELETED:
        return None
    mapped = [_map_line(diff_file, n) for n in range(start, end + 1)]
    if any(m is None for m in mapped):
        return None
    first, last = mapped[0], mapped[-1]
    if first is None or last is None or last - first != end - start:
        return None
    return diff_file.new_path or path, first, last
