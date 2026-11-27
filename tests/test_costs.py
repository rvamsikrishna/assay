"""Phase 3 step 6b: the cost report."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from assay.costs import DAYS_SHOWN, cost_report, purpose_label
from assay.db.models import ChatMessage, LlmCall
from assay.db.types import utcnow
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def client(h: Harness, tmp_path: Path) -> TestClient:
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html>", encoding="utf-8")
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=static)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


def _drain(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


@pytest.mark.parametrize(
    ("purpose", "label"),
    [
        ("review:security", "Specialist reviews"),
        ("trial:design", "Prompt trials"),
        ("verify", "Verification"),
        ("something_new", "something_new"),
    ],
)
def test_purpose_labels(purpose: str, label: str) -> None:
    assert purpose_label(purpose) == label


def test_empty_report(h: Harness) -> None:
    with h.sessions() as session:
        report = cost_report(session)
    assert report["totals"] == {
        "today": 0.0,
        "last_7_days": 0.0,
        "last_30_days": 0.0,
        "all_time": 0.0,
    }
    assert (report["by_pr"], report["by_agent"], report["by_purpose"]) == ([], [], [])
    assert len(report["daily"]) == DAYS_SHOWN


def test_costs_by_pr_agent_purpose_and_model(client: TestClient, h: Harness) -> None:
    pr_id = int(client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]["pr_id"])
    _drain(h)
    client.post(f"/api/prs/{pr_id}/chat", json={"question": "Where does sort come from?"})
    client.post("/api/agents/design/trials", json={"pr_id": pr_id, "prompt": "Look."})
    _drain(h)

    report = client.get("/api/costs").json()
    with h.sessions() as session:
        everything = float(session.scalar(select(func.sum(LlmCall.cost_usd))) or 0.0)
        analysis = float(
            session.scalar(select(func.sum(LlmCall.cost_usd)).where(LlmCall.run_id.is_not(None)))
            or 0.0
        )
        chat = float(session.scalar(select(func.sum(ChatMessage.cost_usd))) or 0.0)
    assert report["totals"]["all_time"] == pytest.approx(everything, abs=1e-4)
    assert report["totals"]["today"] == report["totals"]["all_time"]
    assert report["daily"][-1]["cost"] == pytest.approx(everything, abs=1e-4)

    (row,) = report["by_pr"]
    assert (row["label"], row["title"], row["runs"]) == ("acme/shop#1", "Sortable orders", 1)
    assert row["analyses"] == pytest.approx(analysis, abs=1e-4)
    assert row["chat"] == pytest.approx(chat, abs=1e-4)
    assert row["chat"] > 0
    assert row["trials"] > 0
    assert row["total"] == pytest.approx(row["analyses"] + row["chat"] + row["trials"], abs=1e-4)
    # Everything spent belongs to this PR.
    assert row["total"] == pytest.approx(everything, abs=1e-3)

    purposes = {p["purpose"]: p for p in report["by_purpose"]}
    assert {"Specialist reviews", "Triage", "Verification", "Chat", "Prompt trials"} <= set(
        purposes
    )
    # The high finding's two turns with the tools, and the medium one checked together.
    assert purposes["Verification"]["calls"] == 3
    assert {m["model"] for m in report["by_model"]} >= {"claude-sonnet-5-5", "claude-opus-5-5"}

    agents = {a["agent"]: a for a in report["by_agent"]}
    assert agents["security"]["runs"] == 1
    assert agents["verifier"]["reviews"] > 0
    assert agents["design"]["trials"] > 0
    assert agents["design"]["average"] is None


def test_windows_follow_the_clock(client: TestClient, h: Harness) -> None:
    client.post("/api/prs", json={"urls": [h.url]})
    _drain(h)
    with h.sessions() as session:
        later = cost_report(session, now=utcnow() + timedelta(days=10))
    assert later["totals"]["today"] == 0.0
    assert later["totals"]["last_7_days"] == 0.0
    assert later["totals"]["last_30_days"] == later["totals"]["all_time"] > 0
