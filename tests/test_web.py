from __future__ import annotations

from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from assay.db.models import DraftState
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.pipeline.analysis import stage_ingest
from assay.web.app import create_app
from assay.web.security import CONTENT_SECURITY_POLICY, SecurityConfig
from tests.fakes import FakePull
from tests.harness import Harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        '<!doctype html><meta name="assay-token" content="__ASSAY_TOKEN__"><div id="root"></div>',
        encoding="utf-8",
    )
    (root / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    return root


@pytest.fixture
def client(h: Harness, static_dir: Path) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    app = create_app(h.services, config, static_dir=static_dir)
    return TestClient(app, headers={"x-assay-token": TOKEN, "origin": ORIGIN})


def _drain_jobs(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


def _add_and_analyse(client: TestClient, h: Harness) -> int:
    response = client.post("/api/prs", json={"urls": [h.url]})
    assert response.status_code == 200
    pr_id = int(response.json()["added"][0]["pr_id"])
    _drain_jobs(h)
    return pr_id


class TestSecurity:
    def test_wrong_host_is_refused(self, client: TestClient) -> None:
        response = client.get("/api/prs", headers={"host": "evil.example.com"})
        assert response.status_code == 400
        assert client.get("/", headers={"host": "127.0.0.1.nip.io:8765"}).status_code == 400

    @pytest.mark.parametrize("token", [None, "wrong", ""])
    def test_token_required(self, h: Harness, static_dir: Path, token: str | None) -> None:
        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        headers = {"x-assay-token": token} if token is not None else {}
        bare = TestClient(create_app(h.services, config, static_dir=static_dir), headers=headers)
        assert bare.get("/api/prs").status_code == 401

    @pytest.mark.parametrize(
        "origin", [None, "https://evil.example.com", "http://testserver.evil.com"]
    )
    def test_state_change_needs_allowed_origin(
        self, h: Harness, client: TestClient, origin: str | None
    ) -> None:
        headers = {"x-assay-token": TOKEN}
        if origin is not None:
            headers["origin"] = origin
        client.headers.pop("origin")
        response = client.post("/api/prs", json={"urls": [h.url]}, headers=headers)
        assert response.status_code == 403
        assert client.get("/api/prs", headers=headers).json() == []

    def test_token_in_query_only_for_events(self, client: TestClient) -> None:
        client.headers.pop("x-assay-token")
        assert client.get(f"/api/prs?token={TOKEN}").status_code == 401

    def test_security_headers(self, client: TestClient) -> None:
        response = client.get("/api/prs")
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert "img-src 'self' data:" in CONTENT_SECURITY_POLICY
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["cache-control"] == "no-store"
        page = client.get("/")
        assert page.headers["content-security-policy"] == CONTENT_SECURITY_POLICY

    def test_for_port(self) -> None:
        config = SecurityConfig.for_port("t", 8765)
        assert config.allowed_hosts == frozenset({"127.0.0.1:8765", "localhost:8765"})
        assert "http://127.0.0.1:8765" in config.allowed_origins
        assert "http://127.0.0.1:5173" not in config.allowed_origins

    def test_dev_also_allows_the_dev_server_origin_only(self) -> None:
        config = SecurityConfig.for_port("t", 8765, dev=True)
        assert config.allowed_hosts == frozenset({"127.0.0.1:8765", "localhost:8765"})
        assert {"http://127.0.0.1:5173", "http://localhost:5173"} <= config.allowed_origins


class TestFrontend:
    def test_index_has_token_and_needs_no_token(self, client: TestClient) -> None:
        client.headers.pop("x-assay-token")
        page = client.get("/")
        assert page.status_code == 200
        assert f'content="{TOKEN}"' in page.text
        assert client.get("/prs/5").text == page.text

    def test_static_files_and_traversal(self, client: TestClient) -> None:
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert "outside" not in client.get("/../secret.txt").text
        assert "outside" not in client.get("/%2e%2e/secret.txt").text
        assert "__ASSAY_TOKEN__" not in client.get("/index.html").text

    def test_unknown_api_path_is_404(self, client: TestClient) -> None:
        assert client.get("/api/nope").status_code == 404

    def test_missing_build(self, h: Harness) -> None:
        config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
        bare = TestClient(create_app(h.services, config, static_dir=None))
        page = bare.get("/").text
        assert "frontend is not built" in page
        # The dev server reads the token from this page.
        assert f'<meta name="assay-token" content="{TOKEN}">' in page


class TestApi:
    def test_add_list_and_detail(self, client: TestClient, h: Harness) -> None:
        response = client.post("/api/prs", json={"urls": [h.url, "not a url"]})
        body = response.json()
        assert len(body["added"]) == 1
        assert body["errors"][0]["url"] == "not a url"
        listed = client.get("/api/prs").json()
        assert listed[0]["job"] == "analyse"
        assert listed[0]["run"]["status"] == "queued"

        _drain_jobs(h)
        pr_id = body["added"][0]["pr_id"]
        detail = client.get(f"/api/prs/{pr_id}").json()
        assert detail["pr"]["title"] == "Sortable orders"
        assert detail["pr"]["verdict"] == "needs_changes"
        assert detail["done_run"]["verdict_reason"]
        assert len(detail["findings"]) == 4
        headings = {item["slug"]: item for item in detail["headings"]}
        assert headings["security"]["state"] == "findings"
        assert headings["performance"]["state"] == "clean"
        assert headings["tests"]["state"] == "clean"
        assert headings["design"]["state"] == "not_checked"
        assert headings["design"]["reason"] == "'design' skipped: triage says design"
        agents = {a["slug"]: a for a in detail["agents"]}
        assert {"security", "correctness", "design", "secret-scan"} <= set(agents)
        assert (agents["database"]["name"], agents["database"]["selected_by"]) == (
            "Database and migrations",
            "rule",
        )
        assert agents["secret-scan"]["name"] == "Secret scan"
        assert agents["security"]["version"] == 1
        assert detail["merge"]["merged"] == 1
        assert detail["snapshot"]["head_sha"] == h.head_sha
        assert detail["explanation"]["why"] == "Lets clients sort the orders list."
        assert [w["path"] for w in detail["explanation"]["walkthrough"]] == [
            "config.py",
            "api.py",
            "package-lock.json",
        ]
        assert client.get("/api/prs/999").status_code == 404

    def test_add_validation(self, client: TestClient) -> None:
        assert client.post("/api/prs", json={"urls": []}).status_code == 422

    def test_diff_and_files(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        diff = client.get(f"/api/prs/{pr_id}/diff").json()
        assert {f["new_path"] for f in diff["files"]} == {
            "api.py",
            "config.py",
            "package-lock.json",
        }
        head = client.get(f"/api/prs/{pr_id}/file", params={"path": "api.py"}).json()
        assert head["lines"][5].strip().startswith("query =")
        assert head["language"] == "Python"
        base = client.get(
            f"/api/prs/{pr_id}/file", params={"path": "api.py", "side": "LEFT"}
        ).json()
        assert len(base["lines"]) == 5
        assert (
            client.get(
                f"/api/prs/{pr_id}/file", params={"path": "config.py", "side": "LEFT"}
            ).status_code
            == 404
        )
        assert (
            client.get(f"/api/prs/{pr_id}/file", params={"path": "../etc/passwd"}).status_code
            == 404
        )

    def test_files_before_analysis(self, client: TestClient, h: Harness) -> None:
        pr_id = client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]["pr_id"]
        assert client.get(f"/api/prs/{pr_id}/diff").status_code == 404
        assert client.get(f"/api/prs/{pr_id}/file", params={"path": "api.py"}).status_code == 404
        assert client.post(f"/api/prs/{pr_id}/review/generate").status_code == 409
        draft = {"path": "api.py", "start_line": 5, "end_line": 5, "body": "x"}
        assert client.post(f"/api/prs/{pr_id}/drafts", json=draft).status_code == 409

    def test_status_and_reanalyse(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        assert client.patch(f"/api/prs/{pr_id}", json={"my_status": "ignored"}).json() == {
            "my_status": "ignored",
            "priority": "normal",
            "due_on": None,
            "tags": [],
            "review_note": "",
        }
        assert client.patch(f"/api/prs/{pr_id}", json={"my_status": "posted"}).status_code == 422
        run = client.post(f"/api/prs/{pr_id}/analyse").json()
        assert run["run_id"] > 0

    def test_tags(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        assert client.get("/api/prs").json()[0]["tags"] == []
        assert client.get("/api/tags").json() == []

        set_tags = {"tags": ["Frontend", "  back   merge ", "frontend", ""]}
        assert client.patch(f"/api/prs/{pr_id}", json=set_tags).json()["tags"] == [
            "frontend",
            "back merge",
        ]
        assert client.get(f"/api/prs/{pr_id}").json()["pr"]["tags"] == ["frontend", "back merge"]
        assert client.get("/api/tags").json() == [
            {"tag": "back merge", "count": 1},
            {"tag": "frontend", "count": 1},
        ]
        # Other fields leave the tags alone; an empty list clears them.
        client.patch(f"/api/prs/{pr_id}", json={"priority": "high"})
        assert client.get("/api/prs").json()[0]["tags"] == ["frontend", "back merge"]
        assert client.patch(f"/api/prs/{pr_id}", json={"tags": []}).json()["tags"] == []
        assert client.get("/api/tags").json() == []

        too_long = {"tags": ["x" * 41]}
        assert client.patch(f"/api/prs/{pr_id}", json=too_long).status_code == 422
        too_many = {"tags": [f"t{i}" for i in range(11)]}
        refused = client.patch(f"/api/prs/{pr_id}", json=too_many)
        assert refused.status_code == 422
        assert "at most 10 tags" in refused.json()["detail"]

    def test_priority_and_due_date(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        listed = client.get("/api/prs").json()[0]
        assert (listed["priority"], listed["due_on"]) == ("normal", None)

        set_both = {"priority": "urgent", "due_on": "2026-11-22"}
        assert client.patch(f"/api/prs/{pr_id}", json=set_both).json() == {
            "my_status": "analysed",
            **set_both,
            "tags": [],
            "review_note": "",
        }
        # Fields left out stay as they are.
        client.patch(f"/api/prs/{pr_id}", json={"my_status": "in_review"})
        listed = client.get("/api/prs").json()[0]
        assert (listed["priority"], listed["due_on"]) == ("urgent", "2026-11-22")
        # null clears the date; a bad priority or date is refused.
        assert client.patch(f"/api/prs/{pr_id}", json={"due_on": None}).json()["due_on"] is None
        assert client.patch(f"/api/prs/{pr_id}", json={"priority": "asap"}).status_code == 422
        assert client.patch(f"/api/prs/{pr_id}", json={"due_on": "soon"}).status_code == 422

    def test_dismiss_finding(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        finding = client.get(f"/api/prs/{pr_id}").json()["findings"][0]
        assert client.post(
            f"/api/findings/{finding['id']}", json={"state": "dismissed"}
        ).json() == {"state": "dismissed", "reason": ""}
        assert client.post("/api/findings/999", json={"state": "open"}).status_code == 404

    def test_review_flow(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        assert client.post(f"/api/prs/{pr_id}/review/generate").json() == {"queued": True}
        _drain_jobs(h)
        detail = client.get(f"/api/prs/{pr_id}").json()
        drafts = detail["drafts"]
        assert len(drafts) == 5
        assert detail["pr"]["review_body"] == "Two problems to fix."

        first = next(d for d in drafts if d["start_line"] == 6)
        patched = client.patch(
            f"/api/drafts/{first['id']}", json={"body": "Edited.", "state": "selected"}
        )
        assert patched.json()["state"] == "selected"
        assert (
            client.patch(f"/api/drafts/{first['id']}", json={"clear_suggestion": True}).status_code
            == 200
        )
        assert client.patch("/api/drafts/999", json={"state": "selected"}).status_code == 404

        manual = client.post(
            f"/api/prs/{pr_id}/drafts",
            json={
                "path": "api.py",
                "side": "RIGHT",
                "start_line": 7,
                "end_line": 6,
                "body": "Manual.",
            },
        )
        assert manual.status_code == 200
        outside = {"path": "api.py", "start_line": 200, "end_line": 200, "body": "x"}
        assert client.post(f"/api/prs/{pr_id}/drafts", json=outside).status_code == 422

        assert client.put(
            f"/api/prs/{pr_id}/review-body", json={"body": "Overall fine."}
        ).json() == {"ok": True}

        preview = client.post(
            f"/api/prs/{pr_id}/review/preview", json={"event": "COMMENT", "body": "Overall fine."}
        )
        assert preview.status_code == 200
        plan = preview.json()
        assert plan["problems"] == []
        assert {c["line"] for c in plan["payload"]["comments"]} >= {7}
        manual_comment = next(c for c in plan["payload"]["comments"] if c["body"] == "Manual.")
        assert manual_comment["start_line"] == 6

        missing = client.post(f"/api/prs/{pr_id}/review/post", json={"event": "COMMENT"})
        assert missing.status_code == 422
        posted = client.post(
            f"/api/prs/{pr_id}/review/post",
            json={
                "event": "COMMENT",
                "body": "Overall fine.",
                "expected_plan": plan["fingerprint"],
            },
        )
        assert posted.status_code == 200
        assert posted.json()["github_review_id"] == 1000
        after = client.get(f"/api/prs/{pr_id}").json()
        assert after["pr"]["my_status"] == "posted"
        assert after["posted_reviews"][0]["comment_count"] == 2
        posted_states = {d["state"] for d in after["drafts"] if d["id"] in (first["id"],)}
        assert posted_states == {DraftState.POSTED.value}
        assert (
            client.patch(f"/api/drafts/{first['id']}", json={"state": "draft"}).status_code == 409
        )

    def test_post_blocked_and_github_errors(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        blocked = client.post(
            f"/api/prs/{pr_id}/review/post",
            json={"event": "COMMENT", "body": "", "expected_plan": "0" * 64},
        )
        assert blocked.status_code == 409
        assert "Nothing to post" in blocked.json()["detail"]["problems"][0]
        preview_blocked = client.post("/api/prs/999/review/preview", json={})
        assert preview_blocked.status_code == 409
        h.github.fail_next = [httpx2.Response(500)] * 3
        failed = client.post(
            f"/api/prs/{pr_id}/review/preview", json={"event": "COMMENT", "body": "x"}
        )
        assert failed.status_code == 502
        h.github.fail_next = [httpx2.Response(500)] * 3
        failed_post = client.post(
            f"/api/prs/{pr_id}/review/post",
            json={"event": "COMMENT", "body": "x", "expected_plan": "0" * 64},
        )
        assert failed_post.status_code == 502

    def test_risk_score_and_breakdown(self, client: TestClient, h: Harness) -> None:
        pr_id = _add_and_analyse(client, h)
        listed = client.get("/api/prs").json()[0]
        detail = client.get(f"/api/prs/{pr_id}").json()
        assert listed["risk_score"] == sum(part["points"] for part in detail["risk"])
        assert listed["risk_score"] > 0
        assert any("open finding" in part["reason"] for part in detail["risk"])

    def test_queue_positions(self, client: TestClient, h: Harness) -> None:
        h.github.add_pull(FakePull("acme", "shop", 2, head_sha=h.head_sha, base_sha=h.base_sha))
        client.post("/api/prs", json={"urls": [h.url, "acme/shop#2"]})
        positions = sorted(pr["queue_position"] for pr in client.get("/api/prs").json())
        assert positions == [1, 2]
        _drain_jobs(h)
        assert [pr["queue_position"] for pr in client.get("/api/prs").json()] == [None, None]

    def test_reanalysis_in_progress_does_not_swap_the_view(
        self, client: TestClient, h: Harness
    ) -> None:
        pr_id = _add_and_analyse(client, h)
        before = client.get(f"/api/prs/{pr_id}/diff").json()
        h.push_new_commit()
        run_id = client.post(f"/api/prs/{pr_id}/analyse").json()["run_id"]
        stage_ingest(h.services, run_id)  # a new snapshot exists; the run is not finished
        assert client.get(f"/api/prs/{pr_id}/diff").json()["head_sha"] == before["head_sha"]
        detail = client.get(f"/api/prs/{pr_id}").json()
        assert detail["snapshot"]["head_sha"] == before["head_sha"]
        assert detail["pr"]["run"]["status"] == "queued"

    def test_session_and_events(self, client: TestClient, h: Harness) -> None:
        version = client.get("/api/session").json()["version"]
        h.services.events.bump()
        client.headers.pop("x-assay-token")
        with client.stream("GET", f"/api/events?token={TOKEN}&since={version}") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            line = next(line for line in response.iter_lines() if line)
        assert line == f'data: {{"version": {version + 1}}}'

    def test_events_end_when_the_server_shuts_down(self, client: TestClient, h: Harness) -> None:
        h.services.events.close()
        client.headers.pop("x-assay-token")
        with client.stream("GET", f"/api/events?token={TOKEN}&since=0") as response:
            assert response.status_code == 200
            assert list(response.iter_lines()) == []
