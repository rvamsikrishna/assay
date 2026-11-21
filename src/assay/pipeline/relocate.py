"""Anchor fallbacks for agent findings whose quoted code is not in the file they name.

Agents sometimes quote real code but name the wrong side or file, or paraphrase the code they
mean. Three fallbacks run before such a finding is written off as possibly invented:

1. Other side, no model: the quote is searched in the other version of the named file (the
   agent said the new version but quoted deleted lines, or the reverse).
2. Cross-file, no model: the quote is searched in the other changed files, the new version
   first, then the old. One file with a hit moves the finding there. When several files hit and
   exactly one of the hits is inside the diff, that one is taken; otherwise the finding stays
   unanchored, since a guess between files is worse than no anchor.
3. A second model call: the small model is given the named file's diff and the finding, and
   copies the code it is about. The answer counts only when that code is really in the diff
   (the normal anchor check, inside a hunk); otherwise the finding stays unanchored.

The model call is capped per analysis, skipped once the spending cap is reached, and a failure
only leaves the finding as it was. The model's answer is kept on the raw finding, so a
re-analysis that carries the finding forward checks that answer again instead of paying for
another call.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Final, Literal

from pydantic import ValidationError

from assay.analysis.context_pack import render_file_diff, skip_reason
from assay.db.models import AnchorStatus
from assay.git.diff_parse import DiffFile, DiffSide
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.budget import OVER_CAP, over_cap
from assay.pipeline.specialists import run_in_parallel
from assay.review.anchor import Anchor, ReadLines, check_anchor
from assay.review.prompts import RELOCATE
from assay.review.schema import RELOCATE_SCHEMA, RawFindingModel, RelocateOutput
from assay.services import Services

MAX_RELOCATIONS: Final = 10
# The key on a raw finding's payload that keeps the model's answer, {"snippet": ...}.
PAYLOAD_KEY: Final = "relocation"
_DIFF_CHARS: Final = 30_000
_DETAIL_CHARS: Final = 2_000
# The two line-number columns and the marker of a diff rendered by render_file_diff.
_RENDERED_PREFIX = re.compile(r"^[ \d]{6} [ \d]{6} [+\- ] ")

Method = Literal["other_side", "cross_file", "model"]


@dataclass(frozen=True)
class Recovery:
    """Where an unanchored finding was found after all, and how."""

    anchor: Anchor
    quote: str
    method: Method
    basis: str


@dataclass(frozen=True)
class Lost:
    """An unanchored finding, and the snippet a model gave for it in an earlier analysis."""

    raw: RawFindingModel
    earlier_snippet: str | None = None


@dataclass
class RelocationRecord:
    """How the fallbacks went in one analysis, kept in the run's config."""

    unanchored: int = 0
    other_side: int = 0
    cross_file: int = 0
    asked: int = 0
    recovered: int = 0
    not_asked: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def earlier_snippet(payload: dict[str, Any]) -> str | None:
    """The snippet a model gave for this raw finding before, if it was asked."""
    kept = payload.get(PAYLOAD_KEY)
    if isinstance(kept, dict) and isinstance(kept.get("snippet"), str):
        return str(kept["snippet"])
    return None


def _searchable(diff_file: DiffFile) -> bool:
    """Files whose content the agents saw; secret-bearing, binary and generated files are not."""
    return skip_reason(diff_file) is None


def _other(side: DiffSide) -> DiffSide:
    return DiffSide.LEFT if side is DiffSide.RIGHT else DiffSide.RIGHT


def _version(side: DiffSide) -> str:
    return "new" if side is DiffSide.RIGHT else "old"


