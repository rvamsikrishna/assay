from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assay.analysis.mechanical import classify
from assay.db.engine import session_scope
from assay.db.models import PullRequest
from assay.git.diff_parse import DiffFile, FileStatus, parse_diff
from assay.git.mirror import Mirror
from assay.git.runner import run_git
from assay.github.urls import parse_pr_ref
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.gitutil import WorkRepo
from tests.harness import Harness


def _diff(text: str) -> list[DiffFile]:
    return parse_diff(text)


class TestMechanical:
    def test_whitespace_only(self) -> None:
        files = _diff(
            "diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1,3 +1,4 @@\n"
            " a\n-if x:  return 1\n+if x:\n+    return 1\n c\n"
        )
        # Reflowed onto two lines: not whitespace-only in git's sense, so not marked.
        assert classify(files) == [[None]]
        indent = _diff(
            "diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1,3 +1,4 @@\n"
            " a\n-def f():\n-  return 1\n+def f():\n+\n+    return 1\n"
        )
        assert classify(indent) == [["whitespace"]]

    def test_moved_block_across_files(self) -> None:
        body = [
            "def helper(rows):",
            "    total = sum(r[0] for r in rows)",
            "    return total / len(rows)",
        ]
        removed = "".join(f"-{line}\n" for line in body)
        added = "".join(f"+    {line}\n" for line in body)
        files = _diff(
            f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,4 +1,1 @@\n x\n{removed}"
            f"diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1,1 +1,4 @@\n y\n{added}"
        )
        assert classify(files) == [["moved"], ["moved"]]

    def test_a_real_change_inside_a_move_is_not_mechanical(self) -> None:
        body = [
            "def helper(rows):",
            "    total = sum(r[0] for r in rows)",
            "    return total / len(rows)",
        ]
        removed = "".join(f"-{line}\n" for line in body)
        added = "".join(f"+{line}\n" for line in body) + "+    print('debug')\n"
        files = _diff(
            f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,4 +1,1 @@\n x\n{removed}"
            f"diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1,1 +1,5 @@\n y\n{added}"
        )
        assert classify(files) == [["moved"], [None]]

    def test_short_or_trivial_blocks_are_not_moves(self) -> None:
        trivial = _diff(
            "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,0 @@\n-}\n-}\n-}\n"
            "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -0,0 +1,3 @@\n+}\n+}\n+}\n"
        )
        assert classify(trivial) == [[None], [None]]
        two_lines = _diff(
            "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,0 @@\n"
            "-long enough line one\n-long enough line two\n"
            "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -0,0 +1,2 @@\n"
            "+long enough line one\n+long enough line two\n"
        )
        assert classify(two_lines) == [[None], [None]]

    def test_ordinary_change_and_empty_hunks(self) -> None:
        files = _diff("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a = 1\n+a = 2\n")
        assert classify(files) == [[None]]
        rename = _diff("diff --git a/x b/y\nsimilarity index 100%\nrename from x\nrename to y\n")
        assert classify(rename) == [[]]


