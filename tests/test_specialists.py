"""Phase 3 step 1: the agent registry, selection, triage, parallel specialists and merging."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from assay.agent_registry import AgentConfig, agent_at_version, load_agents, sync_builtin_agents
from assay.db.engine import session_scope
from assay.db.models import (
    Agent,
    AgentRun,
    AgentRunStatus,
    AgentVersion,
    AnalysisRun,
    AnchorStatus,
    ConfidenceTier,
    Finding,
    FindingState,
    LlmCall,
    RunStatus,
    Severity,
    Side,
)
from assay.git.diff_parse import DiffFile, DiffLine, FileStatus, Hunk, LineKind
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis, stage_ingest
from assay.pipeline.merge import (
    Cluster,
    FindingData,
    clusters_from_output,
    combine,
    fold_test_gaps,
    overlap_groups,
    same_fingerprint,
)
from assay.pipeline.specialists import (
    clear_agent_runs,
    plan_selection,
    run_in_parallel,
    stage_review,
    stage_triage,
)
from assay.review.agents import DEFAULT_AGENTS, REQUIRED_SLUGS, rule_reason
from assay.review.schema import MergeOutput
from tests.harness import MERGED_SQL_TITLE, SQL_FIX, Harness, Scenario
from tests.llm_fake import Reply


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _agent_runs(h: Harness, run_id: int) -> dict[str, AgentRun]:
    with h.sessions() as session:
        return {
            a.agent_slug: a
            for a in session.scalars(select(AgentRun).where(AgentRun.run_id == run_id))
        }


def _purposes(h: Harness, run_id: int) -> list[str]:
    with h.sessions() as session:
        return list(
            session.scalars(
                select(LlmCall.purpose).where(LlmCall.run_id == run_id).order_by(LlmCall.id)
            )
        )


def _findings(h: Harness, run_id: int) -> dict[str, Finding]:
    with h.sessions() as session:
        return {
            f.title: f for f in session.scalars(select(Finding).where(Finding.run_id == run_id))
        }


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


# --- the registry ---------------------------------------------------------------------------


class TestRegistry:
    def test_seeded_once_with_version_one(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            assert sync_builtin_agents(session) == len(DEFAULT_AGENTS)
        with session_scope(h.sessions) as session:
            assert sync_builtin_agents(session) == 0
            versions = list(session.scalars(select(AgentVersion)))
            assert len(versions) == len(DEFAULT_AGENTS)
            assert {v.version for v in versions} == {1}
            assert {v.origin for v in versions} == {"default"}

    def test_required_agents_come_first(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            agents = load_agents(session)
        assert tuple(a.slug for a in agents[:2]) == REQUIRED_SLUGS
        assert {a.slug for a in agents} == {spec.slug for spec in DEFAULT_AGENTS}
        database = next(a for a in agents if a.slug == "database")
        assert database.categories == ("breaking", "performance", "correctness")
        assert database.prompt.startswith("The database is PostgreSQL")

    def test_user_settings_survive_a_sync(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            sync_builtin_agents(session)
            design = session.scalar(select(Agent).where(Agent.slug == "design"))
            assert design is not None
            design.enabled = False
        with session_scope(h.sessions) as session:
            sync_builtin_agents(session)
            config = next(a for a in load_agents(session) if a.slug == "design")
            assert config.enabled is False

    def test_agent_at_version(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            sync_builtin_agents(session)
            assert agent_at_version(session, "security", 1) is not None
            assert agent_at_version(session, "security", 2) is None
            assert agent_at_version(session, "nobody", 1) is None


# --- selection ------------------------------------------------------------------------------


def _config(slug: str, **kwargs: Any) -> AgentConfig:
    values: dict[str, Any] = {
        "slug": slug,
        "name": slug.title(),
        "when_relevant": "",
        "categories": ("design",),
        "always_run": False,
        "rules": (),
        "extra_context": (),
        "enabled": True,
        "model_override": None,
        "version": 1,
        "prompt": "Look for things.",
    }
    values.update(kwargs)
    return AgentConfig(**values)


def _file(path: str, added: list[str] | None = None) -> DiffFile:
    lines = [DiffLine(LineKind.ADD, text, None, n) for n, text in enumerate(added or ["x"], 1)]
    return DiffFile(
        old_path=path,
        new_path=path,
        status=FileStatus.MODIFIED,
        hunks=[Hunk(0, 0, 1, len(lines), "", lines)],
    )


class TestRules:
    def test_signal(self) -> None:
        signals = {"sensitive": {"migrations": ["db/migrate/1.rb", "db/migrate/2.rb"]}}
        assert rule_reason([{"signal": "migrations"}], [], signals) == (
            "migrations files changed (db/migrate/1.rb and 1 more)"
        )
        assert rule_reason([{"signal": "ci"}], [], signals) is None

    def test_path_is_matched_lowercased(self) -> None:
        rules = [{"path": r"(^|/)routes?(/|\.[a-z]+$)"}]
        assert rule_reason(rules, [_file("app/Routes.py")], {}) == (
            "matching file changed (app/Routes.py)"
        )
        assert rule_reason(rules, [_file("app/router_utils.py")], {}) is None

    def test_added_sql(self) -> None:
        database = next(s for s in DEFAULT_AGENTS if s.slug == "database")
        sql = _file("repo.py", ['cur.execute("alter table orders add column x int")'])
        assert rule_reason(database.rules, [sql], {}) == "the diff adds SQL"
        assert rule_reason(database.rules, [_file("repo.py", ["select_all()"])], {}) is None

    def test_no_test_changes(self) -> None:
        rule = [{"no_test_changes": True}]
        assert rule_reason(rule, [_file("a.py")], {}) == "code changed and no test file changed"
        assert rule_reason(rule, [_file("a.py"), _file("tests/test_a.py")], {}) is None
        assert rule_reason(rule, [], {}) is None

    def test_default_rule_agents(self) -> None:
        by_slug = {s.slug: s for s in DEFAULT_AGENTS}
        assert rule_reason(by_slug["ui"].rules, [_file("web/Button.tsx")], {})
        assert rule_reason(by_slug["api"].rules, [_file("proto/orders.proto")], {})
        assert rule_reason(by_slug["infrastructure"].rules, [_file(".env.example")], {})
        signals = {"sensitive": {"dependencies": ["package.json"]}}
        assert rule_reason(by_slug["infrastructure"].rules, [], signals)


class TestPlanSelection:
    def test_layers(self) -> None:
        agents = [
            _config("security", enabled=False),
            _config("design", enabled=False),
            _config("always", always_run=True),
            _config("ruled", rules=({"path": r"\.sql$"},)),
            _config("optional"),
        ]
        decided, candidates = plan_selection(agents, [_file("db/1.sql")], {})
        plan = {s.slug: (s.run, s.required, s.selected_by, s.reason) for s in decided}
        # Security is forced on in code, even when disabled in the registry.
        assert plan["security"] == (True, True, "rule", "always runs")
        assert plan["design"] == (False, False, "settings", "disabled in settings")
        assert plan["always"] == (True, True, "rule", "always runs")
        assert plan["ruled"] == (True, True, "rule", "matching file changed (db/1.sql)")
        assert [c.slug for c in candidates] == ["optional"]

    def test_the_users_choices_for_a_pr_win(self) -> None:
        agents = [
            _config("security"),
            _config("design", enabled=False),
            _config("ruled", rules=({"path": r"\.sql$"},)),
        ]
        overrides = {"add": ["design"], "remove": ["ruled", "security"]}
        decided, candidates = plan_selection(agents, [_file("db/1.sql")], {}, overrides)
        plan = {s.slug: (s.run, s.selected_by, s.reason) for s in decided}
        assert plan == {
            # Removing a required agent has no effect.
            "security": (True, "rule", "always runs"),
            "design": (True, "user", "added by you for this PR"),
            "ruled": (False, "user", "removed by you for this PR"),
        }
        assert candidates == []


# --- running in parallel --------------------------------------------------------------------


class TestRunInParallel:
    def test_others_wait_for_the_first_to_start_streaming(self) -> None:
        events: list[str] = []
        lock = threading.Lock()

        def first(on_start: Any) -> None:
            with lock:
                events.append("first sent")
            time.sleep(0.05)
            with lock:
                events.append("first streaming")
            on_start()
            time.sleep(0.05)

        def other(_on_start: Any) -> None:
            with lock:
                events.append("other sent")

        run_in_parallel([first, other, other])
        assert events[:2] == ["first sent", "first streaming"]
        assert events.count("other sent") == 2

    def test_a_failed_first_task_releases_the_rest_and_is_raised(self) -> None:
        ran: list[str] = []

        def first(_on_start: Any) -> None:
            raise RuntimeError("boom")

        def other(_on_start: Any) -> None:
            ran.append("other")

        with pytest.raises(RuntimeError, match="boom"):
            run_in_parallel([first, other])
        assert ran == ["other"]

    def test_nothing_to_run(self) -> None:
        run_in_parallel([])


# --- the pipeline ---------------------------------------------------------------------------


class TestPipeline:
    def test_selection_is_recorded_with_reasons(self, h: Harness) -> None:
        run_id = _analyse(h)
        agents = _agent_runs(h, run_id)
        ran = {slug for slug, a in agents.items() if a.status is AgentRunStatus.DONE}
        assert ran == {
            "security",
            "correctness",
            "database",
            "api",
            "testing",
            "maintainability",
            "secret-scan",
            "verifier",
        }
        selection = {
            slug: (a.selected_by, a.selection_reason, a.required) for slug, a in agents.items()
        }
        assert selection["security"] == ("rule", "always runs", True)
        assert selection["database"] == ("rule", "the diff adds SQL", True)
        assert selection["api"] == ("rule", "matching file changed (api.py)", True)
        assert selection["testing"] == ("rule", "code changed and no test file changed", True)
        assert selection["maintainability"] == ("triage", "triage says maintainability", False)
        assert selection["design"] == ("triage", "triage says design", False)
        assert agents["design"].status is AgentRunStatus.SKIPPED

        correctness = agents["correctness"]
        assert correctness.files_examined == ["api.py", "config.py"]
        assert correctness.files_skipped == [{"path": "package-lock.json", "reason": "lock file"}]
        assert correctness.error == "1 malformed finding(s) dropped"
        # Only the agent's own headings count as checked, whatever it claims.
        assert correctness.categories_checked == ["correctness"]
        assert agents["database"].categories_checked == ["breaking", "performance", "correctness"]

        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert set(run.config["agents"]) == ran - {"secret-scan", "verifier"}
            assert run.config["merge"] == {
                "same_code": 1,
                "groups": 1,
                "merged": 1,
                "error": None,
                "test_gaps": 0,
            }
            call = session.scalar(select(LlmCall).where(LlmCall.purpose == "review:correctness"))
            assert call is not None
            assert call.agent_run_id == correctness.id

    def test_calls_triage_first_then_one_agent_then_the_rest(self, h: Harness) -> None:
        run_id = _analyse(h)
        purposes = _purposes(h, run_id)
        assert purposes[:2] == ["triage", "review:security"]
        assert sorted(purposes[2:7]) == [
            "review:api",
            "review:correctness",
            "review:database",
            "review:maintainability",
            "review:testing",
        ]
        # Two findings are verified, each in two turns (read a file, then decide).
        assert purposes[7:11] == [
            "explain",
            "diagram",
            # The invented finding's anchor is looked for once more by the small model.
            "relocate",
            "merge",
        ]
        # Screening first; then the high finding checked with the tools (two turns), the
        # medium one together, side by side, so in either order.
        assert purposes[11] == "screen"
        assert sorted(purposes[12:-1]) == ["verify", "verify", "verify:batch"]
        assert purposes[-1] == "verdict_reason"
        triage = next(r for r in h.anthropic.requests if "decisions" in str(r["output_config"]))
        assert triage["model"] == "claude-haiku-5-5"
        assert "Ignore" not in triage["system"][0]["text"]
        reviewers = {r["slug"] for r in _json_user(triage)["reviewers"]}
        assert reviewers == {
            "design",
            "performance",
            "error-handling",
            "infrastructure",
            "ui",
            "maintainability",
        }

    def test_every_agent_shares_the_cached_pack(self, h: Harness) -> None:
        _analyse(h)
        requests = h.agent_requests()
        packs = {r["system"][0]["text"] for r in requests.values()}
        assert len(packs) == 1
        for slug, request in requests.items():
            assert request["system"][0]["cache_control"] == {"type": "ephemeral"}
            assert f"(agent `{slug}`)" in request["system"][1]["text"]
            assert "cache_control" not in request["system"][1]

    def test_merged_findings(self, h: Harness) -> None:
        run_id = _analyse(h)
        findings = _findings(h, run_id)
        sql = findings[MERGED_SQL_TITLE]
        assert (sql.category, sql.severity, sql.why_it_matters, sql.detail) == (
            "security",
            Severity.HIGH,
            "Any caller can inject SQL.",
            "Merged detail.",
        )
        assert [s["agent"] for s in sql.sources] == ["security", "correctness"]
        assert sql.assumptions == [
            "sort comes from the query string",
            "callers pass arbitrary strings",
        ]
        assert "raised independently by 2 checks (security, correctness)" in sql.confidence_basis
        assert sql.suggested_fix == {"start_line": 6, "end_line": 6, "code": SQL_FIX}
        # The model's report of the committed token was folded into the scanner's finding.
        secret = findings["GitHub token committed in config.py"]
        assert [s["agent"] for s in secret.sources] == ["secret-scan", "security"]
        assert (secret.severity, secret.confidence_tier) == (
            Severity.CRITICAL,
            ConfidenceTier.CONFIRMED,
        )
        assert secret.verification == {"status": "deterministic"}
        assert "Hard-coded GitHub token" not in findings

    def test_merge_failure_keeps_findings_apart(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(merge_reply=Reply.error(500, "api_error")))
        run_id = _analyse(h)
        findings = _findings(h, run_id)
        assert "SQL injection through sort" in findings
        assert "Unvalidated sort value reaches the query" in findings
        # Identical quotes are still merged by code.
        assert "Hard-coded GitHub token" not in findings
        with h.sessions() as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            assert run.status is RunStatus.DONE
            assert run.config["merge"]["error"].startswith("overlapping findings were not compared")

    def test_triage_failure_runs_every_optional_agent(self, tmp_path: Path) -> None:
        h = Harness(tmp_path, Scenario(triage_reply=Reply.error(400, "invalid_request_error")))
        run_id = _analyse(h)
        agents = _agent_runs(h, run_id)
        assert agents["design"].status is AgentRunStatus.DONE
        assert agents["design"].selection_reason == "triage failed; run to be safe"
        assert agents["design"].required is False

    def test_missing_triage_decision_runs_the_agent(self, tmp_path: Path) -> None:
        partial = Reply.json(
            {"decisions": [{"slug": "design", "run": False, "reason": "no new modules"}]}
        )
        h = Harness(tmp_path, Scenario(triage_reply=partial))
        agents = _agent_runs(h, _analyse(h))
        assert agents["design"].status is AgentRunStatus.SKIPPED
        assert agents["design"].selection_reason == "no new modules"
        assert agents["performance"].status is AgentRunStatus.DONE
        assert agents["performance"].selection_reason == "triage gave no decision; run to be safe"

    def test_a_failed_optional_agent_does_not_change_the_verdict(self, tmp_path: Path) -> None:
        h = Harness(
            tmp_path,
            Scenario(
                with_secret=False,
                agent_replies={"maintainability": Reply.error(400, "invalid_request_error")},
            ),
        )
        run_id = _analyse(h)
        agents = _agent_runs(h, run_id)
        assert agents["maintainability"].status is AgentRunStatus.FAILED
        assert agents["maintainability"].required is False
        failing = Harness(
            tmp_path / "other",
            Scenario(
                with_secret=False,
                agent_replies={"testing": Reply.error(400, "invalid_request_error")},
            ),
        )
        with h.sessions() as session, failing.sessions() as other:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            other_run = other.get(AnalysisRun, _analyse(failing))
            assert other_run is not None
            # Same findings either way; a failed required (rule-selected) agent is what shows.
            assert run.verdict == other_run.verdict

    def test_disabled_agent_is_skipped_by_settings(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            sync_builtin_agents(session)
            agent = session.scalar(select(Agent).where(Agent.slug == "api"))
            assert agent is not None
            agent.enabled = False
        agents = _agent_runs(h, _analyse(h))
        assert (agents["api"].status, agents["api"].selected_by) == (
            AgentRunStatus.SKIPPED,
            "settings",
        )

    def test_resume_reruns_only_unfinished_agents(self, h: Harness) -> None:
        run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            correctness = session.scalar(
                select(AgentRun).where(
                    AgentRun.run_id == run_id, AgentRun.agent_slug == "correctness"
                )
            )
            assert correctness is not None
            clear_agent_runs(session, run_id, ["correctness"])
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status, run.stage = RunStatus.RUNNING, "triage"
        before = len(h.anthropic.requests)
        run_analysis(h.services, run_id)
        again = [r for r in h.anthropic.requests[before:] if "findings" in str(r["output_config"])]
        assert len(again) == 1
        assert "(agent `correctness`)" in again[0]["system"][1]["text"]

    def test_deleted_agent_fails_instead_of_running(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
        stage_ingest(h.services, run_id)
        stage_triage(h.services, run_id)
        with session_scope(h.sessions) as session:
            api = session.scalar(select(Agent).where(Agent.slug == "api"))
            assert api is not None
            for version in session.scalars(
                select(AgentVersion).where(AgentVersion.agent_id == api.id)
            ):
                session.delete(version)
            session.flush()
            session.delete(api)
        stage_review(h.services, run_id)
        agents = _agent_runs(h, run_id)
        assert (agents["api"].status, agents["api"].error) == (
            AgentRunStatus.FAILED,
            "the agent no longer exists",
        )


def _json_user(request: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(request["messages"][0]["content"])
    return result


class TestDatabaseContext:
    def test_schema_file_is_given_to_the_database_agent(self, tmp_path: Path) -> None:
        h = Harness(
            tmp_path,
            Scenario(
                base_files={"db/schema.sql": "CREATE TABLE orders (id int);\n"},
                head_files={"db/migrate/002_sort.sql": "ALTER TABLE orders ADD sort text;\n"},
            ),
        )
        _analyse(h)
        system = h.agent_requests()["database"]["system"]
        assert len(system) == 3
        assert "<database_schema>" in system[2]["text"]
        assert "### db/schema.sql\nCREATE TABLE orders (id int);" in system[2]["text"]
        assert "cache_control" not in system[2]
        assert len(h.agent_requests()["security"]["system"]) == 2

    def test_recent_migrations_when_there_is_no_schema_file(self, tmp_path: Path) -> None:
        h = Harness(
            tmp_path,
            Scenario(
                base_files={f"migrations/00{n}_step.sql": f"-- step {n}\n" for n in range(1, 8)},
                head_files={"migrations/009_sort.sql": "ALTER TABLE orders ADD sort text;\n"},
            ),
        )
        _analyse(h)
        text = h.agent_requests()["database"]["system"][2]["text"]
        assert "### migrations/007_step.sql" in text
        assert "### migrations/003_step.sql" in text
        assert "### migrations/002_step.sql" not in text
        # The changed migration is already in the diff.
        assert "### migrations/009_sort.sql" not in text


# --- merging, without a model ---------------------------------------------------------------


def _data(fid: int, start: int, end: int, **kwargs: Any) -> FindingData:
    values: dict[str, Any] = {
        "id": fid,
        "path": "a.py",
        "side": "RIGHT",
        "start_line": start,
        "end_line": end,
        "anchored": True,
        "fingerprint": f"fp{fid}",
        "agents": ("security",),
        "category": "security",
        "severity": Severity.MEDIUM,
        "title": f"finding {fid}",
        "why_it_matters": "",
        "detail": "",
    }
    values.update(kwargs)
    return FindingData(**values)


class TestGrouping:
    def test_groups_every_anchored_finding_of_a_file(self) -> None:
        # Lines need not overlap: one mistake can be reported at two places in a file.
        items = [
            _data(4, 20, 21),
            _data(1, 1, 5),
            _data(2, 4, 8),
            _data(5, 4, 4, side="LEFT"),
            _data(6, 4, 4, path="b.py"),
            _data(7, 4, 4, anchored=False),
        ]
        assert [[f.id for f in g] for g in overlap_groups(items)] == [[1, 5, 2, 4]]

    def test_same_fingerprint_buckets(self) -> None:
        items = [_data(1, 1, 1, fingerprint="x"), _data(2, 9, 9), _data(3, 1, 1, fingerprint="x")]
        assert [[f.id for f in b] for b in same_fingerprint(items)] == [[1, 3], [2]]

    def test_model_output_is_validated(self) -> None:
        groups = [
            [_data(1, 1, 2), _data(2, 2, 3), _data(3, 3, 3)],
            [_data(4, 9, 9), _data(5, 9, 9)],
        ]
        output = MergeOutput.model_validate(
            {
                "groups": [
                    {
                        "group": 0,
                        "clusters": [
                            # 4 belongs to another group; 1 is repeated.
                            {
                                "finding_ids": [1, 1, 4, 2],
                                "title": " Merged ",
                                "why_it_matters": "",
                                "detail": "",
                            },
                            {
                                "finding_ids": [2, 3],
                                "title": "",
                                "why_it_matters": "",
                                "detail": "",
                            },
                        ],
                    },
                    {"group": 7, "clusters": []},
                    {
                        "group": 1,
                        "clusters": [
                            {"finding_ids": [4], "title": "", "why_it_matters": "", "detail": ""}
                        ],
                    },
                    {"bad": True},
                ]
            }
        )
        assert clusters_from_output(output, groups) == [Cluster((1, 2), "Merged", "", "")]


def _finding(fid: int, severity: Severity, **kwargs: Any) -> Finding:
    values: dict[str, Any] = {
        "id": fid,
        "category": "security",
        "severity": severity,
        "confidence_tier": ConfidenceTier.LIKELY,
        "confidence_basis": "quoted code found",
        "title": f"finding {fid}",
        "why_it_matters": "why",
        "detail": "detail",
        "path": "a.py",
        "side": Side.RIGHT,
        "start_line": 3,
        "end_line": 3,
        "head_sha": "x",
        "anchor_status": AnchorStatus.EXACT,
        "evidence": [{"path": "a.py", "start_line": 3, "end_line": 3, "quote": "q"}],
        "assumptions": [],
        "suggested_fix": None,
        "sources": [{"agent": f"agent{fid}", "agent_version": 1}],
        "verification": {"status": "not_run"},
        "fingerprint": f"fp{fid}",
        "state": FindingState.OPEN,
    }
    values.update(kwargs)
    return Finding(**values)


class TestCombine:
    def test_most_severe_member_is_the_base(self) -> None:
        low = _finding(1, Severity.LOW, suggested_fix={"start_line": 3, "end_line": 3, "code": "y"})
        high = _finding(2, Severity.HIGH, assumptions=["a"])
        base, removed = combine([low, high], Cluster((1, 2), "Merged", "", ""))
        assert (base.id, [f.id for f in removed]) == (2, [1])
        assert (base.title, base.why_it_matters, base.severity) == ("Merged", "why", Severity.HIGH)
        assert base.suggested_fix == {"start_line": 3, "end_line": 3, "code": "y"}
        assert [s["agent"] for s in base.sources] == ["agent2", "agent1"]
        assert len(base.evidence) == 1

    def test_deterministic_member_wins_and_severity_still_rises(self) -> None:
        scan = _finding(1, Severity.MEDIUM, verification={"status": "deterministic"})
        model = _finding(2, Severity.HIGH)
        base, _ = combine([model, scan], Cluster((1, 2)))
        assert (base.id, base.severity, base.title) == (1, Severity.HIGH, "finding 1")

    def test_a_dismissed_member_keeps_the_merge_dismissed(self) -> None:
        dismissed = _finding(1, Severity.LOW, state=FindingState.DISMISSED)
        base, _ = combine([dismissed, _finding(2, Severity.HIGH)], Cluster((1, 2)))
        assert base.state is FindingState.DISMISSED

    def test_same_agent_twice_is_not_corroboration(self) -> None:
        one = _finding(1, Severity.LOW, sources=[{"agent": "security"}])
        two = _finding(2, Severity.LOW, sources=[{"agent": "security"}])
        base, _ = combine([one, two], Cluster((1, 2)))
        assert base.sources == [{"agent": "security"}]
        assert "raised independently" not in base.confidence_basis


class TestTestGaps:
    @staticmethod
    def _point(run: AnalysisRun, severity: Severity, line: int, *agents: str) -> Finding:
        return Finding(
            run_id=run.id,
            pr_id=run.pr_id,
            category="tests",
            severity=severity,
            confidence_tier=ConfidenceTier.LIKELY,
            title=f"No test for branch {line}",
            path="api.py",
            side=Side.RIGHT,
            start_line=line,
            end_line=line,
            head_sha="h",
            anchor_status=AnchorStatus.EXACT,
            sources=[{"agent": a} for a in agents],
            fingerprint=f"gap{line}{severity.value}",
        )

    def test_smaller_testing_points_are_listed_in_one_finding(self, h: Harness) -> None:
        run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            session.add_all(
                [
                    self._point(run, Severity.LOW, 9, "testing"),
                    self._point(run, Severity.MEDIUM, 3, "testing"),
                    # Kept alone: high, or raised by another agent too.
                    self._point(run, Severity.HIGH, 5, "testing"),
                    self._point(run, Severity.LOW, 7, "testing", "correctness"),
                ]
            )
            session.flush()
            assert fold_test_gaps(session, run) == 2
            # Folding again finds nothing new and keeps one summary.
            assert fold_test_gaps(session, run) == 0
        with h.sessions() as session:
            findings = list(session.scalars(select(Finding).where(Finding.run_id == run_id)))
        gaps = [f for f in findings if f.title.startswith("Test gaps")]
        assert len(gaps) == 1
        summary = gaps[0]
        assert summary.title == "Test gaps: 2 points"
        assert summary.path is None
        assert summary.severity is Severity.MEDIUM
        assert summary.state is FindingState.OPEN
        assert summary.verification == {"status": "deterministic"}
        # In line order, each with its place.
        assert summary.detail.index("`api.py:3`") < summary.detail.index("`api.py:9`")
        folded = sorted(f.start_line or 0 for f in findings if f.state is FindingState.FOLDED)
        assert folded == [3, 9]
        alone = {f.start_line for f in findings if f.fingerprint in ("gap5high", "gap7low")}
        assert alone == {5, 7}
        assert all(
            f.state is FindingState.OPEN
            for f in findings
            if f.fingerprint in ("gap5high", "gap7low")
        )

    def test_a_later_fold_adds_to_the_summary(self, h: Harness) -> None:
        run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            session.add(self._point(run, Severity.LOW, 2, "testing"))
            session.flush()
            fold_test_gaps(session, run)
            session.add(self._point(run, Severity.LOW, 4, "testing"))
            session.flush()
            assert fold_test_gaps(session, run) == 1
            summary = session.scalar(
                select(Finding).where(Finding.run_id == run_id, Finding.path.is_(None))
            )
            assert summary is not None
            assert summary.title == "Test gaps: 2 points"
            assert summary.severity is Severity.LOW

    def test_nothing_to_fold_adds_nothing(self, h: Harness) -> None:
        run_id = _analyse(h)
        with session_scope(h.sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            before = len(list(session.scalars(select(Finding))))
            assert fold_test_gaps(session, run) == 0
            assert len(list(session.scalars(select(Finding)))) == before
