"""In-memory stand-ins for GitHub, used through httpx2.MockTransport."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx2

API = "https://api.github.com"


@dataclass
class RecordedRequest:
    method: str
    path: str
    token: str
    body: Any


@dataclass
class FakePull:
    owner: str
    repo: str
    number: int
    head_sha: str
    base_sha: str
    base_ref: str = "main"
    head_ref: str = "feature"
    title: str = "Add feature"
    body: str = "Description"
    author: str = "alice"
    state: str = "open"
    merged: bool = False
    comments: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    # Issues GitHub links as closed by this PR (GraphQL closingIssuesReferences nodes).
    closing_issues: list[dict[str, Any]] = field(default_factory=list)
    # Review threads (GraphQL reviewThreads nodes): isResolved, isOutdated and the comments.
    review_threads: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title,
            "body": self.body,
            "user": {"login": self.author},
            "state": "closed" if self.merged else self.state,
            "merged_at": "2026-01-01T00:00:00Z" if self.merged else None,
            "draft": False,
            "base": {"ref": self.base_ref, "sha": self.base_sha},
            "head": {
                "ref": self.head_ref,
                "sha": self.head_sha,
                "repo": {"full_name": f"{self.owner}/{self.repo}"},
            },
            "additions": 1,
            "deletions": 1,
            "changed_files": 1,
            "html_url": f"https://github.com/{self.owner}/{self.repo}/pull/{self.number}",
        }


class FakeGitHub:
    def __init__(self, login: str = "reviewer") -> None:
        self.login = login
        self.pulls: dict[tuple[str, str, int], FakePull] = {}
        self.requests: list[RecordedRequest] = []
        self.check_runs: dict[str, list[dict[str, Any]]] = {}
        self.statuses: dict[str, dict[str, Any]] = {}
        self.page_size = 100
        self.fail_next: list[httpx2.Response] = []
        self.next_review_id = 1000
        self.next_comment_id = 5000
        # owner/name -> default branch, for GET /repos/{owner}/{repo}
        self.repos: dict[str, str] = {}
        # GET responses carry an ETag; a matching If-None-Match gets a 304, as on GitHub.
        self.etags = True
        self.not_modified = 0
        # Check run id -> its annotations; "owner/name#number" -> an issue (REST shape).
        self.annotations: dict[int, list[dict[str, Any]]] = {}
        self.issues: dict[str, dict[str, Any]] = {}
        # When False, /graphql answers like a token without access (errors, no data).
        self.graphql = True
        # Like a fine-grained token: check runs are refused (no Checks permission exists).
        self.checks_refused = False
        # GitHub Actions: runs by head SHA, jobs by run id, logs by job id (served from a
        # storage host behind a redirect, as GitHub does). None refuses Actions.
        self.actions_runs: dict[str, list[dict[str, Any]]] | None = {}
        self.actions_jobs: dict[int, list[dict[str, Any]]] = {}
        self.job_logs: dict[int, str] = {}
        # The rollup state by commit SHA (SUCCESS, FAILURE, PENDING...), for GraphQL.
        self.rollup: dict[str, str] = {}
        # GET /search/issues: the PRs requesting the token owner's review (search items), and
        # the queries asked. None answers like a token GitHub refuses to search with.
        self.review_requests: list[dict[str, Any]] | None = []
        self.searches: list[str] = []

    def writes(self) -> list[RecordedRequest]:
        """Requests that change something. GraphQL queries are reads, sent as POST."""
        return [r for r in self.requests if r.method != "GET" and r.path != "/graphql"]

    def add_pull(self, pull: FakePull) -> FakePull:
        self.pulls[(pull.owner.lower(), pull.repo.lower(), pull.number)] = pull
        return pull

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=self.transport())

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        response = self._route(request)
        if not self.etags or request.method != "GET" or response.status_code != 200:
            return response
        etag = '"' + hashlib.sha256(response.content).hexdigest()[:20] + '"'
        if request.headers.get("if-none-match") == etag:
            self.not_modified += 1
            return httpx2.Response(304, headers={"etag": etag})
        return httpx2.Response(
            200, content=response.content, headers={**response.headers, "etag": etag}
        )

    def _route(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else None
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        self.requests.append(RecordedRequest(request.method, request.url.path, token, body))
        if self.fail_next:
            return self.fail_next.pop(0)
        path = request.url.path
        if path == "/user":
            return httpx2.Response(200, json={"login": self.login})
        special = self._special(request, path, body)
        if special is not None:
            return special

        match = re.fullmatch(r"/repos/[^/]+/[^/]+/check-runs/(\d+)/annotations", path)
        if match:
            return self._page(request, self.annotations.get(int(match[1]), []))

        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/issues/(\d+)", path)
        if match:
            issue = self.issues.get(f"{match[1]}/{match[2]}#{match[3]}".lower())
            if issue is None:
                return httpx2.Response(404, json={"message": "Not Found"})
            return httpx2.Response(200, json=issue)

        repo_match = re.fullmatch(r"/repos/([^/]+)/([^/]+)", path)
        if repo_match:
            name = f"{repo_match[1]}/{repo_match[2]}".lower()
            if name not in self.repos:
                return httpx2.Response(404, json={"message": "Not Found"})
            return httpx2.Response(
                200, json={"full_name": name, "default_branch": self.repos[name]}
            )

        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/pulls/(\d+)(/.*)?", path)
        if match:
            pull = self.pulls.get((match[1].lower(), match[2].lower(), int(match[3])))
            if pull is None:
                return httpx2.Response(404, json={"message": "Not Found"})
            return self._pull_route(request, pull, match[4] or "", body)

        match = re.fullmatch(r"/repos/[^/]+/[^/]+/commits/([0-9a-f]+)/(check-runs|status)", path)
        if match:
            sha = match[1]
            if match[2] == "check-runs":
                runs = self.check_runs.get(sha, [])
                return httpx2.Response(200, json={"total_count": len(runs), "check_runs": runs})
            return httpx2.Response(
                200, json=self.statuses.get(sha, {"state": "pending", "total_count": 0})
            )
        return httpx2.Response(404, json={"message": "Not Found"})

    def _special(self, request: httpx2.Request, path: str, body: Any) -> httpx2.Response | None:
        """GraphQL, log storage, refused check runs and GitHub Actions; None for the rest."""
        if path == "/graphql" and request.method == "POST":
            return self._graphql(body or {})
        if path == "/search/issues":
            return self._search(request)
        if request.url.host == "storage.example":
            job_id = int(path.rsplit("/", 1)[1])
            return httpx2.Response(200, text=self.job_logs.get(job_id, ""))
        if path.endswith("/check-runs") and self.checks_refused:
            return httpx2.Response(403, json={"message": "Resource not accessible"})
        return self._actions(request, path)

    def _search(self, request: httpx2.Request) -> httpx2.Response:
        self.searches.append(request.url.params.get("q", ""))
        if self.review_requests is None:
            return httpx2.Response(403, json={"message": "Resource not accessible"})
        items = self.review_requests
        return httpx2.Response(
            200, json={"total_count": len(items), "incomplete_results": False, "items": items}
        )

    def _actions(self, request: httpx2.Request, path: str) -> httpx2.Response | None:
        """GitHub Actions endpoints, or None when the path is not one."""
        if "/actions/" not in path:
            return None
        if self.actions_runs is None:
            return httpx2.Response(403, json={"message": "Resource not accessible"})
        if path.endswith("/actions/runs"):
            runs = self.actions_runs.get(request.url.params.get("head_sha", ""), [])
            return httpx2.Response(200, json={"total_count": len(runs), "workflow_runs": runs})
        match = re.search(r"/actions/runs/(\d+)/jobs$", path)
        if match:
            jobs = self.actions_jobs.get(int(match[1]), [])
            return httpx2.Response(200, json={"total_count": len(jobs), "jobs": jobs})
        match = re.search(r"/actions/jobs/(\d+)/logs$", path)
        if match:
            if int(match[1]) not in self.job_logs:
                return httpx2.Response(404, json={"message": "Not Found"})
            location = f"https://storage.example/logs/{match[1]}"
            return httpx2.Response(302, headers={"location": location})
        return httpx2.Response(404, json={"message": "Not Found"})

    def _graphql(self, body: dict[str, Any]) -> httpx2.Response:
        if not self.graphql:
            return httpx2.Response(
                200, json={"errors": [{"message": "Resource not accessible by integration"}]}
            )
        variables = body.get("variables") or {}
        if "statusCheckRollup" in str(body.get("query")):
            state = self.rollup.get(str(variables.get("oid")))
            rollup = {"state": state} if state else None
            commit = {"repository": {"object": {"statusCheckRollup": rollup}}}
            return httpx2.Response(200, json={"data": commit})
        pull = self.pulls.get(
            (
                str(variables.get("owner")).lower(),
                str(variables.get("name")).lower(),
                int(variables.get("number") or 0),
            )
        )
        if pull is None:
            return httpx2.Response(200, json={"data": {"repository": {"pullRequest": None}}})
        if "reviewThreads" in str(body.get("query")):
            threads: dict[str, Any] = {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": pull.review_threads,
            }
            return httpx2.Response(
                200, json={"data": {"repository": {"pullRequest": {"reviewThreads": threads}}}}
            )
        references = {"nodes": pull.closing_issues}
        data = {"repository": {"pullRequest": {"closingIssuesReferences": references}}}
        return httpx2.Response(200, json={"data": data})

    def _pull_route(
        self,
        request: httpx2.Request,
        pull: FakePull,
        rest: str,
        body: Any,
    ) -> httpx2.Response:
        if rest == "" and request.method == "GET":
            return httpx2.Response(200, json=pull.to_json())
        if rest == "/comments" and request.method == "GET":
            return self._page(request, pull.comments)
        if rest == "/reviews" and request.method == "GET":
            return self._page(request, pull.reviews)
        if rest == "/reviews" and request.method == "POST":
            return self._create_review(pull, body)
        reply_to = re.fullmatch(r"/comments/(\d+)/replies", rest)
        if reply_to and request.method == "POST":
            return self._reply(pull, int(reply_to[1]), body)
        review_comments = re.fullmatch(r"/reviews/(\d+)/comments", rest)
        if review_comments and request.method == "GET":
            review_id = int(review_comments[1])
            items = [
                {
                    k: v
                    for k, v in c.items()
                    if k not in ("line", "side", "start_line", "start_side")
                }
                for c in pull.comments
                if c.get("pull_request_review_id") == review_id
            ]
            return self._page(request, items)
        return httpx2.Response(404, json={"message": "Not Found"})

    def _reply(self, pull: FakePull, root_id: int, body: dict[str, Any]) -> httpx2.Response:
        """A reply in a review thread; GitHub points every reply at the thread's first comment."""
        root = next((c for c in pull.comments if c["id"] == root_id), None)
        if root is None:
            return httpx2.Response(404, json={"message": "Not Found"})
        comment_id = self.next_comment_id
        self.next_comment_id += 1
        reply: dict[str, Any] = {
            **{k: root[k] for k in ("path", "line", "side", "commit_id") if k in root},
            "id": comment_id,
            "in_reply_to_id": root_id,
            "pull_request_review_id": None,
            "user": {"login": self.login},
            "body": body["body"],
            "html_url": f"{pull.to_json()['html_url']}#discussion_r{comment_id}",
        }
        pull.comments.append(reply)
        return httpx2.Response(201, json=reply)

    def _create_review(self, pull: FakePull, body: dict[str, Any]) -> httpx2.Response:
        if body.get("commit_id") != pull.head_sha:
            return httpx2.Response(422, json={"message": "commit_id is not the head"})
        if any(r["state"] == "PENDING" and r["user"]["login"] == self.login for r in pull.reviews):
            return httpx2.Response(
                422, json={"message": "User can only have one pending review per pull request"}
            )
        review_id = self.next_review_id
        self.next_review_id += 1
        state = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}.get(
            body.get("event", ""), "COMMENTED"
        )
        pull.reviews.append(
            {
                "id": review_id,
                "user": {"login": self.login},
                "state": state,
                "commit_id": pull.head_sha,
            }
        )
        for comment in body.get("comments", []):
            comment_id = self.next_comment_id
            self.next_comment_id += 1
            pull.comments.append(
                {
                    "id": comment_id,
                    "pull_request_review_id": review_id,
                    "user": {"login": self.login},
                    "commit_id": pull.head_sha,
                    "html_url": f"{pull.to_json()['html_url']}#discussion_r{comment_id}",
                    **comment,
                }
            )
        return httpx2.Response(
            200,
            json={
                "id": review_id,
                "state": state,
                "html_url": f"{pull.to_json()['html_url']}#pullrequestreview-{review_id}",
            },
        )

    def _page(self, request: httpx2.Request, items: list[dict[str, Any]]) -> httpx2.Response:
        page = int(request.url.params.get("page", "1"))
        size = min(int(request.url.params.get("per_page", "30")), self.page_size)
        chunk = items[(page - 1) * size : page * size]
        headers = {}
        if page * size < len(items):
            next_url = request.url.copy_set_param("page", str(page + 1)).copy_set_param(
                "per_page", str(size)
            )
            headers["link"] = f'<{next_url}>; rel="next"'
        return httpx2.Response(200, json=chunk, headers=headers)
