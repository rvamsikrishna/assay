from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assay.app_settings import model_choices
from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, AppSetting
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=None)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


class TestModels:
    def test_defaults(self, client: TestClient) -> None:
        shown = client.get("/api/settings/models").json()
        assert shown["roles"]["verifier"] == {
            "model": "claude-opus-5-5",
            "default": "claude-opus-5-5",
            "chosen": False,
        }
        assert set(shown["roles"]) == {
            "small",
            "specialist",
            "combined",
            "verifier",
            "advisor",
            "deep",
        }
        # Auto review effort's model for a risky PR's security and correctness.
        # The reviewers' model unless one is chosen: Opus measured no better on the bench.
        assert shown["roles"]["deep"]["default"] == "claude-sonnet-5-5"
        # No advisor unless one is chosen.
        assert shown["roles"]["advisor"] == {"model": "", "default": "", "chosen": False}
        assert "claude-sonnet-5-5" in shown["suggestions"]

    def test_a_chosen_verifier_is_used(self, client: TestClient, h: Harness) -> None:
        saved = client.put(
            "/api/settings/models", json={"models": {"verifier": " claude-sonnet-5-5 "}}
        ).json()
        assert saved["roles"]["verifier"] == {
            "model": "claude-sonnet-5-5",
            "default": "claude-opus-5-5",
            "chosen": True,
        }
        assert h.services.model("verifier") == "claude-sonnet-5-5"
        assert h.services.model("small") == "claude-haiku-5-5"

        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr).id
        run_analysis(h.services, run_id)
        with h.sessions() as session:
            config = session.get(AnalysisRun, run_id)
            assert config is not None
            # The run records the models it was started with.
            assert config.config["models"]["verifier"] == "claude-sonnet-5-5"
        verify_requests = [
            r
            for r in h.anthropic.requests
            if "tools" in r and r["system"][1]["text"].startswith("You check one finding")
        ]
        assert verify_requests
        assert {r["model"] for r in verify_requests} == {"claude-sonnet-5-5"}

        back = client.put("/api/settings/models", json={"models": {"verifier": ""}}).json()
        assert back["roles"]["verifier"]["model"] == "claude-opus-5-5"
        assert back["roles"]["verifier"]["chosen"] is False

    @pytest.mark.parametrize(
        ("models", "message"),
        [
            ({"verifier": "gpt-5"}, "is not a Claude model id"),
            ({"verifier": "claude-Opus 5"}, "is not a Claude model id"),
            ({"writer": "claude-sonnet-5-5"}, "unknown role"),
        ],
    )
    def test_refused(self, client: TestClient, models: dict[str, str], message: str) -> None:
        refused = client.put("/api/settings/models", json={"models": models})
        assert refused.status_code == 422
        assert message in refused.json()["detail"]

    def test_stored_junk_is_ignored(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            session.add(
                AppSetting(
                    key="models",
                    value={"verifier": "not a model", "small": 3, "other": "claude-x-1"},
                )
            )
        with h.sessions() as session:
            assert model_choices(session) == {}
        assert h.services.model("verifier") == "claude-opus-5-5"
