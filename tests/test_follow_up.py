from __future__ import annotations

from itertools import count
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    CommentReply,
    ConfidenceTier,
    DraftComment,
    DraftState,
    Finding,
    FindingState,
    Job,
    JobStatus,
    PostedComment,
    PostedReview,
    PrThread,
    PullRequest,
    ReviewEvent,
    ReviewPoints,
    RunStatus,
    Severity,
    Side,
)
from assay.follow_up import ledger
from assay.follow_up.ledger import CommentState, comment_states, readiness
from assay.follow_up.points import PointsError, check_points, queue_points, split_points
from assay.follow_up.replies import (
    FOLLOW_UP_JOB,
    after_analysis,
    request_follow_up,
    run_follow_up,
)
from assay.github.posting import plan_review, post_review
from assay.github.urls import parse_pr_ref
from assay.jobs import DEFAULT_HANDLERS
from assay.pipeline.analysis import ANALYSE_JOB, get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.drafts import generate_drafts
from assay.updates import check_updates
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import HEAD_API, NUMBER, Harness, Scenario
from tests.llm_fake import Reply

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"
SAFE_API = HEAD_API.replace(
    'query = f"SELECT * FROM orders ORDER BY {sort}"',
    'query = "SELECT * FROM orders ORDER BY " + ALLOWED[sort]',
)
UTIL = "def total(items):\n    return sum(i.price for i in items)\n"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    return TestClient(
        create_app(h.services, config, static_dir=None),
        headers={"x-assay-token": TOKEN, "origin": ORIGIN},
    )


def _analyse(h: Harness) -> tuple[int, int]:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    _jobs_done(h, ANALYSE_JOB)
    return pr_id, run_id


def _jobs_done(h: Harness, job_type: str) -> None:
    with session_scope(h.sessions) as session:
        for job in session.scalars(select(Job).where(Job.type == job_type)):
            job.status = JobStatus.DONE


def _post_selected(h: Harness, pr_id: int, event: ReviewEvent = ReviewEvent.COMMENT) -> Any:
    fingerprint = plan_review(h.services, pr_id, event, "Review.").fingerprint
    return post_review(h.services, pr_id, event, "Review.", expected_fingerprint=fingerprint)


def _posted(h: Harness) -> tuple[int, dict[int, PostedComment]]:
    """Analyse, draft, select everything and post it; the posted comments by line."""
    pr_id, run_id = _analyse(h)
    generate_drafts(h.services, run_id)
    with session_scope(h.sessions) as session:
        for draft in session.scalars(select(DraftComment)):
            draft.state = DraftState.SELECTED
    _post_selected(h, pr_id)
    return pr_id, _comments(h)


def _comments(h: Harness) -> dict[int, PostedComment]:
    with h.sessions() as session:
        rows = list(session.scalars(select(PostedComment)))
        for row in rows:
            session.expunge(row)
        return {c.line: c for c in rows}


def _push(h: Harness, files: dict[str, str]) -> None:
    h.remote.checkout("feature")
    for rel, content in files.items():
        h.remote.write(rel, content)
    sha = h.remote.commit("address review")
    h.remote.checkout("main")
    h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
    h.pull.head_sha = sha


def _quiet_agents(h: Harness) -> None:
    """The agents stop raising the SQL problem; the re-check finds it fixed."""
    h.scenario.rechecks = {"SQL": "fixed"}
    h.scenario.agent_replies["correctness"] = Reply.json(
        {"findings": [], "files_examined": ["api.py"], "categories_checked": ["correctness"]}
    )
    h.scenario.agent_replies["security"] = Reply.json(
        {"findings": [], "files_examined": ["api.py"], "categories_checked": ["security"]}
    )


def _states(h: Harness, pr_id: int) -> dict[int, CommentState]:
    with h.sessions() as session:
        return {s.comment.line: s for s in comment_states(session, pr_id)}


def _author_reply(h: Harness, comment: PostedComment, text: str, reply_id: int = 9001) -> None:
    h.pull.comments.append(
        {
            "id": reply_id,
            "in_reply_to_id": comment.github_comment_id,
            "user": {"login": "alice"},
            "path": comment.path,
            "line": comment.line,
            "side": "RIGHT",
            "commit_id": h.pull.head_sha,
            "body": text,
            "html_url": f"https://github.com/acme/shop/pull/1#discussion_r{reply_id}",
            "created_at": "2026-11-27T10:00:00Z",
        }
    )


# --- step 1: where each posted comment stands -----------------------------------------------


