from __future__ import annotations

import contextlib

import httpx2
import pytest

from assay.github.reader import GitHubReader, parse_pull, parse_review_comment
from assay.github.rest import (
    GitHubAuthError,
    GitHubError,
    GitHubNotFoundError,
    GitHubRateLimitError,
    GitHubRest,
)
from assay.github.urls import PrRef, PrUrlError, parse_pr_ref
from tests.fakes import FakeGitHub, FakePull

HEAD = "a" * 40
BASE = "b" * 40


class TestParsePrRef:
    @pytest.mark.parametrize(
        "text",
        [
            "https://github.com/rvamsikrishna/prwb-sandbox/pull/12",
            "https://github.com/rvamsikrishna/prwb-sandbox/pull/12/",
            "https://github.com/rvamsikrishna/prwb-sandbox/pull/12/files",
            "https://github.com/rvamsikrishna/prwb-sandbox/pull/12/files?diff=split#r1",
            "http://www.github.com/rvamsikrishna/prwb-sandbox/pull/12",
            "github.com/rvamsikrishna/prwb-sandbox/pull/12",
            "  rvamsikrishna/prwb-sandbox#12 ",
        ],
    )
    def test_accepted_forms(self, text: str) -> None:
        assert parse_pr_ref(text) == PrRef("rvamsikrishna", "prwb-sandbox", 12)

    @pytest.mark.parametrize(
        "text",
        [
            "https://gitlab.com/o/r/pull/1",
            "https://github.com.evil.com/o/r/pull/1",
            "https://user:pw@github.com/o/r/pull/1",
            "https://github.com:8443/o/r/pull/1",
            "https://github.com/o/r/issues/1",
            "https://github.com/o/r/pull/0",
            "https://github.com/o/r/pull/abc",
            "https://github.com/o/r.git/pull/1",
            "https://github.com/o-/r/pull/1",
            "https://github.com/a--b/r/pull/1",
            "https://github.com/o/../pull/1",
            "ftp://github.com/o/r/pull/1",
            "o/r#0",
            "",
        ],
    )
    def test_rejected_forms(self, text: str) -> None:
        with pytest.raises(PrUrlError):
            parse_pr_ref(text)

    def test_properties(self) -> None:
        ref = PrRef("Owner", "Repo", 3)
        assert ref.full_name == "Owner/Repo"
        assert ref.html_url == "https://github.com/Owner/Repo/pull/3"
        assert ref.key == "owner/repo#3"


@pytest.fixture
def fake() -> FakeGitHub:
    gh = FakeGitHub(login="me")
    gh.add_pull(FakePull("o", "r", 1, head_sha=HEAD, base_sha=BASE))
    return gh


def _rest(
    fake: FakeGitHub, sleeps: list[float] | None = None, *, writable: bool = False
) -> GitHubRest:
    record = sleeps if sleeps is not None else []
    return GitHubRest("github_pat_read", http=fake.client(), sleep=record.append, writable=writable)


