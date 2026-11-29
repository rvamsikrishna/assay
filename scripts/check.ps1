# Runs every quality gate. Stops on the first failure.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$nodeDir = if ($env:ASSAY_NODE_DIR) { $env:ASSAY_NODE_DIR } else { "C:\ProgramData\nvm\v22.23.5" }
if (Test-Path $nodeDir) { $env:PATH = "$nodeDir;$env:PATH" }

function Step([string]$label, [scriptblock]$block) {
    Write-Host "== $label"
    & $block
    if ($LASTEXITCODE -ne 0) { throw "$label failed" }
}

Step "ruff check" { uv run ruff check }
Step "ruff format" { uv run ruff format --check }
Step "mypy" { uv run mypy }
# Eight workers: about 7 times faster than one process (pytest-xdist); coverage merges across them.
Step "pytest" { uv run pytest -q --cov -n 8 }
Set-Location frontend
Step "typecheck" { npm run typecheck }
Step "eslint" { npm run lint }
Step "vitest" { npm test }
Step "build" { npm run build }
Step "playwright" { npm run e2e }
Write-Host "All checks passed."
