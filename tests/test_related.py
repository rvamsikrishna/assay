from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assay.analysis.related import PrFacts, find_references, suggest_links, ticket_ids
from assay.chat.conversation import answer, ask
from assay.chat.tools import ChatTools, RepoTarget
from assay.db.engine import session_scope
from assay.db.models import PrGroup, PullRequest, ServiceLink
from assay.git.diff_parse import parse_diff
from assay.git.mirror import Mirror
from assay.git.runner import run_git
from assay.github.urls import parse_pr_ref
from assay.groups import GroupError, chat_scope, ensure_repo, link, unlink
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.fakes import FakePull
from tests.gitutil import WorkRepo
from tests.harness import Harness


def _pr(id_: int, **kw: str | int) -> PrFacts:
    values: dict[str, str | int] = {
        "repo": "acme/shop",
        "number": id_,
        "title": "",
        "body": "",
        "head_ref": f"branch-{id_}",
        "base_ref": "main",
        "url": f"https://github.com/acme/shop/pull/{id_}",
    }
    values.update(kw)
    return PrFacts(id=id_, **values)  # type: ignore[arg-type]


class TestSuggestions:
    def test_ticket_ids(self) -> None:
        assert ticket_ids("PAY-123: fix", "feature/PAY-123-x", "see OPS-9") == {"PAY-123", "OPS-9"}
        assert ticket_ids("utf-8 and x-1 and A-0") == set()

    def test_shared_ticket_branch_and_mentions(self) -> None:
        pr = _pr(1, title="PAY-7 charge in cents", head_ref="pay-7-cents", body="Needs acme/web#4")
        others = [
            _pr(
                2,
                repo="acme/web",
                title="Show cents (PAY-7)",
                head_ref="pay-7-cents",
                number=4,
                url="https://github.com/acme/web/pull/4",
            ),
            _pr(3, title="Unrelated"),
            _pr(4, repo="acme/ledger", head_ref="main"),
        ]
        (suggestion,) = suggest_links(pr, others)
        assert suggestion.pr_id == 2
        assert suggestion.relation == "cross-service"
        assert suggestion.reasons == [
            "same ticket PAY-7",
            "same branch name pay-7-cents",
            "one mentions the other",
        ]

    def test_generic_branch_names_and_same_repo_branches_are_not_evidence(self) -> None:
        pr = _pr(1, repo="acme/shop", head_ref="develop")
        assert suggest_links(pr, [_pr(2, repo="acme/web", head_ref="develop")]) == []

    def test_stacked_both_directions(self) -> None:
        parent = _pr(1, head_ref="feature-a")
        child = _pr(2, base_ref="feature-a", head_ref="feature-b")
        assert suggest_links(child, [parent])[0].reasons == [
            "this PR is based on acme/shop#1's branch feature-a"
        ]
        down = suggest_links(parent, [child])[0]
        assert (down.relation, down.reasons) == (
            "stacked",
            ["acme/shop#2 is based on this PR's branch feature-a"],
        )

    def test_same_repo_hash_mentions_and_urls(self) -> None:
        pr = _pr(1, body="Follow-up to #2.")
        assert suggest_links(pr, [_pr(2)])[0].reasons == ["one mentions the other"]
        other_repo = _pr(3, repo="acme/web", number=2, url="https://github.com/acme/web/pull/2")
        assert suggest_links(pr, [other_repo]) == []
        by_url = _pr(5, body="Pairs with https://github.com/acme/web/pull/2")
        assert suggest_links(by_url, [other_repo])[0].reasons == ["one mentions the other"]
        assert suggest_links(pr, [pr]) == []


