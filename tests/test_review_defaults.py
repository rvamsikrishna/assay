"""Review defaults (Settings > Reviews): how every repository is reviewed unless it chooses
otherwise. A repository's own choice wins; "default" puts it back on the default."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assay.app_settings import (
    CHECKLISTS_KEY,
    TEST_FILES_KEY,
    checklists_enabled,
    repo_strictness,
    review_effort,
    review_instructions,
    reviews_test_files,
    save_review_defaults,
)
from assay.db.engine import session_scope
from assay.db.models import AppSetting, Repo
from assay.github.urls import parse_pr_ref
from assay.pipeline.analysis import get_or_create_pr, queue_analysis, run_analysis
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import Harness


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def client(h: Harness) -> TestClient:
    config = SecurityConfig("t", frozenset({"testserver"}), frozenset({"http://testserver"}))
    return TestClient(
        create_app(h.services, config),
        headers={"x-assay-token": "t", "origin": "http://testserver"},
    )


def _repo_id(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        return get_or_create_pr(session, h.services, parse_pr_ref(h.url)).repo_id


def _repo(client: TestClient, repo_id: int) -> dict[str, Any]:
    body: dict[str, Any] = client.get(f"/api/repos/{repo_id}").json()
    return body


class TestDefaults:
    def test_the_defaults_start_as_before(self, client: TestClient, h: Harness) -> None:
        defaults = client.get("/api/settings/review-defaults").json()
        assert {k: defaults[k] for k in ("strictness", "effort", "checklists", "test_files")} == {
            "strictness": "strict",
            # The configured effort, until a default is chosen.
            "effort": h.services.settings.default_repo_effort,
            "checklists": True,
            "test_files": False,
        }
        assert defaults["instructions"] == ""
        assert [level["name"] for level in defaults["effort_levels"]] == [
            "low",
            "medium",
            "high",
            "auto",
        ]

    def test_a_repository_follows_the_defaults_until_it_chooses(
        self, client: TestClient, h: Harness
    ) -> None:
        repo_id = _repo_id(h)
        saved = client.put(
            "/api/settings/review-defaults",
            json={"strictness": "relaxed", "effort": "auto", "checklists": False},
        ).json()
        assert (saved["strictness"], saved["effort"], saved["checklists"]) == (
            "relaxed",
            "auto",
            False,
        )
        repo = _repo(client, repo_id)
        settings = (repo["strictness"], repo["effort"], repo["checklists"])
        assert settings == ("relaxed", "auto", False)
        assert repo["own"] == {
            "strictness": None,
            "effort": None,
            "checklists": None,
            "test_files": None,
        }
        # The repository's own choice wins over the default ...
        client.put(
            f"/api/repos/{repo_id}",
            json={
                "strictness": "standard",
                "effort": "high",
                "checklists": True,
                "test_files": True,
            },
        )
        repo = _repo(client, repo_id)
        assert (repo["strictness"], repo["effort"], repo["checklists"], repo["test_files"]) == (
            "standard",
            "high",
            True,
            True,
        )
        assert repo["own"] == {
            "strictness": "standard",
            "effort": "high",
            "checklists": True,
            "test_files": True,
        }
        # ... and changing the default leaves it alone.
        client.put("/api/settings/review-defaults", json={"effort": "low"})
        assert _repo(client, repo_id)["effort"] == "high"
        # "default" puts each setting back on the default.
        back = client.put(
            f"/api/repos/{repo_id}",
            json={
                "strictness": "default",
                "effort": "default",
                "checklists": "default",
                "test_files": "default",
            },
        ).json()
        assert (back["strictness"], back["effort"], back["checklists"], back["test_files"]) == (
            "relaxed",
            "low",
            False,
            False,
        )
        assert set(back["own"].values()) == {None}

    def test_unknown_values_are_refused(self, client: TestClient, h: Harness) -> None:
        bad = client.put("/api/settings/review-defaults", json={"strictness": "harsh"})
        assert (bad.status_code, bad.json()["detail"]) == (422, "unknown strictness 'harsh'")
        bad = client.put("/api/settings/review-defaults", json={"effort": "max"})
        assert bad.status_code == 422
        bad = client.put(f"/api/repos/{_repo_id(h)}", json={"effort": "max"})
        assert bad.status_code == 422

    def test_choices_saved_by_older_versions_still_count(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            session.add(AppSetting(key=CHECKLISTS_KEY, value={"off_repos": [repo_id]}))
            session.add(AppSetting(key=TEST_FILES_KEY, value={"on_repos": [repo_id]}))
        with session_scope(h.sessions) as session:
            save_review_defaults(session, checklists=True, test_files=False)
            assert checklists_enabled(session, repo_id) is False
            assert reviews_test_files(session, repo_id) is True
            # Another repository follows the defaults.
            assert checklists_enabled(session, repo_id + 1) is True
            assert reviews_test_files(session, repo_id + 1) is False

    def test_the_configured_effort_applies_until_a_default_is_chosen(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            assert review_effort(session, repo_id, "high") == "high"
            save_review_defaults(session, effort="low")
            assert review_effort(session, repo_id, "high") == "low"

    def test_strictness_left_unset_follows_the_default(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            repo = session.get(Repo, repo_id)
            assert repo is not None
            assert repo.strictness is None
            save_review_defaults(session, strictness="standard")
            assert repo_strictness(session, repo) == "standard"


class TestInstructions:
    def test_default_instructions_come_before_the_repository_s_own(self, h: Harness) -> None:
        repo_id = _repo_id(h)
        with session_scope(h.sessions) as session:
            repo = session.get(Repo, repo_id)
            assert repo is not None
            assert review_instructions(session, repo) == ""
            save_review_defaults(session, instructions="Flag raw SQL.")
            assert review_instructions(session, repo) == "Flag raw SQL."
            repo.instructions = "Public API changes need a changelog entry."
            assert review_instructions(session, repo) == (
                "For every repository:\nFlag raw SQL.\n\n"
                "For this repository:\nPublic API changes need a changelog entry."
            )

    def test_reviewers_read_both(self, client: TestClient, h: Harness) -> None:
        repo_id = _repo_id(h)
        client.put("/api/settings/review-defaults", json={"instructions": "Flag raw SQL."})
        client.put(f"/api/repos/{repo_id}", json={"instructions": "Keep handlers thin."})
        # The repository page keeps its own instructions apart from the default ones.
        repo = _repo(client, repo_id)
        assert (repo["instructions"], repo["defaults"]["instructions"]) == (
            "Keep handlers thin.",
            "Flag raw SQL.",
        )
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            run_id = queue_analysis(session, h.services, pr, full=True).id
        run_analysis(h.services, run_id)
        pack: str = h.agent_requests()["security"]["system"][0]["text"]
        assert "For every repository:\nFlag raw SQL." in pack
        assert "For this repository:\nKeep handlers thin." in pack
