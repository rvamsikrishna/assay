from __future__ import annotations

import json

import pytest

from assay.db.models import (
    AgentRunStatus,
    AnchorStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    Severity,
    Verdict,
)
from assay.git.diff_parse import DiffSide, parse_diff
from assay.review.anchor import Anchor, check_anchor, fingerprint, locate, split_lines
from assay.review.categories import CATEGORIES, CATEGORY_SLUGS
from assay.review.schema import (
    AGENT_REVIEW_SCHEMA,
    MERGE_SCHEMA,
    TRIAGE_SCHEMA,
    WRITER_SCHEMA,
    ExtraRemark,
    RawFindingModel,
    parse_items,
)
from assay.review.verdict import (
    AgentFacts,
    FindingFacts,
    compute_verdict,
    heading_states,
    risk_severities,
)

FILE = [
    "import os",
    "",
    "def handler(request):",
    "    sort = request.args['sort']",
    "    query = f'SELECT * FROM orders ORDER BY {sort}'",
    "    return db.execute(query)",
    "",
    "def other():",
    "    return db.execute(query)",
]


class TestLocate:
    def test_exact_within_claimed_range_keeps_range(self) -> None:
        assert locate(FILE, "query = f'SELECT * FROM orders ORDER BY {sort}'", 4, 6) == (4, 6, True)

    def test_exact_multiline(self) -> None:
        quote = (
            "    sort = request.args['sort']\n    query = f'SELECT * FROM orders ORDER BY {sort}'"
        )
        assert locate(FILE, quote, 4, 5) == (4, 5, True)

    def test_claimed_range_smaller_than_quote(self) -> None:
        quote = "sort = request.args['sort']\nquery = f'SELECT"
        assert locate(FILE, quote, 4, 4) == (4, 5, True)

    def test_relocates_to_nearest(self) -> None:
        assert locate(FILE, "return db.execute(query)", 8, 8) == (9, 9, False)
        assert locate(FILE, "return db.execute(query)", 1, 1) == (6, 6, False)

    def test_strips_line_numbers_and_markers(self) -> None:
        assert locate(FILE, "     4 | sort = request.args['sort']", 4, 4) == (4, 4, True)
        assert locate(FILE, "+    sort = request.args['sort']", 4, 4) == (4, 4, True)

    def test_not_found_or_too_short(self) -> None:
        assert locate(FILE, "DROP TABLE users", 4, 4) is None
        assert locate(FILE, "", 4, 4) is None
        assert locate(FILE, "\n\n", 4, 4) is None
        assert locate(FILE, "os", 1, 1) is None

    def test_range_past_end_of_file(self) -> None:
        assert locate(FILE, "return db.execute(query)", 9, 40) == (9, 9, True)

    def test_split_lines(self) -> None:
        assert split_lines(b"a\r\nb\n") == ["a", "b"]
        assert split_lines(b"a") == ["a"]


DIFF = parse_diff(
    "diff --git a/old.py b/api.py\nsimilarity index 80%\nrename from old.py\nrename to api.py\n"
    "--- a/old.py\n+++ b/api.py\n@@ -3,3 +3,4 @@ def handler(request):\n"
    " def handler(request):\n-    sort = 'id'\n+    sort = request.args['sort']\n"
    "+    query = f'SELECT * FROM orders ORDER BY {sort}'\n     return db.execute(query)\n"
)
OLD_FILE = [
    "import os",
    "",
    "def handler(request):",
    "    sort = 'id'",
    "    return db.execute(query)",
]


def _read(side: DiffSide, path: str) -> list[str] | None:
    if side is DiffSide.RIGHT and path == "api.py":
        return FILE
    if side is DiffSide.LEFT and path == "old.py":
        return OLD_FILE
    return None