class TestRest:
    def test_headers_and_token(self, fake: FakeGitHub) -> None:
        _rest(fake).get_json("/user")
        assert fake.requests[0].token == "github_pat_read"

    def test_refuses_foreign_hosts(self, fake: FakeGitHub) -> None:
        with pytest.raises(ValueError, match="refusing to send the token"):
            _rest(fake).request("GET", "https://evil.example.com/x")
        with pytest.raises(ValueError, match="refusing to send the token"):
            _rest(fake).request("GET", "https://api.github.com.evil.com/x")
        assert fake.requests == []

    def test_pagination_follows_links(self, fake: FakeGitHub) -> None:
        fake.page_size = 2
        pull = fake.pulls[("o", "r", 1)]
        pull.comments = [{"id": n, "path": "f", "body": str(n)} for n in range(5)]
        ids = [c["id"] for c in _rest(fake).paginate("/repos/o/r/pulls/1/comments")]
        assert ids == [0, 1, 2, 3, 4]
        assert len(fake.requests) == 3

    def test_retries_server_errors(self, fake: FakeGitHub) -> None:
        fake.fail_next = [httpx2.Response(502), httpx2.Response(503)]
        sleeps: list[float] = []
        assert _rest(fake, sleeps).get_json("/user") == {"login": "me"}
        assert sleeps == [2.0, 2.0]

    def test_writes_are_never_retried(self, fake: FakeGitHub) -> None:
        # A create-review POST that returns 502 may still have created the review.
        fake.fail_next = [httpx2.Response(502), httpx2.Response(200, json={"id": 1})]
        sleeps: list[float] = []
        with pytest.raises(GitHubError) as exc_info:
            _rest(fake, sleeps, writable=True).request(
                "POST", "/repos/o/r/pulls/1/reviews", json={}
            )
        assert exc_info.value.status == 502
        assert sleeps == []
        assert [r.method for r in fake.requests] == ["POST"]

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "post"])
    def test_read_client_refuses_writes(self, fake: FakeGitHub, method: str) -> None:
        with pytest.raises(ValueError, match="read-only GitHub client"):
            _rest(fake).request(method, "/repos/o/r/pulls/1/reviews", json={})
        assert fake.requests == []

    def test_read_client_sends_graphql_queries(self, fake: FakeGitHub) -> None:
        # Whatever the fake answers, reaching it is what matters.
        with contextlib.suppress(GitHubError, KeyError):
            _rest(fake).request("POST", "/graphql", json={"query": "query { viewer { login } }"})
        assert [r.method for r in fake.requests] == ["POST"]

    @pytest.mark.parametrize(
        "body",
        [
            {"query": "mutation { addComment(input: {}) { clientMutationId } }"},
            {"query": "query A { viewer { login } }\nMUTATION B { x }"},
            {"query": "subscription { x }"},
            {"variables": {}},
            None,
        ],
    )
    def test_read_client_refuses_graphql_writes(self, fake: FakeGitHub, body: object) -> None:
        with pytest.raises(ValueError, match="read-only GitHub client"):
            _rest(fake).request("POST", "/graphql", json=body)
        assert fake.requests == []

    def test_gives_up_after_three_attempts(self, fake: FakeGitHub) -> None:
        fake.fail_next = [httpx2.Response(502)] * 3
        with pytest.raises(GitHubError) as exc_info:
            _rest(fake).get_json("/user")
        assert exc_info.value.status == 502

    def test_secondary_rate_limit_retry_after(self, fake: FakeGitHub) -> None:
        fake.fail_next = [httpx2.Response(403, headers={"retry-after": "5"}, json={"message": "x"})]
        sleeps: list[float] = []
        assert _rest(fake, sleeps).get_json("/user") == {"login": "me"}
        assert sleeps == [5.0]

    def test_long_retry_after_is_not_waited(self, fake: FakeGitHub) -> None:
        fake.fail_next = [
            httpx2.Response(
                429, headers={"retry-after": "3600", "x-ratelimit-reset": "1700000000"}, json={}
            )
        ]
        sleeps: list[float] = []
        with pytest.raises(GitHubRateLimitError) as exc_info:
            _rest(fake, sleeps).get_json("/user")
        assert exc_info.value.reset_at == 1700000000.0
        assert sleeps == []

    def test_primary_rate_limit(self, fake: FakeGitHub) -> None:
        fake.fail_next = [
            httpx2.Response(
                403,
                headers={"x-ratelimit-remaining": "0"},
                json={"message": "API rate limit exceeded"},
            )
        ]
        with pytest.raises(GitHubRateLimitError) as exc_info:
            _rest(fake).get_json("/user")
        assert exc_info.value.reset_at is None

    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (httpx2.Response(401, json={"message": "Bad credentials"}), GitHubAuthError),
            (httpx2.Response(403, json={"message": "Resource not accessible"}), GitHubAuthError),
            (httpx2.Response(404, json={"message": "Not Found"}), GitHubNotFoundError),
            (httpx2.Response(422, json={"message": "Validation Failed"}), GitHubError),
            (httpx2.Response(500, text="<html>oops"), GitHubError),
        ],
    )
    def test_error_mapping(self, fake: FakeGitHub, response: httpx2.Response, error: type) -> None:
        fake.fail_next = [response]
        with pytest.raises(error):
            _rest(fake).get_json("/user")

    def test_context_manager_closes_owned_client(self) -> None:
        with GitHubRest("t") as rest:
            http = rest._http
        assert http.is_closed

    def test_borrowed_client_is_not_closed(self, fake: FakeGitHub) -> None:
        http = fake.client()
        with GitHubRest("t", http=http):
            pass
        assert not http.is_closed


