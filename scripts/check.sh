#!/usr/bin/env bash
# Runs every quality gate. Exits non-zero on the first failure.
set -euo pipefail
cd "$(dirname "$0")/.."
NODE_DIR="${ASSAY_NODE_DIR:-/c/ProgramData/nvm/v22.23.5}"
[ -d "$NODE_DIR" ] && export PATH="$NODE_DIR:$PATH"

echo "== backend: ruff, mypy, pytest"
uv run ruff check
uv run ruff format --check
uv run mypy
# Eight workers: about 7 times faster than one process (pytest-xdist); coverage merges across them.
uv run pytest -q --cov -n 8

echo "== frontend: types, lint, unit tests, build"
cd frontend
npm run typecheck
npm run lint
npm test
npm run build

echo "== end to end (Edge)"
npm run e2e
echo "All checks passed."
