from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from assay.analysis.ci_context import MAX_CI_CHARS, MAX_ISSUES_CHARS, render_ci, render_issues
from assay.db.engine import session_scope
from assay.db.models import PrSnapshot
from assay.github.ci import (
    MAX_ANNOTATIONS_PER_CHECK,
    MAX_LOG_LINES,
    ci_report,
    closing_references,
    linked_issues,
    log_tail,
)
from assay.github.rest import GitHubError, GitHubRest
from assay.github.urls import PrRef, parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from tests.fakes import FakeGitHub, FakePull
from tests.harness import READ_TOKEN, Harness

HEAD = "a" * 40
REF = PrRef("acme", "shop", 1)


@pytest.fixture
def fake() -> FakeGitHub:
    github = FakeGitHub()
    github.add_pull(FakePull("acme", "shop", 1, head_sha=HEAD, base_sha="b" * 40))
    return github


def _rest(fake: FakeGitHub) -> GitHubRest:
    return GitHubRest(READ_TOKEN, http=fake.client())


def _annotation(n: int, level: str = "failure") -> dict[str, Any]:
    return {
        "path": "tests/test_orders.py",
        "start_line": n,
        "end_line": n,
        "annotation_level": level,
        "title": f"test_case_{n}",
        "message": "AssertionError: expected 1, got 2",
    }


def _failed_run(run_id: int, annotations: int) -> dict[str, Any]:
    return {
        "id": run_id,
        "name": "tests",
        "status": "completed",
        "conclusion": "failure",
        "html_url": "https://github.com/acme/shop/runs/1",
        "output": {
            "title": "2 tests failed",
            "summary": "Ran 40 tests",
            "annotations_count": annotations,
        },
    }


