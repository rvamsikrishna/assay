"""The quick check: run after each step, instead of the full gate.

It looks at what changed against a base (main by default, plus uncommitted
work) and runs only the checks that change can affect: ruff and mypy when any
Python changed, the test files for the changed modules, and the frontend
checks when the frontend changed. The full gate (scripts/check.sh) still runs
once per feature, before the commit.

    uv run python scripts/quick.py            # against main
    uv run python scripts/quick.py --base HEAD # only uncommitted work
    uv run python scripts/quick.py --e2e       # also build and run Playwright
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
NODE_DIR = os.environ.get("ASSAY_NODE_DIR", r"C:\ProgramData\nvm\v22.23.5")

# Shared test plumbing: a change here can break any test, so run them all.
_SHARED_TEST_FILES = {
    "conftest.py",
    "harness.py",
    "fakes.py",
    "llm_fake.py",
    "fake_claude.py",
    "fake_gh.py",
    "gitutil.py",
}
# Past this many test files, the whole suite is about as quick to run.
_MAX_SELECTED = 30


def changed_paths(base: str) -> list[str]:
    """Paths changed since the merge base with ``base``, plus uncommitted and untracked work."""
    out: set[str] = set()
    merge_base = _git("merge-base", base, "HEAD").strip() or base
    out.update(_git("diff", "--name-only", merge_base).split())
    out.update(_git("ls-files", "--others", "--exclude-standard").split())
    return sorted(p for p in out if (ROOT / p).exists())


def _git(*args: str) -> str:
    git = shutil.which("git") or "git"
    done = subprocess.run(  # noqa: S603 - fixed git commands
        [git, *args], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return done.stdout


def module_name(path: str) -> str | None:
    """``src/assay/pipeline/merge.py`` -> ``assay.pipeline.merge``."""
    if not (path.startswith("src/assay/") and path.endswith(".py")):
        return None
    parts = Path(path[len("src/") : -len(".py")]).parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def tests_for(paths: list[str]) -> list[str] | None:
    """The test files to run, or None when the whole suite should run."""
    selected: set[str] = set()
    test_sources = {p.name: p.read_text(encoding="utf-8") for p in TESTS.glob("*.py")}
    for path in paths:
        if path.startswith("tests/"):
            name = Path(path).name
            if name in _SHARED_TEST_FILES:
                return None
            if name.startswith("test_") and name.endswith(".py"):
                selected.add(name)
            continue
        if path.startswith("src/assay/migrations/") or path == "src/assay/db/models.py":
            selected.add("test_db.py")
        module = module_name(path)
        if module is None:
            continue
        stem = module.rsplit(".", 1)[-1]
        if f"test_{stem}.py" in test_sources:
            selected.add(f"test_{stem}.py")
        package, _, leaf = module.rpartition(".")
        patterns = [re.escape(module) + r"\b"]
        if package:
            patterns.append(rf"from {re.escape(package)} import [^\n]*\b{re.escape(leaf)}\b")
        pattern = re.compile("|".join(patterns))
        selected.update(
            name
            for name, text in test_sources.items()
            if name.startswith("test_") and pattern.search(text)
        )
    if len(selected) > _MAX_SELECTED:
        return None
    return sorted(selected)


def run(label: str, command: list[str], cwd: Path = ROOT) -> None:
    print(f"== {label}", flush=True)
    done = subprocess.run(command, cwd=cwd, check=False)  # noqa: S603 - fixed commands
    if done.returncode != 0:
        print(f"{label} failed", flush=True)
        sys.exit(done.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="main", help="compare against this ref (default main)")
    parser.add_argument("--e2e", action="store_true", help="also build and run Playwright")
    parser.add_argument("--all-tests", action="store_true", help="run the whole pytest suite")
    args = parser.parse_args()

    paths = changed_paths(args.base)
    if not paths:
        print("Nothing changed.")
        return
    print("Changed:", ", ".join(paths), flush=True)

    python = [p for p in paths if p.endswith(".py")]
    frontend = [p for p in paths if p.startswith("frontend/")]

    if python:
        run("ruff check", ["uv", "run", "ruff", "check"])
        run("ruff format", ["uv", "run", "ruff", "format", "--check"])
        run("mypy", ["uv", "run", "mypy"])
        selected = None if args.all_tests else tests_for(paths)
        if selected is None:
            run("pytest (all)", ["uv", "run", "pytest", "-q", "--no-cov", "-n", "8"])
        elif selected:
            # Workers take a few seconds to start, so a file or two runs faster in one process.
            workers = ["-n", "4"] if len(selected) > 2 else []
            run(
                f"pytest ({len(selected)} files)",
                [
                    "uv",
                    "run",
                    "pytest",
                    "-q",
                    "--no-cov",
                    *workers,
                    *[f"tests/{n}" for n in selected],
                ],
            )
        else:
            print("== pytest: no test files match the change", flush=True)

    if frontend or args.e2e:
        if Path(NODE_DIR).is_dir():
            os.environ["PATH"] = NODE_DIR + os.pathsep + os.environ["PATH"]
        npm = shutil.which("npm") or "npm"
        web = ROOT / "frontend"
        run("typecheck", [npm, "run", "typecheck"], web)
        run("eslint", [npm, "run", "lint"], web)
        run("vitest", [npm, "test"], web)
        if args.e2e:
            run("build", [npm, "run", "build"], web)
            run("playwright", [npm, "run", "e2e"], web)

    print("Quick check passed. Run the full gate before the commit.", flush=True)


if __name__ == "__main__":
    main()
