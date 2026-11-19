"""Seed the sandbox repository with fixture pull requests for live checks.

    uv run python scripts/seed_sandbox.py --repo rvamsikrishna/prwb-sandbox --gh-user rvamsikrishna

Idempotent: branches and PRs that already exist are left alone. Uses the `gh` login of
--gh-user; the token is passed to git through the environment only, never stored.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from prwb.git.runner import git_text, run_git, token_auth_env

BASE_FILES = {
    "README.md": "# prwb sandbox\n\nFixture repository for PR Review Workbench live checks.\n",
    "app/__init__.py": "",
    "app/db.py": (
        "import sqlite3\n\n\n"
        "def connect(path: str = 'shop.db') -> sqlite3.Connection:\n"
        "    return sqlite3.connect(path)\n"
    ),
    "app/orders.py": (
        "from app.db import connect\n\n\n"
        "def list_orders():\n"
        "    with connect() as conn:\n"
        '        return conn.execute("SELECT id, total FROM orders ORDER BY id").fetchall()\n'
    ),
    "app/helpers.py": (
        'def money(cents: int) -> str:\n    return f"{cents // 100}.{cents % 100:02d}"\n'
    ),
    "migrations/0001_orders.sql": (
        "CREATE TABLE orders (\n    id INTEGER PRIMARY KEY,\n    total INTEGER NOT NULL\n);\n"
    ),
    "tests/test_helpers.py": (
        'from app.helpers import money\n\n\ndef test_money():\n    assert money(1234) == "12.34"\n'
    ),
}


def _injection(root: Path) -> None:
    (root / "app/orders.py").write_text(
        "from app.db import connect\n\n"
        'DB_PASSWORD = "s3cret-Passw0rd-123"\n\n\n'
        "def list_orders(request):\n"
        '    sort = request.args["sort"]\n'
        '    query = f"SELECT id, total FROM orders ORDER BY {sort}"\n'
        "    with connect() as conn:\n"
        "        return conn.execute(query).fetchall()\n",
        encoding="utf-8",
    )


def _migration(root: Path) -> None:
    (root / "migrations/0002_customer.sql").write_text(
        "ALTER TABLE orders ADD COLUMN customer_id INTEGER NOT NULL;\n"
        "CREATE INDEX orders_customer ON orders (customer_id);\n"
        "UPDATE orders SET total = total * 100;\n",
        encoding="utf-8",
    )
    (root / "app/orders.py").write_text(
        BASE_FILES["app/orders.py"] + "\n\ndef orders_for(customer_id: int):\n"  # noqa: S608 - fixture code
        "    with connect() as conn:\n"
        '        rows = conn.execute("SELECT id FROM orders").fetchall()\n'
        "        return [conn.execute(\n"
        '            "SELECT * FROM orders WHERE id = ? AND customer_id = ?", (r[0], customer_id)\n'
        "        ).fetchone() for r in rows]\n",
        encoding="utf-8",
    )


def _rename(root: Path) -> None:
    (root / "app/helpers.py").rename(root / "app/formatting.py")
    test = root / "tests/test_helpers.py"
    test.write_text(
        test.read_text(encoding="utf-8").replace("app.helpers", "app.formatting"), encoding="utf-8"
    )


def _large(root: Path) -> None:
    for n in range(12):
        (root / f"app/reports/report_{n:02d}.py").parent.mkdir(parents=True, exist_ok=True)
        body = "".join(
            f"def metric_{n}_{i}(rows):\n    return sum(r[{i % 3}] for r in rows) / len(rows)\n\n\n"
            for i in range(25)
        )
        (root / f"app/reports/report_{n:02d}.py").write_text(body, encoding="utf-8")


CI_WORKFLOW = """\
name: tests
on: pull_request
jobs:
  tests:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: python3 tests/run_tests.py
"""

# Runs the tests without installing anything, and reports each failure as a GitHub annotation
# on the failing assertion, titled with the test name, as CI test reporters do.
CI_RUNNER = """\
import importlib
import pathlib
import sys
import traceback

sys.path.insert(0, str(pathlib.Path.cwd()))  # the repository root, for app and tests
failed = 0
for path in sorted(pathlib.Path("tests").glob("test_*.py")):
    module = importlib.import_module("tests." + path.stem)
    for name in sorted(n for n in dir(module) if n.startswith("test_")):
        try:
            getattr(module, name)()
            print("ok", name)
        except Exception as exc:
            failed += 1
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            message = (str(exc) or type(exc).__name__).replace("\\n", " ")
            file = pathlib.Path(frame.filename).resolve().relative_to(pathlib.Path.cwd())
            print(f"::error file={file.as_posix()},line={frame.lineno},title={name}::{message}")
