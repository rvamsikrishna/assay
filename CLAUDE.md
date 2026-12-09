# CLAUDE.md

Assay is a local, single-user pull request review assistant (formerly "PR Review Workbench",
`prwb`). Paste a PR link; it analyses the PR with Claude, gives an assessment under nine
headings with a rule-based verdict and risk score, shows the diff with findings inline, drafts
review comments, and posts one batched review only when you press Post. Design and rationale:
[PLAN.md](PLAN.md); user-facing setup: [README.md](README.md).

## GitHub: always use the personal account

This is a personal project. For every GitHub operation (git push and fetch, `gh` commands, the
GitHub API, sandbox PRs), always use the personal account **`rvamsikrishna`**, never the work
account, which is `gh`'s active account on this machine. Don't switch the active account; pass
the personal token per command:

```bash
# gh and the GitHub API
GH_TOKEN=$(gh auth token --user rvamsikrishna) gh <command>

# git push / fetch: the token as a one-off header, never stored in the remote URL or git config
AUTH=$(printf 'x-access-token:%s' "$(gh auth token --user rvamsikrishna)" | base64 -w0)
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \
  GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $AUTH" git push
```

- Repository: `rvamsikrishna/assay`, **public** since 2026-12-09; `main` tracks `origin/main`.
  Push only when asked. Nothing from work may be committed: no work organisation, repository,
  account, email or PR link, in code, tests, docs or screenshots. Tests use `acme/...`; README
  media come from public PRs (`scripts/demo_server.py`).
- Sandbox for live checks: `rvamsikrishna/prwb-sandbox` (private; keeps its old name), fixture
  PRs from `scripts/seed_sandbox.py`. Post test reviews only there, never on real repos.

## Stack

- Backend: Python 3.12, uv, FastAPI bound to 127.0.0.1, SQLite through SQLAlchemy 2, Alembic.
  Jobs run in an in-process worker with the queue in SQLite; live updates over server-sent
  events (`/api/events`).
- Frontend: React 19, TypeScript, Vite, served as built files by FastAPI (`frontend/dist`).
- LLM: Anthropic SDK, or the user's own Claude Code CLI headless (`claude -p`), chosen in
  Settings > Model. A model per role (small tasks, reviewers, verification) in Settings > Models.
- Code access: app-owned bare git mirrors under the data folder; nothing is checked out.
- Secrets: the OS credential store via `keyring` (service `assay`): Windows Credential Manager,
  or the Keychain on macOS. Entered in Settings > Credentials (write-only API,
  `web/secrets_api.py`, returns masked hints only) or with `assay secrets`. An owner can instead
  be linked to a named account of the user's GitHub CLI (`github_cli.py`): the token is read from
  `gh auth token --user` when needed, never stored, and gh's active account is never used.

## Commands

Node 22 is not the global Node (that stays 16 on purpose); put it first on PATH for any npm work:
`export PATH="/c/ProgramData/nvm/v22.23.5:$PATH"` (bash) or
`$env:PATH = "C:\ProgramData\nvm\v22.23.5;$env:PATH"` (PowerShell).

| What | Command |
|---|---|
| Quick check (after each step) | `uv run python scripts/quick.py` (`--e2e` when the UI changed; `--all-tests` for the whole suite) |
| Full gate (once per feature, before the commit) | `bash scripts/check.sh` (or `scripts/check.ps1`) |
| Run the app | `uv run assay serve` (port 8765, opens a tab) |
| Hot reload | `uv run assay serve --dev` + `cd frontend; npm run dev` → http://127.0.0.1:5173 |
| Backend only | `uv run ruff check`, `uv run ruff format`, `uv run mypy`, `uv run pytest -q tests/test_x.py --no-cov` |
| Frontend only | in `frontend/`: `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`, `npm run e2e` |
| Secrets | Settings > Credentials, or `uv run assay secrets setup --owner rvamsikrishna` / `status` / `check` |
| Release wheel for colleagues | `uv run python scripts/build_release.py` → `dist/release/` (wheel + INSTALL.md); smoke test an install with `scripts/smoke_release.py --command <assay>` (not port 8765) |
| New migration | `uv run alembic revision --autogenerate -m "..."`, then edit it by hand |
| Test server for screenshots | `uv run python -m tests.e2e_server --port 8791 --data <fresh empty dir>` |
| Probing sandbox | `uv run assay probe status` / `check` (conformance kit in Docker); `ASSAY_DOCKER_TESTS=1 uv run pytest tests/test_probe_docker.py --no-cov` |

The gate is ruff, ruff format, mypy (strict, src and tests), pytest with coverage (90% minimum),
tsc, ESLint (no warnings), Vitest, the production build, and Playwright in Edge. It takes about
4 minutes (pytest ~3, on 8 workers with pytest-xdist): run it in the background. The quick
check runs ruff and mypy, the test files for the modules changed since the last commit
(`--base main` for the whole branch; every test when shared test plumbing changed), and the
frontend checks when the frontend changed.

## Code map

