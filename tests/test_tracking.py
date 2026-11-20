from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from assay.agent_stats import build_report
from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, AnchorStatus, Finding, FindingState
from assay.github.urls import parse_pr_ref
from assay.pipeline import tracking
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.tracking import stage_track
from tests.harness import (
    HEAD_API,
    LEAKED_TOKEN,
    MERGED_SQL_TITLE,
    NUMBER,
    Harness,
    security_findings,
)
from tests.llm_fake import Reply


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _analyse(h: Harness, *, full: bool = False) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr, full=full).id
    run_analysis(h.services, run_id)
    return run_id


def _push(h: Harness, files: dict[str, str | None]) -> None:
    """Commit on the PR branch: write each file, or remove it when the content is None."""
    h.remote.checkout("feature")
    for rel, content in files.items():
        if content is None:
            h.remote.remove(rel)
        else:
            h.remote.write(rel, content)
    sha = h.remote.commit("follow-up")
    h.remote.checkout("main")
    h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
    h.pull.head_sha = sha


def _findings(h: Harness, run_id: int) -> list[Finding]:
    with h.sessions() as session:
        rows = list(
            session.scalars(select(Finding).where(Finding.run_id == run_id).order_by(Finding.id))
        )
        for row in rows:
            session.expunge(row)
        return rows


def _by_title(h: Harness, run_id: int) -> dict[str, Finding]:
    return {f.title: f for f in _findings(h, run_id)}


def _config(h: Harness, run_id: int) -> dict[str, Any]:
    with h.sessions() as session:
        run = session.get(AnalysisRun, run_id)
        assert run is not None
        return dict(run.config)


def _quiet_agents(h: Harness) -> None:
    """From now on the agents raise only the token finding: the rest have gone away."""
    token_only = [f for f in security_findings() if f["path"] == "config.py"]
    h.scenario.agent_replies["security"] = Reply.json(
        {"findings": token_only, "files_examined": ["api.py"], "categories_checked": ["security"]}
    )
    h.scenario.agent_replies["correctness"] = Reply.json(
        {"findings": [], "files_examined": ["api.py"], "categories_checked": ["correctness"]}
    )


SAFE_API = HEAD_API.replace(
    'query = f"SELECT * FROM orders ORDER BY {sort}"',
    'query = "SELECT * FROM orders ORDER BY " + ALLOWED[sort]',
)


