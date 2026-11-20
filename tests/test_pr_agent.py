"""Phase 3 step 7: PR-Agent as the optional baseline agent."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from assay import cli, pragent, secrets
from assay.agent_registry import sync_builtin_agents
from assay.db.engine import session_scope
from assay.db.models import (
    Agent,
    AgentRun,
    AgentRunStatus,
    AgentTrial,
    AnalysisRun,
    Finding,
    LlmCall,
    PullRequest,
)
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.pipeline.trial import run_trial, start_trial
from assay.secrets import SecretKind, SecretRef
from tests.conftest import ANTHROPIC_KEY
from tests.harness import LEAKED_TOKEN, MERGED_SQL_TITLE, Harness

FAKE = Path(__file__).parent / "fake_pr_agent.py"
FIXTURE = Path(__file__).parent / "fixtures" / "pr_agent_0_50_0_review.json"


# --- the adapter, without a subprocess -------------------------------------------------------


class TestContract:
    """The real output of PR-Agent 0.50.0 on sandbox PR #1, recorded in the spike."""

    def test_recorded_output_maps_to_raw_findings(self) -> None:
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        head = {"app/orders.py": [f"line {n}" for n in range(1, 13)]}
        result = pragent.to_raw_findings(data, head.get)
        titles = [(f["title"], f["category"], f["severity"]) for f in result.findings]
        assert titles == [
            ("SQL Injection", "security", "high"),
            ("Hard-coded Credential", "security", "high"),
            ("Missing Input Handling", "error_handling", "medium"),
            ("Signature Change", "breaking", "medium"),
        ]
        first = result.findings[0]
        # The trailing newlines PR-Agent leaves on file names and headers are gone.
        assert (first["path"], first["side"], first["start_line"], first["end_line"]) == (
            "app/orders.py",
            "RIGHT",
            7,
            10,
        )
        assert first["quote"] == "line 7\nline 8\nline 9\nline 10"
        assert first["why_it_matters"].startswith("The `sort` value comes straight from")
        assert first["why_it_matters"].endswith("f-string.")
        assert (result.prompt_tokens, result.completion_tokens) == (2730, 887)
        assert result.files_not_reviewed == []

    @pytest.mark.parametrize(
        ("data", "message"),
        [({}, "has no 'review' object"), ({"review": {"key_issues_to_review": 3}}, "not a list")],
    )
    def test_unexpected_shapes(self, data: dict[str, Any], message: str) -> None:
        with pytest.raises(pragent.PrAgentError, match=message):
            pragent.to_raw_findings(data, lambda _p: None)

    def test_bad_entries_are_skipped(self) -> None:
        data = {
            "review": {
                "key_issues_to_review": [
                    "text",
                    {"relevant_file": "a.py", "issue_header": "X", "start_line": "nope"},
                    {
                        "relevant_file": "a.py",
                        "issue_header": "Lines past the end",
                        "start_line": 50,
                    },
                ]
            }
        }
        (finding,) = pragent.to_raw_findings(data, lambda _p: ["one"]).findings
        assert (finding["title"], finding["quote"]) == ("Lines past the end", "")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Possible SQL injection", ("security", "high")),
        ("N+1 query", ("performance", "medium")),
        ("Breaking API change", ("breaking", "medium")),
        ("Unhandled exception", ("error_handling", "medium")),
        ("Missing tests", ("tests", "low")),
        ("Dead code", ("maintainability", "low")),
        ("Off-by-one in loop", ("correctness", "medium")),
    ],
)
def test_guess_heading(header: str, expected: tuple[str, str]) -> None:
    assert pragent.guess_heading(header) == expected


def test_config_file() -> None:
    text = pragent.config_toml("claude-sonnet-5-5", 'Say "why".\nBe brief.')
    assert 'model = "anthropic/claude-sonnet-5-5"' in text
    assert "fallback_models = []" in text
    assert "use_repo_settings_file = false" in text
    assert 'extra_instructions = "Say \\"why\\".\\nBe brief."' in text


def test_last_error_line_is_plain_and_masked() -> None:
    log = f"INFO start\n\x1b[31mERROR | bad key {LEAKED_TOKEN}\x1b[0m\nusage: ..."
    text = pragent._last_error(log)
    assert text.startswith("ERROR | bad key [REDACTED")
    assert LEAKED_TOKEN not in text


