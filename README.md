# Assay

A pull request review assistant that runs on your own machine. Paste a PR link and Assay
reviews it with Claude: an assessment under nine headings with a rule-based verdict and risk
score, the diff with findings under the lines they point at, a chat that reads the code, a
diagram of the change, and draft review comments. You choose the comments, see exactly what
will be sent, and post one batched review. **Nothing reaches GitHub until you press Post.**

https://github.com/user-attachments/assets/9f7d7270-85d0-48f8-80bb-b441480a2195

*The walkthrough reviews public pull requests from Django, Celery, FastAPI, Pydantic, httpx,
requests and pytest. Every finding, answer and draft in it is real model output, unedited.*

## What it does

**A queue of pull requests, worst first.** Paste one or several links (add a note on what to
focus on). Each PR gets a verdict, a risk score and its findings by severity; open PRs are
checked for new commits while the app runs.

![The pull request list, sorted by risk](docs/images/dashboard.png)

**A verdict you can trace.** The verdict comes from rules over the findings (severity, whether
the verifier confirmed them, what the PR touches), not from the model's mood, and it says why.
The overview explains why the change exists, how it works, and the order to read the files in.

![A PR's overview: verdict, risk score and summary](docs/images/overview.png)

**Findings that were checked.** Several reviewers (security, correctness, tests, breaking
changes and more, chosen per PR) look at the change. A verifier then reads the code with tools
and confirms or refutes each serious finding, quoting the lines. Here it confirms that the PR's
new "encryption" of password-reset ids is a fixed XOR keystream anyone can reverse.

![A security finding confirmed by the verifier, with the code it quoted](docs/images/assessment.png)

**Findings in the diff.** Each finding sits under the lines it points at, next to existing
review comments from GitHub and its drafted comment. Shortlist or dismiss it where you read it.

![The diff with findings and a draft comment inline](docs/images/diff.png)

**Ask about the code.** Select lines and ask; the answer cites lines you can click back into
the diff, and can be kept as a note that later reviews of the repository read.

![A chat answer about the selected lines](docs/images/chat.png)

**The change as a diagram.** Drawn from the diff and checked against it: what was added or
modified, how the parts call each other, and which parts carry findings. Click a part to see
its findings and open its code.

![The flow diagram with a part selected](docs/images/diagram.png)

**Draft comments, then exactly what will be sent.** Drafts are written from the findings in
your repository's strictness; edit them, pick the ones to send, and choose the verdict. The
preview is the request itself: posting is refused if it differs from what you saw or the PR has
new commits since.

![Draft comments chosen for the review](docs/images/drafts.png)

![The preview of the review as it will be posted](docs/images/preview.png)

**Watch an analysis run.** Each stage and each reviewer as it works: why it was chosen, the
model, the time, the tokens and the cost, against a spending cap per PR.

![An analysis in progress](docs/images/live-run.png)

**Costs and reviewers you control.** Every model call is logged with its cost. Reviewers'
prompts can be edited (as new versions), turned off, or added; findings you keep dismissing
can become rules.

![The costs page](docs/images/costs.png)

Also: [features and batches across several PRs](#a-focus-note-and-features-or-batches-across-several-prs),
follow-up reviews that track the comments you posted and the replies to them,
[language checklists and repository rules](#language-checklists-and-repository-rules),
[large PRs reviewed in groups](#large-prs-review-in-groups), and
[probing](#probing-run-a-function-from-the-pr): running one changed function in a locked-down
Docker sandbox.

## How it stays safe

- **Local and single-user.** A web app on `127.0.0.1` with a per-session token; requests from
  other origins are refused. Data lives in a local SQLite database.
- **Read-only until you post.** Analysis uses a read-only GitHub token (or a client that refuses
  writes); only the Post button uses write access, and only for the review you previewed.
- **Secrets stay in the OS credential store** (Windows Credential Manager or the macOS
  Keychain), never in the database, config files or logs. Text sent to the model is masked for
  secrets first.
- **PR text and model output are untrusted.** They are rendered sanitised, without raw HTML or
  remote images, so a prompt-injected PR cannot leak data through the page.
- **PR code never runs**, except in probing: off per repository until you allow it, and then
  only in a container with no network, no secrets and a read-only copy of the code.

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 22, to build the frontend
- git 2.31 or newer
- Claude: an [Anthropic API key](https://console.anthropic.com/), or your own
  [Claude Code](https://claude.com/claude-code) signed in to your Claude plan
- Docker Desktop, for probing only
- Microsoft Edge, for the browser tests only

## First run

```bash
git clone https://github.com/rvamsikrishna/assay.git
cd assay
uv sync
cd frontend && npm ci && npm run build && cd ..
uv run assay secrets setup --owner <github-owner>   # or link your GitHub CLI; see Secrets
uv run assay secrets check
uv run assay serve
```

`serve` opens `http://127.0.0.1:8765/`. Data (database, git mirrors, logs) lives in
`%LOCALAPPDATA%\assay` on Windows, `~/Library/Application Support/assay` on macOS and
`$XDG_DATA_HOME/assay` (by default `~/.local/share/assay`) on Linux; set `ASSAY_DATA_DIR` to
use another folder. Repositories are read from bare git mirrors in that folder; nothing is
checked out.

The design and its reasons are in [PLAN.md](PLAN.md).

## Secrets

Secrets live in the operating system's credential store (service name `assay`): Windows
Credential Manager on Windows, the Keychain on macOS. They are never written to the database or
a file. Add, replace, test and remove them in **Settings → Credentials**, which lists what is
already stored (masked, e.g. `github_pat_****9f2c`; a saved value is never shown again), or on
the command line, where `setup` asks for each value with hidden input:

| Secret | What to create |
|---|---|
| GitHub read-only token | Fine-grained token. Resource owner: the owner given with `--owner`. Repository access: only the repos to review. Repository permissions, all **read-only**: Contents, Pull requests, Issues, Actions, Commit statuses, Metadata. Fine-grained tokens cannot read check runs (GitHub offers them no Checks permission), so CI failures come from GitHub Actions jobs and their logs and from commit statuses; annotations with file and line need a token that can read check runs (classic). |
| GitHub write token | A **second** fine-grained token, same owner and repos. Repository permissions: Pull requests **read and write**, Metadata read. Used only when you press "Post review". |
| Anthropic API key | From console.anthropic.com, in a workspace with a spend limit. Not needed if you use your own Claude Code (below). |

A fine-grained token covers one owner. Repos under another user or organisation need their
own pair: run `setup` again with that `--owner`.

```powershell
uv run assay secrets status                              # what is stored, masked
uv run assay secrets set github-read --owner <owner>     # set or replace one value
uv run assay secrets delete github-write --owner <owner>
```

### Or use your GitHub CLI

If you already use the GitHub CLI (`gh auth login`), you can skip the tokens. In **Settings →
Credentials → Add → Use GitHub CLI**, pick one of gh's accounts, tick the owners whose pull
requests you review (the account itself and its organisations), and choose whether reviews you
post go out as that account. On the command line:

```powershell
uv run assay secrets gh accounts                                  # gh's logins and scopes
uv run assay secrets gh link --owner <owner> --account <login>    # add --no-post to keep posting off
uv run assay secrets gh unlink --owner <owner>
```

- The token stays in gh. Assay asks `gh auth token --user <login>` for it when needed and keeps it
  in memory for five minutes, so signing out of gh or revoking the token takes effect here too.
- Assay uses the account you named, never gh's active one, so `gh auth switch` changes nothing.
- A gh token has the `repo` scope, which can write. Assay reads through a client that refuses
  writes and posts only when you press "Post review". With tokens, GitHub itself enforces the
  read-only side; with gh, Assay's code does.
- A stored token still wins for its role, so you can read with gh and post with a write token, or
  the other way round.
- Needs gh 2.40 or later. An organisation that restricts OAuth apps must allow the GitHub CLI.

## Model: an API key or your own Claude Code

Settings → Model chooses where model requests go:

- **An Anthropic API key** (the default): billed per call to that key.
- **My Claude Code**: your installed `claude` CLI, signed in with your own Claude plan. The
  app runs it headless (`claude -p`) with its own prompts, none of Claude Code's tools and none
  of your Claude Code settings or CLAUDE.md; chat and verification read code through the app's
  own read-only tools, served to it over a local MCP endpoint. The app never sees your Claude
  credentials. Calls count against your plan's usage limits, and the costs shown are Claude
  Code's estimates. Install Claude Code, sign in once with `claude`, and press **Test**, which
  tries each model the app uses. Newer models need a newer Claude Code: if yours rejects one,
  pick another for that role under **Models** (small tasks, reviewers, verification), such as
  `claude-sonnet-5-5` for verification.

## New commits and review requests

While `serve` runs, the app checks open PRs for new commits every 5 minutes (set on the
dashboard; "never" turns it off). Settings → Review requests can also add PRs where your review
is requested, searched once per owner with that owner's read token, and queue an analysis of
each. It is off until you turn it on. At most five PRs are added per check, drafts wait until
they are ready, PRs already in the app are left alone, and each analysis follows the spending
limits. You can limit it to a list of repositories.

## Picking findings for your review

While you read the diff, each finding's line has **Shortlist** (and **Dismiss**); the finding's
card on the Assessment tab has the same, and `i` shortlists the finding under the cursor. A
shortlisted finding's comment is written already included, even where the repository's
strictness would leave it out (a nit under Standard, say); if its comment is written already, it
is included at once. On the Review tab, "Write the shortlist only" drafts just the findings you
picked instead of a comment per finding. Including or leaving out a finding's draft on the
Review tab picks or drops the finding too, and your picks carry over when the PR is analysed
again.

## A focus note, and features or batches across several PRs

Type anything besides the links in the Analyse box and it becomes a focus note: "check the
refund flow stays idempotent". Every reviewer, the verifier and chat read it with the
repository instructions. Change it later on the PR page under "Focus for the reviewers"; it
applies from the next analysis.

With two or more links, choose how to review them under "How to review them" (and give the
group a name if you like). "As one feature" is for one change split across services or stacked
branches; "As one batch" is for the same change made in several repositories, such as a
dependency upgrade (below). The PRs are linked, the note goes to the whole group, and its page
opens:

- Each PR is still analysed on its own, but every reviewer also gets a summary of the other
  PRs (their summaries, changed files, and the diffs of files that look like interfaces:
  routes, schemas, types, events, clients). The contract check, which compares the PRs with
  each other, waits until all of them are analysed. When any PR changes later, the others get
  a cross-check: only the contract check runs again; everything else is kept.
- Once every PR is analysed and cross-checked, the model writes an overview: what the feature
  does end to end, the order to merge and deploy the PRs, the flow across services, and risks
  between the PRs.
- A strip above the feature page and above each of its PRs' pages switches between them in one
  click, or with `[` and `]`; each PR opens on the tab you left it on.
- The feature page lists the PRs, every PR's findings (worst first), the mismatches found
  between them, and every PR's draft comments, which you can edit and pick there. For a feature
  (not a batch) it also joins the PRs' diagrams into one: a band per PR, with lines where one
  PR's code reaches another's (from the overview) and red dashed lines where a mismatch sits.
- Each PR still gets its own review on GitHub. Post them one at a time from each PR's page, or
  all at once from the feature page: choose each PR's verdict (Comment by default) and summary,
  preview every review together, then press Post. Every review is checked with GitHub first and
  none is posted unless all of them can be; approving a PR Assay says needs changes is flagged in
  the preview.
- On the dashboard a feature is one row with its PRs under it (the highest risk, the worst
  verdict, the totals). Linking PRs from the Related changes card makes a feature too.

A batch works the same way, with three differences:

- The summary of the other PRs shows their dependency files first (`package.json`,
  `pyproject.toml`, requirements files, `go.mod`, `.csproj`, Dockerfiles, tool-version files and
  the like), then other diffs while the budget lasts; lockfiles show up in the changed-file list.
- The contract check looks for the PR that differs from the rest instead of mismatched
  interfaces: another target version, a step the others take that it leaves out (a lockfile, a
  second manifest, CI, a code change for a breaking change), or a change the others do not make.
- The overview says what each PR changes, which PRs differ from the rest, and the risks across
  the batch, instead of a merge order and a flow.

Switch between a feature and a batch on the group's page under "Review as"; the PRs are
cross-checked again and the overview is written again.

## Language checklists and repository rules

Reviewers get a short checklist for each kind of file in the PR (70 in all: Python, SQL,
TypeScript/JavaScript, Terraform and more), chosen by file path; documentation and plain
text get none. The Checks panel lists the checklists an analysis used. Turn them off per
repository in Settings → Repositories → the repository → Use language checklists.

A repository can add its own rules in `.opencodereview/rule.json`, read from the branch the PR
targets (so a PR cannot change its own rules):

```json
{"rules": [{"path": "**/*.sql", "rule": "docs/sql-review.md", "merge_system_rule": false}]}
```

`path` is a glob; `rule` is the rule's text or a `.md`/`.txt` file in the repository. The first
matching entry applies to a file. With `merge_system_rule` true (the default) the rule is added
to the built-in checklist; with false it replaces it for those files. A broken file is ignored
and noted under "Also used". The checklists and the rule-file format come from
[alibaba/open-code-review](https://github.com/alibaba/open-code-review) (Apache-2.0; see
`NOTICE`).

## Large PRs: review in groups

When a PR's diffs do not fit one review (400,000 characters of diff and surrounding code), it is
split into groups of related files and every check reviews each group, so no file is left out.
Related files stay together: a test with its source, an interface with its implementation,
translations of the same messages, then files of one folder, at most 10 files a group. Only if
that has to mix unrelated folders is a small model asked once to group the files; anything
odd in its answer is fixed in code, and a failure keeps the folder grouping. A single file too
large for a group is reviewed in parts. The cost estimate counts every group, Run progress shows
"3 of 5 groups" for each check, and the Checks panel lists the groups. A file counts as not
reviewed only when its group failed or the spending cap stopped it. Explanations, the diagram
and PR-Agent still read the whole PR. After
[alibaba/open-code-review](https://github.com/alibaba/open-code-review) (Apache-2.0).

## Probing: run a function from the PR

The Probe tab calls one changed function in a sandbox, with arguments you choose, words you
type ("pass an empty list") or cases the model suggests, and shows what it returned, raised,
printed and called. With "Record each step" on (Python), you can replay the run line by line,
and follow it over the flow diagram. A run can become a draft review comment or a unit test
(pytest or Vitest) to copy.

- It needs **Docker Desktop**, running. The sandbox has no network, a read-only copy of the head
  commit, no access to your files or secrets, and limits on time, memory and processes.
- Running code is **off for every repository** until you allow it, in Settings → Probing or on
  the Probe tab. Allow it only for repositories you trust: it is still code from the PR.
- Outside services and SDKs (notifications, Firebase, HTTP) never really run. A call that
  reaches for the network is refused and named, so you can stub it; stubs return a value, raise
  an error, or fake a whole package and record every call.
- Dependencies are installed once per lockfile (requirements.txt or pyproject.toml for Python;
  package-lock, pnpm or yarn for TypeScript, with install scripts off) into a cached image. That
  step has network access; the first run of a repository takes a few minutes.
- Python and TypeScript/JavaScript are built in. Other languages and sandboxes are plugins:
  Python packages with an `assay.probe_adapters` or `assay.probe_backends` entry point
  ([src/assay/probe/plugins.py](src/assay/probe/plugins.py) describes both).

```powershell
uv run assay probe status   # the installed languages and sandboxes, and whether Docker answers
uv run assay probe check    # the conformance kit against every adapter, in Docker
```

## Optional: PR-Agent

PR-Agent can run as one more agent, a second opinion whose findings are merged with the others.
It is off by default, and it calls the Anthropic API itself, so it needs the API key even when
the app uses your Claude Code. To use it:

```powershell
uv run assay pr-agent install   # PR-Agent 0.50.0 in its own environment under the data folder
uv run assay pr-agent status
```

Then enable "PR-Agent baseline" on the Agents page. It reviews the same masked diff as the
other agents, without access to GitHub, and adds about $0.01–0.02 per PR.

## Benchmark: AACR-Bench

`assay bench` measures the review against [AACR-Bench](https://huggingface.co/datasets/Alibaba-Aone/aacr-bench)
(Apache-2.0): PRs on public GitHub repositories with review comments that experts checked.
It reviews each PR with the normal pipeline, pinned to the commits the comments were written
against, then a judge model decides which reference comments each finding matches, as the
dataset's own evaluator does (precision, recall and F1, overall, per language and per agent).
Each number comes twice from the same judgements: file-level (a finding matches a reference
anywhere in the same file, the evaluator's default) and line-level (it must also overlap the
reference's lines on the same diff side, the stricter score the AACR-Bench paper reports).

It only ever uses a scratch data folder given with `--data`, and refuses your own
(`%LOCALAPPDATA%\assay`). Nothing is posted to GitHub. It does use your model usage: every PR
is a full analysis, and every finding one judge call. Repositories are mirrored in full, so the
default slice skips repositories over 500 MB on GitHub (`--max-repo-mb`).

```powershell
$scratch = "D:\scratch\assay-bench"
uv run assay bench fetch --data $scratch            # the pinned dataset (v2 by default)
uv run assay bench run --data $scratch --slice small-20 `
  --languages python,typescript,go,java --max-prs 20 --github-owner <owner>
uv run assay bench score --data $scratch --slice small-20
```

`--github-owner` names whose stored read token reads the public repositories. Model calls go to
your own Claude Code unless `--source api` is given, using the default model per role
(`--model ROLE=MODEL` changes one). Repositories whose size GitHub does not report are left
out unless `--allow-unknown-size` is given. `score` leaves out unanchored findings
(their quote was not found in the code) unless `--include-unanchored` is given. Both `run` and
`score` resume where they stopped. Results go to `<scratch>\bench\<slice>\results.json` and
`report.md`, with each number's 95% interval over the slice's PRs, the score of only what the PR
page shows by default, duplicates, and each half of the slice (tune on one, report on the
other). `unmatched.md` lists findings that matched no reference, for you to mark as real issues
or not, since the references are incomplete.

A slice of 20 PRs moves F1 by about ±0.06 between runs, so compare two runs with:

```powershell
uv run assay bench compare $before\bench\small-20\results.json $after\bench\small-20\results.json
```

It pairs the runs PR by PR and says whether the change is clear or within the noise.

One run per side often cannot tell, so run each side (arm) several times. Each trial needs its
own scratch folder: run again in the same folder, a PR's analysis would carry the earlier
findings forward instead of reviewing afresh. `--same-prs-as` gives a new folder the first
one's PRs (each folder fetches the dataset and mirrors the repositories again):

```powershell
foreach ($n in 2, 3) {
  uv run assay bench fetch --data "$scratch-$n"
  uv run assay bench run --data "$scratch-$n" --slice small-20 --same-prs-as $scratch `
    --languages python,typescript,go,java --max-prs 20 --github-owner <owner>
  uv run assay bench score --data "$scratch-$n" --slice small-20
}
uv run assay bench compare `
  --before $scratch\bench\small-20\results.json "$scratch-2\bench\small-20\results.json" `
  --after $after\bench\small-20\results.json "$after-2\bench\small-20\results.json" `
  --out D:\scratch\comparison.md
```

`compare` averages each PR over its arm's trials and gives, for both metrics, precision, recall
and F1 per arm with intervals, the paired change with its interval and in percent, and each
trial's F1; then review cost, tokens by kind (input, cache write, cache read, output) and
findings per PR, with the change in percent. It prints this and writes it as markdown (by
default `comparison.md` beside the first after results). Results scored before the line-level
metric and token counts existed lack them; score those runs again to add them (judgements are
cached, so it makes no new judge calls).

## Live checks with a sandbox repository

`scripts/seed_sandbox.py` opens fixture PRs in a repository of your own, to try the whole flow
on GitHub, posting included, without touching real code:

```bash
uv run python scripts/seed_sandbox.py --repo <you>/<sandbox> --gh-user <your gh login>
```

| PR | What it exercises |
|---|---|
| Sort orders by a query parameter | SQL injection and a hard-coded password |
| Add customer to orders | An unsafe migration and an N+1 query |
| Rename helpers module | A rename-only change |
| Add reporting metrics | A 12-file change |
| Show order totals in pounds | A failing CI run and the issue it fixes |

After `secrets check` passes:

1. Paste the first PR's link on the dashboard and wait for the verdict. Confirm on GitHub that
   nothing appeared on the PR.
2. Open the PR, read the assessment, open Changes, generate a review, select comments,
   preview, and post. Confirm the review on GitHub matches the preview.
3. Push a commit to the PR's branch, then try to post again without re-analysing: the app must
   refuse because the PR has new commits.

## Working on the frontend: hot reload

`serve` uses the built frontend, so edits show only after `npm run build`. For hot reload, run
the server in dev mode and the Vite dev server beside it, in two terminals:

```bash
uv run assay serve --dev
```

```bash
cd frontend && npm run dev
```

Open `http://127.0.0.1:5173/`; it updates as you save. The dev server forwards `/api` to the
app and takes the session token from the app's page, so restarting `serve` needs only a page
refresh. `--dev` changes one thing: state-changing requests may also come from
`http://127.0.0.1:5173` (and `localhost:5173`). Set `ASSAY_BACKEND` if `serve` runs on another
port.

## Sharing a release

Others can install Assay from one wheel file, on Windows, macOS or Linux, without access to
this repository and without code signing (uv installs it; nothing is an executable download):

```powershell
uv run python scripts/build_release.py
```

This builds the frontend, packs it into the wheel (`assay/frontend_dist`, which git ignores),
checks the wheel holds the frontend, migrations, probe harnesses, checklists and NOTICE, and
writes the wheel and [docs/INSTALL.md](docs/INSTALL.md) to `dist/release/`. Send both files;
INSTALL.md is the install guide. Raise `version` in `pyproject.toml` before each release so
`uv tool install --force` upgrades are easy to tell apart. The wheel holds the Python source,
so anyone who installs it can read the code.

To check an installed copy starts and serves, use another port than 8765:
`uv run python scripts/smoke_release.py --command <path to the installed assay>`.

The **Platforms** workflow (`.github/workflows/platforms.yml`) builds the wheel, installs and
starts it on the systems you tick in **Actions → Platforms → Run workflow** (Linux, Windows,
macOS), and keeps the wheel and INSTALL.md as a download on the run's page. Tick **Also run
the tests** to run the backend and frontend tests there too (about 25 minutes per system). Only
ticked systems start a runner; on a private repo a minute counts 1× on Linux, 2× on Windows and
10× on macOS. A `v*` tag runs Linux only, with the tests.

## Screenshots and the walkthrough video

The pictures above are recorded, not mocked up: the real app reviewing public pull requests,
with your own Claude Code and read-only GitHub access. To record them again:

```bash
# 1. The app with a scratch data folder, secrets kept in memory, and read-only access to the
#    public owners through your GitHub CLI login. No write access exists, so nothing can post.
uv run python scripts/demo_server.py --data <empty folder> --gh-user <your gh login> \
  --owner django --owner celery --owner fastapi --owner pydantic --owner encode --owner psf
# 2. Paste the PRs on http://127.0.0.1:8792/ and wait for their analyses, then:
cd frontend
npx playwright install ffmpeg          # once: Playwright's video encoder
DEMO_PASTE=<a public PR not in the list yet> npx playwright test -c playwright.demo.config.ts
```

The screenshots go to `docs/images/`; the video is `frontend/demo-results/*/video.webm`
(GitHub plays a video inline only when it is uploaded through its web editor, so it is not kept
in the repository).

## Quality checks

One command runs everything: ruff, mypy (strict), pytest with coverage, TypeScript,
ESLint (strict, no warnings), Vitest, the production build, and Playwright in Edge.

```bash
bash scripts/check.sh      # or .\scripts\check.ps1 in PowerShell
```

The browser tests start the real app against a fake GitHub and a fake Anthropic API
(`tests/e2e_server.py`); nothing leaves the machine.

## License

MIT; see [LICENSE](LICENSE). The language checklists and the repository rule format come from
[alibaba/open-code-review](https://github.com/alibaba/open-code-review) under Apache-2.0; see
[NOTICE](NOTICE).
