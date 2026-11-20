"""Phase 5 step 8: a probe as a unit test and as a review comment."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from assay.db.engine import session_scope
from assay.db.models import DraftComment, DraftState
from assay.probe.testcode import (
    call_text,
    comment_body,
    outcome_text,
    python_test,
    typescript_test,
    unit_test,
)
from tests.harness import SORT_REQUEST, Harness
from tests.test_probe_app import _analysed, _drain, _enable, _target

PY_REQUEST: dict[str, Any] = {
    "language": "python",
    "path": "src/app/metrics.py",
    "function": "metric_0_1",
    "args": [[]],
    "kwargs": {},
    "receiver": None,
    "stubs": [],
    "expect": {"kind": "raises", "type": "ZeroDivisionError", "calls": []},
    "trace": False,
}


def _returned(value: Any) -> dict[str, Any]:
    return {"status": "returned", "value": {"repr": repr(value), "has_json": True, "json": value}}


def test_a_python_test_checks_the_expected_error() -> None:
    code = python_test(PY_REQUEST, _returned(0), "empty rows")
    assert code == (
        "from unittest import mock\n"
        "import pytest\n"
        "\n"
        "\n"
        "def test_metric_0_1_empty_rows():\n"
        "    from app.metrics import metric_0_1\n"
        "\n"
        "    with pytest.raises(ZeroDivisionError):\n"
        "        metric_0_1([])\n"
    )


def test_a_python_test_patches_stubs_and_builds_the_instance() -> None:
    request = {
        **PY_REQUEST,
        "path": "app/orders.py",
        "function": "Orders.total",
        "args": [[1, 2]],
        "kwargs": {"rounding": None, "when": {"$expr": "date(2024, 1, 1)"}},
        "receiver": {"$expr": "Orders(scale=2)"},
        "stubs": [
            {"target": "firebase_admin", "behaviour": "fake", "value": None},
            {"target": "app.orders.send", "behaviour": "return", "value": {"id": "m", "ok": True}},
            {
                "target": "clock",
                "behaviour": "raise",
                "value": {"type": "app.errors.Late", "message": "x"},
            },
            {"target": "app.orders.log", "behaviour": "fake", "value": None},
        ],
        "expect": {"kind": "returns", "value": 6},
    }
    code = python_test(request, None, "")
    assert "from app.errors import Late" in code
    assert 'mock.patch.dict("sys.modules", {"firebase_admin": mock.MagicMock()}), \\' in code
    assert "mock.patch(\"app.orders.send\", return_value={'id': 'm', 'ok': True}), \\" in code
    assert "mock.patch(\"app.orders.clock\", side_effect=Late('x')), \\" in code
    assert 'mock.patch("app.orders.log"):' in code
    assert "from app.orders import Orders" in code
    assert "assert Orders(scale=2).total([1, 2], rounding=None, when=date(2024, 1, 1)) == 6" in code
    assert "def test_total():" in code


def test_with_nothing_expected_the_test_pins_what_the_run_did() -> None:
    request = {**PY_REQUEST, "expect": {"kind": "any", "calls": []}}
    pinned = python_test(request, _returned([1, None]), "x")
    assert "# Pins what the probe saw" in pinned
    assert "assert metric_0_1([]) == [1, None]" in pinned
    raised = {"status": "raised", "exception": {"type": "KeyError", "message": "'a'"}}
    assert "with pytest.raises(KeyError):" in python_test(request, raised, "x")
    assert python_test(request, {"status": "timeout"}, "x").endswith("    metric_0_1([])\n")
    assert python_test(request, None, "x").endswith("    metric_0_1([])\n")


def test_the_generated_python_test_runs_and_fails_on_the_bug(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "metrics.py").write_text(
        "def metric_0_1(rows):\n    return sum(r[1] for r in rows) / len(rows)\n"
    )
    expect_zero = {
        **PY_REQUEST,
        "path": "app/metrics.py",
        "expect": {"kind": "returns", "value": 0},
    }
    (tmp_path / "test_bug.py").write_text(python_test(expect_zero, None, "empty"))
    (tmp_path / "test_pinned.py").write_text(
        python_test(PY_REQUEST | {"path": "app/metrics.py"}, None, "empty")
    )
    result = subprocess.run(  # noqa: S603 - this interpreter running pytest on generated tests
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--no-cov", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "1 failed, 1 passed" in result.stdout, result.stdout
    assert "ZeroDivisionError" in result.stdout


def test_a_typescript_test_uses_vitest_mocks() -> None:
    request = {
        "language": "typescript",
        "path": "src/notify.ts",
        "function": "Clock.now",
        "args": [1, {"$expr": "new Date(0)"}],
        "kwargs": {"retry": True},
        "receiver": None,
        "stubs": [
            {"target": "firebase-admin", "behaviour": "fake", "value": None},
            {"target": "src/notifier.ts#send", "behaviour": "return", "value": {"id": "m"}},
            {
                "target": "stripe#charges",
                "behaviour": "raise",
                "value": {"type": "CardError", "message": "no"},
            },
            {"target": "src/log.ts#write", "behaviour": "fake", "value": None},
        ],
        "expect": {"kind": "raises", "type": "app.TypeError", "calls": []},
    }
    code = typescript_test(request, None, "now")
    assert 'import { Clock } from "./src/notify";' in code
    assert 'vi.mock("firebase-admin");' in code
    assert 'vi.mock("./src/notifier", async (original) => ({' in code
    assert '  send: vi.fn().mockReturnValue({ "id": "m" }),' in code
    assert 'throw Object.assign(new Error("no"), { name: "CardError" });' in code
    assert "  write: vi.fn()," in code
    assert (
        'await expect(async () => new Clock().now(1, new Date(0), { "retry": true })).rejects'
        in code
    )
    assert 'expect.objectContaining({ name: "TypeError" }),' in code
    plain = typescript_test(
        {
            **request,
            "function": "add",
            "args": [1, 2],
            "kwargs": {},
            "stubs": [],
            "expect": {"kind": "returns", "value": 3},
        },
        None,
        "",
    )
    assert 'it("add", async () => {' in plain
    assert "expect(await add(1, 2)).toEqual(3);" in plain
    assert "vi.mock" not in plain
    receiver = typescript_test(
        {**request, "receiver": {"$expr": "new Clock(5)"}, "stubs": [], "expect": {"kind": "any"}},
        None,
        "x",
    )
    assert '  await new Clock(5).now(1, new Date(0), { "retry": true });' in receiver
    assert unit_test(request, None, "now") == code


def test_comment_words() -> None:
    assert call_text(PY_REQUEST) == "metric_0_1([])"
    assert call_text({**PY_REQUEST, "language": "typescript", "args": ["x" * 400]}).endswith("…")
    assert outcome_text(None) == "did not run"
    assert outcome_text(_returned(3)) == "returned `3`"
    assert outcome_text({"status": "timeout"}) == "did not finish in time"
    raised = {
        "status": "raised",
        "exception": {
            "type": "ZeroDivisionError",
            "message": "division by zero",
            "where": {"path": "a.py", "line": 5},
        },
    }
    assert outcome_text(raised) == "raised `ZeroDivisionError: division by zero` at `a.py:5`"
    crashed = {"status": "crashed", "exception": {"type": "ImportError", "message": ""}}
    assert outcome_text(crashed) == "failed before the call with `ImportError`"
    body = comment_body(
        {**PY_REQUEST, "stubs": [{"target": "db", "behaviour": "fake", "value": None}]},
        raised,
        ["Expected 0, got ZeroDivisionError."],
        "empty",
    )
    assert body.startswith(
        "Calling `metric_0_1([])` raised `ZeroDivisionError: division by zero` at `a.py:5`."
    )
    assert "- Expected 0, got ZeroDivisionError." in body
    assert "(Run with these stubbed: `db`.)" in body
    assert "```python\nfrom unittest import mock" in body


# Through the app.


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    from tests.test_probe_app import _harness  # noqa: PLC0415

    return _harness(tmp_path)


@pytest.fixture
def client(h: Harness) -> TestClient:
    from tests.test_probe_app import _client  # noqa: PLC0415

    return _client(h)


def _finished_run(client: TestClient, h: Harness, fields: dict[str, Any]) -> tuple[int, int]:
    pr_id, repo_id = _analysed(client, h)
    _enable(client, repo_id)
    target = _target(client, pr_id)
    probe = client.post(f"/api/probe-targets/{target['id']}/probes", json=fields).json()
    run = client.post(f"/api/probes/{probe['id']}/run").json()
    _drain(h)
    return pr_id, int(run["id"])


def test_a_failed_run_becomes_a_draft_on_the_failing_line(client: TestClient, h: Harness) -> None:
    pr_id, run_id = _finished_run(
        client,
        h,
        {
            "label": "no sort",
            "args": [{"$expr": "__import__('types').SimpleNamespace(args={})"}],
            "stubs": [{"target": "db"}],
            "expect": {"kind": "returns", "value": []},
        },
    )
    made = client.post(f"/api/probe-runs/{run_id}/draft").json()
    assert made["path"] == "api.py"
    assert made["line"] == 5  # sort = request.args["sort"] raised the KeyError
    with session_scope(h.sessions) as session:
        draft = session.scalars(select(DraftComment).where(DraftComment.id == made["id"])).one()
        assert draft.state is DraftState.DRAFT  # yours to select; never posted by itself
        assert draft.current_body.startswith("Calling `list_orders(")
        assert "raised `KeyError: 'sort'` at `api.py:5`" in draft.current_body
        assert "- Expected a return value, but the call raised KeyError." in draft.current_body
    drafts = client.get(f"/api/prs/{pr_id}").json()["drafts"]
    assert any(d["id"] == made["id"] for d in drafts)


def test_a_run_becomes_a_test_to_copy(client: TestClient, h: Harness) -> None:
    _pr, run_id = _finished_run(
        client,
        h,
        {"label": "sorted", "args": [{"$expr": SORT_REQUEST}], "stubs": [{"target": "db"}]},
    )
    test = client.get(f"/api/probe-runs/{run_id}/test").json()
    assert test["language"] == "python"
    assert test["filename"] == "test_api_probe.py"
    assert 'mock.patch.dict("sys.modules", {"db": mock.MagicMock()}):' in test["code"]
    assert "from api import list_orders" in test["code"]
    assert client.get("/api/probe-runs/999/test").status_code == 404


def test_a_draft_needs_a_finished_run_at_the_current_commit(client: TestClient, h: Harness) -> None:
    pr_id, run_id = _finished_run(client, h, {"stubs": [{"target": "db"}]})
    assert client.post("/api/probe-runs/999/draft").status_code == 409
    h.push_new_commit()
    client.post(f"/api/prs/{pr_id}/analyse")
    # Analyse, but leave the re-run the analysis queued for later.
    from assay.jobs import DEFAULT_HANDLERS, claim_next, run_job  # noqa: PLC0415

    claimed = claim_next(h.services)
    assert claimed is not None
    run_job(h.services, DEFAULT_HANDLERS, *claimed)
    stale = client.post(f"/api/probe-runs/{run_id}/draft")
    assert stale.status_code == 409
    assert "at the commit you are reviewing" in stale.json()["detail"]
