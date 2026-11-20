from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import (
    AnalysisRun,
    DraftComment,
    DraftOrigin,
    DraftState,
    Finding,
    PostedComment,
    PostedReview,
    PrSnapshot,
    ReviewEvent,
    Side,
)
from assay.git.diff_parse import parse_diff
from assay.git.line_map import map_range
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.draft_carry import FILE_LEFT, FINDING_FIXED, LINES_CHANGED
from assay.pipeline.drafts import generate_drafts
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import HEAD_API, MERGED_SQL_TITLE, NUMBER, Harness, security_findings
from tests.llm_fake import Reply

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"

# A header line pushes everything down by one; the count query is rewritten.
MOVED_API = "# orders API\n" + HEAD_API.replace("count(*)", "count(id)")
SAFE_API = HEAD_API.replace(
    'query = f"SELECT * FROM orders ORDER BY {sort}"',
    'query = "SELECT * FROM orders ORDER BY " + ALLOWED[sort]',
)


ONE_FILE = """\
diff --git a/a.py b/a.py
index 1111111..2222222 100644
--- a/a.py
+++ b/a.py
@@ -2,3 +2,4 @@
 two
-three
+THREE
+inserted
 four
"""


class TestMapRange:
    def test_unchanged_file_keeps_its_lines(self) -> None:
        assert map_range(None, "a.py", 3, 4) == ("a.py", 3, 4)

    def test_lines_before_and_after_a_change(self) -> None:
        diff = parse_diff(ONE_FILE.encode())[0]
        assert map_range(diff, "a.py", 1, 2) == ("a.py", 1, 2)
        assert map_range(diff, "a.py", 4, 4) == ("a.py", 5, 5)
        assert map_range(diff, "a.py", 7, 8) == ("a.py", 8, 9)

    def test_changed_lines_or_an_insertion_inside_are_outdated(self) -> None:
        diff = parse_diff(ONE_FILE.encode())[0]
        assert map_range(diff, "a.py", 3, 3) is None
        assert map_range(diff, "a.py", 2, 4) is None

    def test_deleted_and_renamed_files(self) -> None:
        deleted = parse_diff(
            b"diff --git a/a.py b/a.py\ndeleted file mode 100644\nindex 1111111..0000000\n"
            b"--- a/a.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
        )[0]
        assert map_range(deleted, "a.py", 1, 1) is None
        renamed = parse_diff(
            b"diff --git a/a.py b/b.py\nsimilarity index 100%\nrename from a.py\nrename to b.py\n"
        )[0]
        assert map_range(renamed, "a.py", 1, 1) == ("b.py", 1, 1)


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _push(h: Harness, files: dict[str, str]) -> None:
    h.remote.checkout("feature")
    for rel, content in files.items():
        h.remote.write(rel, content)
    sha = h.remote.commit("follow-up")
    h.remote.checkout("main")
    h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
    h.pull.head_sha = sha


def _snapshot(h: Harness, run_id: int) -> PrSnapshot:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        snapshot = session.get(PrSnapshot, run.snapshot_id)
        assert snapshot is not None
        session.expunge(snapshot)
        return snapshot


def _drafts(h: Harness) -> dict[str, DraftComment]:
    with h.sessions() as session:
        rows = list(session.scalars(select(DraftComment)))
        for row in rows:
            session.expunge(row)
        return {d.current_body: d for d in rows}


def _manual(h: Harness, run_id: int, path: str, line: int, body: str) -> None:
    snapshot = _snapshot(h, run_id)
    with session_scope(h.sessions) as session:
        session.add(
            DraftComment(
                pr_id=snapshot.pr_id,
                snapshot_id=snapshot.id,
                origin=DraftOrigin.MANUAL,
                path=path,
                side=Side.RIGHT,
                start_line=line,
                end_line=line,
                generated_body=body,
                current_body=body,
                state=DraftState.SELECTED,
            )
        )