class TestCiReport:
    def test_failed_checks_with_annotations(self, fake: FakeGitHub) -> None:
        fake.check_runs[HEAD] = [
            _failed_run(7, 2),
            {"id": 8, "name": "lint", "status": "completed", "conclusion": "success"},
            {"id": 9, "name": "build", "status": "in_progress", "conclusion": None},
        ]
        fake.annotations[7] = [_annotation(3, "warning"), _annotation(12)]
        fake.statuses[HEAD] = {
            "state": "failure",
            "total_count": 2,
            "statuses": [
                {"state": "error", "context": "deploy/preview", "target_url": "https://x"},
                {"state": "success", "context": "license"},
            ],
        }
        report = ci_report(_rest(fake), REF, HEAD)
        assert report.status == "failure"
        assert report.total == 5
        assert report.pending == ["build"]
        tests, deploy = report.failed
        assert (tests.name, tests.kind, tests.title) == ("tests", "check", "2 tests failed")
        # Failures before warnings: they are what made the check fail.
        assert [a.title for a in tests.annotations] == ["test_case_12", "test_case_3"]
        assert (deploy.name, deploy.kind, deploy.conclusion) == (
            "deploy/preview",
            "status",
            "error",
        )
        assert report.problem is None

    def test_annotations_are_capped(self, fake: FakeGitHub) -> None:
        fake.check_runs[HEAD] = [_failed_run(7, 100)]
        fake.annotations[7] = [_annotation(n) for n in range(1, 101)]
        report = ci_report(_rest(fake), REF, HEAD)
        assert len(report.failed[0].annotations) == MAX_ANNOTATIONS_PER_CHECK

    def test_annotations_that_cannot_be_read(self, fake: FakeGitHub) -> None:
        fake.check_runs[HEAD] = [_failed_run(7, 1)]
        fake.annotations[7] = [_annotation(1)]
        rest = _rest(fake)
        # The check runs and the status read fine; the annotations request fails.
        fake.fail_next = []
        original = fake._route

        def failing_annotations(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/annotations"):
                return httpx2.Response(500, json={"message": "boom"})
            return original(request)

        fake._route = failing_annotations  # type: ignore[method-assign]
        report = ci_report(rest, REF, HEAD)
        assert report.status == "failure"
        assert report.failed[0].annotations == []
        assert report.problem is not None
        assert report.problem.startswith("annotations of tests could not be read")

    @staticmethod
    def _refuse(fake: FakeGitHub, *suffixes: str) -> None:
        """Answer 403 to requests whose path ends with any of the suffixes."""
        original = fake._route

        def route(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith(suffixes):
                return httpx2.Response(403, json={"message": "Resource not accessible"})
            return original(request)

        fake._route = route  # type: ignore[method-assign]

    def test_no_permission(self, fake: FakeGitHub) -> None:
        self._refuse(fake, "/check-runs", "/status")
        fake.actions_runs = None
        fake.graphql = False
        report = ci_report(_rest(fake), REF, HEAD)
        assert report.status == "unknown"
        assert report.problem == (
            "the read token cannot read CI results; give it Actions and Commit statuses read access"
        )

    def test_statuses_without_checks_or_actions(self, fake: FakeGitHub) -> None:
        fake.checks_refused = True
        fake.actions_runs = None
        fake.statuses[HEAD] = {
            "state": "failure",
            "total_count": 1,
            "statuses": [{"state": "failure", "context": "ci/legacy"}],
        }
        report = ci_report(_rest(fake), REF, HEAD)
        assert report.status == "failure"
        assert [c.name for c in report.failed] == ["ci/legacy"]
        assert report.problem == (
            "the read token cannot read GitHub Actions; give it Actions read access"
        )

    def test_the_rollup_stands_in_for_unreadable_checks(self, fake: FakeGitHub) -> None:
        fake.checks_refused = True
        fake.actions_runs = None
        fake.rollup[HEAD] = "FAILURE"
        report = ci_report(_rest(fake), REF, HEAD)
        # Something failed that this token cannot list: the state is still known.
        assert report.status == "failure"
        assert report.failed == []

    def test_a_fine_grained_token_gets_actions_jobs_and_logs(self, fake: FakeGitHub) -> None:
        fake.checks_refused = True
        fake.rollup[HEAD] = "FAILURE"
        assert fake.actions_runs is not None
        fake.actions_runs[HEAD] = [
            {"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"},
            {"id": 2, "name": "lint", "status": "completed", "conclusion": "success"},
            {"id": 3, "name": "deploy", "status": "in_progress", "conclusion": None},
        ]
        fake.actions_jobs[1] = [
            {
                "id": 11,
                "name": "py312",
                "conclusion": "failure",
                "html_url": "https://github.com/acme/shop/actions/runs/1/job/11",
                "steps": [
                    {"name": "Set up job", "conclusion": "success"},
                    {"name": "Run pytest", "conclusion": "failure"},
                ],
            },
            {"id": 12, "name": "py311", "conclusion": "success", "steps": []},
        ]
        fake.job_logs[11] = JOB_LOG
        rest = _rest(fake)
        report = ci_report(rest, REF, HEAD)
        assert report.status == "failure"
        assert report.pending == ["deploy"]
        assert report.problem is None
        (job,) = report.failed
        assert (job.name, job.kind, job.title) == (
            "tests / py312",
            "actions",
            "Failed step: Run pytest",
        )
        assert job.log == (
            "FAILED tests/test_orders.py::test_sort - KeyError: 'sort'\n"
            "error: Process completed with exit code 1."
        )
        # The log comes from the storage host, without the token.
        storage = [r for r in fake.requests if r.path == "/logs/11"]
        assert [r.token for r in storage] == [""]

    def test_an_unreadable_log_still_lists_the_job(self, fake: FakeGitHub) -> None:
        fake.checks_refused = True
        assert fake.actions_runs is not None
        fake.actions_runs[HEAD] = [
            {"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"}
        ]
        fake.actions_jobs[1] = [
            {
                "id": 11,
                "name": "unit",
                "conclusion": "failure",
                "steps": [{"name": "Run pytest", "conclusion": "failure"}],
            }
        ]
        (job,) = ci_report(_rest(fake), REF, HEAD).failed
        assert (job.name, job.log) == ("tests / unit", "")

    def test_checks_without_statuses(self, fake: FakeGitHub) -> None:
        self._refuse(fake, "/status")
        fake.check_runs[HEAD] = [
            {"id": 1, "name": "t", "status": "completed", "conclusion": "success"}
        ]
        report = ci_report(_rest(fake), REF, HEAD)
        # A pass is not sure while the statuses cannot be read.
        assert report.status == "unknown"
        assert report.problem == (
            "the read token cannot read commit statuses; give it Commit statuses read access"
        )

    def test_nothing_reported(self, fake: FakeGitHub) -> None:
        assert ci_report(_rest(fake), REF, HEAD).status == "none"


JOB_LOG = (
    "2026-11-19T09:55:10.0000000Z ##[group]Run actions/checkout@v4\n"
    "2026-11-19T09:55:10.1000000Z checking out\n"
    "2026-11-19T09:55:10.2000000Z ##[endgroup]\n"
    "2026-11-19T09:55:11.0000000Z ##[group]Run pytest\n"
    "2026-11-19T09:55:11.1000000Z \x1b[36;1mpytest -q\x1b[0m\n"
    "2026-11-19T09:55:11.2000000Z shell: /usr/bin/bash -e {0}\n"
    "2026-11-19T09:55:11.3000000Z ##[endgroup]\n"
    "2026-11-19T09:55:12.0000000Z FAILED tests/test_orders.py::test_sort - KeyError: 'sort'\n"
    "2026-11-19T09:55:12.1000000Z \n"
    "2026-11-19T09:55:12.2000000Z ##[error]Process completed with exit code 1.\n"
    "2026-11-19T09:55:13.0000000Z Post job cleanup.\n"
    "2026-11-19T09:55:13.1000000Z removing files\n"
)


class TestLogTail:
    def test_only_the_failed_steps_own_output(self) -> None:
        assert log_tail(JOB_LOG, "Run pytest") == (
            "FAILED tests/test_orders.py::test_sort - KeyError: 'sort'\n"
            "error: Process completed with exit code 1."
        )

    def test_a_step_not_found_gives_the_end_of_the_log(self) -> None:
        tail = log_tail(JOB_LOG, "Run something else")
        assert tail.startswith("checking out")
        assert "pytest -q" in tail  # no echo to skip without the step's group

    def test_long_logs_keep_their_last_lines(self) -> None:
        raw = "##[group]Run t\n##[endgroup]\n" + "".join(f"line {n}\n" for n in range(500))
        tail = log_tail(raw, "Run t")
        assert tail.splitlines()[-1] == "line 499"
        assert len(tail.splitlines()) == MAX_LOG_LINES


class TestDownload:
    def test_without_a_redirect(self) -> None:
        def handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=b"0123456789")

        rest = GitHubRest(READ_TOKEN, http=httpx2.Client(transport=httpx2.MockTransport(handler)))
        assert rest.download("/x", 4) == b"6789"

    def test_storage_errors(self) -> None:
        def handler(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "storage.example":
                return httpx2.Response(410)
            return httpx2.Response(302, headers={"location": "https://storage.example/l"})

        rest = GitHubRest(READ_TOKEN, http=httpx2.Client(transport=httpx2.MockTransport(handler)))
        with pytest.raises(GitHubError, match="download failed"):
            rest.download("/x", 100)


class TestLinkedIssues:
    def test_from_githubs_own_link(self, fake: FakeGitHub) -> None:
        fake.pulls[("acme", "shop", 1)].closing_issues = [
            {
                "number": 12,
                "title": "Orders cannot be sorted",
                "body": "Sort by date, newest first.",
                "state": "OPEN",
                "url": "https://github.com/acme/shop/issues/12",
                "repository": {"nameWithOwner": "acme/shop"},
                "labels": {"nodes": [{"name": "bug"}]},
            }
        ]
        issues, problem = linked_issues(_rest(fake), REF, "")
        assert problem is None
        assert [(i.repo, i.number, i.state, i.labels) for i in issues] == [
            ("acme/shop", 12, "open", ["bug"])
        ]

    def test_from_the_description_when_graphql_is_not_allowed(self, fake: FakeGitHub) -> None:
        fake.graphql = False
        fake.issues["acme/shop#12"] = {
            "number": 12,
            "title": "Sort orders",
            "body": "Please.",
            "state": "open",
            "html_url": "https://github.com/acme/shop/issues/12",
            "labels": [{"name": "feature"}],
        }
        fake.issues["acme/shop#13"] = {"number": 13, "title": "A PR", "pull_request": {}}
        fake.issues["acme/api#3"] = {"number": 3, "title": "API side", "state": "closed"}
        body = "Fixes #12, closes #13 and resolves acme/api#3. Also fixes #12 again."
        issues, problem = linked_issues(_rest(fake), REF, body)
        assert problem is None
        assert [(i.repo, i.number, i.title) for i in issues] == [
            ("acme/shop", 12, "Sort orders"),
            ("acme/api", 3, "API side"),
        ]

    def test_references_that_cannot_be_read(self, fake: FakeGitHub) -> None:
        fake.graphql = False
        issues, problem = linked_issues(_rest(fake), REF, "Fixes #99")
        assert issues == []
        assert problem == "the read token cannot read issues; give it Issues read access"

    def test_none(self, fake: FakeGitHub) -> None:
        fake.graphql = False
        assert linked_issues(_rest(fake), REF, "No issue here, see #4.") == ([], None)

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("Closes #1", [("acme/shop", 1)]),
            ("fixed: #2", [("acme/shop", 2)]),
            ("Resolved other-org/other.repo#3", [("other-org/other.repo", 3)]),
            ("Fix #1 fix #2 fix #3 fix #4", [("acme/shop", n) for n in (1, 2, 3)]),
            ("Refs #5", []),
            ("prefix#6 fixes", []),
        ],
    )
    def test_closing_keywords(self, body: str, expected: list[tuple[str, int]]) -> None:
        assert closing_references(body, REF) == expected


