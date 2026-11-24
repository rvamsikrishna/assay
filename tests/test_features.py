"""Features: PRs pasted with a note and reviewed as one change (assay.features)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import (
    AgentRun,
    AgentRunStatus,
    AnalysisRun,
    Diagram,
    Explanation,
    Job,
    JobStatus,
    PrGroup,
    PullRequest,
    RunStatus,
    Severity,
    Verdict,
)
from assay.features import (
    coordinate,
    needs_cross_check,
    set_kind,
    worst_verdict,
    write_overview,
)
from assay.github.posting import _post_lock
from assay.github.urls import parse_pr_ref
from assay.groups import link
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.analysis import get_or_create_pr, queue_analysis
from assay.pipeline.feature_context import (
    feature_label,
    focus_for,
    is_dependency_path,
    is_interface_path,
    linked_basis,
    pending_siblings,
    related_digest,
)
from assay.pipeline.specialists import BATCH_CHECK
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness, Scenario, agent_slug
from tests.llm_fake import Reply
from tests.test_contract import LEDGER, SHOP, TITLE, _harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"
NOTE = "Check the order total stays in cents end to end."


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return _harness(tmp_path)


def _client(h: Harness) -> TestClient:
    static = Path(h.services.settings.data_dir) / "dist"
    static.mkdir(exist_ok=True)
    (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    return TestClient(
        create_app(h.services, config, static_dir=static),
        headers={"x-assay-token": TOKEN, "origin": ORIGIN},
    )


def _drain(h: Harness) -> list[str]:
    """Run queued jobs one at a time, oldest first, as the worker does. Returns their types."""
    done: list[str] = []
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)
        done.append(claimed[1])
    return done


def _paste(client: TestClient, **extra: Any) -> dict[str, Any]:
    body = {"urls": [SHOP, LEDGER], "note": NOTE, "feature": True, **extra}
    response = client.post("/api/prs", json=body)
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


def _ids(h: Harness) -> tuple[int, int]:
    with h.sessions() as session:
        shop = get_or_create_pr(session, h.services, parse_pr_ref(SHOP)).id
        ledger = get_or_create_pr(session, h.services, parse_pr_ref(LEDGER)).id
    return shop, ledger


def _runs(h: Harness, pr_id: int) -> list[AnalysisRun]:
    with h.sessions() as session:
        return list(
            session.scalars(
                select(AnalysisRun).where(AnalysisRun.pr_id == pr_id).order_by(AnalysisRun.id)
            )
        )


def _schema_count(h: Harness, key: str) -> int:
    """How many model requests asked for an answer with this property."""
    return sum(
        1
        for r in h.anthropic.requests
        if key
        in r.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
    )


def _contract_row(h: Harness, run_id: int) -> AgentRun:
    with h.sessions() as session:
        row = session.scalar(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "contract")
        )
        assert row is not None
        return row


class TestPaste:
    def test_a_feature_links_the_prs_and_keeps_the_note(self, h: Harness) -> None:
        client = _client(h)
        result = _paste(client, feature_name=" Order totals ")
        assert len(result["added"]) == 2
        assert result["errors"] == []
        with h.sessions() as session:
            group = session.get(PrGroup, result["feature_id"])
            assert group is not None
            assert (group.name, group.note, group.formed_by) == ("Order totals", NOTE, "manual")
            assert len(group.members) == 2
            # The note is the feature's, not each PR's.
            assert {pr.review_note for pr in session.scalars(select(PullRequest))} == {""}

    def test_without_feature_the_note_goes_on_each_pr(self, h: Harness) -> None:
        client = _client(h)
        result = _paste(client, feature=False, urls=[SHOP, LEDGER, "not a link"])
        assert result["feature_id"] is None
        assert [e["url"] for e in result["errors"]] == ["not a link"]
        with h.sessions() as session:
            assert {pr.review_note for pr in session.scalars(select(PullRequest))} == {NOTE}
            assert session.scalars(select(PrGroup)).all() == []

    def test_one_pr_is_not_a_feature(self, h: Harness) -> None:
        client = _client(h)
        result = _paste(client, urls=[SHOP, SHOP])
        assert len(result["added"]) == 1
        assert result["feature_id"] is None
        with h.sessions() as session:
            (pr,) = session.scalars(select(PullRequest))
            assert pr.review_note == NOTE

    def test_the_note_on_a_pr_can_be_edited(self, h: Harness) -> None:
        client = _client(h)
        pr_id = _paste(client, feature=False, urls=[SHOP])["added"][0]["pr_id"]
        patched = client.patch(f"/api/prs/{pr_id}", json={"review_note": "  Look at SQL.  "})
        assert patched.json()["review_note"] == "Look at SQL."
        assert client.get(f"/api/prs/{pr_id}").json()["pr"]["review_note"] == "Look at SQL."


class TestContext:
    def test_every_reviewer_gets_the_focus_and_the_other_pr(self, h: Harness) -> None:
        _paste(_client(h))
        _drain(h)
        packs = [
            r["system"][0]["text"] for r in h.anthropic.requests if agent_slug(r) == "security"
        ]
        # The shop first, while the ledger was still queued; then the ledger, after the shop.
        # The shop's cross-check kept the security result, so asked nothing more.
        first, second = packs
        for pack in packs:
            assert f"<review_focus>\nFor the whole feature:\n{NOTE}\n</review_focus>" in pack
            assert "<related_changes>" in pack
        assert "## acme/ledger#9" in first
        assert "Not analysed yet" in first
        assert "## acme/shop#1 Sortable orders" in second
        assert "Changed files:\n- api.py (modified" in second

    def test_focus_combines_the_feature_and_the_pr(self, h: Harness) -> None:
        result = _paste(_client(h))
        shop, ledger = _ids(h)
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, shop)
            assert pr is not None
            pr.review_note = "And the SQL."
        with h.sessions() as session:
            assert focus_for(session, shop) == (
                f"For the whole feature:\n{NOTE}\n\nFor this PR:\nAnd the SQL."
            )
            assert focus_for(session, ledger) == f"For the whole feature:\n{NOTE}"
        with session_scope(h.sessions) as session:
            group = session.get(PrGroup, result["feature_id"])
            assert group is not None
            group.note = ""
        with h.sessions() as session:
            assert focus_for(session, shop) == "And the SQL."

    def test_digest_before_and_after_analysis(self, h: Harness) -> None:
        _paste(_client(h), feature_name="Totals")
        shop, _ledger = _ids(h)
        with h.sessions() as session:
            before = related_digest(session, shop)
        assert '("Totals"), across services.' in before
        assert "Not analysed yet" in before
        _drain(h)
        with h.sessions() as session:
            after = related_digest(session, shop)
            small = related_digest(session, shop, max_chars=10)
            assert related_digest(session, 999) == ""
        assert "## acme/ledger#9 PAY-7 (pay-7 -> main)" in after
        assert "- ledger/consumer.py (modified, +1 -1)" in after
        assert "Summary: Adds sorting to the orders list." in after
        # ledger/consumer.py is not an interface path, so its diff is not shown.
        assert "Diffs of the files" not in after
        assert "Diffs of the files" not in small

    def test_interface_paths(self) -> None:
        for path in (
            "api/orders.py",
            "src/routes/pay.ts",
            "proto/order.proto",
            "schema.graphql",
            "app/models/order.rb",
            "db/migrations/0001_x.sql",
            "types/index.d.ts",
            "docs/openapi.yaml",
        ):
            assert is_interface_path(path), path
        for path in ("src/utils/math.py", "README.md", "ledger/consumer.py"):
            assert not is_interface_path(path), path

    def test_interface_diffs_are_shown_within_the_budget(self, h: Harness) -> None:
        _paste(_client(h))
        _drain(h)
        _shop, ledger = _ids(h)
        with h.sessions() as session:
            digest = related_digest(session, ledger)
        # api.py is an interface path: the shop's diff of it reaches the ledger's reviewers.
        assert "Diffs of the files most likely to be seen by other services:" in digest
        assert "api.py" in digest


class TestCrossChecks:
    def test_contract_waits_then_a_cross_check_runs_it(self, h: Harness) -> None:
        _paste(_client(h))
        shop, ledger = _ids(h)
        jobs = _drain(h)
        assert jobs == ["analyse", "analyse", "analyse", "feature-overview"]

        first_shop, cross_check = _runs(h, shop)
        (only_ledger,) = _runs(h, ledger)
        waited = _contract_row(h, first_shop.id)
        assert waited.status is AgentRunStatus.SKIPPED
        assert waited.selection_reason.startswith("waits for 1 other PR(s) of the feature")
        assert first_shop.config["linked_basis"] is None
        # The ledger ran after the shop finished: it compared with the shop straight away.
        assert _contract_row(h, only_ledger.id).status is AgentRunStatus.DONE
        assert only_ledger.config["linked_basis"] == [[shop, first_shop.snapshot_id]]

        assert (cross_check.kind, cross_check.status) == ("cross-check", RunStatus.DONE)
        assert cross_check.config["mode"] == "cross-check"
        assert cross_check.snapshot_id == first_shop.snapshot_id
        assert _contract_row(h, cross_check.id).status is AgentRunStatus.DONE
        with h.sessions() as session:
            rows = session.scalars(select(AgentRun).where(AgentRun.run_id == cross_check.id))
            kept = {r.agent_slug: r for r in rows if r.agent_slug in ("security", "correctness")}
            assert set(kept) == {"security", "correctness"}
            assert all("results kept" in r.selection_reason for r in kept.values())
            explained = session.scalar(
                select(Explanation).where(Explanation.run_id == cross_check.id)
            )
            assert explained is not None
            assert explained.why == "Lets clients sort the orders list."
            assert cross_check.summary == first_shop.summary
            assert not needs_cross_check(session, session.get(PullRequest, shop))  # type: ignore[arg-type]
            assert not needs_cross_check(session, session.get(PullRequest, ledger))  # type: ignore[arg-type]
        # The cross-check kept the explanation and the diagram: one of each per PR, from the
        # first analyses only.
        assert _schema_count(h, "reading_order") == 2
        assert _schema_count(h, "nodes") == 2

    def test_nothing_happens_while_a_pr_is_being_analysed(self, h: Harness) -> None:
        result = _paste(_client(h))
        with session_scope(h.sessions) as session:
            group = session.get(PrGroup, result["feature_id"])
            assert group is not None
            assert coordinate(session, h.services, group) == []
            shop, ledger = _ids(h)
            assert [p.id for p in pending_siblings(session, shop)] == [ledger]

    def test_cross_checks_do_not_wait_for_each_other(self, h: Harness) -> None:
        _paste(_client(h))
        _drain(h)
        shop, ledger = _ids(h)
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, ledger)
            assert pr is not None
            queue_analysis(session, h.services, pr, cross_check=True)
        with h.sessions() as session:
            assert pending_siblings(session, shop) == []

    def test_linking_analysed_prs_queues_cross_checks(self, h: Harness) -> None:
        client = _client(h)
        for url in (SHOP, LEDGER):
            client.post("/api/prs", json={"urls": [url]})
            _drain(h)
        shop, ledger = _ids(h)
        created = client.post("/api/groups", json={"pr_ids": [shop, ledger]})
        assert created.status_code == 200
        with h.sessions() as session:
            queued = session.scalars(
                select(AnalysisRun).where(AnalysisRun.status == RunStatus.QUEUED)
            )
            assert sorted(r.pr_id for r in queued) == [shop, ledger]
            assert linked_basis(session, shop)[0][0] == ledger
        assert _drain(h) == ["analyse", "analyse", "feature-overview"]

    def test_a_removed_contract_agent_needs_no_cross_check(self, h: Harness) -> None:
        client = _client(h)
        for url in (SHOP, LEDGER):
            client.post("/api/prs", json={"urls": [url]})
            _drain(h)
        shop, ledger = _ids(h)
        with session_scope(h.sessions) as session:
            for pr in session.scalars(select(PullRequest)):
                pr.agent_overrides = {"remove": ["contract"]}
            link(session, [shop, ledger], relation="cross-service", formed_by="manual")
        with h.sessions() as session:
            assert not needs_cross_check(session, session.get(PullRequest, shop))  # type: ignore[arg-type]

    def test_leaving_the_feature(self, h: Harness) -> None:
        client = _client(h)
        _paste(client)
        _drain(h)
        shop, _ledger = _ids(h)
        assert client.delete(f"/api/prs/{shop}/group").status_code == 200
        with h.sessions() as session:
            assert session.scalars(select(PrGroup)).all() == []


class TestOverview:
    def test_written_once_everything_is_cross_checked(self, h: Harness) -> None:
        result = _paste(_client(h))
        _drain(h)
        with h.sessions() as session:
            group = session.get(PrGroup, result["feature_id"])
            assert group is not None
            overview = dict(group.overview)
        assert overview["summary"] == "The shop renames the order total; the ledger reads it."
        assert [s["pr"] for s in overview["order"]] == ["acme/ledger#9", "acme/shop#1"]
        assert [s["what"] for s in overview["flow"]] == ["order.created event"]
        assert overview["risks"] == [
            {"text": "The ledger reads a field the shop no longer sends.", "prs": ["acme/shop#1"]}
        ]
        assert len(overview["basis"]) == 2
        request = next(
            r
            for r in h.anthropic.requests
            if "flow"
            in r.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
        )
        material = request["messages"][0]["content"]
        assert '"pr": "acme/ledger#9"' in material
        assert TITLE in material  # the contract finding, with its other side

    def test_a_refusal_is_kept_as_the_error(self, tmp_path: Path) -> None:
        h = _harness(tmp_path, Scenario(overview_reply=Reply(blocks=[], stop_reason="refusal")))
        result = _paste(_client(h))
        _drain(h)
        with h.sessions() as session:
            group = session.get(PrGroup, result["feature_id"])
            assert group is not None
            assert group.overview["error"] == "the model declined to write the overview"

    def test_a_missing_group_is_ignored(self, h: Harness) -> None:
        write_overview(h.services, 12345)


class TestApi:
    def test_detail_patch_and_actions(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client, feature_name="Totals")["feature_id"]
        assert client.post(f"/api/features/{feature_id}/overview").status_code == 409
        assert client.post(f"/api/features/{feature_id}/review/generate").status_code == 409
        _drain(h)
        shop, ledger = _ids(h)

        detail = client.get(f"/api/features/{feature_id}").json()
        assert (detail["label"], detail["note"], detail["relation"]) == (
            "Totals",
            NOTE,
            "cross-service",
        )
        verdicts = [m["verdict"] for m in detail["members"]]
        assert detail["counts"] == {
            "members": 2,
            "analysed": 2,
            "running": 0,
            "needs_changes": verdicts.count("needs_changes"),
        }
        assert detail["verdict"] == "needs_changes"
        assert [m["id"] for m in detail["members"]] == [shop, ledger]
        assert detail["members"][0]["summary"] == "Adds sorting to the orders list."
        assert detail["members"][0]["needs_cross_check"] is False
        assert detail["members"][0]["drafts"] == []
        # Each side's contract check raises the mismatch on its own PR.
        cross = detail["cross_findings"]
        assert {c["title"] for c in cross} == {TITLE}
        assert "acme/shop#1" in {c["pr_label"] for c in cross}
        overview = detail["overview"]
        assert (overview["stale"], overview["writing"], overview["error"]) == (False, False, None)

        listed = client.get("/api/prs").json()
        assert {pr["feature"]["id"] for pr in listed} == {feature_id}
        assert listed[0]["feature"]["label"] == "Totals"
        assert client.get("/api/features").json() == [
            {"id": feature_id, "label": "Totals", "kind": "feature", "member_count": 2}
        ]

        patched = client.patch(f"/api/features/{feature_id}", json={"name": "", "note": " New "})
        assert patched.json() == {"id": feature_id, "name": "", "note": "New", "kind": "feature"}
        # Without a name, a ticket both PRs share names the feature.
        assert client.get(f"/api/features/{feature_id}").json()["label"] in (
            "PAY-7",
            "Sortable orders",
        )

        assert client.post(f"/api/features/{feature_id}/overview").json() == {"queued": True}
        assert client.get(f"/api/features/{feature_id}").json()["overview"]["writing"] is True
        generated = client.post(f"/api/features/{feature_id}/review/generate").json()
        assert generated == {"pr_ids": [shop, ledger]}
        assert len(client.post(f"/api/features/{feature_id}/analyse").json()["run_ids"]) == 2
        _drain(h)
        drafts = client.get(f"/api/features/{feature_id}").json()["members"][0]["drafts"]
        assert drafts

        assert client.get("/api/features/999").status_code == 404

    def test_adding_members(self, h: Harness) -> None:
        client = _client(h)
        feature_id = client.post("/api/prs", json={"urls": [SHOP, LEDGER], "feature": True}).json()[
            "feature_id"
        ]
        with h.sessions() as session:
            group = session.get(PrGroup, feature_id)
            assert group is not None
            assert group.note == ""
        added = client.post(
            f"/api/features/{feature_id}/members",
            json={"urls": [SHOP, "https://github.com/acme/web/pull/4", "nope"]},
        ).json()
        assert len(added["added"]) == 1
        assert [e["url"] for e in added["errors"]] == ["nope"]
        assert client.get(f"/api/features/{feature_id}").json()["counts"]["members"] == 3


class TestViews:
    def test_worst_verdict(self) -> None:
        assert worst_verdict([]) is None
        assert worst_verdict([None, Verdict.SAFE, Verdict.CAREFUL_LOOK]) == "careful_look"

    def test_overview_stale_after_a_new_analysis(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, _ledger = _ids(h)
        with session_scope(h.sessions) as session:
            pr = session.get(PullRequest, shop)
            assert pr is not None
            queue_analysis(session, h.services, pr, full=True)
        for claimed in iter(lambda: claim_next(h.services), None):
            run_job(h.services, {**DEFAULT_HANDLERS, "feature-overview": lambda *_: None}, *claimed)
        assert client.get(f"/api/features/{feature_id}").json()["overview"]["stale"] is True
        with h.sessions() as session:
            jobs = session.scalars(select(Job).where(Job.type == "feature-overview"))
            assert any(j.status is JobStatus.DONE for j in jobs)


class TestBatch:
    def test_a_batch_is_checked_for_prs_that_differ(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client, kind="batch", feature_name="Bump the client")["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)
        with h.sessions() as session:
            group = session.get(PrGroup, feature_id)
            assert group is not None
            assert group.relation == "batch"
            digest = related_digest(session, ledger)
            assert "make the same change" in digest
            assert '("Bump the client")' in digest
            assert "Diffs, dependency files first:" in digest
            assert not needs_cross_check(session, session.get(PullRequest, shop))  # type: ignore[arg-type]
        contract = [r for r in h.anthropic.requests if agent_slug(r) == "contract"]
        assert contract
        assert all(BATCH_CHECK.splitlines()[0] in json.dumps(r) for r in contract)
        assert all(r.config.get("linked_kind") == "batch" for r in _runs(h, ledger))

        detail = client.get(f"/api/features/{feature_id}").json()
        assert detail["kind"] == "batch"
        overview = detail["overview"]
        assert overview["kind"] == "batch"
        assert overview["summary"].startswith("Both PRs move to the same client")
        assert [c["pr"] for c in overview["changes"]] == ["acme/shop#1", "acme/ledger#9"]
        assert overview["outliers"] == [
            {"text": "Only the ledger leaves its lockfile alone.", "prs": ["acme/ledger#9"]}
        ]
        assert (overview["order"], overview["flow"], overview["stale"]) == ([], [], False)
        assert client.get("/api/prs").json()[0]["feature"]["kind"] == "batch"
        request = next(
            r
            for r in h.anthropic.requests
            if "outliers"
            in r.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
        )
        material = request["messages"][0]["content"]
        assert '"batch": "Bump the client"' in material
        assert '"dependency_diffs": []' in material

    def test_changing_the_kind_cross_checks_and_rewrites_the_overview(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)
        patched = client.patch(f"/api/features/{feature_id}", json={"kind": "batch"})
        assert patched.json()["kind"] == "batch"
        assert _runs(h, ledger)[-1].config["mode"] == "cross-check"
        assert client.get(f"/api/features/{feature_id}").json()["overview"]["stale"] is True
        assert _drain(h) == ["analyse", "analyse", "feature-overview"]
        overview = client.get(f"/api/features/{feature_id}").json()["overview"]
        assert (overview["kind"], overview["stale"]) == ("batch", False)
        with session_scope(h.sessions) as session:
            group = session.get(PrGroup, feature_id)
            assert group is not None
            # Choosing the kind it already is changes nothing.
            set_kind(session, h.services, group, "batch")
            assert not needs_cross_check(session, session.get(PullRequest, shop))  # type: ignore[arg-type]
        assert (
            client.patch(f"/api/features/{feature_id}", json={"kind": "other"}).status_code == 422
        )

    def test_runs_from_before_batches_count_as_a_feature(self, h: Harness) -> None:
        _paste(_client(h))
        _drain(h)
        shop, _ledger = _ids(h)
        with session_scope(h.sessions) as session:
            run = _runs(h, shop)[-1]
            stored = session.get(AnalysisRun, run.id)
            assert stored is not None
            stored.config = {k: v for k, v in stored.config.items() if k != "linked_kind"}
        with h.sessions() as session:
            assert not needs_cross_check(session, session.get(PullRequest, shop))  # type: ignore[arg-type]

    def test_dependency_paths_and_label(self) -> None:
        for path in (
            "package.json",
            "svc/pyproject.toml",
            "requirements-dev.txt",
            "go.mod",
            "Api/Api.csproj",
            "Dockerfile",
            ".nvmrc",
            "build.gradle.kts",
        ):
            assert is_dependency_path(path), path
        for path in ("src/package.json.bak", "app.py", "package-lock.json"):
            assert not is_dependency_path(path), path
        assert feature_label(PrGroup(id=5, name="", relation="batch"), []) == "Batch 5"
        assert feature_label(PrGroup(id=5, name="", relation="stacked"), []) == "Feature 5"


class TestWorkspace:
    def test_findings_diagram_and_switcher(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)

        detail = client.get(f"/api/features/{feature_id}").json()
        findings = detail["findings"]
        assert findings
        # Worst first, every one in a PR of the feature, none of them about the other PR.
        ranks = [Severity(f["severity"]).rank for f in findings]
        assert ranks == sorted(ranks, reverse=True)
        assert {f["pr_id"] for f in findings} <= {shop, ledger}
        assert all(f["related"] is None and not f["below_strictness"] for f in findings)
        assert TITLE not in {f["title"] for f in findings}

        # The overview's one sound link joins the shop's count to the ledger's list_orders.
        assert detail["overview"]["links"] == [
            {
                "from_pr": "acme/shop#1",
                "from_node": "count",
                "to_pr": "acme/ledger#9",
                "to_node": "list_orders",
                "kind": "emits",
                "what": "order.created",
            }
        ]
        diagram = detail["diagram"]
        assert [lane["pr_id"] for lane in diagram["lanes"]] == [shop, ledger]
        assert all(lane["diagram"]["nodes"] for lane in diagram["lanes"])
        assert diagram["links"] == [
            {
                "from_pr_id": shop,
                "from_node": "count",
                "to_pr_id": ledger,
                "to_node": "list_orders",
                "kind": "emits",
                "what": "order.created",
                "finding": None,
            }
        ]
        request = next(
            r
            for r in h.anthropic.requests
            if "links"
            in r.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
        )
        assert '"id": "list_orders"' in request["messages"][0]["content"]

        # The PR page lists the feature's PRs for the switcher.
        tabs = client.get(f"/api/prs/{ledger}").json()["feature_members"]
        assert [t["id"] for t in tabs] == [shop, ledger]
        assert tabs[0]["repo"] == "acme/shop"
        assert tabs[0]["status"] == "done"
        assert set(tabs[0]) == {"id", "repo", "number", "title", "risk_score", "verdict", "status"}

    def test_a_mismatch_between_parts_is_drawn_as_a_link(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)
        # The ledger's diagram gets a part at the lines the shop's contract finding points to.
        with session_scope(h.sessions) as session:
            run = _runs(h, ledger)[-1]
            diagram = session.scalar(select(Diagram).where(Diagram.run_id == run.id))
            assert diagram is not None
            graph = dict(diagram.graph)
            consumer = {
                "id": "consumer",
                "kind": "function",
                "label": "read_total",
                "status": "unchanged",
                "description": "",
                "anchors": [{"path": "ledger/consumer.py", "start_line": 1, "end_line": 3}],
            }
            diagram.graph = {**graph, "nodes": [*graph["nodes"], consumer]}
            # Links written from older diagrams can name a part or a PR that is gone: not drawn.
            group = session.get(PrGroup, feature_id)
            assert group is not None
            first = group.overview["links"][0]
            links = [first, {**first, "to_node": "gone"}, {**first, "to_pr": "acme/left#1"}]
            group.overview = {**group.overview, "links": links}
        view = client.get(f"/api/features/{feature_id}").json()["diagram"]
        mismatches = [link for link in view["links"] if link["finding"]]
        assert len(mismatches) == 1
        mismatch = mismatches[0]
        assert (mismatch["from_pr_id"], mismatch["from_node"]) == (shop, "count")
        assert (mismatch["to_pr_id"], mismatch["to_node"]) == (ledger, "consumer")
        assert (mismatch["kind"], mismatch["finding"]["title"]) == ("mismatch", TITLE)
        assert len(view["links"]) == 2

    def test_a_batch_has_no_joined_diagram_and_a_lone_pr_no_switcher(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client, kind="batch")["feature_id"]
        _drain(h)
        assert client.get(f"/api/features/{feature_id}").json()["diagram"] is None
        shop, _ledger = _ids(h)
        assert client.delete(f"/api/prs/{shop}/group").status_code == 200
        assert client.get(f"/api/prs/{shop}").json()["feature_members"] == []


def _preview_all(
    client: TestClient, feature_id: int, reviews: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    response = client.post(f"/api/features/{feature_id}/reviews/preview", json={"reviews": reviews})
    assert response.status_code == 200
    result: list[dict[str, Any]] = response.json()["reviews"]
    return result


def _post_all(
    client: TestClient,
    feature_id: int,
    asked: list[dict[str, Any]],
    previews: list[dict[str, Any]],
) -> httpx2.Response:
    reviews = [
        {**a, "expected_plan": p["plan"]["fingerprint"]}
        for a, p in zip(asked, previews, strict=True)
    ]
    return client.post(f"/api/features/{feature_id}/reviews/post", json={"reviews": reviews})


class TestPostAll:
    def test_previews_then_posts_every_review(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)
        asked = [
            {"pr_id": shop, "event": "APPROVE", "body": ""},
            {"pr_id": ledger, "event": "COMMENT", "body": "Reads the new field."},
        ]
        previews = _preview_all(client, feature_id, asked)
        assert [(p["pr_id"], p["label"], p["problems"]) for p in previews] == [
            (shop, "acme/shop#1", []),
            (ledger, "acme/ledger#9", []),
        ]
        assert previews[1]["plan"]["payload"]["body"] == "Reads the new field."

        posted = _post_all(client, feature_id, asked, previews)
        assert posted.status_code == 200
        results = posted.json()["results"]
        assert [(r["pr_id"], r["error"]) for r in results] == [(shop, None), (ledger, None)]
        assert all("#pullrequestreview-" in r["html_url"] for r in results)
        states = [
            [r["state"] for r in h.github.pulls[key].reviews]
            for key in (("acme", "shop", 1), ("acme", "ledger", 9))
        ]
        assert states == [["APPROVED"], ["COMMENTED"]]
        members = client.get(f"/api/features/{feature_id}").json()["members"]
        assert [m["my_status"] for m in members] == ["approved", "posted"]

    def test_nothing_is_posted_unless_every_review_can_be(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)
        asked = [
            {"pr_id": shop, "event": "APPROVE", "body": ""},
            {"pr_id": ledger, "event": "APPROVE", "body": ""},
        ]
        previews = _preview_all(client, feature_id, asked)
        # The ledger gets a new commit after the preview.
        h.github.pulls[("acme", "ledger", 9)].head_sha = "f" * 40
        refused = _post_all(client, feature_id, asked, previews)
        assert refused.status_code == 409
        problems = refused.json()["detail"]["problems"]
        assert problems
        assert all(p.startswith("acme/ledger#9: ") for p in problems)
        assert h.github.pulls[("acme", "shop", 1)].reviews == []
        # The preview shows the same problem, for that PR only.
        again = _preview_all(client, feature_id, asked)
        assert again[0]["problems"] == []
        assert "new commits" in again[1]["problems"][0]

    def test_one_failure_while_posting_leaves_the_others_posted(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, ledger = _ids(h)
        asked = [
            {"pr_id": shop, "event": "APPROVE", "body": ""},
            {"pr_id": ledger, "event": "APPROVE", "body": ""},
        ]
        previews = _preview_all(client, feature_id, asked)
        # A post of the shop's review is already under way (a second click elsewhere).
        lock = _post_lock(shop)
        lock.acquire()
        try:
            results = _post_all(client, feature_id, asked, previews).json()["results"]
        finally:
            lock.release()
        assert results[0]["error"] == "A review for this PR is already being posted."
        assert results[1]["error"] is None
        assert len(h.github.pulls[("acme", "ledger", 9)].reviews) == 1

    def test_requests_are_checked(self, h: Harness) -> None:
        client = _client(h)
        feature_id = _paste(client)["feature_id"]
        _drain(h)
        shop, _ledger = _ids(h)
        item = {"pr_id": shop, "event": "APPROVE", "body": ""}
        url = f"/api/features/{feature_id}/reviews/preview"
        assert client.post(url, json={"reviews": [item, item]}).status_code == 422
        assert client.post(url, json={"reviews": [{**item, "pr_id": 999}]}).status_code == 422
        assert client.post(url, json={"reviews": []}).status_code == 422
        missing = client.post("/api/features/999/reviews/preview", json={"reviews": [item]})
        assert missing.status_code == 404
        # A PR with nothing to post, or that GitHub does not answer for, shows its problem.
        nothing = _preview_all(client, feature_id, [{**item, "event": "COMMENT"}])
        assert nothing[0]["plan"] is not None
        assert "Nothing to post" in nothing[0]["problems"][0]
        h.github.fail_next = [httpx2.Response(500)] * 3
        unreachable = _preview_all(client, feature_id, [item])
        assert (unreachable[0]["plan"], len(unreachable[0]["problems"])) == (None, 1)
        h.github.fail_next = [httpx2.Response(500)] * 3
        failed = client.post(
            f"/api/features/{feature_id}/reviews/post",
            json={"reviews": [{**item, "expected_plan": "0" * 64}]},
        )
        assert failed.status_code == 502
