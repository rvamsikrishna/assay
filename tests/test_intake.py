from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.app_settings import (
    MAX_INTAKE_REPOS,
    SettingsError,
    intake_settings,
    intake_status,
    save_intake_settings,
)
from assay.db.engine import session_scope
from assay.db.models import AnalysisRun, Job, JobStatus, MyStatus, PullRequest
from assay.github.rest import GitHubRest
from assay.github.urls import parse_pr_ref
from assay.intake import MAX_NEW_PER_CHECK, QUERY, take_in
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.analysis import ANALYSE_JOB, get_or_create_pr
from assay.secrets import SecretMissingError
from assay.updates import CHECK_JOB, queue_check
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.harness import NUMBER, OWNER, READ_TOKEN, REPO, Harness

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"


def item(
    owner: str = OWNER, repo: str = REPO, number: int = NUMBER, **extra: Any
) -> dict[str, Any]:
    """A search result for a PR, as GET /search/issues returns it."""
    return {
        "number": number,
        "html_url": f"https://github.com/{owner}/{repo}/pull/{number}",
        "repository_url": f"https://api.github.com/repos/{owner}/{repo}",
        "title": f"Change {number}",
        "user": {"login": "alice"},
        "draft": False,
        "pull_request": {"url": "..."},
        **extra,
    }


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _turn_on(h: Harness, repos: list[str] | None = None) -> None:
    with session_scope(h.sessions) as session:
        save_intake_settings(session, True, repos or [])


def _prs(h: Harness) -> list[tuple[str, int, bool]]:
    """(repo, number, taken in automatically) for every PR the app knows."""
    with h.sessions() as session:
        return [
            (pr.repo.full_name, pr.number, pr.intake_at is not None)
            for pr in session.scalars(select(PullRequest).order_by(PullRequest.id))
        ]


def _queued_runs(h: Harness) -> int:
    with h.sessions() as session:
        return len(session.scalars(select(Job).where(Job.type == ANALYSE_JOB)).all())