class TestReferences:
    def test_settings_topics_and_hosts_on_added_lines(self) -> None:
        files = parse_diff(
            "diff --git a/c.py b/c.py\n--- a/c.py\n+++ b/c.py\n@@ -1,1 +1,5 @@\n"
            "-OLD_URL = 1\n"
            "+PAYMENTS_URL = os.environ['PAYMENTS_URL']\n"
            "+producer.send(topic='order.created', value=x)\n"
            "+requests.get('https://ledger.internal:8443/v1')\n"
            "+requests.get('http://localhost:8000/x')\n"
            "+PAYMENTS_URL again\n"
        )
        refs = [(r.kind, r.value, r.line) for r in find_references(files)]
        assert refs == [
            ("http", "PAYMENTS_URL", 1),
            ("queue", "order.created", 2),
            ("http", "ledger.internal", 3),
        ]

    def test_limit(self) -> None:
        body = "".join(f"+S{i}_URL = 1\n" for i in range(40))
        files = parse_diff(f"diff --git a/c b/c\n--- a/c\n+++ b/c\n@@ -0,0 +1,40 @@\n{body}")
        assert len(find_references(files, limit=5)) == 5


# --- grouping, the service map and chat scope with the harness -------------------------------


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    harness = Harness(tmp_path)
    # A second service, acme/ledger, with its own remote and an open PR in the same change.
    ledger = WorkRepo(tmp_path / "ledger")
    ledger.write(
        "ledger/consumer.py", "def on_order_created(event):\n    return event['total_cents']\n"
    )
    base = ledger.commit("base")
    ledger.checkout_new("pay-7")
    ledger.write("ledger/consumer.py", "def on_order_created(event):\n    return event['total']\n")
    head = ledger.commit("rename field")
    ledger.checkout("main")
    ledger.git("update-ref", "refs/pull/9/head", head)
    harness.github.add_pull(
        FakePull(
            "acme",
            "ledger",
            9,
            head_sha=head,
            base_sha=base,
            head_ref="pay-7",
            title="PAY-7 read total",
        )
    )
    harness.github.repos["acme/ledger"] = "main"
    harness.pull.title = "PAY-7 sortable orders"
    remotes = {"shop": str(harness.remote.path), "ledger": str(ledger.path)}
    harness.services.remote_url = lambda _owner, repo: remotes.get(repo, str(tmp_path / "none"))
    return harness


def _analyse(h: Harness, url: str) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(url))
        run_id = queue_analysis(session, h.services, pr).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    return pr_id


SHOP = "https://github.com/acme/shop/pull/1"
LEDGER = "https://github.com/acme/ledger/pull/9"