class TestRendering:
    def test_ci_sections(self) -> None:
        assert render_ci(None) is None
        assert render_ci({"status": "success", "total": 3, "failed": [], "pending": []}) is None
        unknown = render_ci({"status": "unknown", "problem": "no access"})
        assert unknown == "<ci_results>\nCI results could not be read: no access.\n</ci_results>"
        text = render_ci(
            {
                "status": "failure",
                "total": 4,
                "pending": ["build"],
                "problem": "annotations of lint could not be read",
                "failed": [
                    {
                        "name": "tests",
                        "kind": "check",
                        "conclusion": "failure",
                        "title": "1 failed",
                        "summary": "Ran 40",
                        "annotations": [
                            {**_annotation(12), "level": "failure"},
                            {"path": "", "level": "notice", "title": "", "message": "x"},
                            {"path": "a.py", "start_line": None, "level": "warning", "title": "t"},
                            {"path": "b.py", "start_line": 1, "end_line": 3, "level": "failure"},
                        ],
                    }
                ],
            }
        )
        assert text is not None
        assert "CI on this commit: failure; 1 of 4 checks failed, 1 still running (build)." in text
        assert (
            "- [failure] tests/test_orders.py:12 test_case_12: AssertionError: expected 1, got 2"
            in text
        )
        assert "- [notice] (no file) x" in text
        assert "- [warning] a.py t:" in text
        assert "- [failure] b.py:1-3" in text
        assert "Note: annotations of lint could not be read." in text

    def test_ci_size_budget(self) -> None:
        big = {
            "name": "big",
            "kind": "check",
            "conclusion": "failure",
            "summary": "x" * MAX_CI_CHARS,
        }
        text = render_ci({"status": "failure", "total": 2, "failed": [big, big]})
        assert text is not None
        assert "## big [details left out: over the size budget]" in text

    def test_issue_sections(self) -> None:
        assert render_issues([], None) is None
        only_problem = render_issues([], "no access")
        assert only_problem is not None
        assert "Linked issues could not be read: no access." in only_problem
        issue = {"repo": "acme/shop", "number": 12, "title": "Sort", "state": "open", "body": ""}
        text = render_issues([{**issue, "labels": ["bug"]}], None)
        assert text is not None
        assert "## acme/shop#12 Sort (open) [labels: bug]\n(no description)" in text
        huge = render_issues(
            [{**issue, "body": "x" * MAX_ISSUES_CHARS}, {**issue, "body": "y" * 10}], None
        )
        assert huge is not None
        assert "## acme/shop#12 Sort (open) [description left out: over the size budget]" in huge