class TestCheckAnchor:
    def _check(self, **kwargs: object) -> Anchor:
        values: dict[str, object] = {
            "path": "api.py",
            "side": DiffSide.RIGHT,
            "start_line": 5,
            "end_line": 5,
            "quote": "query = f'SELECT * FROM orders ORDER BY {sort}'",
            "diff_files": {f.path: f for f in DIFF},
            "read_lines": _read,
        }
        values.update(kwargs)
        return check_anchor(**values)  # type: ignore[arg-type]

    def test_exact_in_diff(self) -> None:
        anchor = self._check()
        assert (anchor.status, anchor.start_line, anchor.end_line, anchor.in_diff) == (
            AnchorStatus.EXACT,
            5,
            5,
            True,
        )
        assert anchor.anchored

    def test_relocated_outside_diff(self) -> None:
        anchor = self._check(start_line=1, end_line=1, quote="def other():")
        assert (anchor.status, anchor.start_line, anchor.in_diff) == (
            AnchorStatus.RELOCATED,
            8,
            False,
        )

    def test_left_side_uses_old_path_of_rename(self) -> None:
        anchor = self._check(side=DiffSide.LEFT, start_line=4, end_line=4, quote="sort = 'id'")
        assert (anchor.status, anchor.in_diff) == (AnchorStatus.EXACT, True)

    def test_unanchored(self) -> None:
        anchor = self._check(quote="nothing like this")
        assert (anchor.status, anchor.in_diff, anchor.anchored) == (
            AnchorStatus.UNANCHORED,
            False,
            False,
        )

    def test_unknown_file(self) -> None:
        anchor = self._check(path="missing.py")
        assert anchor.status is AnchorStatus.UNANCHORED

    def test_file_outside_diff_is_never_in_diff(self) -> None:
        def read(_side: DiffSide, _path: str) -> list[str] | None:
            return FILE

        anchor = self._check(path="unchanged.py", read_lines=read)
        assert (anchor.status, anchor.in_diff) == (AnchorStatus.EXACT, False)


class TestFingerprint:
    def test_ignores_whitespace_and_line_numbers(self) -> None:
        a = fingerprint("O/R", "a.py", "  x = 1\n\n  y = 2  ", "security")
        b = fingerprint("o/r", "a.py", "x = 1\ny = 2", "security")
        assert a == b
        assert len(a) == 32

    def test_differs_by_category_and_path(self) -> None:
        base = fingerprint("o/r", "a.py", "x", "security")
        assert base != fingerprint("o/r", "a.py", "x", "correctness")
        assert base != fingerprint("o/r", "b.py", "x", "security")


class TestSchemas:
    def test_categories(self) -> None:
        assert len(CATEGORIES) == 9
        assert AGENT_REVIEW_SCHEMA["properties"]["categories_checked"]["items"]["enum"] == list(
            CATEGORY_SLUGS
        )

    def _strict(self, node: object) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                self._strict(value)
        elif isinstance(node, list):
            for value in node:
                self._strict(value)

    def test_every_object_is_strict(self) -> None:
        for schema in (AGENT_REVIEW_SCHEMA, WRITER_SCHEMA, TRIAGE_SCHEMA, MERGE_SCHEMA):
            self._strict(schema)
            json.dumps(schema)

    def test_raw_finding_validation(self) -> None:
        good = {
            "category": "security",
            "severity": "high",
            "title": " SQL injection ",
            "why_it_matters": "x",
            "detail": "y",
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 6,
            "end_line": 4,
            "quote": "q",
            "suggested_fix": None,
            "assumptions": ["", " callers pass user input "],
        }
        bad_category = {**good, "category": "style"}
        bad_line = {**good, "start_line": 0}
        valid, dropped = parse_items(RawFindingModel, [good, bad_category, bad_line, {"x": 1}])
        assert dropped == 3
        (finding,) = valid
        assert (finding.title, finding.start_line, finding.end_line) == ("SQL injection", 4, 6)
        assert finding.assumptions == ["callers pass user input"]

    def test_extra_remark_severity_is_limited(self) -> None:
        remark = {
            "category": "maintainability",
            "severity": "high",
            "path": "a",
            "side": "RIGHT",
            "start_line": 1,
            "end_line": 1,
            "quote": "x",
            "body": "b",
            "suggestion_code": None,
        }
        assert parse_items(ExtraRemark, [remark])[1] == 1
        assert parse_items(ExtraRemark, [{**remark, "severity": "nit"}])[1] == 0


def _finding(
    severity: Severity,
    confidence: ConfidenceTier,
    *,
    state: FindingState = FindingState.OPEN,
    category: str = "security",
) -> FindingFacts:
    return FindingFacts(category, severity, confidence, state, title=f"{severity.value} issue")


