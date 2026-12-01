"""An end-to-end test world: a local git "remote", a fake GitHub and a fake Anthropic API."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from assay.analysis.secret_scan import mask_secrets
from assay.config import Settings
from assay.db.engine import make_engine, make_session_factory, migrate
from assay.github.rest import GitHubRest
from assay.llm.gateway import LlmGateway
from assay.services import ChangeFeed, Services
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
MERGED_SQL_TITLE = "Sort parameter is injected into SQL"
ALL_CATEGORIES = [
    "security",
    "correctness",
    "design",
    "performance",
    "breaking",
    "tests",
    "error_handling",
    "dependencies",
    "maintainability",
]
_AGENT_RE = re.compile(r"\(agent `([a-z0-9-]+)`\)")
# A combined call (pipeline.specialists.combined_system) names each agent it asks.
_COMBINED_RE = re.compile(r'<focus reviewer="[^"]*" agent="([a-z0-9-]+)"')

_BASE_FINDING: dict[str, Any] = {
    "why_it_matters": "It matters.",
    "detail": "Details.",
    "assumptions": [],
    "suggested_fix": None,
}


def security_findings() -> list[dict[str, Any]]:
    """The security agent: the injection, and the committed token the scanner also finds."""
    return [
        {
            **_BASE_FINDING,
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
            **_BASE_FINDING,
            "category": "security",
            "severity": "high",
            "title": "Hard-coded GitHub token",
            "path": "config.py",
            "side": "RIGHT",
            "start_line": 1,
            "end_line": 1,
            # The model only ever sees the masked line, so it quotes the placeholder.
            "quote": mask_secrets(f'GITHUB_TOKEN = "{LEAKED_TOKEN}"'),
        },
    ]


COUNT_QUOTE = 'return db.execute("SELECT count(*) FROM orders")'
LEDGER_QUOTE = "return event['total']"


def _pack_blocks(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The system blocks of a request that hold the pack: those marked for caching (a
    group's pack is two, the part every group shares and its own), else the first."""
    system: list[dict[str, Any]] = body["system"]
    cached = [b for b in system if "cache_control" in b]
    return cached or system[:1]


def pack_text(body: dict[str, Any]) -> str:
    """The whole pack a request carries, whether in one block or split in two."""
    return "".join(str(b["text"]) for b in _pack_blocks(body))


def contract_reply(body: dict[str, Any]) -> Reply:
    """The contract agent: the shop and the ledger disagree on the order total's name.

    Anchored on whichever side the request's own pack is for, pointing at the other.
    """
    on_ledger = "Repository: acme/ledger" in pack_text(body)
    shop = {"repo": "acme/shop", "path": "api.py", "start_line": 11, "end_line": 11}
    ledger = {"repo": "acme/ledger", "path": "ledger/consumer.py", "start_line": 2, "end_line": 2}
    here, there = (ledger, shop) if on_ledger else (shop, ledger)
    finding = {
        **_BASE_FINDING,
        "category": "breaking",
        "severity": "high",
        "title": "Order total field renamed on one side only",
        "path": here["path"],
        "side": "RIGHT",
        "start_line": here["start_line"],
        "end_line": here["end_line"],
        "quote": LEDGER_QUOTE if on_ledger else COUNT_QUOTE,
        "other_side": {
            "repo": there["repo"],
            "path": there["path"],
            "start_line": there["start_line"],
            "end_line": there["end_line"],
            "quote": COUNT_QUOTE if on_ledger else LEDGER_QUOTE,
        },
        "fix_in": "this" if on_ledger else "other",
    }
    return Reply.json(
        {"findings": [finding], "files_examined": [], "categories_checked": ["breaking"]}
    )