class TestReader:
    def test_pull(self, fake: FakeGitHub) -> None:
        info = GitHubReader(_rest(fake)).pull(PrRef("O", "R", 1))
        assert (info.number, info.head_sha, info.base_sha, info.state, info.author) == (
            1,
            HEAD,
            BASE,
            "open",
            "alice",
        )
        assert info.head_repo_full_name == "o/r"

    def test_merged_state_and_missing_fields(self) -> None:
        info = parse_pull(
            {
                "number": 2,
                "title": None,
                "body": None,
                "user": None,
                "state": "closed",
                "merged_at": "2026-01-01T00:00:00Z",
                "base": {"ref": "main", "sha": BASE},
                "head": {"ref": "x", "sha": HEAD, "repo": None},
            }
        )
        assert (info.state, info.title, info.body, info.author, info.head_repo_full_name) == (
            "merged",
            "",
            "",
            "",
            None,
        )
        assert info.additions == 0

    def test_unknown_pull(self, fake: FakeGitHub) -> None:
        with pytest.raises(GitHubNotFoundError):
            GitHubReader(_rest(fake)).pull(PrRef("o", "r", 99))

    def test_review_comments(self, fake: FakeGitHub) -> None:
        fake.pulls[("o", "r", 1)].comments = [
            {
                "id": 11,
                "user": {"login": "bob"},
                "path": "a.py",
                "side": "RIGHT",
                "line": 4,
                "start_line": 2,
                "original_line": 4,
                "commit_id": HEAD,
                "body": "nit",
                "html_url": "u",
                "created_at": "2026-02-03T04:05:06Z",
            },
            {"id": 12, "in_reply_to_id": 11, "path": "a.py", "side": "BOTH", "line": True},
        ]
        first, reply = GitHubReader(_rest(fake)).review_comments(PrRef("o", "r", 1))
        assert (first.author, first.side, first.line, first.start_line) == ("bob", "RIGHT", 4, 2)
        assert first.created_at is not None
        assert first.created_at.year == 2026
        assert (reply.in_reply_to_id, reply.side, reply.line, reply.created_at) == (
            11,
            None,
            None,
            None,
        )

    def test_parse_review_comment_minimal(self) -> None:
        comment = parse_review_comment({"id": 1})
        assert (comment.path, comment.body, comment.author) == ("", "", "")

    def test_reviews_and_login(self, fake: FakeGitHub) -> None:
        fake.pulls[("o", "r", 1)].reviews = [
            {"id": 5, "user": {"login": "me"}, "state": "PENDING", "commit_id": HEAD}
        ]
        reader = GitHubReader(_rest(fake))
        (review,) = reader.reviews(PrRef("o", "r", 1))
        assert (review.id, review.author, review.state) == (5, "me", "PENDING")
        assert reader.current_login() == "me"


class TestCiStatus:
    def _status(self, fake: FakeGitHub) -> str:
        return GitHubReader(_rest(fake)).ci_status(PrRef("o", "r", 1), HEAD)

    def test_none(self, fake: FakeGitHub) -> None:
        assert self._status(fake) == "none"

    @pytest.mark.parametrize(
        ("runs", "combined", "expected"),
        [
            ([{"status": "completed", "conclusion": "success"}], None, "success"),
            ([{"status": "completed", "conclusion": "skipped"}], None, "success"),
            ([{"status": "in_progress", "conclusion": None}], None, "pending"),
            (
                [
                    {"status": "completed", "conclusion": "success"},
                    {"status": "completed", "conclusion": "timed_out"},
                ],
                None,
                "failure",
            ),
            ([], {"state": "error", "total_count": 1}, "failure"),
            ([], {"state": "pending", "total_count": 2}, "pending"),
            (
                [{"status": "completed", "conclusion": "success"}],
                {"state": "success", "total_count": 1},
                "success",
            ),
        ],
    )
    def test_aggregation(
        self,
        fake: FakeGitHub,
        runs: list[dict[str, object]],
        combined: dict[str, object] | None,
        expected: str,
    ) -> None:
        fake.check_runs[HEAD] = runs
        if combined is not None:
            fake.statuses[HEAD] = combined
        assert self._status(fake) == expected

    def test_no_permission_gives_unknown(self, fake: FakeGitHub) -> None:
        # Check runs refused, and neither Actions nor the rollup to stand in for them.
        fake.fail_next = [
            httpx2.Response(
                403, json={"message": "Resource not accessible by personal access token"}
            )
        ]
        fake.actions_runs = None
        fake.graphql = False
        assert self._status(fake) == "unknown"
