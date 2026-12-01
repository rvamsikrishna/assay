"""Phase 3 step 8: the contract agent for linked PRs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.analysis.context_pack import OVER_BUDGET
from assay.db.engine import session_scope
from assay.db.models import AgentRun, AgentRunStatus, AnalysisRun, Finding
from assay.github.urls import parse_pr_ref
from assay.groups import link
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.specialists import IN_THE_GROUPS
from assay.review.schema import CONTRACT_REVIEW_SCHEMA, RawFindingModel
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.fakes import FakePull
from tests.gitutil import WorkRepo
from tests.harness import LEDGER_QUOTE, Harness, Scenario, agent_slug, pack_text
from tests.llm_fake import Reply

SHOP = "https://github.com/acme/shop/pull/1"
LEDGER = "https://github.com/acme/ledger/pull/9"
TOKEN = "test-session-token"
ORIGIN = "http://testserver"
TITLE = "Order total field renamed on one side only"


def _harness(tmp_path: Path, scenario: Scenario | None = None) -> Harness:
    """The shop PR plus a ledger PR in another service, as in the linked-PR tests."""
    harness = Harness(tmp_path, scenario)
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
        FakePull("acme", "ledger", 9, head_sha=head, base_sha=base, head_ref="pay-7", title="PAY-7")
    )
    harness.github.repos["acme/ledger"] = "main"
    remotes = {"shop": str(harness.remote.path), "ledger": str(ledger.path)}
    harness.services.remote_url = lambda _owner, repo: remotes.get(repo, str(tmp_path / "none"))
    return harness


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return _harness(tmp_path)


def _analyse(h: Harness, url: str) -> tuple[int, int]:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(url))
        run_id = queue_analysis(session, h.services, pr).id
        pr_id = pr.id
    run_analysis(h.services, run_id)
    return pr_id, run_id


def _linked(h: Harness) -> tuple[int, int, int]:
    """Analyse both, link them, then analyse the shop PR again: now it has a linked PR."""
    shop, _ = _analyse(h, SHOP)
    ledger, _ = _analyse(h, LEDGER)
    with session_scope(h.sessions) as session:
        link(session, [shop, ledger], relation="cross-service", formed_by="manual")
    _, run_id = _analyse(h, SHOP)
    return shop, ledger, run_id


def _contract_run(h: Harness, run_id: int) -> AgentRun:
    with h.sessions() as session:
        row = session.scalar(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "contract")
        )
        assert row is not None
        return row


def _contract_finding(h: Harness, run_id: int) -> Finding:
    with h.sessions() as session:
        finding = session.scalar(
            select(Finding).where(Finding.run_id == run_id, Finding.title == TITLE)
        )
        assert finding is not None
        return finding


class TestSelection:
    def test_skipped_when_the_pr_is_not_linked(self, h: Harness) -> None:
        _, run_id = _analyse(h, SHOP)
        row = _contract_run(h, run_id)
        assert (row.status, row.selected_by, row.selection_reason) == (
            AgentRunStatus.SKIPPED,
            "rule",
            "not linked to another analysed PR",
        )

    def test_runs_and_is_required_once_linked(self, h: Harness) -> None:
        _, _, run_id = _linked(h)
        row = _contract_run(h, run_id)
        assert (row.status, row.required, row.selection_reason) == (
            AgentRunStatus.DONE,
            True,
            "linked to 1 other analysed PR(s)",
        )


class TestRequest:
    def test_sees_the_other_prs_diff_and_reports_the_other_side(self, h: Harness) -> None:
        _linked(h)
        contract = h.agent_requests()["contract"]
        linked = contract["system"][2]["text"]
        assert linked.startswith("<linked_changes>")
        assert "## acme/ledger#9 PAY-7 (pay-7 -> main)" in linked
        assert f"+     {LEDGER_QUOTE}" in linked
        assert "<related_changes>" in linked
        assert "cache_control" not in contract["system"][2]
        properties = contract["output_config"]["format"]["schema"]["properties"]
        assert "other_side" in properties["findings"]["items"]["properties"]
        assert contract["output_config"]["format"]["schema"] == CONTRACT_REVIEW_SCHEMA

    def test_other_agents_keep_the_plain_schema(self, h: Harness) -> None:
        _linked(h)
        security = h.agent_requests()["security"]
        items = security["output_config"]["format"]["schema"]["properties"]["findings"]["items"]
        assert "other_side" not in items["properties"]


class TestFindings:
    def test_other_side_is_checked_in_the_linked_pr(self, h: Harness) -> None:
        _shop, ledger, run_id = _linked(h)
        finding = _contract_finding(h, run_id)
        assert (finding.category, finding.path, finding.start_line) == ("breaking", "api.py", 11)
        assert finding.related == {
            "repo": "acme/ledger",
            "pr_id": ledger,
            "number": 9,
            "path": "ledger/consumer.py",
            "start_line": 2,
            "end_line": 2,
            "quote": LEDGER_QUOTE,
            "anchored": True,
            "in_diff": True,
            "fix_in": "other",
        }

    def test_appears_on_the_other_pr_too(self, h: Harness) -> None:
        shop, ledger, _ = _linked(h)
        static = Path(h.services.settings.data_dir) / "dist"
        static.mkdir()
        (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        client = TestClient(
            create_app(h.services, config, static_dir=static),
            headers={"x-assay-token": TOKEN, "origin": ORIGIN},
        )
        on_ledger = client.get(f"/api/prs/{ledger}").json()["linked_findings"]
        (item,) = on_ledger
        assert (item["title"], item["from_pr"]["label"], item["related"]["fix_in"]) == (
            TITLE,
            "acme/shop#1",
            "other",
        )
        assert client.get(f"/api/prs/{shop}").json()["linked_findings"] == []
        shop_findings = client.get(f"/api/prs/{shop}").json()["findings"]
        assert any(f["related"] and f["related"]["number"] == 9 for f in shop_findings)

    def test_an_other_side_outside_the_change_set_is_dropped(self, tmp_path: Path) -> None:
        invented: dict[str, Any] = {
            "findings": [
                {
                    "category": "breaking",
                    "severity": "high",
                    "title": TITLE,
                    "why_it_matters": "",
                    "detail": "",
                    "path": "api.py",
                    "side": "RIGHT",
                    "start_line": 11,
                    "end_line": 11,
                    "quote": 'return db.execute("SELECT count(*) FROM orders")',
                    "suggested_fix": None,
                    "assumptions": [],
                    "other_side": {
                        "repo": "acme/elsewhere",
                        "path": "x.py",
                        "start_line": 1,
                        "end_line": 1,
                        "quote": "x",
                    },
                    "fix_in": "other",
                }
            ],
            "files_examined": [],
            "categories_checked": ["breaking"],
        }
        h = _harness(tmp_path, Scenario(agent_replies={"contract": Reply.json(invented)}))
        _, _, run_id = _linked(h)
        assert _contract_finding(h, run_id).related is None

    def test_verifier_can_read_the_linked_repository(self, h: Harness) -> None:
        _, _, run_id = _linked(h)
        verify = [
            r
            for r in h.anthropic.requests
            if "tools" in r and r["system"][1]["text"].startswith("You check one finding")
        ]
        assert verify
        assert "acme/ledger" in verify[-1]["system"][1]["text"]
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status.value == "done"


def test_raw_finding_reads_the_other_side() -> None:
    raw = RawFindingModel.model_validate(
        {
            "category": "breaking",
            "severity": "high",
            "title": "x",
            "path": "a.py",
            "start_line": 1,
            "end_line": 1,
            "other_side": {"repo": " acme/b ", "path": "b.py", "start_line": 3, "end_line": 4},
            "fix_in": "both",
        }
    )
    assert raw.other_side is not None
    assert (raw.other_side.repo, raw.fix_in) == ("acme/b", "both")


class TestLargePr:
    def test_a_grouped_pr_is_checked_against_the_others_once(self, tmp_path: Path) -> None:
        # A budget this small puts each of the shop PR's files in a group of its own.
        h = _harness(tmp_path, Scenario(max_context_chars=200))
        _, _, run_id = _linked(h)
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert len(run.config["groups"]) > 1
        contract = [r for r in h.anthropic.requests if agent_slug(r) == "contract"]
        assert len(contract) == 1
        assert "<review_group>" not in pack_text(contract[0])
        # Files the whole-PR pack has no room for are the group reviewers', not a gap.
        row = _contract_run(h, run_id)
        assert row.status is AgentRunStatus.DONE, row.error
        assert IN_THE_GROUPS in {s["reason"] for s in row.files_skipped}
        assert OVER_BUDGET not in {s["reason"] for s in row.files_skipped}
