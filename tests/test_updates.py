from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from assay.app_settings import save_updates_settings, updates_settings
from assay.db.engine import session_scope
from assay.db.models import Job, JobStatus, MyStatus, PullRequest
from assay.git.mirror import parse_range_diff
from assay.github.rest import CACHE_HIT_HEADER, EtagCache, GitHubRest
from assay.github.urls import parse_pr_ref
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline import analysis as analysis_module
from assay.pipeline.analysis import ANALYSE_JOB, get_or_create_pr, queue_analysis, run_analysis
from assay.services import Services
from assay.updates import (
    CHECK_JOB,
    UpdatePoller,
    changed_paths,
    check_pr,
    check_updates,
    prs_to_check,
    queue_check,
)
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.fakes import API
from tests.harness import HEAD_API, NUMBER, READ_TOKEN, Harness

TOKEN = "t" * 43
ORIGIN = "http://127.0.0.1:8765"  # the app's own origin


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    harness = Harness(tmp_path)
    cache = EtagCache()
    harness.services.github = lambda _owner: GitHubRest(
        READ_TOKEN, http=harness.github.client(), etags=cache
    )
    return harness


def _add(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        return get_or_create_pr(session, h.services, parse_pr_ref(h.url)).id


def _analyse(h: Harness) -> int:
    with session_scope(h.sessions) as session:
        pr = get_or_create_pr(session, h.services, parse_pr_ref(h.url))
        run = queue_analysis(session, h.services, pr)
        pr_id, run_id = pr.id, run.id
    run_analysis(h.services, run_id)
    with session_scope(h.sessions) as session:  # ran directly, so its job is not left waiting
        session.execute(update(Job).where(Job.type == ANALYSE_JOB).values(status=JobStatus.DONE))
    return pr_id


def _pr(h: Harness, pr_id: int) -> PullRequest:
    with h.sessions() as session:
        pr = session.get(PullRequest, pr_id)
        assert pr is not None
        session.expunge(pr)
        return pr


def _publish(h: Harness, sha: str) -> None:
    h.remote.git("update-ref", f"refs/pull/{NUMBER}/head", sha)
    h.pull.head_sha = sha


def _force_push(h: Harness) -> str:
    """Rewrite the PR as one new commit on the base: the old head is no longer an ancestor."""
    h.remote.checkout("feature")
    h.remote.git("reset", "--quiet", "--hard", h.base_sha)
    h.remote.write("api.py", HEAD_API + "\n# squashed\n")
    sha = h.remote.commit("feature, squashed")
    h.remote.checkout("main")
    _publish(h, sha)
    return sha


# --- conditional requests -------------------------------------------------------------------


class TestEtags:
    def _rest(self, h: Harness, cache: EtagCache | None, token: str = READ_TOKEN) -> GitHubRest:
        return GitHubRest(token, http=h.github.client(), etags=cache)

    def test_second_read_is_conditional_and_served_from_cache(self, h: Harness) -> None:
        cache = EtagCache()
        path = f"/repos/acme/shop/pulls/{NUMBER}"
        first = self._rest(h, cache).request("GET", path)
        second = self._rest(h, cache).request("GET", path)
        assert second.json() == first.json()
        assert second.headers[CACHE_HIT_HEADER] == "hit"
        assert h.github.not_modified == 1
        assert cache.hits == 1
        assert len(cache) == 1

    def test_a_change_is_fetched_again(self, h: Harness) -> None:
        cache = EtagCache()
        path = f"/repos/acme/shop/pulls/{NUMBER}"
        self._rest(h, cache).get_json(path)
        h.pull.title = "Renamed"
        assert self._rest(h, cache).get_json(path)["title"] == "Renamed"
        assert h.github.not_modified == 0

    def test_entries_are_per_token(self, h: Harness) -> None:
        cache = EtagCache()
        path = f"/repos/acme/shop/pulls/{NUMBER}"
        self._rest(h, cache).get_json(path)
        self._rest(h, cache, token="other-token").get_json(path)
        assert h.github.not_modified == 0
        assert len(cache) == 2

    def test_without_a_cache_no_condition_is_sent(self, h: Harness) -> None:
        seen: list[str | None] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request.headers.get("if-none-match"))
            return h.github.handle(request)

        rest = GitHubRest(READ_TOKEN, http=httpx2.Client(transport=httpx2.MockTransport(handler)))
        rest.get_json(f"/repos/acme/shop/pulls/{NUMBER}")
        rest.get_json(f"/repos/acme/shop/pulls/{NUMBER}")
        assert seen == [None, None]

    def test_writes_are_never_cached(self) -> None:
        cache = EtagCache()

        def handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json={"id": 1}, headers={"etag": '"x"'})

        rest = GitHubRest(
            READ_TOKEN,
            http=httpx2.Client(transport=httpx2.MockTransport(handler)),
            etags=cache,
            writable=True,
        )
        rest.request("POST", "/repos/acme/shop/pulls/1/reviews", json={})
        assert len(cache) == 0

    def test_pages_keep_their_links_when_cached(self, h: Harness) -> None:
        h.github.page_size = 1
        h.pull.comments = [
            {"id": i, "user": {"login": "bob"}, "path": "api.py", "body": f"c{i}"} for i in (1, 2)
        ]
        cache = EtagCache()
        path = f"/repos/acme/shop/pulls/{NUMBER}/comments"
        first = [c["id"] for c in self._rest(h, cache).paginate(path)]
        second = [c["id"] for c in self._rest(h, cache).paginate(path)]
        assert first == second == [1, 2]
        assert h.github.not_modified == 2

    def test_least_recently_used_entries_are_dropped(self) -> None:
        cache = EtagCache(max_entries=2)

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json={}, headers={"etag": f'"{request.url.path}"'})

        rest = GitHubRest(
            READ_TOKEN, http=httpx2.Client(transport=httpx2.MockTransport(handler)), etags=cache
        )
        for path in ("/a", "/b", "/c"):
            rest.get_json(path)
        assert len(cache) == 2
        assert cache.get((rest._token_key, f"{API}/a?")) is None
        assert cache.get((rest._token_key, f"{API}/c?")) is not None


