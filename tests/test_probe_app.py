"""Phase 5 steps 3 and 4: probes in the app, their jobs and API, and the model's suggestions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.app_settings import save_probing_backend
from assay.chat.tools import RepoTarget
from assay.db.engine import session_scope
from assay.db.models import Job, ProbeRun, ProbeTarget
from assay.git.mirror import Mirror, MirrorError
from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job
from assay.probe.planner import _other_callers, case_fields, stub_fields
from assay.probe.plugins import Availability, EnvSpec, ProbeRegistry, SandboxError
from assay.probe.python_adapter import PythonAdapter
from assay.probe.service import OFF_MESSAGE, queue_reruns
from assay.probe.ts_adapter import TypeScriptAdapter
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.gitutil import WorkRepo
from tests.harness import SORT_REQUEST, Harness, Scenario
from tests.llm_fake import Reply
from tests.probe_local import LocalBackend

TOKEN = "test-session-token"
ORIGIN = "http://testserver"


class Unavailable(LocalBackend):
    name = "down"

    def available(self) -> Availability:
        return Availability(False, "Docker is installed but not running. Start Docker Desktop.")


class Unbuildable(LocalBackend):
    name = "broken"

    def prepare(self, env: EnvSpec, key: str, work_dir: Path) -> str:
        del env, key, work_dir
        raise SandboxError("Installing the dependencies failed.", "ERROR: no wheel for x")


def _registry() -> ProbeRegistry:
    registry = ProbeRegistry()
    registry.add_adapter(PythonAdapter())
    registry.add_adapter(TypeScriptAdapter())
    for backend in (LocalBackend(), Unavailable(), Unbuildable()):
        registry.add_backend(backend)
    return registry


def _harness(tmp_path: Path, scenario: Scenario | None = None) -> Harness:
    h = Harness(tmp_path, scenario)
    h.services.probing = _registry()
    with session_scope(h.sessions) as session:
        save_probing_backend(session, "local", h.services.probing.backends)
    return h


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return _harness(tmp_path)


def _client(h: Harness) -> TestClient:
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    return TestClient(
        create_app(h.services, config), headers={"x-assay-token": TOKEN, "origin": ORIGIN}
    )


@pytest.fixture
def client(h: Harness) -> TestClient:
    return _client(h)


def _drain(h: Harness) -> None:
    while (claimed := claim_next(h.services)) is not None:
        run_job(h.services, DEFAULT_HANDLERS, *claimed)


def _analysed(client: TestClient, h: Harness) -> tuple[int, int]:
    pr_id = int(client.post("/api/prs", json={"urls": [h.url]}).json()["added"][0]["pr_id"])
    _drain(h)
    panel = client.get(f"/api/prs/{pr_id}/probe").json()
    return pr_id, int(panel["repo_id"])


def _target(client: TestClient, pr_id: int, qualname: str = "list_orders") -> dict[str, Any]:
    response = client.post(
        f"/api/prs/{pr_id}/probe/targets", json={"path": "api.py", "qualname": qualname}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _enable(client: TestClient, repo_id: int, enabled: bool = True) -> None:
    response = client.put(f"/api/repos/{repo_id}/probing", json={"enabled": enabled})
    assert response.status_code == 200
    assert response.json()["enabled"] is enabled


def test_the_panel_lists_the_changed_functions(client: TestClient, h: Harness) -> None:
    pr_id, _repo = _analysed(client, h)
    panel = client.get(f"/api/prs/{pr_id}/probe").json()
    assert panel["enabled"] is False
    assert panel["backend"] == {
        "name": "local",
        "label": "This machine (tests only)",
        "ok": True,
        "detail": "runs on this machine",
    }
    functions = {f["qualname"]: f for f in panel["functions"]}
    assert set(functions) == {"list_orders", "count_orders"}
    assert functions["list_orders"]["changed"] is True
    assert functions["list_orders"]["signature"] == "def list_orders(request):"
    assert functions["count_orders"]["callers"] == []
    assert panel["languages"]["python"] == {"label": "Python", "can_trace": True}
    assert panel["targets"] == []
    assert client.get("/api/prs/999/probe").status_code == 404


def test_targets_are_functions_in_the_pr(client: TestClient, h: Harness) -> None:
    pr_id, _repo = _analysed(client, h)
    target = _target(client, pr_id)
    assert target["qualname"] == "list_orders"
    assert target["language"] == "python"
    assert _target(client, pr_id)["id"] == target["id"]  # the same one again
    missing = client.post(
        f"/api/prs/{pr_id}/probe/targets", json={"path": "api.py", "qualname": "nope"}
    )
    assert missing.status_code == 422
    assert "not a function in this PR's changed files" in missing.json()["detail"]


def test_probes_are_checked_when_saved(client: TestClient, h: Harness) -> None:
    pr_id, _repo = _analysed(client, h)
    target = _target(client, pr_id)
    url = f"/api/probe-targets/{target['id']}/probes"
    probe = client.post(
        url,
        json={
            "label": "sorted",
            "args": [{"$expr": SORT_REQUEST}],
            "stubs": [{"target": "db", "behaviour": "fake"}],
            "expect": {"kind": "returns", "value": None},
        },
    ).json()
    assert probe["origin"] == "manual"
    assert probe["stubs"] == [{"target": "db", "behaviour": "fake", "value": None}]
    assert probe["last_run"] is None
    for bad, words in (
        ({"args": "1, 2"}, None),
        ({"stubs": [{"behaviour": "fake"}]}, "target"),
        ({"stubs": "db"}, None),
        ({"stubs": [{"target": f"t{i}"} for i in range(31)]}, "At most"),
        ({"expect": {"kind": "raises"}}, "which error"),
        ({"receiver": {"code": "x"}}, "expression"),
        ({"args": ["x" * 100_001]}, "too large"),
    ):
        response = client.post(url, json=bad)
        assert response.status_code == 422, bad
        if words is not None:  # None: refused by the request's own validation
            assert words in response.json()["detail"]
    kwargs = client.post(url, json={"kwargs": {"a": 1}, "receiver": {"$expr": "X()"}}).json()
    assert kwargs["receiver"] == {"$expr": "X()"}
    changed = client.patch(
        f"/api/probes/{kwargs['id']}", json={"label": "renamed", "clear_receiver": True}
    ).json()
    assert changed["label"] == "renamed"
    assert changed["receiver"] is None
    assert client.patch(f"/api/probes/{kwargs['id']}", json={"args": {}}).status_code == 422
    assert client.delete(f"/api/probes/{kwargs['id']}").json() == {"deleted": kwargs["id"]}
    assert client.patch("/api/probes/999", json={}).status_code == 404
    assert client.post("/api/probe-targets/999/probes", json={}).status_code == 404


def test_nothing_runs_until_the_repository_allows_it(client: TestClient, h: Harness) -> None:
    pr_id, repo_id = _analysed(client, h)
    target = _target(client, pr_id)
    probe = client.post(
        f"/api/probe-targets/{target['id']}/probes",
        json={"args": [{"$expr": SORT_REQUEST}], "stubs": [{"target": "db"}]},
    ).json()
    refused = client.post(f"/api/probes/{probe['id']}/run")
    assert refused.status_code == 409
    assert refused.json()["detail"] == OFF_MESSAGE
    assert client.put("/api/repos/999/probing", json={"enabled": True}).status_code == 404

    _enable(client, repo_id)
    run = client.post(f"/api/probes/{probe['id']}/run").json()
    assert run["status"] == "queued"
    # Turned off again before the job starts: the run fails without running anything.
    _enable(client, repo_id, False)
    _drain(h)
    failed = client.get(f"/api/probe-runs/{run['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error"] == OFF_MESSAGE
    assert h.services.probing.backends["local"].runs == []  # type: ignore[attr-defined]


def test_a_probe_runs_and_is_judged(client: TestClient, h: Harness) -> None:
    pr_id, repo_id = _analysed(client, h)
    _enable(client, repo_id)
    target = _target(client, pr_id)
    probe = client.post(
        f"/api/probe-targets/{target['id']}/probes",
        json={
            "label": "sorted by id",
            "args": [{"$expr": SORT_REQUEST}],
            "stubs": [{"target": "db"}],
            "expect": {"kind": "raises", "type": "KeyError"},
            "trace": True,
        },
    ).json()
    queued = client.post(f"/api/probes/{probe['id']}/run").json()
    again = client.post(f"/api/probes/{probe['id']}/run")
    assert again.status_code == 409
    assert "already running" in again.json()["detail"]
    assert client.delete(f"/api/probes/{probe['id']}").status_code == 409
    _drain(h)

    run = client.get(f"/api/probe-runs/{queued['id']}").json()
    assert run["status"] == "done"
    assert run["environment"] == "Python 3.12, no dependencies found"
    result = run["result"]
    assert result["status"] == "returned"
    assert result["value"]["repr"].startswith("<MagicMock name='db.execute()'")
    assert result["calls"] == [
        {"stub": "db", "call": "db.execute('SELECT * FROM orders ORDER BY id')"}
    ]
    assert run["verdict"] == "fail"
    assert run["reasons"] == [
        "Expected KeyError, but the call returned " + result["value"]["repr"] + "."
    ]
    assert result["has_trace"] is True
    assert result["trace"]["steps"][0]["function"] == "list_orders"

    panel = client.get(f"/api/prs/{pr_id}/probe").json()
    last = panel["targets"][0]["probes"][0]["last_run"]
    assert last["verdict"] == "fail"
    assert last["result"]["trace"] is None  # the panel leaves traces out
    assert last["result"]["has_trace"] is True
    assert panel["targets"][0]["probes"][0]["stale"] is False
    assert client.get("/api/probe-runs/999").status_code == 404


def test_run_all_runs_every_probe_of_the_function(client: TestClient, h: Harness) -> None:
    pr_id, repo_id = _analysed(client, h)
    _enable(client, repo_id)
    target = _target(client, pr_id, "count_orders")
    url = f"/api/probe-targets/{target['id']}/probes"
    client.post(url, json={"stubs": [{"target": "db.execute", "behaviour": "return", "value": 3}]})
    client.post(url, json={"stubs": [{"target": "db", "behaviour": "fake"}]})
    assert client.post(f"/api/probe-targets/{target['id']}/run").json() == {"queued": 2}
    assert client.post(f"/api/probe-targets/{target['id']}/run").json() == {"queued": 0}
    _drain(h)
    probes = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]["probes"]
    assert probes[0]["last_run"]["result"]["value"]["json"] == 3
    assert probes[0]["last_run"]["result"]["calls"] == [
        {"stub": "db.execute", "call": "db.execute('SELECT count(*) FROM orders')"}
    ]
    assert probes[1]["last_run"]["result"]["status"] == "returned"
    _enable(client, repo_id, False)
    assert client.post(f"/api/probe-targets/{target['id']}/run").status_code == 409


@pytest.mark.parametrize(
    ("backend", "error"),
    [
        ("down", "Docker is installed but not running. Start Docker Desktop."),
        ("broken", "Installing the dependencies failed."),
    ],
)
def test_a_sandbox_that_cannot_run_fails_the_run(
    client: TestClient, h: Harness, backend: str, error: str
) -> None:
    pr_id, repo_id = _analysed(client, h)
    _enable(client, repo_id)
    assert client.put("/api/probing", json={"backend": backend}).json()["backend"] == backend
    target = _target(client, pr_id, "count_orders")
    probe = client.post(f"/api/probe-targets/{target['id']}/probes", json={}).json()
    run = client.post(f"/api/probes/{probe['id']}/run").json()
    _drain(h)
    failed = client.get(f"/api/probe-runs/{run['id']}").json()
    assert failed["status"] == "failed"
    assert failed["error"] == error
    if backend == "broken":
        assert failed["log"] == "ERROR: no wheel for x"


def test_a_run_without_its_adapter_or_sandbox_fails(client: TestClient, h: Harness) -> None:
    pr_id, repo_id = _analysed(client, h)
    _enable(client, repo_id)
    target = _target(client, pr_id, "count_orders")
    probe = client.post(f"/api/probe-targets/{target['id']}/probes", json={}).json()
    first = client.post(f"/api/probes/{probe['id']}/run").json()
    h.services.probing.backends.pop("local")
    _drain(h)
    assert client.get(f"/api/probe-runs/{first['id']}").json()["error"] == (
        "No sandbox named local."
    )
    h.services.probing.adapters.pop("python")
    second = client.post(f"/api/probes/{probe['id']}/run").json()
    _drain(h)
    assert client.get(f"/api/probe-runs/{second['id']}").json()["error"] == (
        "No adapter for python."
    )
    panel = client.get(f"/api/prs/{pr_id}/probe").json()
    assert panel["backend"]["ok"] is False
    assert panel["backend"]["detail"] == "This sandbox is not installed."


def test_suggestions_propose_stubs_and_cases(client: TestClient, h: Harness) -> None:
    pr_id, repo_id = _analysed(client, h)
    target = _target(client, pr_id)
    assert client.post(f"/api/probe-targets/{target['id']}/suggest").json() == {"queued": True}
    busy = client.post(f"/api/probe-targets/{target['id']}/suggest")
    assert busy.status_code == 409
    _drain(h)
    shown = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]
    assert shown["suggest_state"] == "done"
    assert shown["stubs"] == [{"target": "db", "behaviour": "fake", "value": None}]
    assert shown["notes"] == "Reads orders through the db module."
    labels = [p["label"] for p in shown["probes"]]
    assert labels == ["sorted by id", "no sort parameter"]  # the unreadable case is dropped
    assert shown["probes"][1]["expect"] == {"kind": "raises", "type": "KeyError", "calls": []}
    assert shown["probes"][1]["note"] == "A missing parameter."
    assert all(p["origin"] == "suggested" for p in shown["probes"])
    assert all(p["stubs"] == shown["stubs"] for p in shown["probes"])

    # The sandbox confirms the suggested error: a missing sort parameter raises KeyError.
    _enable(client, repo_id)
    client.post(f"/api/probes/{shown['probes'][1]['id']}/run")
    client.patch(f"/api/probes/{shown['probes'][0]['id']}", json={"label": "mine"})
    _drain(h)
    shown = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]
    assert shown["probes"][1]["last_run"]["verdict"] == "pass"
    assert shown["probes"][0]["origin"] == "manual"

    # Asking again replaces only suggestions never run nor changed.
    client.post(f"/api/probe-targets/{target['id']}/suggest")
    _drain(h)
    again = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]
    assert [p["label"] for p in again["probes"]] == [
        "mine",
        "no sort parameter",
        "sorted by id",
        "no sort parameter",
    ]
    llm = [
        r
        for r in h.anthropic.requests
        if r["output_config"]["format"]["schema"]["properties"].get("cases")
    ]
    assert "def list_orders(request):" in llm[0]["system"][0]["text"]
    assert "Stub targets in Python" in llm[0]["system"][1]["text"]


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (Reply(blocks=[], stop_reason="refusal"), "The model declined to suggest cases."),
        (Reply.error(400, "invalid_request_error"), "invalid_request_error"),
    ],
)
def test_failed_suggestions_are_shown(tmp_path: Path, reply: Reply, error: str) -> None:
    h = _harness(tmp_path, Scenario(probe_suggest_reply=reply))
    client = _client(h)
    pr_id, _repo = _analysed(client, h)
    target = _target(client, pr_id)
    client.post(f"/api/probe-targets/{target['id']}/suggest")
    _drain(h)
    shown = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]
    assert shown["suggest_state"] == "failed"
    assert error in (shown["suggest_error"] or "")


def test_typed_words_become_a_probe_to_check(client: TestClient, h: Harness) -> None:
    pr_id, _repo = _analysed(client, h)
    target = _target(client, pr_id)
    url = f"/api/probe-targets/{target['id']}/interpret"
    assert client.post(url, json={"text": "  "}).status_code == 422
    client.post(url, json={"text": "sort by name"})
    assert client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]["typing"] is True
    _drain(h)
    shown = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]
    assert shown["typing"] is False
    assert shown["typed_error"] is None
    probe = shown["probes"][0]
    assert probe["origin"] == "typed"
    assert probe["label"] == "sort by name"
    assert probe["note"] == "sort by name"
    assert probe["last_run"] is None  # nothing runs from typed words directly
    llm = [
        r
        for r in h.anthropic.requests
        if "understood" in r["output_config"]["format"]["schema"]["properties"]
    ]
    assert "The reviewer wrote:\nsort by name" in llm[0]["messages"][0]["content"]


def test_words_that_are_not_a_call_are_explained(tmp_path: Path) -> None:
    reply = Reply.json(
        {
            "understood": False,
            "problem": "That reads like a question about the database.",
            "label": "",
            "args_json": "",
            "kwargs_json": "",
            "receiver_expr": "",
            "expect_kind": "any",
            "expect_value_json": "",
            "expect_type": "",
        }
    )
    h = _harness(tmp_path, Scenario(probe_interpret_reply=reply))
    client = _client(h)
    pr_id, _repo = _analysed(client, h)
    target = _target(client, pr_id)
    client.post(f"/api/probe-targets/{target['id']}/interpret", json={"text": "is the db slow?"})
    _drain(h)
    shown = client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]
    assert (
        shown["typed_error"] == "“is the db slow?”: That reads like a question about the database."
    )
    assert shown["probes"] == []


def test_probes_run_again_after_new_commits(client: TestClient, h: Harness) -> None:
    pr_id, repo_id = _analysed(client, h)
    _enable(client, repo_id)
    target = _target(client, pr_id, "count_orders")
    ran = client.post(
        f"/api/probe-targets/{target['id']}/probes", json={"stubs": [{"target": "db"}]}
    ).json()
    never = client.post(f"/api/probe-targets/{target['id']}/probes", json={}).json()
    client.post(f"/api/probes/{ran['id']}/run")
    _drain(h)

    h.push_new_commit()
    client.post(f"/api/prs/{pr_id}/analyse")
    _drain(h)  # the analysis, then the re-run it queued
    probes = {
        p["id"]: p for p in client.get(f"/api/prs/{pr_id}/probe").json()["targets"][0]["probes"]
    }
    assert probes[ran["id"]]["last_run"]["head_sha"] == h.pull.head_sha
    assert probes[ran["id"]]["stale"] is False
    assert probes[never["id"]]["last_run"] is None
    with session_scope(h.sessions) as session:
        runs = session.scalars(select(ProbeRun).where(ProbeRun.probe_id == ran["id"])).all()
        assert len(runs) == 2
        assert queue_reruns(h.services, 999) == 0


def test_settings_list_plugins_and_choose_the_sandbox(client: TestClient, h: Harness) -> None:
    _analysed(client, h)
    settings = client.get("/api/probing").json()
    assert settings["backend"] == "local"
    plugins = {(p["kind"], p["name"]): p for p in settings["plugins"]}
    assert plugins[("adapter", "python")]["source"] == "built in"
    assert plugins[("backend", "down")]["ok"] is False
    assert plugins[("backend", "local")]["isolated"] is False
    assert settings["repos"] == [{"id": 1, "full_name": "acme/shop", "enabled": False}]
    assert client.put("/api/probing", json={"backend": "nope"}).status_code == 422


def test_planner_parsing_and_other_callers(tmp_path: Path) -> None:
    assert case_fields(
        {"args_json": "[1, 2]", "expect_kind": "returns", "expect_value_json": "3"}
    ) == {
        "label": "",
        "args": [1, 2],
        "kwargs": {},
        "receiver": None,
        "expect": {"kind": "returns", "value": 3},
    }
    assert case_fields({"receiver_expr": "Orders(2)", "expect_kind": "raises"})["expect"] == {
        "kind": "raises",
        "type": "Exception",
    }
    with pytest.raises(TypeError):
        case_fields({"args_json": "{}"})
    with pytest.raises(ValueError, match="Expecting"):
        case_fields({"args_json": "[1,"})
    assert stub_fields({"target": " x ", "behaviour": "raise", "value_json": '{"type": "E"}'}) == {
        "target": "x",
        "behaviour": "raise",
        "value": {"type": "E"},
    }
    assert stub_fields({"target": "x", "behaviour": "odd"}) == {
        "target": "x",
        "behaviour": "fake",
        "value": None,
    }

    other = WorkRepo(tmp_path / "other")
    other.write("svc/use.py", "".join(f"  metric(rows)  # {n}\n" for n in range(30)))
    sha = other.commit("use")

    def readable() -> RepoTarget:
        return RepoTarget(Mirror(other.path / ".git", ""), sha, None)

    def broken() -> RepoTarget:
        raise MirrorError("no such repository")

    found = _other_callers({"acme/b": readable, "acme/a": broken}, "metric")
    assert len(found) == 10  # at most ten hits a repository
    assert found[0] == {
        "repo": "acme/b",
        "path": "svc/use.py",
        "line": 1,
        "text": "metric(rows)  # 0",
    }


def test_the_job_queue_knows_the_probe_jobs(h: Harness) -> None:
    assert {"probe_run", "probe_suggest", "probe_interpret"} <= set(DEFAULT_HANDLERS)
    with session_scope(h.sessions) as session:
        assert session.scalars(select(Job)).all() == []
        assert session.scalars(select(ProbeTarget)).all() == []