def relocate_other_side(
    raw: RawFindingModel, diff_files: dict[str, DiffFile], read_lines: ReadLines
) -> Recovery | None:
    """The finding moved to the other version of its own file, if the quote is there."""
    side = _other(DiffSide(raw.side))
    anchor = check_anchor(
        path=raw.path,
        side=side,
        start_line=raw.start_line,
        end_line=raw.end_line,
        quote=raw.quote,
        diff_files=diff_files,
        read_lines=read_lines,
    )
    if not anchor.anchored:
        return None
    return Recovery(
        dataclasses.replace(anchor, status=AnchorStatus.RELOCATED),
        raw.quote,
        "other_side",
        f"quoted code found in the {_version(side)} version of the same file at lines "
        f"{anchor.start_line}-{anchor.end_line}, not the version the agent pointed at; moved; "
        "not independently verified",
    )


def relocate_across_files(
    raw: RawFindingModel, diff_files: dict[str, DiffFile], read_lines: ReadLines
) -> Recovery | None:
    """The finding moved to the one other changed file that holds its quote.

    When several files hold it, the one hit inside the diff wins if there is exactly one.
    """
    hits: list[Anchor] = []
    for path, diff_file in diff_files.items():
        if path == raw.path or not _searchable(diff_file):
            continue
        for side in (DiffSide.RIGHT, DiffSide.LEFT):
            anchor = check_anchor(
                path=path,
                side=side,
                start_line=raw.start_line,
                end_line=raw.end_line,
                quote=raw.quote,
                diff_files=diff_files,
                read_lines=read_lines,
            )
            if anchor.anchored:
                hits.append(anchor)
                break
    if len(hits) > 1:
        hits = [hit for hit in hits if hit.in_diff]
    if len(hits) != 1:
        return None
    anchor = dataclasses.replace(hits[0], status=AnchorStatus.RELOCATED)
    version = "" if anchor.side is DiffSide.RIGHT else " (old version)"
    return Recovery(
        anchor,
        raw.quote,
        "cross_file",
        f"quoted code found in {anchor.path}{version} at lines {anchor.start_line}-"
        f"{anchor.end_line}, not in {raw.path} where the agent pointed; moved; not "
        "independently verified",
    )


def clean_snippet(snippet: str) -> str:
    """The snippet without the diff's line-number columns, if the model copied them."""
    lines = snippet.split("\n")
    body = [line for line in lines if line.strip()]
    if body and all(_RENDERED_PREFIX.match(line) for line in body):
        return "\n".join(_RENDERED_PREFIX.sub("", line, count=1) for line in lines)
    return snippet


def relocate_payload(raw: RawFindingModel, diff_file: DiffFile) -> str:
    finding = {
        "title": raw.title,
        "why_it_matters": raw.why_it_matters,
        "detail": raw.detail[:_DETAIL_CHARS],
        "path": raw.path,
        "lines": f"{raw.start_line}-{raw.end_line}",
        "quoted_code_not_found": raw.quote,
    }
    return "\n".join(
        [
            f"<diff path={diff_file.path}>",
            render_file_diff(diff_file)[:_DIFF_CHARS],
            "</diff>",
            "",
            "Finding (JSON):",
            json.dumps(finding, indent=1),
        ]
    )


def anchor_snippet(
    raw: RawFindingModel, snippet: str, diff_files: dict[str, DiffFile], read_lines: ReadLines
) -> Anchor | None:
    """The snippet's place in the named file, on the finding's side first; only inside the diff."""
    code = clean_snippet(snippet)
    if not code.strip():
        return None
    first = DiffSide(raw.side)
    for side in (first, _other(first)):
        anchor = check_anchor(
            path=raw.path,
            side=side,
            start_line=raw.start_line,
            end_line=raw.end_line,
            quote=code,
            diff_files=diff_files,
            read_lines=read_lines,
        )
        if anchor.anchored and anchor.in_diff:
            return dataclasses.replace(anchor, status=AnchorStatus.RELOCATED)
    return None


def recovery_from_snippet(
    raw: RawFindingModel, snippet: str, diff_files: dict[str, DiffFile], read_lines: ReadLines
) -> Recovery | None:
    anchor = anchor_snippet(raw, snippet, diff_files, read_lines)
    if anchor is None:
        return None
    version = "" if anchor.side is DiffSide.RIGHT else " (old version)"
    return Recovery(
        anchor,
        clean_snippet(snippet).strip("\n"),
        "model",
        "anchor recovered by a second model call: the quoted code was not in the file, the "
        f"code it describes is at lines {anchor.start_line}-{anchor.end_line}{version}; not "
        "independently verified",
    )


