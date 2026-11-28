"""Runs the real app against the fake world in tests/harness.py, for the browser tests.

    uv run python -m tests.e2e_server --port 8790 --data <empty directory>

Everything is real except GitHub and Anthropic: git, SQLite, the worker, the API, the security
checks and the built frontend. A test-only route, /e2e/github-requests, exposes what the fake
GitHub received so the browser tests can check exactly what was posted, and /e2e/push-commit
adds a commit to PR #1 for the change-tracking test; /e2e/author-reply has the PR's author answer
your posted comment, for the follow-up test.

Probes run on this machine (tests.probe_local) rather than in Docker, so the browser tests need
neither Docker nor network; the backend says it is not isolated.

Secrets live in an in-memory keyring holding fake tokens, so Settings > Credentials never reads
the real credential store of the machine running the tests. The GitHub CLI is a fake (tests.fake_gh)
with two accounts, and the Credentials checks and owner lookups reach a fake GitHub here, so the
page never runs the real gh or calls GitHub.
"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path
from typing import Any

import httpx2
import keyring
import uvicorn
from fastapi.routing import APIRoute

from assay import secrets as stored_secrets
from assay.app_settings import save_probing_backend
from assay.config import default_static_dir
from assay.db.engine import session_scope
from assay.github_cli import GitHubCli
from assay.jobs import Worker
from assay.probe.plugins import ProbeRegistry
from assay.probe.python_adapter import PythonAdapter
from assay.probe.ts_adapter import TypeScriptAdapter
from assay.web import secrets_api
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.conftest import READ_TOKEN, WRITE_TOKEN, MemoryKeyring
from tests.fake_gh import GH_TOKEN_PERSONAL, GH_TOKEN_WORK, FakeGh
from tests.fakes import FakePull
from tests.gitutil import WorkRepo
from tests.harness import Harness, Scenario
from tests.probe_local import LocalBackend

# Who each fake token belongs to, for GET /user from the Credentials checks.
_LOGINS = {
    READ_TOKEN: "acme-reader",
    WRITE_TOKEN: "acme-writer",
    GH_TOKEN_PERSONAL: "Personal",
    GH_TOKEN_WORK: "work-account",
}


def _credentials_github(request: httpx2.Request) -> httpx2.Response:
    """GitHub as the Credentials checks and the gh owner lookup see it."""
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    login = _LOGINS.get(token)
    if login is None:
        return httpx2.Response(401, json={"message": "Bad credentials"})
    # Only OAuth tokens carry scopes, as on GitHub.
    headers = {"x-oauth-scopes": "gist, read:org, repo"} if token.startswith("gho_") else {}
    if request.url.path == "/user":
        return httpx2.Response(200, json={"login": login}, headers=headers)
    if request.url.path == "/user/orgs":
        orgs = ["acme", "labs"] if login == "Personal" else []
        return httpx2.Response(200, json=[{"login": org} for org in orgs], headers=headers)
    return httpx2.Response(404, json={"message": "Not Found"})


def author_reply(harness: Harness) -> dict[str, int]:
    """The PR's author answers your posted comment on api.py line 6, as on GitHub."""
    root = next(
        c
        for c in harness.pull.comments
        if c.get("user", {}).get("login") == harness.github.login
        and c.get("line") == 6
        and c.get("in_reply_to_id") is None
    )
    reply_id = harness.github.next_comment_id
    harness.github.next_comment_id += 1
    harness.pull.comments.append(
        {
            "id": reply_id,
            "in_reply_to_id": root["id"],
            "user": {"login": "alice"},
            "path": "api.py",
            "line": 6,
            "side": "RIGHT",
            "commit_id": harness.pull.head_sha,
            "body": "The sort value is validated by the router before it gets here.",
            "html_url": f"https://github.com/acme/shop/pull/1#discussion_r{reply_id}",
            "created_at": "2026-11-27T10:00:00Z",
        }
    )
    return {"reply_id": reply_id}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    keyring.set_keyring(MemoryKeyring())
    stored_secrets.github_cli = GitHubCli(("gh",), run=FakeGh())
    secrets_api.http_client = lambda: httpx2.Client(
        transport=httpx2.MockTransport(_credentials_github)
    )
    stored_secrets.set_secret(
        stored_secrets.SecretRef(stored_secrets.SecretKind.GITHUB_READ, "acme"), READ_TOKEN
    )
    stored_secrets.set_secret(
        stored_secrets.SecretRef(stored_secrets.SecretKind.GITHUB_WRITE, "acme"), WRITE_TOKEN
    )

    # An untouched caller, so the overview lists code outside the diff that uses a change.
    routes = (
        "from api import list_orders\n\n\ndef orders(request):\n    return list_orders(request)\n"
    )
    harness = Harness(args.data, Scenario(base_files={"routes.py": routes}))
    harness.pull.body = (
        "Adds sorting.\n\n![tracking pixel](https://evil.example.com/pixel.png?leak=1)\n\n"
        "<script>window.__pwned = true</script>"
    )
    harness.pull.comments = [
        {
            "id": 77,
            "user": {"login": "bob"},
            "path": "api.py",
            "side": "RIGHT",
            "line": 5,
            "body": "Validate the sort parameter against an allow-list.",
            "html_url": "https://github.com/acme/shop/pull/1#discussion_r77",
        }
    ]
    # CI failed on the PR, with a test annotation, and the PR closes an issue.
    harness.github.check_runs[harness.head_sha] = [
        {
            "id": 31,
            "name": "tests",
            "status": "completed",
            "conclusion": "failure",
            "html_url": "https://github.com/acme/shop/runs/31",
            "output": {"title": "1 test failed", "summary": "", "annotations_count": 1},
        }
    ]
    harness.github.annotations[31] = [
        {
            "path": "api.py",
            "start_line": 6,
            "end_line": 6,
            "annotation_level": "failure",
            "title": "test_sort_rejects_unknown_columns",
            "message": "sqlite3.OperationalError: no such column: x",
        }
    ]
    harness.pull.closing_issues = [
        {
            "number": 12,
            "title": "Orders cannot be sorted",
            "body": "Allow sorting by date or total only.",
            "state": "OPEN",
            "url": "https://github.com/acme/shop/issues/12",
            "repository": {"nameWithOwner": "acme/shop"},
            "labels": {"nodes": [{"name": "feature"}]},
        }
    ]
    # A second service in the same change (ticket PAY-7), for linking PRs across repositories.
    harness.pull.title = "PAY-7 Sortable orders"
    ledger = WorkRepo(args.data / "ledger")
    ledger.write("ledger/consumer.py", "def on_order_created(event):\n    return event['total']\n")
    ledger_base = ledger.commit("base")
    ledger.checkout_new("pay-7")
    ledger.write(
        "ledger/consumer.py", "def on_order_created(event):\n    return event['total_cents']\n"
    )
    ledger_head = ledger.commit("read cents")
    ledger.checkout("main")
    ledger.git("update-ref", "refs/pull/9/head", ledger_head)
    harness.github.add_pull(
        FakePull(
            "acme",
            "ledger",
            9,
            head_sha=ledger_head,
            base_sha=ledger_base,
            title="PAY-7 Read totals in cents",
        )
    )
    remotes = {"shop": str(harness.remote.path), "ledger": str(ledger.path)}
    harness.services.remote_url = lambda _owner, repo: remotes[repo]
    services = harness.services
    probing = ProbeRegistry()
    probing.add_adapter(PythonAdapter())
    probing.add_adapter(TypeScriptAdapter())
    probing.add_backend(LocalBackend())
    services.probing = probing
    with session_scope(services.sessions) as session:
        save_probing_backend(session, "local", probing.backends)
    worker = Worker(services, poll_seconds=0.2)
    token = secrets.token_urlsafe(24)
    app = create_app(
        services,
        SecurityConfig.for_port(token, args.port),
        static_dir=default_static_dir(),
        on_job_queued=worker.wake,
        lifespan_hooks=(worker.start, worker.stop),
    )

    def github_requests() -> list[dict[str, Any]]:
        return [
            {"method": r.method, "path": r.path, "token": r.token, "body": r.body}
            for r in harness.github.requests
        ]

    def push_commit() -> dict[str, str]:
        """A new commit on PR #1, as if its author pushed while the app was open."""
        return {"head_sha": harness.push_new_commit()}

    # Ahead of the frontend's catch-all route.
    app.router.routes.insert(
        0, APIRoute("/e2e/author-reply", lambda: author_reply(harness), methods=["GET"])
    )
    app.router.routes.insert(0, APIRoute("/e2e/github-requests", github_requests, methods=["GET"]))
    app.router.routes.insert(0, APIRoute("/e2e/push-commit", push_commit, methods=["GET"]))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