def _agent(status: AgentRunStatus = AgentRunStatus.DONE, **kwargs: object) -> AgentFacts:
    values: dict[str, object] = {
        "slug": "general",
        "required": True,
        "status": status,
        "categories": list(CATEGORY_SLUGS),
        "categories_checked": list(CATEGORY_SLUGS),
        "files_examined": ["a.py"],
    }
    values.update(kwargs)
    return AgentFacts(**values)  # type: ignore[arg-type]


class TestVerdict:
    def test_confirmed_high_needs_changes(self) -> None:
        verdict, reasons = compute_verdict(
            [_finding(Severity.HIGH, ConfidenceTier.CONFIRMED)], [_agent()]
        )
        assert verdict is Verdict.NEEDS_CHANGES
        assert reasons == ["confirmed high finding: high issue"]

    def test_a_posted_finding_still_needs_changes(self) -> None:
        # Posting a comment does not fix the code: a run that finishes after the review was
        # posted must give the same verdict.
        posted = _finding(Severity.CRITICAL, ConfidenceTier.CONFIRMED, state=FindingState.CONVERTED)
        verdict, reasons = compute_verdict([posted], [_agent()])
        assert verdict is Verdict.NEEDS_CHANGES
        assert reasons == ["confirmed critical finding: critical issue"]

    def test_risk_counts_what_the_page_shows_and_what_was_posted(self) -> None:
        def row(state: FindingState, tier: ConfidenceTier, severity: Severity) -> Finding:
            return Finding(state=state, confidence_tier=tier, severity=severity)

        findings = [
            row(FindingState.OPEN, ConfidenceTier.LIKELY, Severity.HIGH),
            row(FindingState.CONVERTED, ConfidenceTier.CONFIRMED, Severity.CRITICAL),
            # Hidden by default, set aside, or folded: not counted.
            row(FindingState.OPEN, ConfidenceTier.SPECULATIVE, Severity.MEDIUM),
            row(FindingState.DISMISSED, ConfidenceTier.CONFIRMED, Severity.HIGH),
            row(FindingState.FOLDED, ConfidenceTier.LIKELY, Severity.LOW),
        ]
        assert risk_severities(findings) == ["high", "critical"]

    def test_dismissed_findings_do_not_count(self) -> None:
        verdict, _ = compute_verdict(
            [_finding(Severity.CRITICAL, ConfidenceTier.CONFIRMED, state=FindingState.DISMISSED)],
            [_agent()],
        )
        assert verdict is Verdict.SAFE

    @pytest.mark.parametrize(
        ("findings", "agents", "reason"),
        [
            ([_finding(Severity.MEDIUM, ConfidenceTier.CONFIRMED)], [_agent()], "confirmed medium"),
            ([_finding(Severity.HIGH, ConfidenceTier.LIKELY)], [_agent()], "unverified high"),
            (
                [_finding(Severity.CRITICAL, ConfidenceTier.SPECULATIVE)],
                [_agent()],
                "unverified critical",
            ),
            ([], [_agent(AgentRunStatus.FAILED)], "required check 'general' failed"),
            ([], [_agent(AgentRunStatus.REFUSED)], "required check 'general' refused"),
            ([], [_agent(files_skipped={"b.py": "over budget"})], "covered only part"),
        ],
    )
    def test_careful_look(
        self, findings: list[FindingFacts], agents: list[AgentFacts], reason: str
    ) -> None:
        verdict, reasons = compute_verdict(findings, agents)
        assert verdict is Verdict.CAREFUL_LOOK
        assert reason in reasons[0]

    def test_safe(self) -> None:
        findings = [
            _finding(Severity.MEDIUM, ConfidenceTier.LIKELY),
            _finding(Severity.LOW, ConfidenceTier.CONFIRMED),
        ]
        optional_failed = _agent(AgentRunStatus.FAILED, slug="perf", required=False)
        assert compute_verdict(findings, [_agent(), optional_failed])[0] is Verdict.SAFE