def ask_relocation(
    services: Services, run_id: int, raw: RawFindingModel, diff_file: DiffFile
) -> str | None:
    """The snippet the small model copies for the finding, or None when it gave no answer."""
    request = LlmRequest(
        purpose="relocate",
        model=services.model("small"),
        system=[SystemBlock(RELOCATE)],
        user=relocate_payload(raw, diff_file),
        schema=RELOCATE_SCHEMA,
        max_tokens=2000,
        effort="low",
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError:
        return None
    if result.refused or result.data is None:
        return None
    try:
        return RelocateOutput.model_validate(result.data).snippet
    except ValidationError:
        return None


def _can_ask(raw: RawFindingModel, diff_files: dict[str, DiffFile]) -> bool:
    diff_file = diff_files.get(raw.path)
    return diff_file is not None and bool(diff_file.hunks) and _searchable(diff_file)


@dataclass
class Outcome:
    """The fallbacks' result for each lost finding, in order."""

    recoveries: list[Recovery | None]
    # Snippets the model gave in this analysis, by position, to keep on the raw findings.
    answers: dict[int, str]
    record: RelocationRecord


def recover_anchors(
    services: Services,
    run_id: int,
    lost: list[Lost],
    diff_files: dict[str, DiffFile],
    read_lines: ReadLines,
) -> Outcome:
    """A recovery, or None, for each unanchored finding, and a record of the work."""
    record = RelocationRecord(unanchored=len(lost))
    recoveries: list[Recovery | None] = []
    for item in lost:
        recovery = relocate_other_side(item.raw, diff_files, read_lines)
        if recovery is None:
            recovery = relocate_across_files(item.raw, diff_files, read_lines)
        recoveries.append(recovery)
    record.other_side = sum(1 for r in recoveries if r is not None and r.method == "other_side")
    record.cross_file = sum(1 for r in recoveries if r is not None and r.method == "cross_file")

    to_ask: list[int] = []
    tried_before = 0
    for index, item in enumerate(lost):
        if recoveries[index] is not None or not _can_ask(item.raw, diff_files):
            continue
        if item.earlier_snippet is not None:
            # Carried from an earlier analysis that already asked: check that answer again.
            tried_before += 1
            recoveries[index] = recovery_from_snippet(
                item.raw, item.earlier_snippet, diff_files, read_lines
            )
        else:
            to_ask.append(index)
    if tried_before:
        record.not_asked.append(
            f"{tried_before} not asked again: an earlier analysis already asked; its answer was "
            "checked again"
        )
    if len(to_ask) > MAX_RELOCATIONS:
        record.not_asked.append(
            f"{len(to_ask) - MAX_RELOCATIONS} not asked: only {MAX_RELOCATIONS} anchors are "
            "recovered by a model call per analysis"
        )
        to_ask = to_ask[:MAX_RELOCATIONS]
    skipped_for_cap: list[int] = []
    answers: dict[int, str] = {}

    def task(index: int, on_start: Callable[[], None]) -> None:
        on_start()
        if over_cap(services, run_id):
            skipped_for_cap.append(index)
            return
        raw = lost[index].raw
        snippet = ask_relocation(services, run_id, raw, diff_files[raw.path])
        if snippet is not None:
            answers[index] = snippet
            recoveries[index] = recovery_from_snippet(raw, snippet, diff_files, read_lines)

    run_in_parallel([partial(task, index) for index in to_ask])
    record.asked = len(to_ask) - len(skipped_for_cap)
    if skipped_for_cap:
        record.not_asked.append(f"{len(skipped_for_cap)} not asked: {OVER_CAP}")
    record.recovered = sum(1 for r in recoveries if r is not None and r.method == "model")
    return Outcome(recoveries, answers, record)