class TestInTheReview:
    def test_agents_see_ci_failures_and_the_issue(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        h.github.check_runs[h.head_sha] = [_failed_run(7, 1)]
        h.github.annotations[7] = [
            {
                "path": "api.py",
                "start_line": 6,
                "end_line": 6,
                "annotation_level": "failure",
                "title": "test_sort_rejects_unknown_columns",
                "message": "sqlite3.OperationalError: no such column: x",
            }
        ]
        h.pull.closing_issues = [
            {
                "number": 12,
                "title": "Orders cannot be sorted",
                "body": "Allow sorting by date or total only.",
                "state": "OPEN",
                "url": "https://github.com/acme/shop/issues/12",
                "repository": {"nameWithOwner": "acme/shop"},
                "labels": {"nodes": []},
            }
        ]
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)

        pack = h.agent_requests()["security"]["system"][0]["text"]
        # Tags on their own lines: the shared preamble names them too.
        assert "\n<ci_results>\n" in pack
        assert "test_sort_rejects_unknown_columns" in pack
        assert "api.py:6" in pack
        assert "\n<linked_issues>\n" in pack
        assert "## acme/shop#12 Orders cannot be sorted (open)" in pack
        assert (
            pack.index("</pull_request>")
            < pack.index("\n<linked_issues>\n")
            < pack.index("\n<ci_results>\n")
            < pack.index("\n<changed_files>\n")
        )
        with h.sessions() as session:
            snapshot = session.query(PrSnapshot).one()
            assert snapshot.signals["ci_status"] == "failure"
            assert snapshot.signals["ci"]["failed"][0]["annotations"][0]["start_line"] == 6
            assert snapshot.signals["linked_issues"][0]["number"] == 12
            assert snapshot.signals["linked_issues_problem"] is None

    def test_a_green_pr_adds_nothing(self, tmp_path: Path) -> None:
        h = Harness(tmp_path)
        h.github.check_runs[h.head_sha] = [
            {"id": 1, "name": "tests", "status": "completed", "conclusion": "success"}
        ]
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)
        pack = h.agent_requests()["security"]["system"][0]["text"]
        assert "\n<ci_results>\n" not in pack
        assert "\n<linked_issues>\n" not in pack
