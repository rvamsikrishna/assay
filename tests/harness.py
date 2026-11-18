"""An end-to-end test world: a local git "remote", a fake GitHub and a fake Anthropic API."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prwb.config import Settings
from prwb.db.engine import make_engine, make_session_factory, migrate
from prwb.github.rest import GitHubRest
from prwb.llm.gateway import LlmGateway
from prwb.services import ChangeFeed, Services
from tests.fakes import FakeGitHub, FakePull
from tests.gitutil import WorkRepo
from tests.llm_fake import FakeAnthropic, Reply

OWNER, REPO, NUMBER = "acme", "shop", 1
READ_TOKEN = "github_pat_READONLY"
WRITE_TOKEN = "github_pat_WRITABLE"
# Built at runtime so the source file holds no literal token.
LEAKED_TOKEN = "ghp_" + "Zx9Yw8Vu7T" * 4

BASE_API = (
    'import db\n\n\ndef list_orders(request):\n    return db.execute("SELECT * FROM orders")\n'
)
HEAD_API = (
    "import db\n\n\n"
    "def list_orders(request):\n"
    '    sort = request.args["sort"]\n'
    '    query = f"SELECT * FROM orders ORDER BY {sort}"\n'
    "    return db.execute(query)\n\n\n"
    "def count_orders():\n"
    '    return db.execute("SELECT count(*) FROM orders")\n'
)
SQL_QUOTE = 'query = f"SELECT * FROM orders ORDER BY {sort}"'
SORT_QUOTE = 'sort = request.args["sort"]'
SQL_FIX = '    query = f"SELECT * FROM orders ORDER BY {ALLOWED[sort]}"'


def review_findings() -> list[dict[str, Any]]:
    base: dict[str, Any] = {
        "why_it_matters": "It matters.",
        "detail": "Details.",
        "assumptions": [],
        "suggested_fix": None,
    }
    return [
        {
            **base,
            "category": "security",
            "severity": "high",
            "title": "SQL injection through sort",
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 6,
            "end_line": 6,
            "quote": SQL_QUOTE,
            "suggested_fix": {"code": SQL_FIX},
            "assumptions": ["sort comes from the query string"],
        },
        {
            **base,
            "category": "correctness",
            "severity": "medium",
            "title": "Missing sort parameter raises KeyError",
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 1,
            "end_line": 1,
            "quote": SORT_QUOTE,
        },
        {
            **base,
            "category": "maintainability",
            "severity": "low",
            "title": "Invented problem",
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 3,
            "end_line": 3,
            "quote": "this code does not exist anywhere",
        },
        {**base, "category": "style", "severity": "low", "title": "Malformed"},
    ]


@dataclass
class Scenario:
    with_secret: bool = True
    review_reply: Reply | None = None
    writer_reply: Reply | None = None
    verdict_reply: Reply | None = None
    explain_reply: Reply | None = None
    # Extra files committed on the base branch, and changed or added by the PR.
    base_files: dict[str, str] = field(default_factory=dict)
    head_files: dict[str, str] = field(default_factory=dict)
    # Replies for chat turns, used in order; when empty, the default script below runs.
    chat_replies: list[Reply] = field(default_factory=list)
    existing_comments: list[dict[str, Any]] = field(default_factory=list)


class Harness:
    def __init__(self, tmp_path: Path, scenario: Scenario | None = None) -> None:
        self.scenario = scenario or Scenario()
        self.remote = WorkRepo(tmp_path / "remote")
        self.remote.write("api.py", BASE_API)
        self.remote.write("package-lock.json", '{"lockfileVersion": 1}\n')
        for rel, content in self.scenario.base_files.items():
            self.remote.write(rel, content)
        self.base_sha = self.remote.commit("base")
        self.remote.checkout_new("feature")
        self.remote.write("api.py", HEAD_API)
        self.remote.write("package-lock.json", '{"lockfileVersion": 2}\n')
        for rel, content in self.scenario.head_files.items():
            self.remote.write(rel, content)
        if self.scenario.with_secret:
            self.remote.write("config.py", f'GITHUB_TOKEN = "{LEAKED_TOKEN}"\n')
        self.head_sha = self.remote.commit("feature")
        self.remote.checkout("main")
        self.remote.git("update-ref", f"refs/pull/{NUMBER}/head", self.head_sha)

        self.github = FakeGitHub(login="reviewer")
        self.pull = self.github.add_pull(
            FakePull(
                OWNER,
                REPO,
                NUMBER,
                head_sha=self.head_sha,
                base_sha=self.base_sha,
                title="Sortable orders",
            )
        )
        self.pull.comments = list(self.scenario.existing_comments)
        self.anthropic = FakeAnthropic(responder=self.respond)

        settings = Settings(data_dir=tmp_path / "data", max_concurrent_llm_calls=2)
        settings.ensure_dirs()
        engine = make_engine(settings.db_path)
        migrate(engine)
        self.sessions = make_session_factory(engine)
        self.services = Services(
            settings=settings,
            sessions=self.sessions,
            llm=LlmGateway(self.anthropic.client(), self.sessions, max_concurrent=2),
            github=lambda _owner: GitHubRest(READ_TOKEN, http=self.github.client()),
            github_writer=lambda _owner: GitHubRest(WRITE_TOKEN, http=self.github.client()),
            remote_url=lambda _owner, _repo: str(self.remote.path),
            git_env=lambda _owner: {},
            events=ChangeFeed(),
        )

    @property
    def url(self) -> str:
        return f"https://github.com/{OWNER}/{REPO}/pull/{NUMBER}"

    def push_new_commit(self) -> str:
        self.remote.checkout("feature")
        self.remote.write("api.py", HEAD_API + "\n# more\n")
        sha = self.remote.commit("more")
        self.remote.checkout("main")
        self.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
        self.pull.head_sha = sha
        return sha

    def respond(self, body: dict[str, Any]) -> Reply:
        if "tools" in body:
            return self.chat_reply(body)
        properties = body["output_config"]["format"]["schema"]["properties"]
        if "findings" in properties:
            return self.scenario.review_reply or Reply.json(
                {
                    "summary": "Adds sorting to the orders list.",
                    "findings": review_findings(),
                    "files_examined": ["api.py", "config.py"],
                    "categories_checked": [
                        "security",
                        "correctness",
                        "design",
                        "performance",
                        "breaking",
                        "error_handling",
                        "dependencies",
                        "maintainability",
                    ],
                },
                cache_write=5000,
            )
        if "comments" in properties:
            if self.scenario.writer_reply is not None:
                return self.scenario.writer_reply
            text = body["messages"][0]["content"]
            findings = json.loads(text[text.index("\n") + 1 :])
            comments = []
            for item in findings:
                code = SQL_FIX if item["title"].startswith("SQL") else None
                comment_body = (
                    "Validate the sort parameter against an allow-list."
                    if item["title"].startswith("Missing sort")
                    else f"Comment: {item['title']}"
                )
                comments.append(
                    {
                        "finding_id": item["finding_id"],
                        "body": comment_body,
                        "suggestion_code": code,
                    }
                )
            remark = {
                "category": "maintainability",
                "severity": "nit",
                "path": "api.py",
                "side": "RIGHT",
                "start_line": 11,
                "end_line": 11,
                "quote": 'return db.execute("SELECT count(*) FROM orders")',
                "body": "nit: name the query.",
                "suggestion_code": None,
            }
            invented = {**remark, "quote": "nothing like this", "body": "dropped"}
            return Reply.json(
                {
                    "comments": comments,
                    "extra_remarks": [remark, invented],
                    "summary": "Two problems to fix.",
                },
                cache_read=5000,
            )
        if "reading_order" in properties:
            return self.scenario.explain_reply or Reply.json(
                {
                    "why": "Lets clients sort the orders list.",
                    "how": "Reads a sort parameter and puts it in the query.",
                    "files": [
                        {"path": "api.py", "summary": "Adds the sort parameter."},
                        {"path": "config.py", "summary": "Adds a token."},
                        {"path": "invented.py", "summary": "Not in the diff."},
                    ],
                    "reading_order": ["config.py", "invented.py", "api.py", "config.py"],
                },
                cache_read=5000,
            )
        if "reason" in properties:
            return self.scenario.verdict_reply or Reply.json(
                {"reason": "A committed token and an injectable sort parameter."},
                model="claude-haiku-5-5",
            )
        raise AssertionError(f"unexpected request schema: {list(properties)}")

    def chat_reply(self, body: dict[str, Any]) -> Reply:
        """Default script: read the changed file once, then answer citing it."""
        if self.scenario.chat_replies:
            return self.scenario.chat_replies.pop(0)
        last = body["messages"][-1]["content"]
        answered_tool = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last)
        if not answered_tool:
            call = {
                "id": f"toolu_{len(body['messages'])}",
                "name": "read_file",
                "input": {"path": "api.py", "start_line": 1, "end_line": 11, "version": "head"},
            }
            return Reply(
                blocks=[
                    ("thinking", ""),
                    ("text", "Let me read the file."),
                    ("tool_use", json.dumps(call)),
                ],
                stop_reason="tool_use",
                cache_read=4000,
            )
        return Reply(
            blocks=[("text", "The sort value goes straight into the query at `api.py:6`.")],
            cache_read=4500,
        )