class TestHeadingStates:
    def test_four_states(self) -> None:
        findings = [_finding(Severity.HIGH, ConfidenceTier.LIKELY, category="security")]
        general = _agent(categories_checked=[s for s in CATEGORY_SLUGS if s != "tests"])
        states = heading_states(findings, [general])
        assert states["security"].state == "findings"
        assert states["security"].finding_count == 1
        assert states["correctness"].state == "clean"
        assert states["correctness"].files_examined == ["a.py"]
        assert states["tests"].state == "not_checked"
        assert states["tests"].reason == "'general' did not report assessing it"

    def test_partial(self) -> None:
        agent = _agent(files_skipped={"big.py": "over budget"})
        findings = [_finding(Severity.LOW, ConfidenceTier.LIKELY, category="design")]
        states = heading_states(findings, [agent])
        assert states["correctness"].state == "partial"
        assert states["design"].reason == "partly checked"

    def test_failed_agent(self) -> None:
        agent = _agent(AgentRunStatus.FAILED, error="timeout")
        secret = _finding(Severity.CRITICAL, ConfidenceTier.CONFIRMED, category="security")
        states = heading_states([secret], [agent])
        assert states["correctness"].state == "not_checked"
        assert states["correctness"].reason == "'general' failed: timeout"
        assert states["security"].state == "findings"

    def test_rejected_findings_are_not_counted(self) -> None:
        rejected = _finding(
            Severity.HIGH, ConfidenceTier.LIKELY, state=FindingState.REJECTED, category="security"
        )
        states = heading_states([rejected], [_agent()])
        assert (states["security"].state, states["security"].finding_count) == ("clean", 0)
        assert compute_verdict([rejected], [_agent()])[0] is Verdict.SAFE

    def test_skipped_agent_gives_its_reason(self) -> None:
        design = _agent(
            AgentRunStatus.SKIPPED,
            slug="design",
            required=False,
            categories=["design"],
            categories_checked=None,
            reason="renames only",
        )
        states = heading_states([], [design])
        assert states["design"].state == "not_checked"
        assert states["design"].reason == "'design' skipped: renames only"

    def test_no_agents(self) -> None:
        states = heading_states([], [])
        assert states["design"].reason == "no agent covers this heading"

    def test_dismissed_not_counted_and_unknown_checked(self) -> None:
        dismissed = _finding(Severity.LOW, ConfidenceTier.LIKELY, state=FindingState.DISMISSED)
        states = heading_states([dismissed], [_agent(categories_checked=None)])
        assert states["security"].state == "clean"


class TestWhitespace:
    def test_code_keeps_indentation_and_blank_titles_fail(self) -> None:
        base = {
            "category": "security",
            "severity": "high",
            "title": "  t  ",
            "path": " a.py ",
            "side": "RIGHT",
            "start_line": 1,
            "end_line": 1,
            "quote": "    x = 1",
            "suggested_fix": {"code": "    x = 2\n"},
        }
        (finding,), _ = parse_items(RawFindingModel, [base])
        assert finding.suggested_fix is not None
        assert finding.suggested_fix.code == "    x = 2\n"
        assert finding.quote == "    x = 1"
        assert (finding.title, finding.path) == ("t", "a.py")
        assert parse_items(RawFindingModel, [{**base, "title": "   "}])[1] == 1


class TestMaskedQuotes:
    def test_placeholder_in_quote_matches_the_real_secret(self) -> None:
        lines = ["from app.db import connect", "", 'DB_PASSWORD = "s3cret-Passw0rd-123"']
        quote = 'DB_PASSWORD = "[REDACTED hard-coded credential]"'
        assert locate(lines, quote, 3, 3) == (3, 3, True)

    def test_placeholder_does_not_match_unrelated_lines(self) -> None:
        lines = ['OTHER = "value"', 'DB_PASSWORD = ""']
        assert locate(lines, 'DB_PASSWORD = "[REDACTED hard-coded credential]"', 1, 1) is None

    def test_regex_characters_around_placeholder_are_literal(self) -> None:
        lines = ['url = "postgres://u:hunter2@db(1).internal"']
        quote = 'url = "postgres://u:[REDACTED password in URL]@db(1).internal"'
        assert locate(lines, quote, 1, 1) == (1, 1, True)
