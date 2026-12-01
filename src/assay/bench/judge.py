"""The judge: which reference comments a generated comment expresses the same concern as.

Ported from AACR-Bench's evaluator, evaluation/judge.py (`match_llm_file_level`), at
github.com/alibaba/aacr-bench commit c99d126f17ada739d2b4d51d814b6c62a2aa4ab9.
Copyright the AACR-Bench authors (Alibaba); Apache License, Version 2.0 (see NOTICE).

Deviation from the original: the judge answers through a JSON schema (the gateway's
structured output: per-reference "verdicts" and the "matched" numbers) instead of free text
with a JSON array of numbers on its last line, so its answer is parsed without guessing. The
-Output- section of the prompt says so; the rest of the wording, the numbered list with line
ranges and the matching rule are the original's. It also runs on Assay's verifier model through
the gateway, so outbound text is masked and the cost logged.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Final

from assay.bench.dataset import Reference
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.services import Services

PURPOSE: Final = "bench_judge"
# Part of every cached judgement's key: a change to the prompt or schema invalidates them.
PROMPT_VERSION: Final = "aacr-file-level-1"

ROLE: Final = (
    "-Role-\n\nYou are an expert code reviewer comparing review comments for semantic equivalence."
)

_TASK: Final = """-Task-

Given a Generated Comment and a numbered list of Reference Comments (all from the same file: \
{path}), determine which Reference Comments express the same concern or suggestion as the \
Generated Comment.

Focus solely on semantic equivalence of the underlying issue — ignore differences in wording, \
tone, formatting, or exact line numbers. If the Generated Comment addresses the same core \
problem as a Reference Comment, include that Reference Comment's number.

-Generated Comment-
[L{lines}] {text}

-Reference Comments-
{references}

-Output-

For each Reference Comment, briefly state whether it matches and why (one line each), in \
"verdicts". Then list the matched numbers in "matched". If none match, "matched" is [].
"""

SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "match": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["number", "match", "reason"],
                "additionalProperties": False,
            },
        },
        "matched": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["verdicts", "matched"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Generated:
    """One of Assay's findings, as a review comment for scoring."""

    path: str
    start_line: int | None
    end_line: int | None
    text: str
    agents: tuple[str, ...] = ()
    severity: str = ""
    # False when the finding's quote was not found in the code (AnchorStatus.UNANCHORED).
    anchored: bool = True
    # What else the app knew about the finding, so a ranking or cut-off can be tried on cached
    # judgements without a new run. None of these reach the judge.
    confidence: str = ""
    # The verifier's status ("confirmed", "plausible", "not_run", ...), or "" when not checked.
    verification: str = ""
    has_fix: bool = False
    # Whether the PR page shows it by default: not speculative, and not below the strictness.
    shown: bool = True
    # The diff side its lines are on, "left" or "right" as the dataset writes it; "" when not
    # recorded (runs from before it was), which scoring reads as the right side, as posting does.
    side: str = ""

    @property
    def lines(self) -> str:
        return line_range(self.start_line, self.end_line)

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "text": self.text,
            "agents": list(self.agents),
            "severity": self.severity,
            "anchored": self.anchored,
            "confidence": self.confidence,
            "verification": self.verification,
            "has_fix": self.has_fix,
            "shown": self.shown,
            "side": self.side,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Generated:
        return cls(
            path=str(data["path"]),
            start_line=data.get("start_line"),
            end_line=data.get("end_line"),
            text=str(data["text"]),
            agents=tuple(data.get("agents", [])),
            severity=str(data.get("severity", "")),
            anchored=bool(data.get("anchored", True)),
            confidence=str(data.get("confidence", "")),
            verification=str(data.get("verification", "")),
            has_fix=bool(data.get("has_fix", False)),
            shown=bool(data.get("shown", True)),
            side=str(data.get("side", "")),
        )


def line_range(start: int | None, end: int | None) -> str:
    """`12-14` as the original writes ranges, or `?` without lines."""
    return f"{start}-{end}" if start and end else "?"


def build_prompt(path: str, generated: Generated, references: list[Reference]) -> str:
    numbered = "\n".join(
        f"{number}. [L{line_range(ref.start_line, ref.end_line)}] {ref.text}"
        for number, ref in enumerate(references, start=1)
    )
    return _TASK.format(path=path, lines=generated.lines, text=generated.text, references=numbered)


def parse_matched(data: dict[str, Any] | None, count: int) -> list[int]:
    """The 1-based reference numbers the judge matched, sorted, without repeats.

    Numbers outside 1..count and anything that is not an integer are dropped, as the original
    does. When "matched" is missing, the verdicts marked as matches are used instead.
    """
    if not isinstance(data, dict):
        return []
    raw = data.get("matched")
    if not isinstance(raw, list):
        verdicts = data.get("verdicts")
        raw = [
            v.get("number")
            for v in (verdicts if isinstance(verdicts, list) else [])
            if isinstance(v, dict) and v.get("match") is True
        ]
    return sorted(
        {n for n in raw if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= count}
    )


def cache_key(model: str, path: str, generated: Generated, references: list[Reference]) -> str:
    """What a judgement depends on: the prompt version, the model and the exact texts."""
    payload = json.dumps(
        [PROMPT_VERSION, model, build_prompt(path, generated, references)], ensure_ascii=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Judgement:
    matched: list[int]
    reasons: list[str]
    cost_usd: float
    model: str


class JudgeError(Exception):
    """The judge gave no usable answer; the judgement is retried on the next score."""


def judge(
    services: Services, path: str, generated: Generated, references: list[Reference]
) -> Judgement:
    model = services.model("verifier")
    request = LlmRequest(
        purpose=PURPOSE,
        model=model,
        system=[SystemBlock(ROLE)],
        user=build_prompt(path, generated, references),
        schema=SCHEMA,
        max_tokens=4000,
        effort="low",
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        raise JudgeError(str(exc)) from exc
    if result.refused or result.data is None:
        raise JudgeError("the judge declined to answer")
    verdicts = result.data.get("verdicts")
    reasons = [
        f"{v.get('number')}. {'match' if v.get('match') else 'no match'}: {v.get('reason', '')}"
        for v in (verdicts if isinstance(verdicts, list) else [])
        if isinstance(v, dict)
    ]
    return Judgement(
        matched=parse_matched(result.data, len(references)),
        reasons=reasons,
        cost_usd=result.cost_usd,
        model=result.model,
    )
