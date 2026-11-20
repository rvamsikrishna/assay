from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.analysis.context_pack import CARRIED, PrDescription, build_context_pack
from assay.db.engine import session_scope
from assay.db.models import AgentRun, AgentRunStatus, AnalysisRun, Finding, FindingState
from assay.git.diff_parse import parse_diff
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.incremental import IncrementalPlan, carried_payloads
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import HEAD_API, NUMBER, Harness
from tests.llm_fake import Reply

_AGENT_RE = re.compile(r"\(agent `([a-z0-9-]+)`\)")
TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _analyse(h: Harness, *, full: bool = False) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr, full=full).id
    run_analysis(h.services, run_id)
    return run_id


def _push(h: Harness, files: dict[str, str]) -> str:
    h.remote.checkout("feature")
    for rel, content in files.items():
        h.remote.write(rel, content)
    sha = h.remote.commit("follow-up")
    h.remote.checkout("main")
    h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
    h.pull.head_sha = sha
    return sha


def _agent_requests(h: Harness, since: int) -> dict[str, dict[str, Any]]:
    """Specialist requests sent after the first `since` requests, by agent."""
    found: dict[str, dict[str, Any]] = {}
    for request in h.anthropic.requests[since:]:
        system = request.get("system", [])
        if len(system) > 1 and (match := _AGENT_RE.search(system[1]["text"])):
            found.setdefault(match.group(1), request)
    return found


def _triage_requests(h: Harness, since: int) -> int:
    """Triage is the only request whose user message lists candidate reviewers."""
    return sum(1 for r in h.anthropic.requests[since:] if '"reviewers"' in str(r["messages"]))


def _agent_runs(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        rows = session.scalars(select(AgentRun).where(AgentRun.run_id == run_id)).all()
        for row in rows:
            session.expunge(row)
        return {row.agent_slug: row for row in rows}


def _open_titles(h: Harness, run_id: int) -> set[str]:
    with h.sessions() as session:
        return set(
            session.scalars(
                select(Finding.title).where(
                    Finding.run_id == run_id, Finding.state == FindingState.OPEN
                )
            )
        )


def _security_sources_in(h: Harness, run_id: int, path: str) -> bool:
    """Whether a finding in `path` came (at least partly) from the security agent."""
    with h.sessions() as session:
        findings = session.scalars(
            select(Finding).where(Finding.run_id == run_id, Finding.path == path)
        ).all()
        return any(s.get("agent") == "security" for f in findings for s in f.sources)


def _run(h: Harness, run_id: int) -> AnalysisRun:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        session.expunge(run)
        return run


class TestReanalysis:
    def test_reviews_only_the_changed_files(self, h: Harness) -> None:
        first = _analyse(h)
        before = len(h.anthropic.requests)
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h)

        run = _run(h, second)
        assert run.kind == "re-analysis"
        plan = run.config["incremental"]
        assert plan["baseline_run_id"] == first
        assert plan["changed"] == ["api.py"]
        assert set(plan["unchanged"]) == {"config.py", "package-lock.json"}

        requests = _agent_requests(h, before)
        assert "security" in requests
        for slug, request in requests.items():
            pack = request["system"][0]["text"]
            assert "<re_review>" in pack, slug
            assert "### api.py" in pack
            assert "### config.py" not in pack
            assert f"config.py (added, +1 -0) [{CARRIED}]" in pack

        security = _agent_runs(h, second)["security"]
        assert security.carried_from_run_id == first
        assert security.files_carried == ["config.py"]
        assert set(security.files_examined) == {"api.py", "config.py"}
        assert "re-checked 1 changed file(s), kept results for 1 unchanged" in (
            security.selection_reason
        )
        # The agent's finding in the unchanged file is still there, from the carried raw one.
        assert _security_sources_in(h, second, "config.py")

    def test_triage_decisions_are_kept(self, h: Harness) -> None:
        _analyse(h)
        before = len(h.anthropic.requests)
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h)
        assert _triage_requests(h, before) == 0
        triaged = [s for s in _run(h, second).config["selection"] if s["selected_by"] == "triage"]
        assert triaged
        assert all(s["reason"].endswith("(decided at the last analysis)") for s in triaged)

    def test_triage_is_asked_again_when_it_failed_last_time(self, h: Harness) -> None:
        h.scenario.triage_reply = Reply.error(500, "api_error")
        first = _analyse(h)
        fallbacks = [s for s in _run(h, first).config["selection"] if s.get("fallback")]
        assert fallbacks
        assert all(s["reason"] == "triage failed; run to be safe" for s in fallbacks)
        h.scenario.triage_reply = None
        before = len(h.anthropic.requests)
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h)
        assert _triage_requests(h, before) == 1
        triaged = [s for s in _run(h, second).config["selection"] if s["selected_by"] == "triage"]
        assert not any(s["reason"].endswith("(decided at the last analysis)") for s in triaged)

    def test_no_reviewable_change_calls_no_agent(self, h: Harness) -> None:
        first = _analyse(h)
        before = len(h.anthropic.requests)
        _push(h, {"package-lock.json": '{"lockfileVersion": 3}\n'})
        second = _analyse(h)

        assert _agent_requests(h, before) == {}
        runs = _agent_runs(h, second)
        security = runs["security"]
        assert security.status is AgentRunStatus.DONE
        assert security.cost_usd == 0
        assert security.selection_reason.endswith("nothing it reviews changed, results kept")
        assert security.categories_checked == ["security"]
        assert security.carried_from_run_id == first
        assert _open_titles(h, second) == _open_titles(h, first)

    def test_a_failed_re_check_still_keeps_the_unchanged_results(self, h: Harness) -> None:
        first = _analyse(h)
        h.scenario.agent_replies["security"] = Reply.error(500, "api_error")
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h)
        security = _agent_runs(h, second)["security"]
        assert security.status is AgentRunStatus.FAILED
        assert security.files_examined == ["config.py"]
        assert _security_sources_in(h, second, "config.py")
        assert first != second

    def test_an_agent_that_failed_last_time_reviews_everything(self, h: Harness) -> None:
        h.scenario.agent_replies["correctness"] = Reply.error(500, "api_error")
        _analyse(h)
        del h.scenario.agent_replies["correctness"]
        before = len(h.anthropic.requests)
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h)
        requests = _agent_requests(h, before)
        assert "<re_review>" not in requests["correctness"]["system"][0]["text"]
        assert "<re_review>" in requests["security"]["system"][0]["text"]
        correctness = _agent_runs(h, second)["correctness"]
        assert correctness.carried_from_run_id is None
        assert correctness.files_carried == []

    def test_full_when_asked(self, h: Harness) -> None:
        _analyse(h)
        before = len(h.anthropic.requests)
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h, full=True)
        run = _run(h, second)
        assert run.kind == "assessment"
        assert run.config["mode"] == "full"
        assert run.config["incremental"] is None
        assert "<re_review>" not in _agent_requests(h, before)["security"]["system"][0]["text"]

    def test_the_same_commits_again_is_a_full_analysis(self, h: Harness) -> None:
        _analyse(h)
        second = _analyse(h)
        run = _run(h, second)
        assert run.config["mode"] == "incremental"
        assert run.config["incremental"] is None
        assert run.kind == "assessment"