# --- installing ------------------------------------------------------------------------------


def test_install_uses_the_pinned_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        if "venv" in args:
            python = pragent.venv_python(tmp_path)
            python.parent.mkdir(parents=True)
            python.write_bytes(b"")
            info = (
                pragent.venv_dir(tmp_path) / "Lib" / "site-packages" / "pr_agent-0.50.0.dist-info"
            )
            info.mkdir(parents=True)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr("assay.pragent.shutil.which", lambda _name: "uv")
    monkeypatch.setattr("assay.pragent.subprocess.run", fake_run)
    assert pragent.install(tmp_path) == "0.50.0"
    assert calls[1][-1] == "pr-agent==0.50.0"


def test_install_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("assay.pragent.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        "assay.pragent.subprocess.run",
        lambda args, **_k: subprocess.CompletedProcess(args, 1, b"", b"no network"),
    )
    with pytest.raises(pragent.PrAgentError, match="no network"):
        pragent.install(tmp_path)


def test_status_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ASSAY_DATA_DIR", str(tmp_path))
    assert cli.main(["pr-agent", "status"]) == 1
    assert "not installed" in capsys.readouterr().out
    python = pragent.venv_python(tmp_path)
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    (pragent.venv_dir(tmp_path) / "Lib" / "site-packages" / "pr_agent-0.49.0.dist-info").mkdir(
        parents=True
    )
    assert cli.main(["pr-agent", "status"]) == 0
    assert "PR-Agent 0.49.0 is installed (the app expects 0.50.0)." in capsys.readouterr().out


def test_install_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ASSAY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pragent, "install", lambda _d: "0.50.0")
    assert cli.main(["pr-agent", "install"]) == 0
    assert "PR-Agent 0.50.0 is installed." in capsys.readouterr().out

    def broken(_d: Path) -> str:
        raise pragent.PrAgentError("disk full")

    monkeypatch.setattr(pragent, "install", broken)
    assert cli.main(["pr-agent", "install"]) == 1


# --- in the pipeline -------------------------------------------------------------------------


def _with_fake(h: Harness, tmp_path: Path, mode: str = "ok") -> Path:
    log = tmp_path / f"pr-agent-{mode}.json"
    command = (sys.executable, str(FAKE), "--log", str(log), "--mode", mode)
    h.services.settings = dataclasses.replace(h.services.settings, pr_agent_command=command)
    return log


def _enable(h: Harness, model: str | None = None) -> None:
    with session_scope(h.sessions) as session:
        sync_builtin_agents(session)
        agent = session.scalar(select(Agent).where(Agent.slug == "pr-agent"))
        assert agent is not None
        assert agent.enabled is False  # off until the user turns it on
        agent.enabled = True
        agent.model_override = model


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run_id = queue_analysis(session, h.services, pr).id
    run_analysis(h.services, run_id)
    return run_id


def _agent_run(h: Harness, run_id: int) -> AgentRun:
    with h.sessions() as session:
        row = session.scalar(
            select(AgentRun).where(AgentRun.run_id == run_id, AgentRun.agent_slug == "pr-agent")
        )
        assert row is not None
        return row


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)
    return Harness(tmp_path)