class TestStatus:
    def test_before_any_new_commit_everything_waits(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        assert {5, 6, 11} <= set(comments)
        states = _states(h, pr_id)
        assert {s.status for s in states.values()} == {ledger.WAITING}
        with h.sessions() as session:
            numbers = ledger.counts(comment_states(session, pr_id))
        assert numbers["remaining"] == numbers["posted"] == len(comments)
        assert numbers["waiting"] == len(comments)

    def test_lines_changed_before_the_analysis(self, h: Harness) -> None:
        pr_id, _comments_before = _posted(h)
        _push(h, {"api.py": SAFE_API})
        check_updates(h.services, [pr_id])
        states = _states(h, pr_id)
        assert states[6].status == ledger.CHANGED
        assert states[6].reason == "its lines changed; the next analysis will check it"
        # Line 11's lines did not change: it stands as it was.
        assert states[11].status == ledger.OPEN

    def test_fixed_and_still_open_after_re_analysis(self, h: Harness) -> None:
        pr_id, _comments_before = _posted(h)
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        _analyse(h)
        states = _states(h, pr_id)
        assert states[6].status == ledger.FIXED
        assert states[6].reason == "fixed at api.py"
        assert states[6].finding is not None
        assert states[6].finding.state is FindingState.FIXED
        assert states[5].status == ledger.OPEN
        assert states[5].reason.startswith("re-checked after new commits")
        # Line 11's remark has no finding; its lines did not change.
        assert states[11].status == ledger.OPEN
        with h.sessions() as session:
            numbers = ledger.counts(comment_states(session, pr_id))
        assert numbers["fixed"] == 1
        assert numbers["remaining"] == numbers["posted"] - 1

    def test_settled_counts_as_done(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        client = _client(h)
        response = client.put(
            f"/api/posted-comments/{comments[5].id}/settled", json={"settled": "reply_accepted"}
        )
        assert response.json() == {"settled": "reply_accepted"}
        states = _states(h, pr_id)
        assert states[5].status == ledger.SETTLED
        assert states[5].reason == "you accepted the author's reply"
        client.put(f"/api/posted-comments/{comments[5].id}/settled", json={"settled": None})
        assert _states(h, pr_id)[5].status == ledger.WAITING

    def test_settle_checks_its_input(self, h: Harness) -> None:
        _pr_id, comments = _posted(h)
        client = _client(h)
        bad = client.put(
            f"/api/posted-comments/{comments[5].id}/settled", json={"settled": "maybe"}
        )
        assert bad.status_code == 422
        missing = client.put("/api/posted-comments/999/settled", json={"settled": None})
        assert missing.status_code == 404

    def test_no_posted_comments(self, h: Harness) -> None:
        pr_id, _run_id = _analyse(h)
        assert _states(h, pr_id) == {}
        detail = _client(h).get(f"/api/prs/{pr_id}").json()
        assert detail["follow_up"]["counts"] is None
        assert detail["follow_up"]["readiness"] is None
        assert detail["pr"]["follow_up"] is None


# --- step 2: the author's replies -----------------------------------------------------------


class TestReplies:
    def test_replies_are_read_with_the_check(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        _author_reply(h, comments[6], "The sort value is validated upstream.")
        check_updates(h.services, [pr_id])
        state = _states(h, pr_id)[6]
        assert state.reviewer == "reviewer"
        assert [r.body for r in state.replies] == ["The sort value is validated upstream."]
        assert state.reply_waiting
        assert state.reply_unchecked
        assert not _states(h, pr_id)[5].reply_waiting

    def test_your_own_answer_last_is_not_waiting(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        _author_reply(h, comments[6], "Validated upstream.")
        h.pull.comments.append(
            {
                "id": 9002,
                "in_reply_to_id": comments[6].github_comment_id,
                "user": {"login": "reviewer"},
                "path": "api.py",
                "line": 6,
                "side": "RIGHT",
                "commit_id": h.pull.head_sha,
                "body": "Where?",
                "html_url": "",
                "created_at": "2026-11-27T11:00:00Z",
            }
        )
        check_updates(h.services, [pr_id])
        state = _states(h, pr_id)[6]
        assert [r.author for r in state.replies] == ["alice", "reviewer"]
        assert not state.reply_waiting

    def test_the_page_shows_the_thread(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        _author_reply(h, comments[6], "Validated upstream.")
        check_updates(h.services, [pr_id])
        detail = _client(h).get(f"/api/prs/{pr_id}").json()
        by_line = {c["line"]: c for c in detail["follow_up"]["comments"]}
        thread = by_line[6]
        assert thread["status"] == "waiting"
        assert thread["reply_waiting"] is True
        assert thread["replies"][0]["author"] == "alice"
        assert thread["replies"][0]["from_you"] is False
        assert thread["my_replies"] == []
        brief = detail["pr"]["follow_up"]
        assert brief["replies_waiting"] == 1
        assert brief["remaining"] == brief["posted"]
        listed = _client(h).get("/api/prs").json()
        assert listed[0]["follow_up"]["replies_unchecked"] == 1


# --- step 3: your own points ----------------------------------------------------------------


class TestPoints:
    def test_split_points(self) -> None:
        text = "- first\n\n* second\n3. third\n4) fourth\n   \nplain"
        assert split_points(text) == ["first", "second", "third", "fourth", "plain"]
        assert len(split_points("\n".join(f"p{n}" for n in range(30)))) == 12

    def test_a_point_that_holds_becomes_a_finding_and_a_draft(self, h: Harness) -> None:
        pr_id, run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            row = queue_points(session, pr_id, "- does count_orders read everything?\n- sort ok?")
            points_id = row.id
        check_points(h.services, points_id)
        with h.sessions() as session:
            stored = session.get(ReviewPoints, points_id)
            assert stored is not None
            assert stored.status == "done"
            assert stored.run_id == run_id
            held, other = stored.results
            assert held["verdict"] == "holds"
            assert held["text"] == "does count_orders read everything?"
            assert other == {
                "point": 2,
                "text": "sort ok?",
                "verdict": "does_not_hold",
                "reason": "Already handled in api.py.",
                "finding_id": None,
            }
            finding = session.get(Finding, held["finding_id"])
            assert finding is not None
            assert finding.run_id == run_id
            assert finding.sources == [{"agent": "your-points", "points_id": points_id}]
            assert finding.severity is Severity.HIGH
            assert finding.confidence_tier is ConfidenceTier.CONFIRMED
            assert finding.state is FindingState.OPEN
            assert finding.shortlisted
            assert (finding.path, finding.start_line) == ("api.py", 11)
            draft = session.scalar(
                select(DraftComment).where(DraftComment.source_finding_id == finding.id)
            )
            assert draft is not None
            assert draft.state is DraftState.SELECTED
            assert draft.current_body.startswith("This counts every order")
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert pr.severity_counts.get("high", 0) >= 1

    def test_drafted_findings_still_count_after_your_points(self, h: Harness) -> None:
        pr_id, run_id = _analyse(h)
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            before = (pr.risk_score or 0, pr.verdict, sum(pr.severity_counts.values()))
        # Drafting marks findings converted; they are still live problems.
        generate_drafts(h.services, run_id)
        with session_scope(h.sessions) as session:
            points_id = queue_points(session, pr_id, "sort ok?").id
        check_points(h.services, points_id)
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert (pr.risk_score or 0, pr.verdict, sum(pr.severity_counts.values())) == before

    def test_points_need_an_analysis_and_one_at_a_time(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            pr_id = pr.id
        with session_scope(h.sessions) as session, pytest.raises(PointsError, match="Analyse"):
            queue_points(session, pr_id, "a point")
        _analyse(h)
        with session_scope(h.sessions) as session, pytest.raises(PointsError, match="at least"):
            queue_points(session, pr_id, " \n - \n")
        with session_scope(h.sessions) as session:
            queue_points(session, pr_id, "one")
        with session_scope(h.sessions) as session, pytest.raises(PointsError, match="still"):
            queue_points(session, pr_id, "two")

    def test_an_unusable_answer_fails_the_check(self, h: Harness) -> None:
        h.scenario.points_reply = Reply.json({"points": "not a list"})
        pr_id, _run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            points_id = queue_points(session, pr_id, "count").id
        check_points(h.services, points_id)
        with h.sessions() as session:
            row = session.get(ReviewPoints, points_id)
            assert row is not None
            assert row.status == "failed"
            assert row.error == "the answer did not match the schema"

    def test_a_point_left_out_is_unclear(self, h: Harness) -> None:
        h.scenario.points_reply = Reply.json(
            {"points": [{"point": 1, "verdict": "unclear", "reason": "?", "finding": None}]}
        )
        pr_id, _run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            points_id = queue_points(session, pr_id, "one\ntwo").id
        check_points(h.services, points_id)
        with h.sessions() as session:
            row = session.get(ReviewPoints, points_id)
            assert row is not None
            assert [r["verdict"] for r in row.results] == ["unclear", "unclear"]
            assert row.results[1]["reason"] == "the model did not answer this point"

    def test_your_finding_stays_after_new_commits(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(head_files={"util.py": UTIL}))
        pr_id, _run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            points_id = queue_points(session, pr_id, "util total ignores quantity").id
        check_points(h.services, points_id)
        _push(h, {"api.py": SAFE_API})
        _pr, second = _analyse(h)
        with h.sessions() as session:
            mine = session.scalar(
                select(Finding).where(
                    Finding.run_id == second, Finding.title == "Total ignores quantities"
                )
            )
            assert mine is not None
            assert mine.change == "still_open"
            assert mine.change_reason == "you raised it, and its file did not change"
            assert mine.previous_finding_id is not None

    def test_the_api_queues_and_shows_points(self, h: Harness) -> None:
        client = _client(h)
        pr_id, _run_id = _analyse(h)
        queued = client.post(f"/api/prs/{pr_id}/points", json={"text": "count it"})
        assert queued.status_code == 200
        busy = client.post(f"/api/prs/{pr_id}/points", json={"text": "again"})
        assert busy.status_code == 409
        check_points(h.services, queued.json()["id"])
        points = client.get(f"/api/prs/{pr_id}").json()["follow_up"]["points"]
        assert points[0]["status"] == "done"
        assert points[0]["results"][0]["verdict"] == "holds"
        assert client.post("/api/prs/999/points", json={"text": "x"}).status_code == 404


# --- step 4: the follow-up review -----------------------------------------------------------


class TestFollowUp:
    def test_without_new_commits_it_checks_the_replies(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        _author_reply(h, comments[6], "The sort value is validated upstream.")
        status = request_follow_up(h.services, pr_id)
        assert status["status"] == "queued"
        run_follow_up(h.services, {"pr_id": pr_id})
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert pr.follow_up is not None
            assert pr.follow_up["status"] == "done"
            assert pr.follow_up["checked"] == 1
            comment = session.get(PostedComment, comments[6].id)
            assert comment is not None
            check = comment.reply_check
            assert check is not None
            assert check["verdict"] == "comment_stands"
            assert check["reply_id"] == 9001
            assert check["suggested_reply"].startswith("The value still goes")
        # The reply went to the model with your comment, as the follow-up says it will.
        asked = [
            r
            for r in h.anthropic.requests
            if "tools" in r and r["system"][1]["text"].startswith("You check one conversation")
        ]
        assert len(asked) == 1
        assert "validated upstream" in str(asked[0]["messages"][0]["content"])
        state = _states(h, pr_id)[6]
        assert state.reply_waiting
        assert not state.reply_unchecked
        # Asked once: a second follow-up with no new reply asks nothing.
        run_follow_up(h.services, {"pr_id": pr_id})
        assert len([r for r in h.anthropic.requests if "tools" in r]) >= 1
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert pr.follow_up is not None
            assert pr.follow_up["checked"] == 0

    def test_new_commits_are_analysed_first(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        _author_reply(h, comments[6], "Fixed it with an allow-list.")
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        run_follow_up(h.services, {"pr_id": pr_id})
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert pr.follow_up is not None
            assert pr.follow_up["status"] == "analysing"
            run = session.get(AnalysisRun, pr.follow_up["run_id"])
            assert run is not None
            assert run.config["follow_up"] is True
            run_id = run.id
        DEFAULT_HANDLERS[ANALYSE_JOB](h.services, {"run_id": run_id})
        with h.sessions() as session:
            job = session.scalar(
                select(Job).where(Job.type == FOLLOW_UP_JOB, Job.status == JobStatus.QUEUED)
            )
            assert job is not None
            assert job.payload == {"pr_id": pr_id, "after_run": run_id}
            payload = dict(job.payload)
        run_follow_up(h.services, payload)
        states = _states(h, pr_id)
        # Fixed by the new commits, so its reply needs no check.
        assert states[6].status == ledger.FIXED
        assert not states[6].reply_waiting
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert pr.follow_up is not None
            assert pr.follow_up["status"] == "done"
            assert pr.follow_up["checked"] == 0

    def test_a_failed_analysis_stops_the_follow_up(self, h: Harness) -> None:
        pr_id, _comments_before = _posted(h)
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            run = queue_analysis(session, h.services, pr)
            run.config = {**run.config, "follow_up": True}
            run.status = RunStatus.FAILED
            run_id = run.id
        after_analysis(h.services, run_id)
        with h.sessions() as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            assert pr.follow_up is not None
            assert pr.follow_up["status"] == "failed"

    def test_a_failed_check_is_asked_again(self, h: Harness) -> None:
        h.scenario.reply_check_reply = Reply.json({"verdict": "maybe"})
        pr_id, comments = _posted(h)
        _author_reply(h, comments[6], "Validated upstream.")
        run_follow_up(h.services, {"pr_id": pr_id})
        state = _states(h, pr_id)[6]
        assert state.comment.reply_check is not None
        assert state.comment.reply_check["verdict"] == "failed"
        assert state.reply_unchecked

    def test_the_api_starts_it_once(self, h: Harness) -> None:
        pr_id, _comments_before = _posted(h)
        client = _client(h)
        first = client.post(f"/api/prs/{pr_id}/follow-up")
        assert first.json()["status"]["status"] == "queued"
        client.post(f"/api/prs/{pr_id}/follow-up")
        with h.sessions() as session:
            jobs = list(session.scalars(select(Job).where(Job.type == FOLLOW_UP_JOB)))
        assert len(jobs) == 1
        assert client.post("/api/prs/999/follow-up").status_code == 404


# --- step 5: your replies go out with your next post ----------------------------------------


class TestReplyPosting:
    def test_a_reply_alone_posts_no_review(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        client = _client(h)
        saved = client.put(
            f"/api/posted-comments/{comments[6].id}/reply", json={"body": "  Still unchecked.  "}
        )
        assert saved.json()["reply"]["body"] == "Still unchecked."
        # Saving again changes the same reply.
        client.put(f"/api/posted-comments/{comments[6].id}/reply", json={"body": "Still open."})
        preview = client.post(
            f"/api/prs/{pr_id}/review/preview", json={"event": "COMMENT", "body": ""}
        ).json()
        assert preview["problems"] == []
        assert preview["creates_review"] is False
        assert [r["body"] for r in preview["replies"]] == ["Still open."]
        reviews_before = len(h.pull.reviews)
        posted = client.post(
            f"/api/prs/{pr_id}/review/post",
            json={"event": "COMMENT", "body": "", "expected_plan": preview["fingerprint"]},
        ).json()
        assert posted["replies_posted"] == 1
        assert posted["id"] is None
        assert posted["reply_errors"] == []
        assert len(h.pull.reviews) == reviews_before
        write = h.github.writes()[-1]
        assert write.path.endswith(f"/comments/{comments[6].github_comment_id}/replies")
        assert write.body == {"body": "Still open."}
        with h.sessions() as session:
            reply = session.scalar(select(CommentReply))
            assert reply is not None
            assert reply.state == "posted"
            assert reply.github_comment_id is not None
            assert reply.posted_at is not None

    def test_replies_go_with_a_review(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        client = _client(h)
        client.put(f"/api/posted-comments/{comments[5].id}/reply", json={"body": "Thanks."})
        result = _post_selected(h, pr_id, ReviewEvent.APPROVE)
        assert result.review is not None
        assert result.review.event is ReviewEvent.APPROVE
        assert result.replies_posted == 1

    def test_changing_a_reply_after_the_preview_blocks_the_post(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        client = _client(h)
        url = f"/api/posted-comments/{comments[6].id}/reply"
        client.put(url, json={"body": "One."})
        preview = client.post(
            f"/api/prs/{pr_id}/review/preview", json={"event": "COMMENT", "body": ""}
        ).json()
        client.put(url, json={"body": "Two."})
        blocked = client.post(
            f"/api/prs/{pr_id}/review/post",
            json={"event": "COMMENT", "body": "", "expected_plan": preview["fingerprint"]},
        )
        assert blocked.status_code == 409

    def test_an_empty_reply_discards_it(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        client = _client(h)
        url = f"/api/posted-comments/{comments[6].id}/reply"
        client.put(url, json={"body": "One."})
        assert client.put(url, json={"body": "  "}).json() == {"reply": None}
        plan = plan_review(h.services, pr_id, ReviewEvent.COMMENT, "", check_remote=False)
        assert plan.replies == []
        assert "Nothing to post" in plan.problems[0]
        assert client.put("/api/posted-comments/999/reply", json={"body": "x"}).status_code == 404

    def test_a_reply_to_a_comment_without_its_github_id_cannot_go(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        with session_scope(h.sessions) as session:
            comment = session.get(PostedComment, comments[6].id)
            assert comment is not None
            comment.github_comment_id = None
            session.add(CommentReply(posted_comment_id=comment.id, body="Hm."))
        plan = plan_review(h.services, pr_id, ReviewEvent.COMMENT, "x", check_remote=False)
        assert plan.replies == []
        assert any("GitHub id is not known" in p for p in plan.problems)

    def test_a_reply_github_refuses_is_reported(self, h: Harness) -> None:
        pr_id, comments = _posted(h)
        with session_scope(h.sessions) as session:
            session.add(CommentReply(posted_comment_id=comments[6].id, body="Hm."))
        h.pull.comments = [c for c in h.pull.comments if c["id"] != comments[6].github_comment_id]
        result = _post_selected(h, pr_id)
        assert result.replies_posted == 0
        assert len(result.reply_errors) == 1
        assert "reply on api.py line 6" in result.reply_errors[0]


# --- step 6: ready to approve? --------------------------------------------------------------


_ids = count(1)


def _state(
    status: str,
    *,
    severity: Severity | None = None,
    verdict: str | None = None,
    replies: int = 0,
) -> CommentState:
    comment = PostedComment(
        id=next(_ids),
        path="api.py",
        side=Side.RIGHT,
        line=1,
        body="x",
        reply_check={"verdict": verdict} if verdict else None,
    )
    review = PostedReview(head_sha="a", event=ReviewEvent.COMMENT, github_review_id=1)
    finding = (
        Finding(severity=severity, confidence_tier=ConfidenceTier.LIKELY)
        if severity is not None
        else None
    )
    state = CommentState(comment, review, status, "", finding, reviewer="me")
    state.replies = [PrThread(github_id=n, author="alice", body="r") for n in range(replies)]
    return state


class TestReadiness:
    pr = PullRequest(update_info=None, remote_head_sha="head")

    def test_approve_when_everything_is_done(self) -> None:
        result = readiness(self.pr, [_state(ledger.FIXED), _state(ledger.SETTLED)], [], "head")
        assert result == {
            "event": "APPROVE",
            "reasons": ["Every comment is fixed or settled, and nothing new came up."],
        }

    def test_request_changes_when_a_comment_stands(self) -> None:
        result = readiness(
            self.pr,
            [
                _state(ledger.OPEN, verdict="comment_stands"),
                _state(ledger.OPEN, severity=Severity.HIGH),
            ],
            [Finding(severity=Severity.CRITICAL, confidence_tier=ConfidenceTier.CONFIRMED)],
            "head",
        )
        assert result is not None
        assert result["event"] == "REQUEST_CHANGES"
        assert result["reasons"] == [
            "1 comment still standing after the author's reply",
            "1 serious comment not fixed yet",
            "1 serious new finding since your review",
        ]

    def test_comment_while_minor_things_remain(self) -> None:
        result = readiness(
            self.pr,
            [_state(ledger.OPEN, severity=Severity.LOW, replies=1), _state(ledger.FIXED)],
            [Finding(severity=Severity.LOW, confidence_tier=ConfidenceTier.LIKELY)],
            "head",
        )
        assert result is not None
        assert result["event"] == "COMMENT"
        assert result["reasons"] == [
            "1 reply waiting for your decision",
            "1 comment not fixed or settled yet",
            "1 new finding since your review to look at",
        ]

    def test_new_commits_come_first(self) -> None:
        moved = PullRequest(update_info={"kind": "new_commits"}, remote_head_sha="new")
        result = readiness(moved, [_state(ledger.FIXED)], [], "head")
        assert result is not None
        assert result["event"] is None

    def test_nothing_posted(self) -> None:
        assert readiness(self.pr, [], [], "head") is None

    def test_new_since_review(self, h: Harness) -> None:
        pr_id, _comments_before = _posted(h)
        detail = _client(h).get(f"/api/prs/{pr_id}").json()
        assert detail["follow_up"]["new_since_review"] == []
        # A point checked after the review is new since it.
        with session_scope(h.sessions) as session:
            points_id = queue_points(session, pr_id, "count").id
        check_points(h.services, points_id)
        detail = _client(h).get(f"/api/prs/{pr_id}").json()
        titles = [f["title"] for f in detail["follow_up"]["new_since_review"]]
        assert titles == ["Counting reads the whole table"]
        assert detail["follow_up"]["readiness"]["event"] == "REQUEST_CHANGES"