class TestGroups:
    def test_link_merge_and_unlink(self, h: Harness) -> None:
        a, b = _analyse(h, SHOP), _analyse(h, LEDGER)
        with session_scope(h.sessions) as session:
            c = get_or_create_pr(session, h.services, parse_pr_ref("acme/shop#5")).id
            d = get_or_create_pr(session, h.services, parse_pr_ref("acme/shop#6")).id
            link(session, [a, b], relation="cross-service", formed_by="suggested")
            link(session, [c, d], relation="stacked", formed_by="manual")
            merged = link(session, [b, c], relation="cross-service", formed_by="manual")
            assert sorted(m.pr_id for m in merged.members) == sorted([a, b, c, d])
            assert len(session.query(PrGroup).all()) == 1
        with session_scope(h.sessions) as session:
            unlink(session, d)
            unlink(session, c)
            unlink(session, b)  # one left: the group dissolves
            assert session.query(PrGroup).all() == []
            with pytest.raises(GroupError, match="not in a group"):
                unlink(session, a)
            with pytest.raises(GroupError, match="at least two"):
                link(session, [a, a], relation="cross-service", formed_by="manual")
            with pytest.raises(GroupError, match="not found"):
                link(session, [a, 999], relation="cross-service", formed_by="manual")

    def test_ensure_repo(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            repo = ensure_repo(session, h.services, " Acme/Billing ")
            assert repo.full_name == "acme/billing"
            assert ensure_repo(session, h.services, "acme/billing").id == repo.id
            with pytest.raises(GroupError, match="not a repository"):
                ensure_repo(session, h.services, "not a repo")


class TestCrossRepoChat:
    def test_scope_reads_group_members_at_their_head_and_mapped_repos_at_default_branch(
        self, h: Harness
    ) -> None:
        shop, ledger = _analyse(h, SHOP), _analyse(h, LEDGER)
        with session_scope(h.sessions) as session:
            link(session, [shop, ledger], relation="cross-service", formed_by="suggested")
            billing = ensure_repo(session, h.services, "acme/ledger")
            shop_repo = session.get(PullRequest, shop).repo_id  # type: ignore[union-attr]
            session.add(
                ServiceLink(
                    from_repo_id=shop_repo,
                    to_repo_id=billing.id,
                    kind="queue",
                    hint="order.created",
                )
            )
        with h.sessions() as session:
            scope = chat_scope(session, h.services, shop)
        assert "<related_changes>" in scope.text
        assert (
            '- acme/ledger#9 "PAY-7 read total" (pay-7 -> main); changed files: ledger/consumer.py'
            in scope.text
        )
        assert "- acme/shop reaches acme/ledger via queue 'order.created'" in scope.text
        assert list(scope.others) == ["acme/ledger"]
        # The group member wins over the service map: read at the PR head, not the default branch.
        target = scope.others["acme/ledger"]()
        assert target.base_sha is not None

    def test_default_branch_resolver_fetches(self, h: Harness) -> None:
        shop = _analyse(h, SHOP)
        with session_scope(h.sessions) as session:
            ledger = ensure_repo(session, h.services, "acme/ledger")
            shop_repo = session.get(PullRequest, shop).repo_id  # type: ignore[union-attr]
            session.add(
                ServiceLink(
                    from_repo_id=shop_repo, to_repo_id=ledger.id, kind="http", hint="LEDGER_URL"
                )
            )
        with h.sessions() as session:
            scope = chat_scope(session, h.services, shop)
        assert "<related_changes>" not in scope.text
        target = scope.others["acme/ledger"]()
        assert target.base_sha is None
        content = target.mirror.read_file(target.head_sha, "ledger/consumer.py")
        assert content is not None
        assert b"total_cents" in content  # default branch, not the PR
        with h.sessions() as session:
            assert session.get(type(ledger), ledger.id).default_branch == "main"  # type: ignore[union-attr]

    def test_chat_reads_the_other_repository(self, h: Harness) -> None:
        shop, ledger = _analyse(h, SHOP), _analyse(h, LEDGER)
        with session_scope(h.sessions) as session:
            link(session, [shop, ledger], relation="cross-service", formed_by="manual")
        import json  # noqa: PLC0415

        call = {
            "id": "t1",
            "name": "read_file",
            "input": {
                "path": "ledger/consumer.py",
                "start_line": 1,
                "end_line": 5,
                "version": "head",
                "repo": "acme/ledger",
            },
        }
        from tests.llm_fake import Reply  # noqa: PLC0415

        h.scenario.chat_replies = [
            Reply(blocks=[("tool_use", json.dumps(call))], stop_reason="tool_use"),
            Reply(blocks=[("text", "The consumer reads `acme/ledger:ledger/consumer.py:2`.")]),
        ]
        before = len(h.anthropic.requests)
        with session_scope(h.sessions) as session:
            conversation_id = ask(session, h.services, shop, "Does the consumer still match?").id
        answer(h.services, conversation_id)
        first, second = h.anthropic.requests[before], h.anthropic.requests[before + 1]
        assert "<related_changes>" in first["system"][1]["text"]
        # The cached pack is the PR's own, with the linked PR summarised in it (features); the
        # chat's reading scope stays in a block of its own.
        pack = first["system"][0]
        assert pack.get("cache_control") == {"type": "ephemeral"}
        assert "acme/shop" in pack["text"]
        assert "## acme/ledger#" in pack["text"]
        assert "Readable repositories" not in pack["text"]
        result = second["messages"][-1]["content"][0]
        assert "event['total']" in result["content"]
        assert result.get("is_error") is False


class TestTools:
    def test_unknown_repo_and_base_of_default_branch(self, tmp_path: Path) -> None:
        repo = WorkRepo(tmp_path / "r")
        repo.write("a.py", "x = 1\n")
        sha = repo.commit()
        mirror = Mirror(tmp_path / "m.git", str(repo.path))
        mirror.ensure()
        run_git(
            ["fetch", "--quiet", str(repo.path), "+refs/heads/*:refs/heads/*"], git_dir=mirror.path
        )
        tools = ChatTools(
            mirror, sha, sha, others={"acme/other": lambda: RepoTarget(mirror, sha, None)}
        )
        unknown = tools.run("list_files", {"path_prefix": "", "repo": "acme/nope"})
        assert unknown.is_error
        assert "Other readable repositories: acme/other" in unknown.text
        other = tools.run(
            "read_file",
            {
                "path": "a.py",
                "start_line": 1,
                "end_line": 1,
                "version": "head",
                "repo": "Acme/Other",
            },
        )
        assert (other.is_error, other.summary) == (False, "acme/other: read a.py:1-1")
        no_base = tools.run(
            "read_file",
            {
                "path": "a.py",
                "start_line": 1,
                "end_line": 1,
                "version": "base",
                "repo": "acme/other",
            },
        )
        assert no_base.is_error
        assert "no base version" in no_base.text


def _client(h: Harness) -> TestClient:
    config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
    return TestClient(
        create_app(h.services, config),
        headers={"x-assay-token": "t", "origin": "http://testserver"},
    )


class TestApi:
    def test_related_link_and_leave(self, h: Harness) -> None:
        client = _client(h)
        shop, ledger = _analyse(h, SHOP), _analyse(h, LEDGER)
        related = client.get(f"/api/prs/{shop}/related").json()
        assert related["group"] is None
        (suggestion,) = related["suggestions"]
        assert suggestion["pr"]["repo"] == "acme/ledger"
        assert suggestion["reasons"] == ["same ticket PAY-7"]
        assert (
            client.post(
                "/api/groups", json={"pr_ids": [shop, ledger], "formed_by": "suggested"}
            ).status_code
            == 200
        )
        related = client.get(f"/api/prs/{shop}/related").json()
        assert [m["repo"] for m in related["group"]["members"]] == ["acme/shop", "acme/ledger"]
        assert related["group"]["members"][0]["is_current"] is True
        assert related["suggestions"] == []
        assert client.delete(f"/api/prs/{ledger}/group").json() == {
            "pr_id": ledger,
            "grouped": False,
        }
        assert client.get(f"/api/prs/{shop}/related").json()["group"] is None
        assert client.delete(f"/api/prs/{shop}/group").status_code == 409
        assert client.post("/api/groups", json={"pr_ids": [shop, 999]}).status_code == 422
        assert client.post("/api/groups", json={"pr_ids": [shop]}).status_code == 422

    def test_service_map(self, h: Harness) -> None:
        client = _client(h)
        shop = _analyse(h, SHOP)
        added = client.post(
            "/api/service-links",
            json={
                "from_repo": "acme/shop",
                "to_repo": "acme/payments",
                "kind": "http",
                "hint": "PAYMENTS_URL",
            },
        ).json()
        assert added["to_repo"] == "acme/payments"
        again = client.post(
            "/api/service-links",
            json={
                "from_repo": "acme/shop",
                "to_repo": "acme/payments",
                "kind": "http",
                "hint": "PAYMENTS_URL",
            },
        ).json()
        assert again["id"] == added["id"]
        assert [link["hint"] for link in client.get("/api/service-links").json()] == [
            "PAYMENTS_URL"
        ]
        related = client.get(f"/api/prs/{shop}/related").json()
        assert related["service_links"][0]["from_repo"] == "acme/shop"
        assert (
            client.post(
                "/api/service-links", json={"from_repo": "acme/shop", "to_repo": "acme/shop"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/service-links", json={"from_repo": "bad name", "to_repo": "acme/x"}
            ).status_code
            == 422
        )
        assert client.delete(f"/api/service-links/{added['id']}").json() == {"deleted": added["id"]}
        assert client.delete(f"/api/service-links/{added['id']}").status_code == 404