class TestInThePipeline:
    def test_disabled_by_default(self, h: Harness) -> None:
        run = _agent_run(h, _analyse(h))
        assert (run.status, run.selection_reason) == (
            AgentRunStatus.SKIPPED,
            "disabled in settings",
        )

    def test_runs_on_masked_reviewable_files_and_merges(self, h: Harness, tmp_path: Path) -> None:
        log_file = _with_fake(h, tmp_path)
        _enable(h)
        run_id = _analyse(h)
        run = _agent_run(h, run_id)
        assert (run.status, run.required, run.selected_by, run.selection_reason) == (
            AgentRunStatus.DONE,
            False,
            "rule",
            "runs on every PR when enabled",
        )
        log = json.loads(log_file.read_text(encoding="utf-8"))
        assert log["command"] == "review"
        # Only the reviewable files, at the head, with secrets masked; never the lock file.
        assert log["tree"] == ["api.py", "config.py"]
        assert "package-lock.json" not in log["diff"]
        assert "diff --git a/api.py b/api.py" in log["diff"]
        assert LEAKED_TOKEN not in log["diff"] + json.dumps(log["files"])
        assert "[REDACTED GitHub token]" in log["files"]["config.py"]
        # The key, and nothing else secret, reaches the subprocess.
        assert log["key"] == ANTHROPIC_KEY
        assert not [name for name in log["env"] if "GITHUB" in name.upper()]
        assert 'model = "anthropic/claude-sonnet-5-5"' in log["config"]
        assert "Report only problems a careful senior reviewer" in log["config"]

        with h.sessions() as session:
            call = session.scalar(select(LlmCall).where(LlmCall.purpose == "review:pr-agent"))
            assert call is not None
            assert (call.input_tokens, call.output_tokens, call.agent_run_id) == (2000, 500, run.id)
            assert call.cost_usd == pytest.approx(run.cost_usd)
            assert call.cost_usd > 0
            findings = {
                f.title: f for f in session.scalars(select(Finding).where(Finding.run_id == run_id))
            }
        # Merged with the specialists' finding about the same query.
        sql = findings[MERGED_SQL_TITLE]
        assert "pr-agent" in [s["agent"] for s in sql.sources]
        # Its other finding, with a heading guessed from the header and checked by the verifier.
        handling = findings["Missing Input Handling"]
        assert (handling.category, handling.anchor_status.value) == ("error_handling", "exact")
        assert handling.verification["status"] == "plausible"

    def test_model_override(self, h: Harness, tmp_path: Path) -> None:
        log_file = _with_fake(h, tmp_path)
        _enable(h, model="claude-opus-5-5")
        _analyse(h)
        log = json.loads(log_file.read_text(encoding="utf-8"))
        assert 'model = "anthropic/claude-opus-5-5"' in log["config"]

    @pytest.mark.parametrize(
        ("mode", "error"),
        [
            ("fail", "PR-Agent wrote no review (exit 1): ERROR | pr_agent | model call failed"),
            ("garbage", "PR-Agent's review file is not valid JSON"),
        ],
    )
    def test_failures_do_not_change_the_verdict(
        self, h: Harness, tmp_path: Path, mode: str, error: str
    ) -> None:
        _with_fake(h, tmp_path, mode)
        _enable(h)
        run_id = _analyse(h)
        run = _agent_run(h, run_id)
        assert run.status is AgentRunStatus.FAILED
        assert (run.error or "").startswith(error)
        with h.sessions() as session:
            done = session.get(AnalysisRun, run_id)
            assert done is not None
            assert "pr-agent" not in (done.verdict_reason or "")

    def test_not_installed(self, h: Harness) -> None:
        _enable(h)
        run = _agent_run(h, _analyse(h))
        assert (run.status, run.error) == (
            AgentRunStatus.FAILED,
            "PR-Agent is not installed: run `uv run assay pr-agent install`",
        )

    def test_no_api_key(self, h: Harness, tmp_path: Path) -> None:
        _with_fake(h, tmp_path)
        _enable(h)
        secrets.delete_secret(SecretRef(SecretKind.ANTHROPIC))
        run = _agent_run(h, _analyse(h))
        assert run.status is AgentRunStatus.FAILED
        assert "Anthropic API key" in (run.error or "")

    def test_try_its_extra_instructions_on_a_past_pr(self, h: Harness, tmp_path: Path) -> None:
        log_file = _with_fake(h, tmp_path, "empty")
        _enable(h)
        run_id = _analyse(h)
        assert _agent_run(h, run_id).status is AgentRunStatus.DONE
        with session_scope(h.sessions) as session:
            pr = session.scalar(select(PullRequest))
            assert pr is not None
            trial_id = start_trial(session, "pr-agent", pr.id, "Only report SQL problems.").id
        _with_fake(h, tmp_path, "ok")
        run_trial(h.services, trial_id)

        with h.sessions() as session:
            trial = session.get(AgentTrial, trial_id)
            assert trial is not None
            assert trial.status == "done"
            assert [i["title"] for i in trial.result["appeared"]] == [
                "SQL Injection",
                "Missing Input Handling",
            ]
            assert trial.cost_usd > 0
        log = json.loads((tmp_path / "pr-agent-ok.json").read_text(encoding="utf-8"))
        assert "Only report SQL problems." in log["config"]
        assert log_file.exists()