class TestDraftsFollowTheCommits:
    def test_moved_kept_and_outdated(self, h: Harness) -> None:
        first = _analyse(h)
        generate_drafts(h.services, first)
        _manual(h, first, "config.py", 1, "Rotate this token.")
        _push(h, {"api.py": MOVED_API})
        second = _analyse(h)
        new_snapshot = _snapshot(h, second).id
        drafts = _drafts(h)

        sql = drafts[f"Comment: {MERGED_SQL_TITLE}"]
        assert sql.snapshot_id == new_snapshot
        assert (sql.start_line, sql.end_line, sql.state) == (7, 7, DraftState.DRAFT)
        with h.sessions() as session:
            finding = session.get(Finding, sql.source_finding_id)
            assert finding is not None
            assert finding.run_id == second

        remark = drafts["nit: name the query."]
        assert remark.state is DraftState.OUTDATED
        assert remark.outdated_reason == LINES_CHANGED
        assert remark.start_line == 11  # kept where it was, for the record

        token = drafts["Rotate this token."]
        assert (token.snapshot_id, token.start_line, token.state) == (
            new_snapshot,
            1,
            DraftState.SELECTED,
        )
        with h.sessions() as session:
            run = session.get(AnalysisRun, second)
            assert run is not None
            assert run.config["drafts_carried"]["outdated"] == 1

    def test_a_fixed_finding_outdates_its_draft(self, h: Harness) -> None:
        first = _analyse(h)
        generate_drafts(h.services, first)
        h.scenario.rechecks = {"SQL": "fixed"}
        token_only = [f for f in security_findings() if f["path"] == "config.py"]
        h.scenario.agent_replies["security"] = Reply.json(
            {"findings": token_only, "files_examined": [], "categories_checked": ["security"]}
        )
        h.scenario.agent_replies["correctness"] = Reply.json(
            {"findings": [], "files_examined": [], "categories_checked": ["correctness"]}
        )
        _push(h, {"api.py": SAFE_API})
        _analyse(h)
        sql = _drafts(h)[f"Comment: {MERGED_SQL_TITLE}"]
        assert sql.state is DraftState.OUTDATED
        assert sql.outdated_reason == FINDING_FIXED

    def test_a_file_that_left_the_pr(self, h: Harness) -> None:
        first = _analyse(h)
        _manual(h, first, "package-lock.json", 1, "Why the lockfile bump?")
        # Back to the base content: the PR no longer changes the lockfile.
        _push(h, {"package-lock.json": '{"lockfileVersion": 1}\n'})
        _analyse(h)
        draft = _drafts(h)["Why the lockfile bump?"]
        assert draft.state is DraftState.OUTDATED
        assert draft.outdated_reason in (FILE_LEFT, LINES_CHANGED)

    def test_posted_drafts_move_and_posted_comments_go_outdated(self, h: Harness) -> None:
        first = _analyse(h)
        old = _snapshot(h, first)
        with session_scope(h.sessions) as session:
            posted_draft = DraftComment(
                pr_id=old.pr_id,
                snapshot_id=old.id,
                origin=DraftOrigin.MANUAL,
                path="api.py",
                side=Side.RIGHT,
                start_line=11,
                end_line=11,
                generated_body="Posted one.",
                current_body="Posted one.",
                state=DraftState.POSTED,
            )
            session.add(posted_draft)
            review = PostedReview(
                pr_id=old.pr_id,
                head_sha=old.head_sha,
                event=ReviewEvent.COMMENT,
                github_review_id=1,
            )
            session.add(review)
            session.flush()
            for line in (5, 11):
                session.add(
                    PostedComment(
                        posted_review_id=review.id,
                        path="api.py",
                        side=Side.RIGHT,
                        line=line,
                        body=f"line {line}",
                    )
                )
        _push(h, {"api.py": MOVED_API})
        second = _analyse(h)
        moved = _drafts(h)["Posted one."]
        assert moved.state is DraftState.POSTED
        assert (moved.snapshot_id, moved.start_line) == (_snapshot(h, second).id, 11)
        with h.sessions() as session:
            outdated = {c.line: c.outdated for c in session.scalars(select(PostedComment))}
        assert outdated == {5: False, 11: True}


@pytest.fixture
def client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=None)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


class TestApi:
    def test_an_outdated_draft_cannot_be_selected_again(
        self, client: TestClient, h: Harness
    ) -> None:
        first = _analyse(h)
        generate_drafts(h.services, first)
        _push(h, {"api.py": MOVED_API})
        _analyse(h)
        remark = _drafts(h)["nit: name the query."]
        refused = client.patch(f"/api/drafts/{remark.id}", json={"state": "selected"})
        assert refused.status_code == 409
        assert LINES_CHANGED in refused.json()["detail"]
        assert client.patch(f"/api/drafts/{remark.id}", json={"state": "discarded"}).is_success
        detail = client.get(f"/api/prs/{remark.pr_id}").json()
        assert all(d["id"] != remark.id for d in detail["drafts"])

    def test_detail_shows_why_and_posted_outdated_counts(
        self, client: TestClient, h: Harness
    ) -> None:
        first = _analyse(h)
        generate_drafts(h.services, first)
        _push(h, {"api.py": MOVED_API})
        _analyse(h)
        remark = _drafts(h)["nit: name the query."]
        detail = client.get(f"/api/prs/{remark.pr_id}").json()
        shown = next(d for d in detail["drafts"] if d["id"] == remark.id)
        assert shown["state"] == "outdated"
        assert shown["outdated_reason"] == LINES_CHANGED

    def test_diff_since_an_earlier_analysis(self, client: TestClient, h: Harness) -> None:
        first = _analyse(h)
        old_head = _snapshot(h, first).head_sha
        h.remote.checkout("main")
        h.remote.write("other.py", "x = 1\n")
        h.pull.base_sha = h.remote.commit("on main")
        h.remote.checkout("feature")
        h.remote.git("merge", "--quiet", "--no-edit", "main")
        h.remote.write("api.py", MOVED_API)
        sha = h.remote.commit("follow-up")
        h.remote.checkout("main")
        h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
        h.pull.head_sha = sha
        second = _analyse(h)
        pr_id = _snapshot(h, second).pr_id
        since = client.get(f"/api/prs/{pr_id}/diff?since={old_head}").json()
        # The base file merged in is not part of the PR's own change.
        assert [f["new_path"] for f in since["files"]] == ["api.py"]
        assert since["since"] == old_head
        assert since["head_sha"] == sha
        unknown = client.get(f"/api/prs/{pr_id}/diff?since={'0' * 40}")
        assert unknown.status_code == 404
