"""JSON schemas sent as structured-output formats, and the models that validate responses.

The API enforces the schema; the pydantic models re-check it, because a response can still be
cut short or come from a fallback model.
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from assay.review.categories import CATEGORY_SLUGS

SeverityName = Literal["critical", "high", "medium", "low", "nit"]
SideName = Literal["RIGHT", "LEFT"]


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_STRING = {"type": "string"}
_INTEGER = {"type": "integer"}
_STRINGS = {"type": "array", "items": _STRING}
_NULLABLE_FIX = {
    "anyOf": [{"type": "null"}, _strict_object({"code": _STRING})],
}

_ANCHOR_PROPERTIES: dict[str, Any] = {
    "path": _STRING,
    "side": {"type": "string", "enum": ["RIGHT", "LEFT"]},
    "start_line": _INTEGER,
    "end_line": _INTEGER,
    "quote": _STRING,
}

FINDING_SCHEMA = _strict_object(
    {
        "category": {"type": "string", "enum": list(CATEGORY_SLUGS)},
        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "nit"]},
        "title": _STRING,
        "why_it_matters": _STRING,
        "detail": _STRING,
        **_ANCHOR_PROPERTIES,
        "suggested_fix": _NULLABLE_FIX,
        "assumptions": _STRINGS,
    }
)

AGENT_REVIEW_SCHEMA = _strict_object(
    {
        "findings": {"type": "array", "items": FINDING_SCHEMA},
        "files_examined": _STRINGS,
        "categories_checked": {
            "type": "array",
            "items": {"type": "string", "enum": list(CATEGORY_SLUGS)},
        },
    }
)

CONTRACT_FINDING_SCHEMA = _strict_object(
    {
        **FINDING_SCHEMA["properties"],
        "other_side": {
            "anyOf": [
                {"type": "null"},
                _strict_object(
                    {
                        "repo": _STRING,
                        "path": _STRING,
                        "start_line": _INTEGER,
                        "end_line": _INTEGER,
                        "quote": _STRING,
                    }
                ),
            ]
        },
        "fix_in": {"type": "string", "enum": ["this", "other", "both"]},
    }
)

CONTRACT_REVIEW_SCHEMA = _strict_object(
    {
        **AGENT_REVIEW_SCHEMA["properties"],
        "findings": {"type": "array", "items": CONTRACT_FINDING_SCHEMA},
    }
)

WRITER_SCHEMA = _strict_object(
    {
        "comments": {
            "type": "array",
            "items": _strict_object(
                {
                    "finding_id": _INTEGER,
                    "body": _STRING,
                    "suggestion_code": {"anyOf": [{"type": "null"}, _STRING]},
                }
            ),
        },
        "extra_remarks": {
            "type": "array",
            "items": _strict_object(
                {
                    "category": {"type": "string", "enum": list(CATEGORY_SLUGS)},
                    "severity": {"type": "string", "enum": ["low", "nit"]},
                    **_ANCHOR_PROPERTIES,
                    "body": _STRING,
                    "suggestion_code": {"anyOf": [{"type": "null"}, _STRING]},
                }
            ),
        },
        "summary": _STRING,
    }
)

VERDICT_REASON_SCHEMA = _strict_object({"reason": _STRING})

# Groups of files to review together (pipeline.grouping), by the index of each file in the list.
GROUPING_SCHEMA = _strict_object(
    {
        "file_groups": {
            "type": "array",
            "items": _strict_object(
                {"label": _STRING, "files": {"type": "array", "items": _INTEGER}}
            ),
        }
    }
)

PLAN_SCHEMA = _strict_object(
    {
        "summary": _STRING,
        "risks": {
            "type": "array",
            "items": _strict_object(
                {
                    "path": _STRING,
                    "risk": _STRING,
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                }
            ),
        },
    }
)

NODE_KINDS = (
    "entry_point",
    "function",
    "component",
    "data_store",
    "event",
    "external_service",
    "config",
)
EDGE_KINDS = ("calls", "reads", "writes", "emits", "consumes")
CHANGE_STATUSES = ("added", "modified", "removed", "unchanged")
_LOCATION = _strict_object({"path": _STRING, "start_line": _INTEGER, "end_line": _INTEGER})
DIAGRAM_SCHEMA = _strict_object(
    {
        "applicable": {"type": "boolean"},
        "reason": _STRING,
        "nodes": {
            "type": "array",
            "items": _strict_object(
                {
                    "id": _STRING,
                    "kind": {"type": "string", "enum": list(NODE_KINDS)},
                    "label": _STRING,
                    "status": {"type": "string", "enum": list(CHANGE_STATUSES)},
                    "description": _STRING,
                    "anchors": {"type": "array", "items": _LOCATION},
                }
            ),
        },
        "edges": {
            "type": "array",
            "items": _strict_object(
                {
                    "from": _STRING,
                    "to": _STRING,
                    "kind": {"type": "string", "enum": list(EDGE_KINDS)},
                    "status": {"type": "string", "enum": list(CHANGE_STATUSES)},
                    "evidence": {"type": "array", "items": _LOCATION},
                }
            ),
        },
    }
)

RECHECK_SCHEMA = _strict_object(
    {
        "status": {"type": "string", "enum": ["fixed", "still_present", "unclear"]},
        "reason": _STRING,
    }
)

RELOCATE_SCHEMA = _strict_object({"snippet": _STRING})

TRIAGE_SCHEMA = _strict_object(
    {
        "decisions": {
            "type": "array",
            "items": _strict_object(
                {"slug": _STRING, "run": {"type": "boolean"}, "reason": _STRING}
            ),
        }
    }
)

MERGE_SCHEMA = _strict_object(
    {
        "groups": {
            "type": "array",
            "items": _strict_object(
                {
                    "group": _INTEGER,
                    "clusters": {
                        "type": "array",
                        "items": _strict_object(
                            {
                                "finding_ids": {"type": "array", "items": _INTEGER},
                                "title": _STRING,
                                "why_it_matters": _STRING,
                                "detail": _STRING,
                            }
                        ),
                    },
                }
            ),
        }
    }
)

# Subjects whose findings a refutation cannot remove (see pipeline/verify.py), or none.
SubjectName = Literal[
    "memory_safety",
    "concurrency",
    "declaration_mismatch",
    "behaviour_change",
    "unused_parameter",
    "none",
]
PROTECTED_SUBJECTS: tuple[str, ...] = tuple(s for s in get_args(SubjectName) if s != "none")

# The reasoning, the evidence and the subject come before the decision on purpose: a model
# writes the properties in this order and commits to what it has already written, so the
# decision follows from the reading rather than the other way round. Nothing on the way to the
# API or to `claude -p --json-schema` sorts the keys; tests/test_verify.py checks the order.
POINT_FINDING_SCHEMA = _strict_object({**FINDING_SCHEMA["properties"], "comment": _STRING})
POINTS_SCHEMA = _strict_object(
    {
        "points": {
            "type": "array",
            "items": _strict_object(
                {
                    "point": _INTEGER,
                    "verdict": {
                        "type": "string",
                        "enum": ["holds", "does_not_hold", "unclear"],
                    },
                    "reason": _STRING,
                    "finding": {"anyOf": [{"type": "null"}, POINT_FINDING_SCHEMA]},
                }
            ),
        }
    }
)

REPLY_CHECK_SCHEMA = _strict_object(
    {
        "verdict": {"type": "string", "enum": ["reply_holds", "comment_stands", "partly"]},
        "reason": _STRING,
        "suggested_reply": _STRING,
    }
)

VERIFICATION_SCHEMA = _strict_object(
    {
        "notes": _STRING,
        "evidence": {
            "type": "array",
            "items": _strict_object(
                {
                    "path": _STRING,
                    "version": {"type": "string", "enum": ["head", "base"]},
                    "start_line": _INTEGER,
                    "end_line": _INTEGER,
                    "quote": _STRING,
                }
            ),
        },
        "protected_subject": {"type": "string", "enum": list(get_args(SubjectName))},
        "status": {"type": "string", "enum": ["confirmed", "plausible", "refuted"]},
        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "nit"]},
    }
)

# Several findings checked in one call (prompts.BATCH_VERIFIER): a decision for each, by number.
BATCH_VERIFICATION_SCHEMA = _strict_object(
    {
        "checks": {
            "type": "array",
            "items": _strict_object({"finding": _INTEGER, **VERIFICATION_SCHEMA["properties"]}),
        }
    }
)

# Findings screened before verification (pipeline.screening): plain yes-or-no facts about
# each, by number; code, not the model, decides what follows from them.
SCREENING_SCHEMA = _strict_object(
    {
        "screens": {
            "type": "array",
            "items": _strict_object(
                {
                    "finding": _INTEGER,
                    "reason": _STRING,
                    "pre_existing": {"type": "boolean"},
                    "opinion_only": {"type": "boolean"},
                    "needs_unshown_input": {"type": "boolean"},
                    "concrete_defect": {"type": "boolean"},
                }
            ),
        }
    }
)

EXPLANATION_SCHEMA = _strict_object(
    {
        "summary": _STRING,
        "why": _STRING,
        "how": _STRING,
        "files": {"type": "array", "items": _strict_object({"path": _STRING, "summary": _STRING})},
        "reading_order": _STRINGS,
        "claims": {
            "type": "array",
            "items": _strict_object(
                {
                    "claim": _STRING,
                    "status": {"type": "string", "enum": ["done", "partly", "missing", "unclear"]},
                    "where": _STRING,
                }
            ),
        },
        "beyond": _STRINGS,
    }
)

# Through Claude Code, the calls of one analysis that start with the shared pack (reviewers,
# plans, the explanation and the diagram) all send this one schema, each answering in its own
# field. Claude Code returns structured output through a tool made from the schema, and tools
# come before the system prompt in the cache: with a schema each, these calls shared nothing of
# the pack's cache entry. One field per kind of answer, none required. The contract agent keeps
# its own schema: its findings look like a reviewer's with more fields, and with both in one
# schema reviewers mixed them up and had their answers refused (3 of 4 in a live check).
SHARED_PACK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "review": AGENT_REVIEW_SCHEMA,
        "plan": PLAN_SCHEMA,
        "explanation": EXPLANATION_SCHEMA,
        "diagram": DIAGRAM_SCHEMA,
        # Medium findings checked together against the pack (pipeline.verify.check_together).
        "checks": BATCH_VERIFICATION_SCHEMA,
    },
    "required": [],
    "additionalProperties": False,
}


class _Model(BaseModel):
    # No global whitespace stripping: code (quotes, suggestions) must keep its indentation.
    model_config = ConfigDict(extra="ignore")


def _strip(value: object) -> object:
    """Runs before validation, so a whitespace-only value fails min_length."""
    return value.strip() if isinstance(value, str) else value


def _known_category(value: str) -> str:
    if value not in CATEGORY_SLUGS:
        raise ValueError(f"unknown category {value!r}")
    return value


class AnchorFields(_Model):
    path: str = Field(min_length=1)
    _path = field_validator("path", mode="before")(_strip)
    side: SideName = "RIGHT"
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    quote: str = ""

    @model_validator(mode="after")
    def _order_lines(self) -> AnchorFields:
        if self.end_line < self.start_line:
            self.start_line, self.end_line = self.end_line, self.start_line
        return self


class SuggestedFix(_Model):
    code: str


class OtherSide(_Model):
    """Where a contract finding's counterpart lives, in a linked PR's repository."""

    repo: str = Field(min_length=1)
    path: str = Field(min_length=1)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    quote: str = ""
    _repo = field_validator("repo", "path", mode="before")(_strip)


class RawFindingModel(AnchorFields):
    category: str
    severity: SeverityName
    title: str = Field(min_length=1)
    why_it_matters: str = ""
    _title = field_validator("title", mode="before")(_strip)
    detail: str = ""
    suggested_fix: SuggestedFix | None = None
    assumptions: list[str] = Field(default_factory=list)
    # Contract agent only.
    other_side: OtherSide | None = None
    fix_in: Literal["this", "other", "both"] | None = None

    _category = field_validator("category")(_known_category)

    @field_validator("assumptions")
    @classmethod
    def _drop_empty(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item.strip()]


class ReviewOutput(_Model):
    findings: list[dict[str, Any]] = Field(default_factory=list)
    files_examined: list[str] = Field(default_factory=list)
    categories_checked: list[str] = Field(default_factory=list)


class WriterComment(_Model):
    finding_id: int
    body: str = Field(min_length=1)
    _body = field_validator("body", mode="before")(_strip)
    suggestion_code: str | None = None


class ExtraRemark(AnchorFields):
    category: str
    severity: Literal["low", "nit"]
    body: str = Field(min_length=1)
    _body = field_validator("body", mode="before")(_strip)
    suggestion_code: str | None = None

    _category = field_validator("category")(_known_category)


class FileNote(_Model):
    path: str
    summary: str = ""


class ClaimCheck(_Model):
    claim: str = ""
    status: Literal["done", "partly", "missing", "unclear"] = "unclear"
    where: str = ""


class ExplanationOutput(_Model):
    summary: str = ""
    why: str = ""
    how: str = ""
    files: list[FileNote] = Field(default_factory=list)
    reading_order: list[str] = Field(default_factory=list)
    # Does it do what it says: each thing the PR's description or linked issue says it does, and
    # whether the diff does it; then changes neither mentions.
    claims: list[ClaimCheck] = Field(default_factory=list)
    beyond: list[str] = Field(default_factory=list)


class WriterOutput(_Model):
    comments: list[dict[str, Any]] = Field(default_factory=list)
    extra_remarks: list[dict[str, Any]] = Field(default_factory=list)
    summary: str = ""


class EvidenceItem(_Model):
    path: str = Field(min_length=1)
    _path = field_validator("path", mode="before")(_strip)
    version: Literal["head", "base"] = "head"
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    quote: str = Field(min_length=1)


class VerificationOutput(_Model):
    notes: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    # Missing from answers given before the field existed; those count as no protected subject.
    protected_subject: SubjectName = "none"
    status: Literal["confirmed", "plausible", "refuted"]
    severity: SeverityName


class PlanRisk(_Model):
    path: str = Field(min_length=1)
    risk: str = Field(min_length=1)
    severity: Literal["high", "medium", "low"] = "medium"
    _text = field_validator("path", "risk", mode="before")(_strip)


class PlanOutput(_Model):
    summary: str = ""
    risks: list[dict[str, Any]] = Field(default_factory=list)


class TriageDecision(_Model):
    slug: str
    run: bool
    reason: str = ""
    _reason = field_validator("reason", mode="before")(_strip)


class RecheckOutput(_Model):
    status: Literal["fixed", "still_present", "unclear"]
    reason: str = ""


class PointResult(_Model):
    point: int
    verdict: Literal["holds", "does_not_hold", "unclear"]
    reason: str = ""
    finding: dict[str, Any] | None = None


class PointsOutput(_Model):
    points: list[dict[str, Any]] = Field(default_factory=list)


class ReplyCheckOutput(_Model):
    verdict: Literal["reply_holds", "comment_stands", "partly"]
    reason: str = ""
    suggested_reply: str = ""


class RelocateOutput(_Model):
    snippet: str = ""


class TriageOutput(_Model):
    decisions: list[dict[str, Any]] = Field(default_factory=list)


class MergeCluster(_Model):
    finding_ids: list[int] = Field(default_factory=list)
    title: str = ""
    why_it_matters: str = ""
    detail: str = ""
    _title = field_validator("title", mode="before")(_strip)


class MergeGroup(_Model):
    group: int
    clusters: list[dict[str, Any]] = Field(default_factory=list)


class MergeOutput(_Model):
    groups: list[dict[str, Any]] = Field(default_factory=list)


def parse_items[T: BaseModel](model: type[T], items: list[dict[str, Any]]) -> tuple[list[T], int]:
    """Validate items one by one. Returns the valid ones and how many were dropped."""
    valid: list[T] = []
    dropped = 0
    for item in items:
        try:
            valid.append(model.model_validate(item))
        except ValidationError:
            dropped += 1
    return valid, dropped


FEATURE_OVERVIEW_SCHEMA = _strict_object(
    {
        "summary": _STRING,
        "order": {"type": "array", "items": _strict_object({"pr": _STRING, "reason": _STRING})},
        "flow": {
            "type": "array",
            "items": _strict_object({"from_repo": _STRING, "to_repo": _STRING, "what": _STRING}),
        },
        "risks": {"type": "array", "items": _strict_object({"text": _STRING, "prs": _STRINGS})},
        # Where a part of one PR's diagram connects to a part of another's, by node id.
        "links": {
            "type": "array",
            "items": _strict_object(
                {
                    "from_pr": _STRING,
                    "from_node": _STRING,
                    "to_pr": _STRING,
                    "to_node": _STRING,
                    "kind": {"type": "string", "enum": list(EDGE_KINDS)},
                    "what": _STRING,
                }
            ),
        },
    }
)


BATCH_OVERVIEW_SCHEMA = _strict_object(
    {
        "summary": _STRING,
        "changes": {"type": "array", "items": _strict_object({"pr": _STRING, "what": _STRING})},
        "outliers": {"type": "array", "items": _strict_object({"text": _STRING, "prs": _STRINGS})},
        "risks": {"type": "array", "items": _strict_object({"text": _STRING, "prs": _STRINGS})},
    }
)


class OrderStep(_Model):
    pr: str = ""
    reason: str = ""


class FlowStep(_Model):
    from_repo: str = ""
    to_repo: str = ""
    what: str = ""


class FeatureRisk(_Model):
    text: str = ""
    prs: list[str] = Field(default_factory=list)


class FeatureLink(_Model):
    from_pr: str = ""
    from_node: str = ""
    to_pr: str = ""
    to_node: str = ""
    kind: str = "calls"
    what: str = ""


class FeatureOverviewOutput(_Model):
    summary: str = ""
    order: list[OrderStep] = Field(default_factory=list)
    flow: list[FlowStep] = Field(default_factory=list)
    risks: list[FeatureRisk] = Field(default_factory=list)
    links: list[FeatureLink] = Field(default_factory=list)


class BatchChange(_Model):
    pr: str = ""
    what: str = ""


class BatchOverviewOutput(_Model):
    summary: str = ""
    changes: list[BatchChange] = Field(default_factory=list)
    outliers: list[FeatureRisk] = Field(default_factory=list)
    risks: list[FeatureRisk] = Field(default_factory=list)