class TestPieces:
    def test_plan_round_trip(self) -> None:
        plan = IncrementalPlan(3, ["a.py"], ["b.py"])
        assert IncrementalPlan.from_json(plan.to_json()) == plan
        assert IncrementalPlan.from_json(None) is None
        assert plan.review_only == frozenset({"a.py"})

    def test_carried_payloads_leave_out_changed_files(self) -> None:
        payloads = [{"path": "a.py"}, {"path": "b.py"}, {"title": "no path"}]
        assert carried_payloads(payloads, frozenset({"a.py"})) == [
            {"path": "b.py"},
            {"title": "no path"},
        ]

    def test_pack_without_review_only_has_no_re_review_section(self) -> None:
        diff = (
            b"diff --git a/a.py b/a.py\nnew file mode 100644\nindex 0000000..1111111\n"
            b"--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+x = 1\n"
        )
        files = parse_diff(diff)
        pr = PrDescription("T", "", "a", "main", "f", "o/r")
        plain = build_context_pack(pr, files, lambda _path: b"x = 1\n")
        assert "<re_review>" not in plain.text
        assert plain.files_carried == []
        scoped = build_context_pack(pr, files, lambda _path: b"x = 1\n", review_only=frozenset())
        assert scoped.files_included == []
        assert scoped.files_carried == ["a.py"]
        assert "<re_review>" in scoped.text


class TestApi:
    def test_full_query_parameter(self, h: Harness) -> None:
        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        client = TestClient(
            create_app(h.services, config, static_dir=None),
            headers={"x-assay-token": TOKEN, "origin": ORIGIN},
        )
        with session_scope(h.sessions) as session:
            pr_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).id
        run_id = client.post(f"/api/prs/{pr_id}/analyse?full=true").json()["run_id"]
        assert _run(h, run_id).config["mode"] == "full"