sys.exit(1 if failed else 0)
"""


def _ci_failure(root: Path) -> None:
    """Totals shown in pounds, with an off-by-100 bug the new test catches."""
    (root / ".github/workflows").mkdir(parents=True, exist_ok=True)
    (root / ".github/workflows/tests.yml").write_text(CI_WORKFLOW, encoding="utf-8")
    (root / "tests/__init__.py").write_text("", encoding="utf-8")
    (root / "tests/run_tests.py").write_text(CI_RUNNER, encoding="utf-8")
    (root / "app/helpers.py").write_text(
        "def money(cents: int) -> str:\n"
        '    return f"{cents // 100}.{cents % 100:02d}"\n\n\n'
        "def pounds(cents: int) -> str:\n"
        '    return "£" + money(cents * 100)\n',
        encoding="utf-8",
    )
    (root / "tests/test_helpers.py").write_text(
        "from app.helpers import money, pounds\n\n\n"
        "def test_money():\n"
        '    assert money(1234) == "12.34"\n\n\n'
        "def test_pounds():\n"
        '    assert pounds(1234) == "£12.34", pounds(1234)\n',
        encoding="utf-8",
    )


# The issue the CI fixture closes, created once.
CI_ISSUE = ("Show order totals in pounds", "Totals are stored in pence; show them as £12.34.")

FIXTURES: list[tuple[str, str, str, Callable[[Path], None]]] = [
    (
        "fixture/sql-injection",
        "Sort orders by a query parameter",
        "Lets the client choose the sort column.",
        _injection,
    ),
    (
        "fixture/migration",
        "Add customer to orders",
        "Adds a customer column and a lookup by customer.",
        _migration,
    ),
    ("fixture/rename-only", "Rename helpers module", "Pure rename; no behaviour change.", _rename),
    ("fixture/large", "Add reporting metrics", "Adds report modules with many metrics.", _large),
    (
        "fixture/ci-failure",
        "Show order totals in pounds",
        "Adds a pounds() formatter. Fixes #{issue}",
        _ci_failure,
    ),
]

IDENTITY = [
    "-c",
    "user.name=prwb fixtures",
    "-c",
    "user.email=prwb-fixtures@users.noreply.github.com",
]


def _gh(args: list[str], token: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed executable, argument list
        ["gh", *args],  # noqa: S607 - the user's own gh CLI
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "GH_TOKEN": token},
    )
    return result.stdout.strip()


def _issue(repo: str, token: str) -> int:
    """The number of the CI fixture's issue, opening it the first time."""
    title, body = CI_ISSUE
    search = ["--state", "all", "--search", title, "--json", "number,title"]
    listed = _gh(["issue", "list", "-R", repo, *search], token)
    for issue in json.loads(listed):
        if issue["title"] == title:
            return int(issue["number"])
    url = _gh(["issue", "create", "-R", repo, "--title", title, "--body", body], token)
    return int(url.rstrip("/").rsplit("/", 1)[1])


class Checkout:
    def __init__(self, root: Path, env: dict[str, str]) -> None:
        self.root = root
        self.env = env

    def git(self, *args: str) -> str:
        return git_text([*IDENTITY, *args], cwd=self.root, env=self.env)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--gh-user", required=True)
    args = parser.parse_args()

    token = subprocess.run(  # noqa: S603
        ["gh", "auth", "token", "--user", args.gh_user],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    env = token_auth_env(token)
    listed = _gh(["pr", "list", "-R", args.repo, "--state", "all", "--json", "headRefName"], token)
    existing = {pr["headRefName"] for pr in json.loads(listed)}

    with tempfile.TemporaryDirectory(prefix="prwb-seed-") as tmp:
        root = Path(tmp) / "repo"
        run_git(["clone", "--quiet", f"https://github.com/{args.repo}.git", str(root)], env=env)
        repo = Checkout(root, env)
        if not (root / "app/orders.py").exists():
            for rel, content in BASE_FILES.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(content, encoding="utf-8")
            repo.git("add", "--all")
            repo.git("commit", "--quiet", "-m", "Add fixture application")
            repo.git("push", "--quiet", "origin", "HEAD:main")
        for branch, title, body, change in FIXTURES:
            if branch in existing:
                print(f"exists: {branch}")
                continue
            repo.git("checkout", "--quiet", "-B", branch, "main")
            change(root)
            repo.git("add", "--all")
            repo.git("commit", "--quiet", "-m", title)
            repo.git("push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}")
            pr_args = ["pr", "create", "-R", args.repo, "--head", branch, "--base", "main"]
            text = body.format(issue=_issue(args.repo, token)) if "{issue}" in body else body
            print(f"opened: {_gh([*pr_args, '--title', title, '--body', text], token)}")
            repo.git("checkout", "--quiet", "main")


if __name__ == "__main__":
    main()
