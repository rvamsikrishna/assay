"""Build the release wheel that colleagues install with `uv tool install <file>`.

The wheel is one file for Windows, macOS and Linux: it carries the built frontend inside the
package (assay/frontend_dist), the migrations, the probe harnesses, the checklists and NOTICE.
Writes it and INSTALL.md to dist/release/, then checks the wheel holds what the app needs.

    uv run python scripts/build_release.py                  # builds the frontend first
    uv run python scripts/build_release.py --skip-frontend  # uses the existing frontend/dist
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
PACKAGED = ROOT / "src" / "assay" / "frontend_dist"
OUT = ROOT / "dist" / "release"
# Node 22 on this machine is not the global Node (CLAUDE.md); elsewhere npm on PATH is used.
DEFAULT_NODE_DIR = Path("C:/ProgramData/nvm/v22.23.5")

# Each must be in the wheel, or the installed app would start without it.
REQUIRED = (
    "assay/frontend_dist/index.html",
    "assay/migrations/env.py",
    "assay/probe/resources/python_harness.py.txt",
    "assay/probe/resources/ts_harness.mjs.txt",
    "assay/review/checklists/default.md",
    "assay/review/checklists/NOTICE",
    "assay/review/checklists/LICENSE",
)
# Never shipped: local data, caches and anything that may hold a secret.
FORBIDDEN_SUFFIXES = (".sqlite3", ".pyc", ".env", ".pem", ".key")


class ReleaseError(Exception):
    """The release could not be built, or the wheel misses something the app needs."""


def check_wheel(wheel: Path) -> list[str]:
    """The problems with a built wheel; empty when it is complete."""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    problems = [f"missing {name}" for name in REQUIRED if name not in names]
    if not any(name.endswith(".dist-info/licenses/NOTICE") for name in names):
        problems.append("missing the NOTICE file in the wheel's licenses")
    if not any(name.startswith("assay/frontend_dist/assets/") for name in names):
        problems.append("missing the frontend's assets")
    problems += [f"must not ship {name}" for name in names if name.endswith(FORBIDDEN_SUFFIXES)]
    return problems


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    print("$", " ".join(command))
    done = subprocess.run(command, cwd=cwd, env=env, check=False)  # noqa: S603 - fixed commands
    if done.returncode != 0:
        raise ReleaseError(f"{' '.join(command)} failed with exit code {done.returncode}")


def _tool(name: str, path: str | None = None) -> str:
    found = shutil.which(name, path=path)
    if found is None:
        raise ReleaseError(f"{name} is not on PATH")
    return found


def build_frontend() -> None:
    env = dict(os.environ)
    node_dir = Path(env.get("ASSAY_NODE_DIR", str(DEFAULT_NODE_DIR)))
    if node_dir.is_dir():
        env["PATH"] = f"{node_dir}{os.pathsep}{env.get('PATH', '')}"
    _run([_tool("npm", env["PATH"]), "run", "build"], FRONTEND, env)


def build(*, skip_frontend: bool) -> Path:
    if not skip_frontend:
        build_frontend()
    dist = FRONTEND / "dist"
    if not (dist / "index.html").is_file():
        raise ReleaseError("frontend/dist has no index.html: build the frontend first")
    shutil.rmtree(OUT, ignore_errors=True)
    shutil.rmtree(PACKAGED, ignore_errors=True)
    shutil.copytree(dist, PACKAGED)
    try:
        _run([_tool("uv"), "build", "--wheel", "--out-dir", str(OUT)], ROOT)
    finally:
        # A source checkout serves frontend/dist; the copy is only for the wheel.
        shutil.rmtree(PACKAGED, ignore_errors=True)
    wheels = sorted(OUT.glob("assay-*.whl"))
    if len(wheels) != 1:
        raise ReleaseError(f"expected one wheel in {OUT}, found {len(wheels)}")
    problems = check_wheel(wheels[0])
    if problems:
        raise ReleaseError("the wheel is incomplete:\n  " + "\n  ".join(problems))
    shutil.copy2(ROOT / "docs" / "INSTALL.md", OUT / "INSTALL.md")
    # uv build leaves a .gitignore in the folder; colleagues only need the two files.
    (OUT / ".gitignore").unlink(missing_ok=True)
    return wheels[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--skip-frontend", action="store_true", help="use the existing frontend/dist"
    )
    args = parser.parse_args()
    try:
        wheel = build(skip_frontend=args.skip_frontend)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"\nRelease ready in {OUT}:\n  {wheel.name}\n  INSTALL.md")
    print("Send both files. Colleagues run: uv tool install <wheel file>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