def review_findings() -> list[dict[str, Any]]:
    """The correctness agent's findings, including an invented and a malformed one."""
    base = _BASE_FINDING
    return [
        {
            **base,
            "category": "correctness",
            "severity": "medium",
            "title": "Unvalidated sort value reaches the query",
            "path": "api.py",
            "side": "RIGHT",
            "start_line": 6,
            "end_line": 6,
            "quote": SQL_QUOTE,
            "assumptions": ["callers pass arbitrary strings"],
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


def diagram_graph() -> dict[str, Any]:
    """The flow the fake model draws: the route reads a sort value into a query."""
    return {
        "applicable": True,
        "reason": "",
        "nodes": [
            {
                "id": "list_orders",
                "kind": "entry_point",
                "label": "list_orders",
                "status": "modified",
                "description": "Reads the sort parameter and builds the query.",
                "anchors": [{"path": "api.py", "start_line": 4, "end_line": 7}],
            },
            {
                "id": "orders",
                "kind": "data_store",
                "label": "orders table",
                "status": "unchanged",
                "description": "Queried, sorted by the parameter.",
                "anchors": [],
            },
            {
                "id": "count",
                "kind": "function",
                "label": "count_orders",
                "status": "added",
                "description": "Counts orders.",
                "anchors": [{"path": "api.py", "start_line": 10, "end_line": 11}],
            },
            {
                "id": "ghost",
                "kind": "function",
                "label": "invented",
                "status": "added",
                "description": "Not in the diff.",
                "anchors": [{"path": "api.py", "start_line": 1, "end_line": 1}],
            },
        ],
        "edges": [
            {
                "from": "list_orders",
                "to": "orders",
                "kind": "reads",
                "status": "modified",
                "evidence": [{"path": "api.py", "start_line": 7, "end_line": 7}],
            },
            {"from": "count", "to": "orders", "kind": "reads", "status": "added", "evidence": []},
            {
                "from": "list_orders",
                "to": "nowhere",
                "kind": "calls",
                "status": "added",
                "evidence": [],
            },
        ],
    }


# A request object the probed list_orders can read its sort parameter from.
SORT_REQUEST = "__import__('types').SimpleNamespace(args={'sort': 'id'})"


def probe_suggestions() -> dict[str, Any]:
    """The model's suggestions for a function in api.py: fake the db, three cases."""
    return {
        "notes": "Reads orders through the db module.",
        "boundaries": [
            {"target": "db", "what": "the database", "behaviour": "fake", "value_json": ""},
            {"target": "", "what": "nothing", "behaviour": "fake", "value_json": ""},
            {"target": "db.x", "what": "bad", "behaviour": "return", "value_json": "{oops"},
        ],
        "cases": [
            {
                "label": "sorted by id",
                "why": "The normal path.",
                "args_json": json.dumps([{"$expr": SORT_REQUEST}]),
                "kwargs_json": "{}",
                "receiver_expr": "",
                "expect_kind": "any",
                "expect_value_json": "",
                "expect_type": "",
            },
            {
                "label": "no sort parameter",
                "why": "A missing parameter.",
                "args_json": json.dumps(
                    [{"$expr": "__import__('types').SimpleNamespace(args={})"}]
                ),
                "kwargs_json": "",
                "receiver_expr": "",
                "expect_kind": "raises",
                "expect_value_json": "",
                "expect_type": "KeyError",
            },
            {
                "label": "unreadable",
                "why": "Dropped: the arguments are not JSON.",
                "args_json": "[1,",
                "kwargs_json": "{}",
                "receiver_expr": "",
                "expect_kind": "returns",
                "expect_value_json": "1",
                "expect_type": "",
            },
        ],
    }


def probe_interpretation() -> dict[str, Any]:
    return {
        "understood": True,
        "problem": "",
        "label": "sort by name",
        "args_json": json.dumps(
            [{"$expr": "__import__('types').SimpleNamespace(args={'sort': 'name'})"}]
        ),
        "kwargs_json": "{}",
        "receiver_expr": "",
        "expect_kind": "any",
        "expect_value_json": "",
        "expect_type": "",
    }


def batch_overview() -> dict[str, Any]:
    """The overview of the shop and ledger PRs as a batch, with a label the batch does not have."""
    return {
        "summary": "Both PRs move to the same client; the ledger leaves out its lockfile.",
        "changes": [
            {"pr": "acme/shop#1", "what": "Adds the sort parameter."},
            {"pr": "acme/ledger#9", "what": "Reads the new field."},
            {"pr": "acme/invented#3", "what": "Not in the batch."},
            {"pr": "acme/shop#1", "what": " "},
        ],
        "outliers": [
            {"text": "Only the ledger leaves its lockfile alone.", "prs": ["acme/ledger#9", "x#1"]}
        ],
        "risks": [],
    }


def feature_overview() -> dict[str, Any]:
    """The overview of the shop and ledger PRs, with one PR label the feature does not have."""
    return {
        "summary": "The shop renames the order total; the ledger reads it.",
        "order": [
            {"pr": "acme/ledger#9", "reason": "The consumer must accept the new field first."},
            {"pr": "acme/shop#1", "reason": "Then the producer can send it."},
            {"pr": "acme/invented#3", "reason": "Not in the feature."},
        ],
        "flow": [
            {"from_repo": "acme/shop", "to_repo": "acme/ledger", "what": "order.created event"},
            {"from_repo": "acme/shop", "to_repo": "acme/ledger", "what": "  "},
        ],
        "risks": [
            {
                "text": "The ledger reads a field the shop no longer sends.",
                "prs": ["acme/shop#1", "x#1"],
            },
            {"text": " ", "prs": []},
        ],
        # One link that joins two real parts; the others name a missing part, stay in one PR,
        # or repeat the first, and are dropped.
        "links": [
            {
                "from_pr": "acme/shop#1",
                "from_node": "count",
                "to_pr": "acme/ledger#9",
                "to_node": "list_orders",
                "kind": "emits",
                "what": " order.created ",
            },
            {
                "from_pr": "acme/shop#1",
                "from_node": "invented",
                "to_pr": "acme/ledger#9",
                "to_node": "list_orders",
                "kind": "calls",
                "what": "",
            },
            {
                "from_pr": "acme/shop#1",
                "from_node": "count",
                "to_pr": "acme/shop#1",
                "to_node": "list_orders",
                "kind": "calls",
                "what": "",
            },
            {
                "from_pr": "acme/shop#1",
                "from_node": "count",
                "to_pr": "acme/ledger#9",
                "to_node": "list_orders",
                "kind": "emits",
                "what": "again",
            },
        ],
    }


def agent_slug(body: dict[str, Any]) -> str | None:
    """The specialist agent a request is for, from its role block, or None."""
    for block in body.get("system", [])[1:]:
        if match := _AGENT_RE.search(block["text"]):
            return match.group(1)
    return None


def combined_slugs(body: dict[str, Any]) -> list[str]:
    """The agents a combined call asks, in order; [] for any other request."""
    for block in body.get("system", [])[1:]:
        if found := _COMBINED_RE.findall(block["text"]):
            return list(found)
    return []


def request_round(body: dict[str, Any]) -> int:
    """1 for an agent's first request, 2 for a later round (review.effort)."""
    content = body["messages"][0]["content"] if body.get("messages") else ""
    return 2 if isinstance(content, str) and "<already_raised>" in content else 1


@dataclass
class Scenario:
    with_secret: bool = True
    # Every specialist agent's reply; per-agent replies in agent_replies win.
    review_reply: Reply | None = None
    agent_replies: dict[str, Reply] = field(default_factory=dict)
    triage_reply: Reply | None = None
    merge_reply: Reply | None = None
    # Optional agents triage selects; the others it skips.
    triage_runs: tuple[str, ...] = ("maintainability",)
    # Verifier decisions by a word in the finding's title; see Harness.verify_decision.
    verifications: dict[str, dict[str, Any]] = field(default_factory=dict)
    verify_reply: Reply | None = None
    # Re-checks of earlier findings after new commits: status by a word in the finding's
    # title (fixed, still_present or unclear); still_present when no word matches.
    rechecks: dict[str, str] = field(default_factory=dict)
    recheck_reply: Reply | None = None
    # Anchor recovery for findings whose quote is not in their file: the snippet the small model
    # copies, by a word in the finding's title; an empty snippet (nothing found) otherwise.
    relocations: dict[str, str] = field(default_factory=dict)
    relocate_reply: Reply | None = None
    diagram_reply: Reply | None = None
    writer_reply: Reply | None = None
    verdict_reply: Reply | None = None
    explain_reply: Reply | None = None
    # Extra files committed on the base branch, and changed or added by the PR.
    base_files: dict[str, str] = field(default_factory=dict)
    head_files: dict[str, str] = field(default_factory=dict)
    # Replies for chat turns, used in order; when empty, the default script below runs.
    chat_replies: list[Reply] = field(default_factory=list)
    existing_comments: list[dict[str, Any]] = field(default_factory=list)
    # Probing: the model's suggested stubs and cases, and its reading of typed words.
    probe_suggest_reply: Reply | None = None
    probe_interpret_reply: Reply | None = None
    # The review effort of repositories nobody set one for (review.effort). Low, one round and
    # no plan, unless a test is about the extra calls.
    effort: str = "low"
    # Later rounds (review.effort), by agent; otherwise the agent repeats its first answer.
    round_two_replies: dict[str, Reply] = field(default_factory=dict)
    plan_reply: Reply | None = None
    # The pack budget (Settings.max_context_chars); small values make the PR reviewed in groups.
    max_context_chars: int = 160_000
    # Agents asked together in one call (Settings.combine_reviewers). Off, so tests see each
    # agent's own request, unless a test is about the combined call.
    combine: bool = False
    # The combined call's answer; otherwise each agent's answer, together.
    combined_reply: Reply | None = None
    # A reviewer that may read code (pipeline.tool_review) reads this file once before
    # it answers; None answers at once.
    reviewer_reads: str | None = None
    # Such a reviewer that keeps reading and never answers, until its turns run out.
    reviewer_loops: bool = False
    # Settings.reviewer_tools.
    reviewer_tools: str = "groups"
    # The answer to medium findings checked together (pipeline.verify.check_together).
    batch_verify_reply: Reply | None = None
    # The small model's grouping of files (pipeline.grouping); by default, one group per folder.
    grouping_reply: Reply | None = None
    # Screening before verification (pipeline.screening): answers by a word in the finding's
    # title; otherwise a concrete defect, not pre-existing, not an opinion, nothing assumed.
    screens: dict[str, dict[str, Any]] = field(default_factory=dict)
    screen_reply: Reply | None = None
    # The feature overview (assay.features); by default feature_overview() below.
    overview_reply: Reply | None = None
    # Your points checked (assay.follow_up.points); by default Harness.points_reply.
    points_reply: Reply | None = None
    # A reply to your comment checked (assay.follow_up.replies): the verdict by default.
    reply_verdict: str = "comment_stands"
    reply_check_reply: Reply | None = None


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

        settings = Settings(
            data_dir=tmp_path / "data",
            max_concurrent_llm_calls=2,
            default_repo_effort=self.scenario.effort,
            max_context_chars=self.scenario.max_context_chars,
            combine_reviewers=self.scenario.combine,
            reviewer_tools=self.scenario.reviewer_tools,
        )
        settings.ensure_dirs()
        engine = make_engine(settings.db_path)
        migrate(engine)
        self.sessions = make_session_factory(engine)
        self.services = Services(
            settings=settings,
            sessions=self.sessions,
            llm=LlmGateway(self.anthropic.client(), self.sessions, max_concurrent=2),
            github=lambda _owner: GitHubRest(READ_TOKEN, http=self.github.client()),
            github_writer=lambda _owner: GitHubRest(
                WRITE_TOKEN, http=self.github.client(), writable=True
            ),
            remote_url=lambda _owner, _repo: str(self.remote.path),
            git_env=lambda _owner: {},
            events=ChangeFeed(),
            github_owners=lambda: [OWNER],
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

    def tool_reply(self, body: dict[str, Any]) -> Reply:
        """A request with tools: the verifier, a point check, a reply check, a reviewer that
        reads code, or else the chat."""
        role = body["system"][1]["text"]
        if role.startswith("You check one finding"):
            return self.scenario.verify_reply or self.verifier_reply(body)
        if role.startswith("The reviewer has read"):
            return self.scenario.points_reply or self.points_reply(body)
        if role.startswith("You check one conversation"):
            return self.scenario.reply_check_reply or Reply.json(
                {
                    "verdict": self.scenario.reply_verdict,
                    "reason": "The sort value still reaches the query at api.py:6.",
                    "suggested_reply": "The value still goes into the query unchecked.",
                },
                model="claude-opus-5-5",
            )
        if agent_slug(body) or combined_slugs(body):
            return self.tool_reviewer_reply(body)
        return self.chat_reply(body)

    def respond(self, body: dict[str, Any]) -> Reply:
        if "tools" in body:
            return self.tool_reply(body)
        properties = body["output_config"]["format"]["schema"]["properties"]
        # A scripted reply for the request's kind, else the default script for it.
        routes: dict[str, tuple[Reply | None, Callable[[dict[str, Any]], Reply]]] = {
            "findings": (None, self.agent_reply),
            "decisions": (self.scenario.triage_reply, self.triage),
            "checks": (self.scenario.batch_verify_reply, self.batch_verifier_reply),
            "screens": (self.scenario.screen_reply, self.screen),
            "file_groups": (self.scenario.grouping_reply, self.grouping),
            "groups": (self.scenario.merge_reply, self.merge),
        }
        for key, (scripted, default) in routes.items():
            if key in properties:
                return scripted or default(body)
        if "risks" in properties:
            return self.risks_reply(body, properties)
        if "comments" in properties:
            if self.scenario.writer_reply is not None:
                return self.scenario.writer_reply
            text = body["messages"][0]["content"]
            # The findings follow the intro line, after any strictness note.
            findings = json.loads(text[text.index("\n[") + 1 :])
            comments = []
            for item in findings:
                code = SQL_FIX if "SQL" in item["title"] else None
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
        if "nodes" in properties:
            return self.scenario.diagram_reply or Reply.json(diagram_graph(), cache_read=5000)
        if "reading_order" in properties:
            return self.scenario.explain_reply or Reply.json(
                {
                    "summary": "Adds sorting to the orders list.",
                    "why": "Lets clients sort the orders list.",
                    "how": "Reads a sort parameter and puts it in the query.",
                    "files": [
                        {"path": "api.py", "summary": "Adds the sort parameter."},
                        {"path": "config.py", "summary": "Adds a token."},
                        {"path": "invented.py", "summary": "Not in the diff."},
                    ],
                    "reading_order": ["config.py", "invented.py", "api.py", "config.py"],
                    "claims": [
                        {"claim": "Sort the orders list", "status": "done", "where": "api.py"},
                        {"claim": "Document the parameter", "status": "missing", "where": ""},
                        {"claim": "  ", "status": "unclear", "where": ""},
                    ],
                    "beyond": ["Adds a GitHub token to config.py.", " "],
                },
                cache_read=5000,
            )
        return self.small_reply(body, properties)

    def points_reply(self, body: dict[str, Any]) -> Reply:
        """A point about counting holds at api.py:11, one about util.py at util.py:2; any
        other point does not hold."""
        brief = body["messages"][0]["content"]
        if isinstance(brief, list):
            brief = brief[0]["text"]
        results: list[dict[str, Any]] = []
        for line in brief.splitlines()[1:]:
            number, _, text = line.partition(". ")
            if "count" in text:
                finding: dict[str, Any] | None = {
                    **_BASE_FINDING,
                    "category": "performance",
                    "severity": "high",
                    "title": "Counting reads the whole table",
                    "path": "api.py",
                    "side": "RIGHT",
                    "start_line": 11,
                    "end_line": 11,
                    "quote": 'return db.execute("SELECT count(*) FROM orders")',
                    "comment": "This counts every order on each call; cache it or add a limit.",
                }
            elif "util" in text:
                finding = {
                    **_BASE_FINDING,
                    "category": "correctness",
                    "severity": "medium",
                    "title": "Total ignores quantities",
                    "path": "util.py",
                    "side": "RIGHT",
                    "start_line": 2,
                    "end_line": 2,
                    "quote": "return sum(i.price for i in items)",
                    "comment": "Multiply by the quantity here.",
                }
            else:
                finding = None
            results.append(
                {
                    "point": int(number),
                    "verdict": "holds" if finding else "does_not_hold",
                    "reason": "Checked at the head." if finding else "Already handled in api.py.",
                    "finding": finding,
                }
            )
        return Reply.json({"points": results}, model="claude-opus-5-5")

    def risks_reply(self, body: dict[str, Any], properties: dict[str, Any]) -> Reply:
        """The answers with risks: a feature's overview (it has a flow), a batch's (it has
        outliers) or a review plan."""
        if "flow" in properties:
            return self.scenario.overview_reply or Reply.json(feature_overview())
        if "outliers" in properties:
            return self.scenario.overview_reply or Reply.json(batch_overview())
        return self.scenario.plan_reply or self.plan(body)

    def small_reply(self, body: dict[str, Any], properties: dict[str, Any]) -> Reply:
        if "status" in properties:
            return self.scenario.recheck_reply or self.recheck(body)
        if "snippet" in properties:
            return self.scenario.relocate_reply or self.relocate(body)
        if "reason" in properties:
            return self.scenario.verdict_reply or Reply.json(
                {"reason": "A committed token and an injectable sort parameter."},
                model="claude-haiku-5-5",
            )
        return self.probe_reply(properties)

    def probe_reply(self, properties: dict[str, Any]) -> Reply:
        if "cases" in properties:
            return self.scenario.probe_suggest_reply or Reply.json(probe_suggestions())
        if "understood" in properties:
            return self.scenario.probe_interpret_reply or Reply.json(probe_interpretation())
        raise AssertionError(f"unexpected request schema: {list(properties)}")

    def recheck(self, body: dict[str, Any]) -> Reply:
        text = body["messages"][0]["content"]
        finding = json.loads(text[text.index("{") : text.index("\n\n<changes_since>")])
        status = next(
            (s for word, s in self.scenario.rechecks.items() if word in finding["title"]),
            "still_present",
        )
        return Reply.json(
            {"status": status, "reason": f"{status} at {finding['location_when_raised']['path']}"},
            model="claude-haiku-5-5",
        )

    def relocate(self, body: dict[str, Any]) -> Reply:
        text = body["messages"][0]["content"]
        finding = json.loads(text[text.index("{", text.index("Finding (JSON):")) :])
        snippet = next(
            (s for word, s in self.scenario.relocations.items() if word in finding["title"]), ""
        )
        return Reply.json({"snippet": snippet}, model="claude-haiku-5-5")

    def plan(self, body: dict[str, Any]) -> Reply:
        """Risk points for the files in the pack, and one for a file the PR does not touch."""
        pack = pack_text(body)
        risks = [
            {"path": path, "risk": f"check the change in {path}", "severity": "medium"}
            for path in ("api.py", "config.py")
            if f"### {path}" in pack
        ]
        risks.append({"path": "invented.py", "risk": "not in the PR", "severity": "high"})
        return Reply.json(
            {"summary": "The risk is in the query.", "risks": risks}, cache_write=5000
        )

    def grouping(self, body: dict[str, Any]) -> Reply:
        """One group per folder of the listed files, by their index."""
        folders: dict[str, list[int]] = {}
        for line in body["messages"][0]["content"].splitlines():
            if match := re.match(r"\[(\d+)\] (\S+)", line):
                folders.setdefault(match.group(2).rpartition("/")[0], []).append(
                    int(match.group(1))
                )
        groups = [{"label": f"{f or 'root'} files", "files": i} for f, i in folders.items()]
        return Reply.json({"file_groups": groups}, model="claude-haiku-5-5")

    def agent_requests(self, round_number: int = 1) -> dict[str, dict[str, Any]]:
        """The first request each specialist agent was sent in a round, by slug."""
        found: dict[str, dict[str, Any]] = {}
        for request in self.anthropic.requests:
            slug = agent_slug(request)
            if slug is not None and request_round(request) == round_number:
                found.setdefault(slug, request)
        return found

    def agent_reply(self, body: dict[str, Any]) -> Reply:
        members = combined_slugs(body)
        if members:
            return self.combined_reply(body, members)
        slug = agent_slug(body)
        assert slug is not None, "agent request without an agent role"
        if request_round(body) > 1 and slug in self.scenario.round_two_replies:
            return self.scenario.round_two_replies[slug]
        if slug in self.scenario.agent_replies:
            return self.scenario.agent_replies[slug]
        if self.scenario.review_reply is not None:
            return self.scenario.review_reply
        if slug == "contract":
            return contract_reply(body)
        findings = {"security": security_findings, "correctness": review_findings}.get(slug)
        checked = [c for c in ALL_CATEGORIES if c != "tests" or slug != "correctness"]
        return Reply.json(
            {
                "findings": findings() if findings else [],
                "files_examined": ["api.py", "config.py"],
                "categories_checked": checked,
            },
            cache_write=5000 if slug == "security" else 0,
            cache_read=0 if slug == "security" else 5000,
        )

    def tool_reviewer_reply(self, body: dict[str, Any]) -> Reply:
        """A reviewer with tools: it reads Scenario.reviewer_reads once, then answers as it
        would without tools. A scripted failure comes at once."""
        answer = self.agent_reply(body)
        last = body["messages"][-1]["content"]
        read = isinstance(last, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in last
        )
        loops = self.scenario.reviewer_loops
        if answer.status != 200 or (read and not loops) or self.scenario.reviewer_reads is None:
            return answer
        call = {
            "id": f"toolu_review_{len(body['messages'])}",
            "name": "read_file",
            "input": {"path": self.scenario.reviewer_reads, "version": "head"},
        }
        return Reply(blocks=[("tool_use", json.dumps(call))], stop_reason="tool_use")

    def combined_reply(self, body: dict[str, Any], members: list[str]) -> Reply:
        """A combined call answers as each agent it asks would, in one answer."""
        if self.scenario.combined_reply is not None:
            return self.scenario.combined_reply
        findings: list[dict[str, Any]] = []
        for slug in members:
            single = {
                **body,
                "system": [*_pack_blocks(body), {"text": f"(agent `{slug}`)"}],
            }
            answer = json.loads("".join(t for kind, t in self.agent_reply(single).blocks))
            findings += answer["findings"]
        return Reply.json(
            {
                "findings": findings,
                "files_examined": ["api.py", "config.py"],
                "categories_checked": list(ALL_CATEGORIES),
            }
        )

    def screen(self, body: dict[str, Any]) -> Reply:
        """Each finding screened: a concrete defect unless the scenario says otherwise."""
        text = body["messages"][0]["content"]
        screens = []
        for part in text.split("\n\nFinding ")[0:]:
            head = part.removeprefix("Finding ").split("\n", 1)[0]
            number, _, title = head.partition(": ")
            title = title.split("] ", 1)[-1]
            answers = next(
                (a for word, a in self.scenario.screens.items() if word in title),
                {"concrete_defect": True},
            )
            screens.append(
                {
                    "finding": int(number),
                    "reason": "scripted",
                    "pre_existing": False,
                    "opinion_only": False,
                    "needs_unshown_input": False,
                    "concrete_defect": False,
                    **answers,
                }
            )
        return Reply.json({"screens": screens}, model="claude-haiku-5-5")

    def triage(self, body: dict[str, Any]) -> Reply:
        payload = json.loads(body["messages"][0]["content"])
        decisions = [
            {
                "slug": reviewer["slug"],
                "run": reviewer["slug"] in self.scenario.triage_runs,
                "reason": f"triage says {reviewer['slug']}",
            }
            for reviewer in payload["reviewers"]
        ]
        return Reply.json({"decisions": decisions}, model="claude-haiku-5-5")

    def merge(self, body: dict[str, Any]) -> Reply:
        """Findings about the query are one problem; anything else stays alone."""
        payload = json.loads(body["messages"][0]["content"])
        groups = []
        for group in payload["groups"]:
            query = [
                f["id"]
                for f in group["findings"]
                if "sql" in f["title"].lower() or "query" in f["title"].lower()
            ]
            clusters = [
                {"finding_ids": [f["id"]], "title": "", "why_it_matters": "", "detail": ""}
                for f in group["findings"]
                if f["id"] not in query
            ]
            if query:
                clusters.append(
                    {
                        "finding_ids": query,
                        "title": MERGED_SQL_TITLE,
                        "why_it_matters": "Any caller can inject SQL.",
                        "detail": "Merged detail.",
                    }
                )
            groups.append({"group": group["group"], "clusters": clusters})
        return Reply.json({"groups": groups}, model="claude-haiku-5-5")

    def verify_decision(self, claim: dict[str, Any]) -> dict[str, Any]:
        """Default: the injection is confirmed with evidence; anything else is plausible."""
        for word, decision in self.scenario.verifications.items():
            if word.lower() in claim["title"].lower():
                return {"severity": claim["severity"], "evidence": [], "notes": "", **decision}
        if "sql" in claim["title"].lower():
            return {
                "status": "confirmed",
                "severity": "high",
                "evidence": [
                    {
                        "path": "api.py",
                        "version": "head",
                        "start_line": 6,
                        "end_line": 6,
                        "quote": SQL_QUOTE,
                    }
                ],
                "notes": "The sort value is interpolated with no allow-list.",
            }
        return {
            "status": "plausible",
            "severity": claim["severity"],
            "evidence": [],
            "notes": "Depends on how callers use it.",
        }

    def batch_verifier_reply(self, body: dict[str, Any]) -> Reply:
        """Medium findings checked together: each decided as the verifier would."""
        text = body["messages"][0]["content"]
        checks = []
        for number, part in enumerate(text.split("Finding to check (JSON):\n")[1:], start=1):
            # Through Claude Code the prompt ends by naming the shared schema's field.
            brief = part.split("\n\nGive your answer as the", 1)[0]
            claim = json.loads(brief.split("\n\nFinding ", 1)[0])
            decision = {"protected_subject": "none", **self.verify_decision(claim)}
            checks.append({"finding": number, **decision})
        return Reply.json({"checks": checks})

    def verifier_reply(self, body: dict[str, Any]) -> Reply:
        """Read the anchored file once, then decide."""
        messages = body["messages"]
        brief = messages[0]["content"]
        if isinstance(brief, list):
            brief = brief[0]["text"]
        claim = json.loads(brief[brief.index("\n") + 1 :])
        if len(messages) == 1:
            location = claim["location"]
            call = {
                "id": "toolu_verify",
                "name": "read_file",
                "input": {
                    "path": location["path"],
                    "start_line": 1,
                    "end_line": 20,
                    "version": location["version"],
                    "repo": "",
                },
            }
            return Reply(
                blocks=[("thinking", ""), ("tool_use", json.dumps(call))],
                stop_reason="tool_use",
                model="claude-opus-5-5",
            )
        return Reply.json(self.verify_decision(claim), model="claude-opus-5-5", cache_read=4000)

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
