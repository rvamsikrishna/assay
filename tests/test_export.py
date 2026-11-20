from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assay.export import export_filename, fence, location, one_line, pr_markdown
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"
WHEN = datetime(2026, 11, 18, 9, 30, tzinfo=UTC)


class TestPieces:
    def test_fence_outgrows_backticks_inside(self) -> None:
        assert fence("x = 1\n") == "```\nx = 1\n```"
        assert fence("a ```` b", "suggestion") == "`````suggestion\na ```` b\n`````"

    def test_one_line(self) -> None:
        assert one_line(" a\n b |c ") == "a b \\|c"
        assert one_line(None) == ""

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ((None, None, None), "whole PR"),
            (("a.py", None, None), "`a.py`"),
            (("a.py", 3, 3), "`a.py:3`"),
            (("a.py", None, 3), "`a.py:3`"),
            (("a.py", 2, 4, "RIGHT"), "`a.py:2-4`"),
            (("a.py", 2, 4, "LEFT"), "`a.py:2-4` (old code)"),
        ],
    )
    def test_location(self, args: tuple[Any, ...], expected: str) -> None:
        assert location(*args) == expected

    def test_filename_is_safe(self) -> None:
        assert export_filename("acme/shop", 7) == "acme-shop-7-review.md"
        assert export_filename('a/"b c', 1) == "a--b-c-1-review.md"


def _bare_detail() -> dict[str, Any]:
    return {
        "pr": {
            "title": "",
            "repo": "acme/shop",
            "number": 3,
            "url": "https://github.com/acme/shop/pull/3",
            "author": None,
            "head_ref": None,
            "base_ref": None,
            "additions": 0,
            "deletions": 0,
            "changed_files": 0,
            "risk_score": None,
            "review_body": "",
        },
        "done_run": None,
        "snapshot": None,
        "explanation": None,
        "risk": [],
        "headings": [],
        "findings": [],
        "drafts": [],
        "posted_reviews": [],
    }


class TestDocument:
    def test_before_analysis(self) -> None:
        text = pr_markdown(_bare_detail(), [], WHEN)
        assert text.startswith("# (untitled)\n\n[acme/shop#3](https://github.com/acme/shop/pull/3)")
        assert "Reviewed at no analysed commit, exported 2026-11-18 09:30 UTC." in text
        assert "Not assessed yet." in text
        for absent in ("## Findings", "## My review", "## What was checked", "## Linked"):
            assert absent not in text
        assert text.endswith("\n")
        assert "\n\n\n" not in text

    def test_linked_prs_leave_out_this_one(self) -> None:
        linked = [
            {"repo": "acme/shop", "number": 3, "url": "u3", "title": "this", "is_current": True},
            {
                "repo": "acme/ledger",
                "number": 9,
                "url": "u9",
                "title": "PAY-7  Read\ncents",
                "verdict": "safe",
                "is_current": False,
            },
            {"repo": "acme/ui", "number": 2, "url": "u2", "title": "x", "verdict": None},
        ]
        text = pr_markdown(_bare_detail(), linked, WHEN)
        assert "## Linked pull requests" in text
        assert "- [acme/ledger#9](u9) PAY-7 Read cents (Safe to approve)" in text
        assert "- [acme/ui#2](u2) x (not assessed)" in text
        assert "[acme/shop#3](u3)" not in text

    def test_a_full_finding_and_review(self) -> None:
        detail = _bare_detail()
        detail["done_run"] = {"verdict": "careful_look", "verdict_reason": "", "summary": "Short."}
        detail["headings"] = [
            {
                "slug": "security",
                "label": "Security",
                "state": "partial",
                "reason": "One file",
                "finding_count": 1,
            },
        ]
        detail["findings"] = [
            {
                "category": "security",
                "severity": "medium",
                "confidence": "likely",
                "title": "Unsafe | join",
                "why_it_matters": "",
                "detail": "Detail.",
                "path": "a.py",
                "side": "LEFT",
                "start_line": 4,
                "end_line": 5,
                "anchor_status": "unanchored",
                "evidence": [{"path": "a.py", "start_line": 4, "end_line": 4, "quote": "x``y"}],
                "assumptions": ["Callers pass\nuser input"],
                "suggested_fix": {"start_line": 4, "end_line": 5, "code": "safe()\n"},
                "state": "open",
            }
        ]
        detail["drafts"] = [
            {
                "path": None,
                "side": None,
                "start_line": None,
                "end_line": None,
                "state": "posted",
                "origin": "finding",
                "body": "Overall note. ",
                "suggestion_code": "fixed()",
            }
        ]
        detail["posted_reviews"] = [
            {
                "event": "REQUEST_CHANGES",
                "html_url": "https://g/r/1",
                "posted_at": "2026-11-18T09:00:00+00:00",
                "comment_count": 1,
                "head_sha": "abcdef1234567890",
            }
        ]
        text = pr_markdown(detail, [], WHEN)
        assert "**Needs a careful look**\n" in text
        assert "## Summary\n\nShort." in text
        assert "| Security | Partly checked (1) | One file |" in text
        assert "### 1. [medium] Unsafe \\| join" in text
        assert "`a.py:4-5` (old code) · Security · likely confidence · could not be matched" in text
        assert "Evidence at `a.py:4`:\n\n```\nx``y\n```" in text
        assert "Assumes:\n\n- Callers pass user input" in text
        assert "Suggested replacement for `a.py:4-5`:\n\n```\nsafe()\n```" in text
        assert "**whole PR** (posted)\n\nOverall note.\n\n```suggestion\nfixed()\n```" in text
        assert (
            "- [request changes](https://g/r/1) on 2026-11-18 09:00, 1 comment, at `abcdef123456`"
            in text
        )


@pytest.fixture
def client(tmp_path: Path, h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    return TestClient(
        create_app(h.services, config, static_dir=tmp_path / "none"),
        headers={"x-assay-token": TOKEN, "origin": ORIGIN},
    )


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _drain(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


def test_export_endpoint(client: TestClient, h: Harness) -> None:
    pr_id = client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]["pr_id"]
    _drain(h)
    client.post(f"/api/prs/{pr_id}/review/generate")
    _drain(h)
    detail = client.get(f"/api/prs/{pr_id}").json()
    dismissed = detail["findings"][-1]
    client.post(f"/api/findings/{dismissed['id']}", json={"state": "dismissed"})
    selected = next(d for d in detail["drafts"] if d["start_line"] == 6)
    client.patch(f"/api/drafts/{selected['id']}", json={"state": "selected"})
    client.post(
        f"/api/prs/{pr_id}/drafts",
        json={"path": "api.py", "side": "RIGHT", "start_line": 7, "end_line": 7, "body": "Mine."},
    )

    response = client.get(f"/api/prs/{pr_id}/export.md")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="acme-shop-1-review.md"'
    text = response.text
    assert text.startswith("# Sortable orders\n")
    assert "· +1 -1 in 1 file\n" in text
    assert f"Reviewed at commit `{h.head_sha[:12]}`" in text
    assert "**Needs changes** · risk " in text
    assert "### Why\n\nLets clients sort the orders list." in text
    assert "### Reading order\n\n1. `config.py`" in text
    assert "| Design problems | Not checked |" in text
    assert "## Findings (3)" in text
    assert "Evidence at `api.py:6`:" in text
    assert f"- [{dismissed['severity']}] {dismissed['title']} (dismissed)" in text
    assert "## My review\n\n> Two problems to fix." in text
    assert "(to post)" in text
    assert "**`api.py:7`** (to post, my own)\n\nMine." in text
    assert client.get("/api/prs/999/export.md").status_code == 404
