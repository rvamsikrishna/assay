from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import DraftComment, DraftState, Job, JobStatus, PostedComment, ReviewEvent
from assay.github.posting import plan_review, post_review
from assay.github.rest import GitHubRest
from assay.github.urls import PrRef, parse_pr_ref
from assay.outcomes import read_threads, refresh
from assay.pipeline.analysis import (
    ANALYSE_JOB,
    get_or_create_pr,
    queue_analysis,
    run_analysis,
)
from assay.pipeline.drafts import generate_drafts
from assay.updates import check_updates
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import HEAD_API, NUMBER, READ_TOKEN, Harness

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


def _thread(comment_id: int, *, resolved: bool = False, comments: int = 1) -> dict[str, Any]:
    return {
        "isResolved": resolved,
        "isOutdated": False,
        "comments": {"totalCount": comments, "nodes": [{"databaseId": comment_id}]},
    }


def _posted(h: Harness) -> tuple[int, dict[int, PostedComment]]:
    """Analyse, draft, select everything and post it; the posted comments by line."""
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    generate_drafts(h.services, run_id)
    with session_scope(h.sessions) as session:
        for draft in session.scalars(select(DraftComment)):
            draft.state = DraftState.SELECTED
        for job in session.scalars(select(Job).where(Job.type == ANALYSE_JOB)):
            job.status = JobStatus.DONE
    fingerprint = plan_review(h.services, pr_id, ReviewEvent.COMMENT, "Review.").fingerprint
    post_review(h.services, pr_id, ReviewEvent.COMMENT, "Review.", expected_fingerprint=fingerprint)
    return pr_id, _comments(h)


def _comments(h: Harness) -> dict[int, PostedComment]:
    with h.sessions() as session:
        rows = list(session.scalars(select(PostedComment)))
        for row in rows:
            session.expunge(row)
        return {c.line: c for c in rows}


def _push(h: Harness, content: str) -> None:
    h.remote.checkout("feature")
    h.remote.write("api.py", content)
    sha = h.remote.commit("address review")
    h.remote.checkout("main")
    h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
    h.pull.head_sha = sha


class TestReadThreads:
    def test_pages_and_replies(self) -> None:
        pages = [
            {
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                "nodes": [_thread(1, resolved=True, comments=3), {"comments": {"nodes": []}}],
            },
            {"pageInfo": {"hasNextPage": False}, "nodes": [_thread(2)]},
        ]
        seen: list[Any] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(json.loads(request.content)["variables"]["after"])
            page = pages[len(seen) - 1]
            data = {"repository": {"pullRequest": {"reviewThreads": page}}}
            return httpx2.Response(200, json={"data": data})

        rest = GitHubRest(READ_TOKEN, http=httpx2.Client(transport=httpx2.MockTransport(handler)))
        threads = read_threads(rest, PrRef("o", "r", 1))
        assert threads is not None
        assert seen == [None, "c1"]
        assert (threads[1].resolved, threads[1].replies) == (True, 2)
        assert (threads[2].resolved, threads[2].replies) == (False, 0)

    def test_unreadable(self) -> None:
        def handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json={"errors": [{"message": "no"}]})

        rest = GitHubRest(READ_TOKEN, http=httpx2.Client(transport=httpx2.MockTransport(handler)))
        assert read_threads(rest, PrRef("o", "r", 1)) is None


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


class TestRefresh:
    def test_resolved_replies_and_changed_lines(self, h: Harness) -> None:
        pr_id, before = _posted(h)
        assert {5, 6, 11} <= set(before)
        assert all(c.github_comment_id for c in before.values())
        h.pull.review_threads = [
            _thread(before[6].github_comment_id or 0, resolved=True, comments=3),
            _thread(before[11].github_comment_id or 0),
        ]
        # The author rewrites the query line (6); line 5 above it and the rest stay as they are.
        _push(h, HEAD_API.replace("ORDER BY {sort}", "ORDER BY {ALLOWED[sort]}"))
        assert check_updates(h.services, [pr_id]) == {"updated": 1}

        after = _comments(h)
        assert (after[6].thread_resolved, after[6].replies) == (True, 2)
        assert after[6].anchored_lines_changed is True
        assert after[6].outdated is True
        assert (after[11].thread_resolved, after[11].replies) == (False, 0)
        assert after[11].anchored_lines_changed is False
        assert after[5].anchored_lines_changed is False
        # No thread for line 5's comment: its thread state stays unknown.
        assert after[5].thread_resolved is None
        assert all(c.outcome_checked_at is not None for c in after.values())

    def test_threads_unreadable_still_records_changed_lines(self, h: Harness) -> None:
        pr_id, _before = _posted(h)
        h.github.graphql = False
        _push(h, HEAD_API.replace("ORDER BY {sort}", "ORDER BY {ALLOWED[sort]}"))
        check_updates(h.services, [pr_id])
        after = _comments(h)
        assert after[6].anchored_lines_changed is True
        assert after[6].thread_resolved is None

    def test_counts(self, h: Harness) -> None:
        pr_id, before = _posted(h)
        h.pull.review_threads = [
            _thread(before[6].github_comment_id or 0, resolved=True, comments=2)
        ]
        assert refresh(h.services, pr_id) == {"resolved": 1, "lines_changed": 0, "replies": 1}

    def test_no_posted_comments_reads_nothing(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
            pr_id = pr.id
        run_analysis(h.services, run_id)
        check_updates(h.services, [pr_id])
        assert refresh(h.services, pr_id) == {}
        queries = [
            r.body["query"]
            for r in h.github.requests
            if r.path == "/graphql" and isinstance(r.body, dict)
        ]
        assert not any("reviewThreads" in q for q in queries)

    def test_unknown_pr(self, h: Harness) -> None:
        assert refresh(h.services, 999) == {}


class TestView:
    def test_posted_review_lists_its_comments(self, h: Harness) -> None:
        pr_id, before = _posted(h)
        h.pull.review_threads = [_thread(before[6].github_comment_id or 0, resolved=True)]
        refresh(h.services, pr_id)
        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        client = TestClient(
            create_app(h.services, config, static_dir=None),
            headers={"x-assay-token": TOKEN, "origin": ORIGIN},
        )
        review = client.get(f"/api/prs/{pr_id}").json()["posted_reviews"][0]
        by_line = {c["line"]: c for c in review["comments"]}
        assert by_line[6]["resolved"] is True
        assert by_line[6]["replies"] == 0
        assert by_line[6]["lines_changed"] is None
        assert by_line[11]["resolved"] is None
        assert set(by_line[6]) == {
            "id",
            "path",
            "side",
            "line",
            "start_line",
            "html_url",
            "body",
            "outdated",
            "resolved",
            "lines_changed",
            "replies",
        }