Backend, `src/assay/`:
- `cli.py` (entry point `assay`), `config.py` (Settings, data dir, legacy `prwb` carry-over),
  `features.py` (a change set reviewed as one feature, or as a batch, relation "batch": cross-checks after any PR changes, the
  overview job, the feature page's JSON; `groups.py` holds linking and chat scope),
  `services.py` (Services container, ChangeFeed for SSE), `jobs.py` (worker), `secrets.py`
  (tokens and gh links; the only token getters), `github_cli.py` (runs gh with GH_TOKEN and the
  like removed), `secrets_check.py` (Test buttons and `assay secrets check`).
- `web/`: `app.py` (FastAPI app, serves the SPA and injects the session token), `security.py`
  (Host/token/Origin checks, CSP), `serving.py` (uvicorn server with prompt shutdown),
  `api.py` + `*_api.py` (routes), `views.py` (JSON shapes; keep in step with `frontend/src/types.ts`).
- `pipeline/`: the analysis stages (`analysis.py`: ingest, triage, review, explain, anchor,
  merge, track, rules, verify, diagram, verdict), `specialists.py`, `merge.py`, `verify.py`,
  `incremental.py`, `tracking.py`, `drafts.py`, `draft_carry.py`, `budget.py`, `trial.py`,
  `feature_context.py` (the focus note and the sibling-PR digest every pack carries; no pipeline
  imports, so `common.py` can use it),
  `grouping.py` (large PRs: related-file groups, by rules then one small-model call if needed;
  stored in `run.config["groups"]`, each agent's group results on `AgentRun.group_results`).
- `follow_up/` (the follow-up review): `ledger.py` (each posted comment's status, replies,
  remaining count, the suggested review type), `points.py` (your own points checked against an
  analysis, added as findings), `replies.py` (the follow-up job: analyse new commits, then the
  reply checks), `asking.py` (a tool-using question with a JSON answer), `sources.py`. Routes in
  `web/follow_up_api.py`; replies are posted by `github/posting.py` with the review.
- `review/`: prompts, JSON schemas, agents and categories (the nine headings), anchoring,
  strictness, verdict. `analysis/`: context pack, signals, risk, secret scan, call sites, CI.
- `review/checklists/`: language checklists vendored from alibaba/open-code-review (see NOTICE), path matching, `.opencodereview/rule.json`.
- `github/`: REST client with ETag cache, reader, CI, `posting.py` (the only code that uses the
  write token; builds the exact review that the preview shows). `git/`: mirrors, diff parsing.
- `llm/`: gateway (masking, caching, cost logging), `claude_code.py`, `tool_server.py` (local
  MCP for chat/verifier tools), pricing. `db/`: models and engine. `migrations/versions/`.
- `probe/` (Phase 5, PLAN.md section 6): `protocol.py` (versioned JSON, result reading, judging),
  `plugins.py` (adapter and backend interfaces, entry-point discovery), `sandbox.py` (Docker
  backend; builds the locked-down `docker run`), `workspace.py` (head exported with git archive,
  secret files left out), `runner.py`, `conformance.py` (the kit), `python_adapter.py`,
  `ts_adapter.py`, `resources/` (the harnesses, run inside the sandbox; .txt so the app's
  linters leave them alone), `service.py` (jobs, runs, views, drafts), `planner.py` (model
  suggestions and typed words), `testcode.py` (a run as pytest or Vitest, and as a comment).

Frontend, `frontend/src/`: `pages/` (Dashboard, PrPage, FeaturePage, Agents, Rules, Costs, Settings;
the Follow-up tab is `components/FollowUpPanel.tsx` with `lib/followUp.ts`;
the feature workspace is `components/FeatureSwitcher.tsx`, `FeatureReviews.tsx` (post every PR's
review at once, `github/posting.py` `post_reviews`), `FeatureDiagram.tsx`, with `lib/workspace.ts`
and `lib/featureFlow.ts`),
`components/`, `lib/` (pure logic with unit tests: `prList.ts`, `features.ts`, `paste.ts`, `format.ts`, `diff.ts`,
`shields.ts`, ...), `api.ts` (every call sends `x-assay-token`), `types.ts`, `styles.css`
(design tokens with light and dark themes; no CSS framework). Probing: `components/ProbeTab.tsx`,
`ProbeEditor.tsx`, `ProbeResult.tsx`, `ProbeReplay.tsx`, `ProbingForm.tsx`; `lib/probe.ts`,
`lib/replay.ts`; the diagram replay is in `DiagramTab.tsx`.

Tests, `tests/`: `harness.py` (a Harness with fake GitHub, fake Anthropic and a real git
remote), `fakes.py`, `llm_fake.py`, `fake_claude.py`, `fake_gh.py` (conftest makes every test
fail if it reaches the real gh), `e2e_server.py` (the app against the fakes, with a fake gh,
for Playwright and screenshots), `probe_local.py` (a sandbox backend that runs harnesses on
this machine, not isolated, for tests and the e2e server). Frontend unit tests sit beside the
code (`*.test.ts(x)`); e2e in `frontend/e2e/`.

## Rules that must not break

- **Nothing is posted without the user's action.** Only `github/posting.py` reads the write
  token, and posting is refused unless it matches the preview the user saw (fingerprint) and the
  PR has no new commits. No automatic posting or approval, ever. Only posting creates a writable
  `GitHubRest(writable=True)`; every other client refuses anything but GET, HEAD and GraphQL
  queries, which is what keeps analysis read-only when the token comes from gh (it can write).
- **PR code runs only in the sandbox, and only where allowed.** Probing is off per repository
  until the user turns it on. The app (`probe/sandbox.py`), never a plugin, builds the container's
  lockdown: no network, read-only root and source, non-root, no capabilities, limits, and only
  fixed environment variables; no secret or data-folder path reaches it. Nothing runs from model
  output or typed words directly: they become probes the user runs.
- **Secrets** never go into SQLite, config files, logs, remote URLs or test fixtures. Outbound
  text to the model is masked at one point (`llm/gateway.py`); the logging filter redacts as a
  backstop. Never ask the user to paste a token or key.
- **Local security**: every request needs the expected Host; every `/api` request the session
  token; every state change an allowed Origin. Keep the CSP: `script-src 'self'` (no inline
  scripts; ship a file under `frontend/public/`), no remote images, fonts and assets served as
  files (`assetsInlineLimit: 0`; `font-src 'self'` blocks data: fonts).
- **Untrusted text** (PR text, model output) renders only through `components/Markdown.tsx`:
  sanitised, raw HTML skipped, images never loaded. shields.io badges are drawn locally from
  their URL, not fetched.
- **Every model change needs an Alembic migration** (`tests/test_db.py` compares them). New
  non-null columns get a server default so migrations survive real data; `migrate()` backs up
  the database first.

## Conventions

- Zero lint and type errors; fix causes, never suppress a rule (no `eslint-disable`, `noqa` only
  where the codebase already uses that pattern, e.g. `PLC0415` for lazy CLI imports).
- Comments are plain sentences that say why; match the surrounding density. UI text is plain
  English, short, and says what happens.
- Backend: `from __future__ import annotations`; routes return plain dicts shaped in `views.py`;
  tests use the Harness rather than mocks of internals.
- Frontend: pure logic goes in `lib/` with unit tests; components are tested with Testing
  Library by role and label; per-viewer state such as the dashboard view lives in sessionStorage
  with a validating parser. Keep aria-labels free of words the e2e tests look up by label
  (Playwright's `getByLabel("Show")` matches any label containing "show").
- Commits: an imperative subject line, then a body that says what changed and why. One feature
  per commit; stage paths explicitly (`git add <paths>`), never `git add -A` over folders that
  may hold the user's untracked files.

## Environment quirks (Windows)

- Python edit scripts must write bytes or `newline=""`: text mode writes CRLF and ruff format then
  flags the whole file. Git Bash's grep cannot see `\r`; check line endings with Python.
- Bash-tool heredocs mangle backslashes and apostrophes: write scripts and commit messages to
  a file and use `git commit -F`.
- Never run two gates at once (concurrent pytest runs make `tests/test_pr_agent.py` fail with
  exit 3221225794), and don't edit files while one runs. Stopping a background gate leaves its
  pytest running; wait for it (`tasklist //FI "IMAGENAME eq pytest.exe"`) before starting another.
- The user runs their own `assay serve` on 8765: never start another server there. The gate
  rebuilds `frontend/dist`, which that running server serves immediately; after backend or
  migration changes tell the user to restart it, or the new page meets the old API.
- Live checks with real models: use a scratch data dir (`build_services(Settings(data_dir=...))`),
  never the user's data in `%LOCALAPPDATA%\assay`.

## How the user works

- One step at a time: build, run the quick check, report real outputs (not claims), and ask
  before the next step. Run the full gate once per feature, before its commit, not after every
  step (agreed 2026-11-29). Verify UI changes visually (screenshots of the e2e test server) as
  well as with tests.
- Commit when asked, push when asked.
- Model source: the user's own Claude Code (Anthropic API credit ran out). Updated on 2026-11-21
  past 2.1.280 (auto-updates stay off), so every model works, including `claude-opus-5-5` for
  verification. Don't re-raise the subscription-policy point.

## Status

Phases 0–5 of PLAN.md are built and merged into `main` (probing, PR #1, merged 2026-11-21),
plus the rename to Assay, the visual design and a round of fixes. The review-quality work
(PLAN.md section 7, between Phases 5 and 6) is merged into `main` (2026-11-23): live run view,
`assay bench` on AACR-Bench, language checklists, anchor recovery, verifier changes, review
effort with plan and second round, and grouped review for large PRs. Its before-and-after bench
run (24 PRs, scratch folders under `D:/workspace/Personal/assay-bench`) came out flat: F1
0.332 before, 0.333 after, at about 20% more cost; precision is the weak spot. Next is
Phase 6, review style (style profile, writer step, learning from edits, outcome stats,
pending-review mode, retention): propose the step breakdown first.