class TestTakeIn:
    def test_off_by_default_and_asks_github_nothing(self, h: Harness) -> None:
        h.github.review_requests = [item()]
        assert take_in(h.services) is None
        assert h.github.searches == []
        assert _prs(h) == []

    def test_adds_new_requests_and_queues_an_analysis(self, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = [item()]
        status = take_in(h.services)
        assert status is not None
        assert h.github.searches == [QUERY]
        assert _prs(h) == [(f"{OWNER}/{REPO}", NUMBER, True)]
        assert [(a["repo"], a["number"]) for a in status["added"]] == [(f"{OWNER}/{REPO}", NUMBER)]
        with h.sessions() as session:
            pr = session.scalars(select(PullRequest)).one()
            assert (pr.title, pr.author) == (f"Change {NUMBER}", "alice")
            run = session.scalars(select(AnalysisRun)).one()
            # The analysis follows the spending limits like any other.
            assert run.config["cost_cap"] > 0
            assert run.config["ask_above"] >= 0
            assert intake_status(session) == status
        assert _queued_runs(h) == 1

    def test_a_known_pr_is_left_alone(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
            pr.my_status = MyStatus.IGNORED  # set aside: stays set aside
        _turn_on(h)
        h.github.review_requests = [item()]
        status = take_in(h.services)
        assert status is not None
        assert status["added"] == []
        assert status["skipped"] == {"known": 1}
        assert _queued_runs(h) == 0
        assert _prs(h) == [(f"{OWNER}/{REPO}", NUMBER, False)]

    def test_taking_in_twice_adds_once(self, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = [item()]
        take_in(h.services)
        again = take_in(h.services)
        assert again is not None
        assert again["added"] == []
        assert _queued_runs(h) == 1

    def test_skips_drafts_other_repos_and_owners_without_a_token(self, h: Harness) -> None:
        _turn_on(h, [f"{OWNER}/{REPO}"])
        h.github.review_requests = [
            item(number=2, draft=True),
            item(repo="warehouse", number=3),
            item(owner="stranger", repo="lib", number=4),
            item(number=5),
        ]
        status = take_in(h.services)
        assert status is not None
        assert status["skipped"] == {"draft": 1, "not_listed": 1, "no_token": 1}
        assert _prs(h) == [(f"{OWNER}/{REPO}", 5, True)]

    def test_takes_in_a_few_per_check(self, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = [item(number=n) for n in range(10, 10 + MAX_NEW_PER_CHECK + 2)]
        first = take_in(h.services)
        assert first is not None
        assert len(first["added"]) == MAX_NEW_PER_CHECK
        assert first["skipped"] == {"later": 2}
        second = take_in(h.services)
        assert second is not None
        assert len(second["added"]) == 2
        assert len(_prs(h)) == MAX_NEW_PER_CHECK + 2

    def test_searches_with_each_owners_token_and_survives_one_failing(self, h: Harness) -> None:
        asked: list[str] = []

        def github(owner: str) -> GitHubRest:
            asked.append(owner)
            if owner == "broken":
                raise SecretMissingError("GitHub read token for broken is not set")
            return GitHubRest(READ_TOKEN, http=h.github.client())

        h.services.github = github
        h.services.github_owners = lambda: [OWNER.upper(), "broken"]
        _turn_on(h)
        h.github.review_requests = [item()]
        status = take_in(h.services)
        assert status is not None
        assert asked == [OWNER, "broken"]
        assert len(status["added"]) == 1
        assert status["errors"] == ["broken: GitHub read token for broken is not set"]

    def test_github_refusing_the_search_is_recorded(self, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = None
        status = take_in(h.services)
        assert status is not None
        assert status["found"] == 0
        assert len(status["errors"]) == 1
        assert status["errors"][0].startswith(f"{OWNER}: ")

    def test_without_any_token(self, h: Harness) -> None:
        h.services.github_owners = list
        _turn_on(h)
        status = take_in(h.services)
        assert status is not None
        assert status["errors"] == [
            "no GitHub read token is set up: run uv run assay secrets setup"
        ]

    def test_unparseable_items_are_ignored(self, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = [item(html_url="https://example.com/x", user=None)]
        status = take_in(h.services)
        assert status is not None
        assert status["found"] == 0


class TestCheckJob:
    def _run_check(self, h: Harness, pr_ids: list[int] | None) -> None:
        with session_scope(h.sessions) as session:
            queue_check(session, pr_ids)
        claimed = claim_next(h.services)
        assert claimed is not None
        assert claimed[1] == CHECK_JOB
        run_job(h.services, DEFAULT_HANDLERS, *claimed)
        with h.sessions() as session:
            job = session.get(Job, claimed[0])
            assert job is not None
            assert job.status is JobStatus.DONE, job.error

    def test_a_check_of_every_pr_takes_in(self, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = [item()]
        self._run_check(h, None)
        assert _prs(h) == [(f"{OWNER}/{REPO}", NUMBER, True)]

    def test_a_check_of_chosen_prs_does_not(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            pr_id = get_or_create_pr(session, h.services, parse_pr_ref(h.url)).id
        _turn_on(h)
        h.github.review_requests = [item(number=9)]
        self._run_check(h, [pr_id])
        assert h.github.searches == []


class TestSettings:
    def test_defaults(self, h: Harness) -> None:
        with h.sessions() as session:
            wanted = intake_settings(session)
            assert (wanted.enabled, wanted.repos) == (False, ())
            assert intake_status(session) is None

    def test_repositories_are_cleaned(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            saved = save_intake_settings(
                session,
                True,
                [" Acme/Shop ", "https://github.com/acme/warehouse/", "", "acme/shop"],
            )
            assert saved.repos == ("acme/shop", "acme/warehouse")
            assert intake_settings(session) == saved

    @pytest.mark.parametrize("repos", [["acme"], ["acme/shop/extra"], ["-bad/name"]])
    def test_rejects_what_is_not_owner_and_name(self, h: Harness, repos: list[str]) -> None:
        with session_scope(h.sessions) as session, pytest.raises(SettingsError, match="owner/name"):
            save_intake_settings(session, True, repos)

    def test_rejects_too_many(self, h: Harness) -> None:
        repos = [f"acme/r{n}" for n in range(MAX_INTAKE_REPOS + 1)]
        with session_scope(h.sessions) as session, pytest.raises(SettingsError, match="at most"):
            save_intake_settings(session, True, repos)


@pytest.fixture
def client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=None)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


class TestApi:
    def test_read_and_turn_on(self, client: TestClient, h: Harness) -> None:
        response = client.get("/api/settings/intake")
        assert response.status_code == 200
        assert response.json() == {"enabled": False, "repos": [], "owners": [OWNER], "status": None}

        saved = client.put("/api/settings/intake", json={"enabled": True, "repos": ["Acme/Shop"]})
        assert saved.status_code == 200
        assert saved.json()["enabled"] is True
        assert saved.json()["repos"] == ["acme/shop"]
        # Turning it on looks straight away.
        with h.sessions() as session:
            jobs = session.scalars(select(Job).where(Job.type == CHECK_JOB)).all()
            assert [job.payload for job in jobs] == [{}]

    def test_turning_off_queues_nothing(self, client: TestClient, h: Harness) -> None:
        assert client.put("/api/settings/intake", json={"enabled": False}).status_code == 200
        with h.sessions() as session:
            assert session.scalars(select(Job)).all() == []

    def test_rejects_a_bad_repository(self, client: TestClient) -> None:
        response = client.put("/api/settings/intake", json={"enabled": True, "repos": ["shop"]})
        assert response.status_code == 422
        assert "owner/name" in response.json()["detail"]

    def test_owners_unreadable(self, client: TestClient, h: Harness) -> None:
        def unreadable() -> list[str]:
            raise SecretMissingError("no credential store")

        h.services.github_owners = unreadable
        assert client.get("/api/settings/intake").json()["owners"] == []

    def test_dashboard_marks_taken_in_prs(self, client: TestClient, h: Harness) -> None:
        _turn_on(h)
        h.github.review_requests = [item()]
        take_in(h.services)
        [summary] = client.get("/api/prs").json()
        assert summary["intake_at"] is not None