# --- comparing versions ---------------------------------------------------------------------


def _file(path: str, lines: list[list[Any]], **extra: Any) -> dict[str, Any]:
    return {
        "old_path": path,
        "new_path": path,
        "status": "modified",
        "binary": False,
        "old_mode": None,
        "new_mode": None,
        "new_blob": None,
        "hunks": [{"lines": lines}],
        **extra,
    }


class TestChangedPaths:
    def test_context_and_line_numbers_do_not_count(self) -> None:
        old = [_file("a.py", [["context", "x", 1, 1], ["add", "y", None, 2]])]
        new = [_file("a.py", [["context", "moved", 9, 9], ["add", "y", None, 10]])]
        assert changed_paths(old, new) == []

    def test_changed_added_and_dropped_files(self) -> None:
        old = [_file("a.py", [["add", "y", None, 1]]), _file("gone.py", [["add", "z", None, 1]])]
        new = [_file("a.py", [["add", "y2", None, 1]]), _file("new.py", [["add", "n", None, 1]])]
        assert changed_paths(old, new) == ["a.py", "new.py", "gone.py"]

    def test_binary_files_compare_by_blob(self) -> None:
        old = [_file("logo.png", [], binary=True, new_blob="1" * 40)]
        same = [_file("logo.png", [], binary=True, new_blob="1" * 40)]
        other = [_file("logo.png", [], binary=True, new_blob="2" * 40)]
        assert changed_paths(old, same) == []
        assert changed_paths(old, other) == ["logo.png"]


RANGE_DIFF = """\
1:  1111111 = 1:  aaaaaaa First
2:  2222222 ! 2:  bbbbbbb Second
    @@ api.py
    - 1:  3333333 = 1:  ccccccc not a pair, indented four
-:  ------- > 3:  ddddddd Added later
3:  4444444 < -:  ------- Dropped
"""