class TestGitPieces:
    @pytest.fixture
    def setup(self, tmp_path: Path) -> tuple[Mirror, WorkRepo, str, list[str]]:
        repo = WorkRepo(tmp_path / "w")
        repo.write("a.txt", "one\n")
        base = repo.commit("base")
        shas = []
        repo.write("a.txt", "two\n")
        shas.append(repo.commit("first change"))
        repo.write("b.txt", "new\n")
        shas.append(repo.commit("second change"))
        mirror = Mirror(tmp_path / "m.git", str(repo.path))
        mirror.ensure()
        run_git(
            ["fetch", "--quiet", str(repo.path), "+refs/heads/*:refs/heads/*"], git_dir=mirror.path
        )
        return mirror, repo, base, shas

    def test_blob_ids_are_recorded(self, setup: tuple[Mirror, WorkRepo, str, list[str]]) -> None:
        mirror, _, base, shas = setup
        files = {f.path: f for f in mirror.diff(base, shas[-1])}
        assert files["a.txt"].new_blob == mirror.blob_sha(shas[-1], "a.txt")
        assert files["a.txt"].old_blob == mirror.blob_sha(base, "a.txt")
        assert (files["b.txt"].status, files["b.txt"].old_blob) == (FileStatus.ADDED, None)
        assert len(files["b.txt"].new_blob or "") == 40

    def test_commits_and_commit_diff(self, setup: tuple[Mirror, WorkRepo, str, list[str]]) -> None:
        mirror, _, base, shas = setup
        commits = mirror.commits(base, shas[-1])
        assert [c.sha for c in commits] == shas
        assert [c.subject for c in commits] == ["first change", "second change"]
        assert commits[0].author == "Test"
        assert [f.path for f in mirror.commit_diff(shas[1])] == ["b.txt"]


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _client(h: Harness) -> TestClient:
    config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
    return TestClient(
        create_app(h.services, config),
        headers={"x-assay-token": "t", "origin": "http://testserver"},
    )


def _analysed(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    return pr_id


class TestApi:
    def test_diff_has_hunk_labels(self, h: Harness) -> None:
        pr_id = _analysed(h)
        files = _client(h).get(f"/api/prs/{pr_id}/diff").json()["files"]
        assert all("mechanical" in hunk for f in files for hunk in f["hunks"])

    def test_viewed_follows_content(self, h: Harness) -> None:
        client = _client(h)
        pr_id = _analysed(h)
        assert client.get(f"/api/prs/{pr_id}/diff").json()["viewed_paths"] == []
        assert (
            client.post(
                f"/api/prs/{pr_id}/viewed", json={"path": "api.py", "viewed": True}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/prs/{pr_id}/viewed", json={"path": "config.py", "viewed": True}
            ).status_code
            == 200
        )
        assert sorted(client.get(f"/api/prs/{pr_id}/diff").json()["viewed_paths"]) == [
            "api.py",
            "config.py",
        ]
        client.post(f"/api/prs/{pr_id}/viewed", json={"path": "config.py", "viewed": False})
        assert client.get(f"/api/prs/{pr_id}/diff").json()["viewed_paths"] == ["api.py"]

        # api.py changes in a new commit: no longer viewed. config.py was not marked.
        h.push_new_commit()
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, pr_id)
            assert pr is not None
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)
        assert client.get(f"/api/prs/{pr_id}/diff").json()["viewed_paths"] == []

        assert (
            client.post(
                f"/api/prs/{pr_id}/viewed", json={"path": "nope.py", "viewed": True}
            ).status_code
            == 404
        )

    def test_commits_and_single_commit_diff(self, h: Harness) -> None:
        client = _client(h)
        pr_id = _analysed(h)
        commits = client.get(f"/api/prs/{pr_id}/commits").json()
        assert [c["subject"] for c in commits] == ["feature"]
        one = client.get(f"/api/prs/{pr_id}/diff", params={"commit": commits[0]["sha"]}).json()
        assert one["commit"] == commits[0]["sha"]
        assert {f["new_path"] for f in one["files"]} == {"api.py", "config.py", "package-lock.json"}
        assert client.get(f"/api/prs/{pr_id}/diff", params={"commit": "a" * 40}).status_code == 404
        assert client.get(f"/api/prs/{pr_id}/diff", params={"commit": "HEAD"}).status_code == 422

    def test_before_analysis(self, h: Harness) -> None:
        client = _client(h)
        pr_id = client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]["pr_id"]
        assert client.get(f"/api/prs/{pr_id}/commits").status_code == 404
        assert (
            client.post(
                f"/api/prs/{pr_id}/viewed", json={"path": "api.py", "viewed": True}
            ).status_code
            == 404
        )
        while (job := claim_next(h.services)) is not None:
            run_job(h.services, DEFAULT_HANDLERS, *job)