class TestTracking:
    def test_first_analysis_has_nothing_to_compare(self, h: Harness) -> None:
        first = _analyse(h)
        assert all(f.change is None for f in _findings(h, first))
        assert _config(h, first)["changes"] is None
        assert "tracking" not in _config(h, first)

    def test_fixed_still_open_and_new(self, h: Harness) -> None:
        first = _analyse(h)
        earlier = _by_title(h, first)
        assert earlier[MERGED_SQL_TITLE].state is FindingState.OPEN
        h.scenario.rechecks = {"SQL": "fixed"}
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        second = _analyse(h)
        now = _by_title(h, second)

        fixed = now[MERGED_SQL_TITLE]
        assert fixed.state is FindingState.FIXED
        assert fixed.change == "fixed"
        assert fixed.change_reason == "fixed at api.py"
        assert fixed.previous_finding_id == earlier[MERGED_SQL_TITLE].id

        missing = now["Missing sort parameter raises KeyError"]
        assert missing.state is FindingState.OPEN
        assert missing.change == "still_open"
        assert missing.change_reason == "re-checked after new commits: still_present at api.py"
        # Anchored again at the new head: the quoted line is still there.
        assert missing.anchor_status is AnchorStatus.EXACT
        assert missing.head_sha == h.pull.head_sha

        token = next(f for f in now.values() if f.path == "config.py")
        assert token.change == "still_open"
        counts = _config(h, second)["tracking"]
        assert counts["fixed"] == 1
        assert counts["rechecked"] >= 2
        assert counts["still_open"] >= 2
        assert counts["carried_ids"]

    def test_unchanged_files_keep_their_verification(self, h: Harness) -> None:
        first = _analyse(h)
        assert _by_title(h, first)[MERGED_SQL_TITLE].verification["status"] == "confirmed"
        _push(h, {"config.py": f'GITHUB_TOKEN = "{LEAKED_TOKEN}"\n# rotated soon\n'})
        since = len(h.anthropic.requests)
        second = _analyse(h)
        assert _config(h, second)["incremental"]["changed"] == ["config.py"]
        sql = _by_title(h, second)[MERGED_SQL_TITLE]
        assert sql.change == "still_open"
        assert sql.verification["status"] == "confirmed"
        assert sql.verification["kept_from_finding"] == _by_title(h, first)[MERGED_SQL_TITLE].id
        assert sql.confidence_basis.endswith("(verified at the last analysis)")
        briefs = [
            r
            for r in h.anthropic.requests[since:]
            if "tools" in r and r["system"][1]["text"].startswith("You check one finding")
        ]
        assert not any("SQL" in str(r["messages"][0]) for r in briefs)

    def test_a_file_dropped_from_the_pr_fixes_its_findings_without_a_call(self, h: Harness) -> None:
        _analyse(h)
        h.scenario.agent_replies["security"] = Reply.json(
            {"findings": [], "files_examined": ["api.py"], "categories_checked": ["security"]}
        )
        before = len(h.anthropic.requests)
        _push(h, {"config.py": None})
        second = _analyse(h)
        fixed = [f for f in _findings(h, second) if f.path == "config.py"]
        assert fixed
        assert all(f.state is FindingState.FIXED for f in fixed)
        assert all(f.change_reason == "the PR no longer changes config.py" for f in fixed)
        rechecks = [
            r
            for r in h.anthropic.requests[before:]
            if "status"
            in r.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
        ]
        assert not any("config.py" in str(r["messages"]) for r in rechecks)

    def test_raised_again_after_being_fixed_is_new(self, h: Harness) -> None:
        _analyse(h)
        h.scenario.rechecks = {"SQL": "fixed"}
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        _analyse(h)
        h.scenario.agent_replies.clear()
        _push(h, {"api.py": HEAD_API})
        third = _analyse(h)
        again = _by_title(h, third)[MERGED_SQL_TITLE]
        assert again.state is FindingState.OPEN
        assert again.change == "new"
        assert again.change_reason == "marked fixed at the last analysis, and raised again"

    def test_a_failed_re_check_keeps_the_finding_open(self, h: Harness) -> None:
        _analyse(h)
        h.scenario.recheck_reply = Reply.error(500, "api_error")
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        second = _analyse(h)
        sql = _by_title(h, second)[MERGED_SQL_TITLE]
        assert sql.state is FindingState.OPEN
        assert sql.change == "still_open"
        assert sql.change_reason is not None
        assert sql.change_reason.startswith("may be fixed; could not tell: the re-check failed")

    def test_re_checks_are_capped(self, h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(tracking, "MAX_RECHECKS", 1)
        _analyse(h)
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        second = _analyse(h)
        reasons = [f.change_reason or "" for f in _findings(h, second) if f.path == "api.py"]
        assert any("not re-checked: only 1 are re-checked per analysis" in r for r in reasons)
        assert _config(h, second)["tracking"]["rechecked"] == 1

    @pytest.mark.parametrize(
        ("reply", "reason"),
        [
            (
                Reply(
                    blocks=[],
                    stop_reason="refusal",
                    stop_details={"type": "refusal", "category": "cyber"},
                    model="claude-haiku-5-5",
                ),
                "the re-check model declined",
            ),
            (
                Reply.json({"status": "gone", "reason": "?"}, model="claude-haiku-5-5"),
                "the re-check answer did not match the schema",
            ),
        ],
    )
    def test_an_unusable_re_check_answer_keeps_the_finding_open(
        self, h: Harness, reply: Reply, reason: str
    ) -> None:
        _analyse(h)
        h.scenario.recheck_reply = reply
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        second = _analyse(h)
        sql = _by_title(h, second)[MERGED_SQL_TITLE]
        assert sql.state is FindingState.OPEN
        assert sql.change_reason == f"may be fixed; could not tell: {reason}"

    def test_still_present_without_its_quoted_code_is_unanchored(self, h: Harness) -> None:
        _analyse(h)
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        second = _analyse(h)
        sql = _by_title(h, second)[MERGED_SQL_TITLE]
        # The re-check says still present, but the quoted line is gone from the new head.
        assert sql.change == "still_open"
        assert sql.anchor_status is AnchorStatus.UNANCHORED
        assert sql.confidence_tier.value == "speculative"
        assert sql.suggested_fix is None

    def test_a_full_re_analysis_is_tracked_too(self, h: Harness) -> None:
        _analyse(h)
        _push(h, {"api.py": HEAD_API + "\n# more\n"})
        second = _analyse(h, full=True)
        assert _config(h, second)["incremental"] is None
        assert _config(h, second)["changes"] is not None
        assert all(f.change in ("still_open", "new") for f in _findings(h, second))

    def test_running_the_stage_again_does_not_double_carried_findings(self, h: Harness) -> None:
        _analyse(h)
        h.scenario.rechecks = {"SQL": "fixed"}
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        second = _analyse(h)
        before = sorted((f.title, f.state.value, f.change) for f in _findings(h, second))
        stage_track(h.services, second)
        after = sorted((f.title, f.state.value, f.change) for f in _findings(h, second))
        assert after == before

    def test_fixed_findings_do_not_count(self, h: Harness) -> None:
        _analyse(h)
        h.scenario.rechecks = {"SQL": "fixed"}
        _quiet_agents(h)
        _push(h, {"api.py": SAFE_API})
        _analyse(h)
        with h.sessions() as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            counts = dict(pr.severity_counts)
        # The fixed high-severity SQL finding is not counted as open.
        open_high = [
            f
            for f in _findings(h, _latest(h))
            if f.state is FindingState.OPEN and f.severity.value == "high"
        ]
        assert counts.get("high", 0) == len(open_high)
        with h.sessions() as session:
            report = build_report(session)
        live = [f for f in _findings(h, _latest(h)) if f.state is not FindingState.FIXED]
        raised = sum(1 for f in live for s in f.sources if s.get("agent") == "security")
        assert report.agents["security"].raised == raised


def _latest(h: Harness) -> int:
    with h.sessions() as session:
        run_id = session.scalar(select(AnalysisRun.id).order_by(AnalysisRun.id.desc()).limit(1))
        assert run_id is not None
        return run_id