class TestRangeDiff:
    def test_parse(self) -> None:
        result = parse_range_diff(RANGE_DIFF)
        assert result.counts == {"unchanged": 1, "changed": 1, "removed": 1, "added": 1}
        assert result.pairs == [
            ("unchanged", "First"),
            ("changed", "Second"),
            ("added", "Added later"),
            ("removed", "Dropped"),
        ]


# --- checking a PR --------------------------------------------------------------------------


class TestCheckPr:
    def test_a_pr_not_yet_analysed_records_the_head_only(self, h: Harness) -> None:
        pr_id = _add(h)
        assert check_pr(h.services, pr_id) == "updated"  # the title arrived
        pr = _pr(h, pr_id)
        assert pr.remote_head_sha == h.head_sha
        assert pr.checked_at is not None
        assert pr.update_info is None
        assert check_pr(h.services, pr_id) == "not_analysed"

    def test_nothing_new_leaves_the_dashboard_order_alone(self, h: Harness) -> None:
        pr_id = _analyse(h)
        before = _pr(h, pr_id).updated_at
        assert check_pr(h.services, pr_id) == "unchanged"
        pr = _pr(h, pr_id)
        assert pr.updated_at == before
        assert pr.checked_at is not None
        assert pr.update_info is None
        assert h.github.not_modified >= 1  # ingest read the PR; the check got a 304

    def test_new_commits(self, h: Harness) -> None:
        pr_id = _analyse(h)
        version = h.services.events.version
        new_head = h.push_new_commit()
        assert check_pr(h.services, pr_id) == "updated"
        info = _pr(h, pr_id).update_info
        assert info is not None
        assert info["kind"] == "new_commits"
        assert info["from_head"] == h.head_sha
        assert info["to_head"] == new_head
        assert [c["subject"] for c in info["commits"]] == ["more"]
        assert info["files"] == ["api.py"]
        assert info["file_count"] == 1
        assert info["base_moved"] is False
        assert info["range_diff"] is None
        assert _pr(h, pr_id).remote_head_sha == new_head
        assert _pr(h, pr_id).head_sha == h.head_sha  # still the analysed head
        assert h.services.events.version > version
        # Known already: nothing is fetched or recomputed.
        assert check_pr(h.services, pr_id) == "unchanged"
        assert _pr(h, pr_id).update_info == info

    def test_force_push_pairs_the_commits(self, h: Harness) -> None:
        pr_id = _analyse(h)
        new_head = _force_push(h)
        check_pr(h.services, pr_id)
        info = _pr(h, pr_id).update_info
        assert info is not None
        assert info["kind"] == "force_push"
        assert info["to_head"] == new_head
        assert [c["subject"] for c in info["commits"]] == ["feature, squashed"]
        assert "api.py" in info["files"]
        # The old "feature" commit and the new squashed one differ, so git pairs them as changed
        # or lists one removed and one added, depending on how similar it finds them.
        counts = info["range_diff"]["counts"]
        assert counts["unchanged"] == 0
        assert counts["changed"] + counts["added"] >= 1
        assert info["range_diff"]["text"]
        assert info["range_diff"]["truncated"] is False

    def test_base_merged_in_does_not_count_base_files(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.remote.write("other.py", "x = 1\n")
        h.pull.base_sha = h.remote.commit("on main")
        h.remote.checkout("feature")
        h.remote.git("merge", "--quiet", "--no-edit", "main")
        merged = h.remote.git("rev-parse", "HEAD")
        h.remote.checkout("main")
        _publish(h, merged)
        check_pr(h.services, pr_id)
        info = _pr(h, pr_id).update_info
        assert info is not None
        assert info["kind"] == "new_commits"
        assert info["base_moved"] is True
        assert info["files"] == []

    def test_base_moving_alone_is_not_a_change(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.remote.write("other.py", "x = 1\n")
        h.pull.base_sha = h.remote.commit("on main")
        assert check_pr(h.services, pr_id) == "unchanged"
        assert _pr(h, pr_id).update_info is None

    def test_retargeted(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.remote.git("branch", "release")
        h.pull.base_ref = "release"
        check_pr(h.services, pr_id)
        info = _pr(h, pr_id).update_info
        assert info is not None
        assert info["kind"] == "retargeted"
        assert (info["from_base_ref"], info["to_base_ref"]) == ("main", "release")
        assert info["files"] == []

    def test_pushed_back_to_the_analysed_head_clears_the_change(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.push_new_commit()
        check_pr(h.services, pr_id)
        _publish(h, h.head_sha)
        assert check_pr(h.services, pr_id) == "updated"
        assert _pr(h, pr_id).update_info is None

    def test_merged_pr_state_is_recorded(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.pull.merged = True
        assert check_pr(h.services, pr_id) == "updated"
        assert _pr(h, pr_id).state == "merged"
        with h.sessions() as session:
            assert prs_to_check(session) == []

    def test_re_analysis_makes_the_new_head_the_baseline(self, h: Harness) -> None:
        pr_id = _analyse(h)
        new_head = h.push_new_commit()
        check_pr(h.services, pr_id)
        _analyse(h)
        pr = _pr(h, pr_id)
        assert pr.update_info is None
        assert pr.head_sha == pr.remote_head_sha == new_head
        with h.sessions() as session:
            assert session.scalar(select(Job).where(Job.type == CHECK_JOB)) is None

    def test_a_push_during_analysis_queues_a_check(
        self, h: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        verdict = analysis_module._STAGE_FUNCTIONS["verdict"]

        def push_then_verdict(services: Services, run_id: int) -> None:
            # The poller saw a new head while the specialists were running.
            with session_scope(h.sessions) as session:
                pr = session.scalars(select(PullRequest)).one()
                pr.remote_head_sha = "f" * 40
            verdict(services, run_id)

        monkeypatch.setitem(analysis_module._STAGE_FUNCTIONS, "verdict", push_then_verdict)
        pr_id = _analyse(h)
        with h.sessions() as session:
            job = session.scalar(select(Job).where(Job.type == CHECK_JOB))
            assert job is not None
            assert job.payload == {"pr_ids": [pr_id]}


class TestCheckUpdates:
    def test_failures_are_recorded_per_pr(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.github.pulls.clear()
        before = _pr(h, pr_id).updated_at
        assert check_updates(h.services) == {"failed": 1}
        pr = _pr(h, pr_id)
        assert pr.check_error is not None
        assert "404" in pr.check_error
        assert pr.updated_at == before
        # A later good check clears it.
        h.github.add_pull(h.pull)
        assert check_updates(h.services, [pr_id]) == {"unchanged": 1}
        assert _pr(h, pr_id).check_error is None

    def test_ignored_and_closed_prs_are_not_polled(self, h: Harness) -> None:
        pr_id = _analyse(h)
        with h.sessions() as session:
            assert prs_to_check(session) == [pr_id]
        with session_scope(h.sessions) as session:
            session.get(PullRequest, pr_id).my_status = MyStatus.IGNORED  # type: ignore[union-attr]
        with h.sessions() as session:
            assert prs_to_check(session) == []

    def test_queue_check_reuses_a_waiting_job(self, h: Harness) -> None:
        pr_id = _add(h)
        with session_scope(h.sessions) as session:
            one = queue_check(session, [pr_id]).id
            assert queue_check(session, [pr_id]).id == one
            everything = queue_check(session).id
            assert everything != one
            # A check of everything already waiting covers a single PR too.
            assert queue_check(session, [pr_id + 1]).id in (one, everything)

    def test_runs_as_a_job(self, h: Harness) -> None:
        pr_id = _analyse(h)
        h.push_new_commit()
        with session_scope(h.sessions) as session:
            queue_check(session, [pr_id])
        claimed = claim_next(h.services)
        assert claimed is not None
        assert claimed[1] == CHECK_JOB
        run_job(h.services, DEFAULT_HANDLERS, *claimed)
        with h.sessions() as session:
            job = session.get(Job, claimed[0])
            assert job is not None
            assert job.status is JobStatus.DONE
        assert _pr(h, pr_id).update_info is not None


class TestPoller:
    def test_checks_at_the_interval(self, h: Harness) -> None:
        now = [1000.0]
        woken: list[int] = []
        poller = UpdatePoller(h.services, lambda: woken.append(1), clock=lambda: now[0])
        assert poller.tick() is True
        assert poller.tick() is False
        now[0] += 5 * 60 - 1
        assert poller.tick() is False
        with h.sessions() as session:  # the first job has not run: no second one queued
            assert len(session.scalars(select(Job)).all()) == 1
        now[0] += 1
        with session_scope(h.sessions) as session:
            for job in session.scalars(select(Job)):
                job.status = JobStatus.DONE
        assert poller.tick() is True
        assert len(woken) == 2

    def test_zero_turns_it_off(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            save_updates_settings(session, 0)
        poller = UpdatePoller(h.services, lambda: None)
        assert poller.tick() is False

    def test_thread_starts_and_stops(self, h: Harness) -> None:
        woken: list[int] = []
        poller = UpdatePoller(h.services, lambda: woken.append(1), tick_seconds=0.01)
        poller.start()
        poller.stop()
        assert woken == [1]
        with h.sessions() as session:
            assert session.scalar(select(Job).where(Job.type == CHECK_JOB)) is not None

    def test_a_failing_tick_does_not_stop_the_thread(
        self, h: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[int] = []
        poller = UpdatePoller(h.services, lambda: None, tick_seconds=0.01)

        def broken() -> bool:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("database is locked")
            poller._stop.set()
            return False

        monkeypatch.setattr(poller, "tick", broken)
        poller.start()
        assert poller._thread is not None
        poller._thread.join(5)
        poller.stop()
        assert len(calls) == 2


# --- settings and HTTP ----------------------------------------------------------------------


class TestSettings:
    def test_defaults_and_limits(self, h: Harness) -> None:
        with session_scope(h.sessions) as session:
            assert updates_settings(session).poll_minutes == 5
            save_updates_settings(session, 15)
            assert updates_settings(session).poll_minutes == 15
            save_updates_settings(session, 30)
            assert updates_settings(session).poll_minutes == 30


@pytest.fixture
def client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=None)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


class TestApi:
    def test_check_now(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(h)
        response = client.post(f"/api/prs/{pr_id}/check")
        assert response.status_code == 200
        everything = client.post("/api/prs/check")
        assert everything.status_code == 200
        assert everything.json()["job_id"] != response.json()["job_id"]
        assert client.post("/api/prs/999/check").status_code == 404

    def test_change_in_list_and_detail(self, client: TestClient, h: Harness) -> None:
        pr_id = _analyse(h)
        listed = client.get("/api/prs").json()[0]
        assert listed["update"] is None
        assert listed["check_error"] is None
        h.push_new_commit()
        check_pr(h.services, pr_id)
        listed = client.get("/api/prs").json()[0]
        assert listed["update"]["kind"] == "new_commits"
        assert listed["update"]["commit_count"] == 1
        assert listed["update"]["file_count"] == 1
        assert "commits" not in listed["update"]
        assert datetime.fromisoformat(listed["checked_at"]) <= datetime.now(UTC)
        detail = client.get(f"/api/prs/{pr_id}").json()["pr"]["update"]
        assert [c["subject"] for c in detail["commits"]] == ["more"]
        assert detail["files"] == ["api.py"]
        assert detail["range_diff"] is None

    def test_poll_setting(self, client: TestClient) -> None:
        assert client.get("/api/settings/updates").json() == {"poll_minutes": 5}
        saved = client.put("/api/settings/updates", json={"poll_minutes": 15})
        assert saved.json() == {"poll_minutes": 15}
        assert client.get("/api/settings/updates").json() == {"poll_minutes": 15}
        refused = client.put("/api/settings/updates", json={"poll_minutes": -1})
        assert refused.status_code == 422
        assert "0 turns checks off" in refused.json()["detail"]
