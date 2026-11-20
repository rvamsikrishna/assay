# Phase 0: findings

What was checked, how, and what it changed. Dated 2026-11-17.

## Confirmed

| Question | Result | Evidence |
|---|---|---|
| Can a mirror fetch a private PR on Windows without storing a token? | Yes. | `Mirror` fetched all four sandbox PRs over HTTPS with the token passed through `GIT_CONFIG_*` environment variables. The token was absent from the mirror's config afterwards. |
| Does the local diff match GitHub's? | Yes, for all four fixture PRs, including a rename and a 12-file change. | Per-file path, status, additions and deletions compared with `GET /pulls/N/files`. |
| Does the batched review endpoint accept file-level comments? | **No.** GitHub returns 422: `subjectType` is not defined on `DraftPullRequestReviewComment`. | Comments that cannot be anchored to a diff line go into the review body, as the plan's fallback said. Implemented in `github/posting.py`. |
| What happens if a pending review exists? | GitHub returns 422 "User can only have one pending review per pull request". The author sees their own pending review in `GET /pulls/N/reviews` with state `PENDING`. Pending reviews can be deleted. | Posting checks for the user's pending review first and refuses with a clear message. |
| Do subprocesses work under the server on Windows? | Yes. All git work runs in worker threads, not on the event loop, which sidesteps the Windows event-loop limitation entirely. | The real server, worker and browser tests run on this machine. |
| Diff library | Neither candidate was used. The viewer renders the server's parsed diff directly. | The line numbers the viewer shows are then exactly the ones used for anchors and posting, which removes a class of mismatch bugs. Highlighting is whole-file (lowlight), split and unified layouts, context expansion, inline widgets and multi-line selection are all implemented and tested. |

## Changed from the plan

- **Git authentication uses the read-only token, not Git Credential Manager.** SSH to GitHub is refused from this machine, and Credential Manager is signed in to a different account and would prompt from a background process. The read token is handed to git through environment variables only: never in a remote URL, never in a config file, and credential helpers are disabled for those calls so nothing can prompt. The token needs `Contents: read`.
- **One test review exists on sandbox PR #3**, from the pending-review check. Its text says it is a test artifact.

## Confirmed with the real tokens (2026-11-18)

| Check | Result |
|---|---|
| Both fine-grained tokens and the Anthropic key work | `assay secrets check`: all ok; all three models available. |
| Read token fetches over git | Mirror fetched PR #1 with it. |
| Read token **cannot** post | GitHub refused a review with 403. |
| Write token can post | Created a pending review, then deleted it. |
| Analysis posts nothing | After two analyses of PR #1: 0 reviews, 0 inline comments, 0 conversation comments. |
| Live analysis | PR #1: SQL injection (critical), committed password, missing-parameter error, missing tests. $0.02-0.03 per run. |
| Live post matches the preview | One review with 6 inline comments on PR #1; lines, sides and bodies matched the preview. The same preview could not post a second time (409). |
| Stale-head guard | After a new commit on the PR branch, preview refused: "The PR has new commits". GitHub's API reports the new head a few seconds after a push; until then nothing can detect it. |

Two bugs found by the live run, both fixed with tests:

- A finding about a masked secret quoted the `[REDACTED ...]` placeholder and was wrongly marked unanchored. The anchor check now treats a placeholder as matching the hidden text.
- GitHub's per-review comment listing omits `line` and `side`, so posted comment links were never recorded. Posting now reads the PR-wide listing, filtered to the review.

## Still open

1. Whether your organisation allows fine-grained tokens for the work repos (risk 2 in the plan).
2. ~~The model and the local secret scanner can report the same committed secret twice.~~ Resolved in Phase 3 step 1: overlapping findings are merged (stage 5), and the scanner's finding absorbs the model's. Live on PR #1, the hard-coded password appears once, sourced from `secret-scan` and `security`.

## PR-Agent (checked in Phase 3 step 7)

- PR-Agent 0.50.0 installs and runs on Windows (Python 3.12, in its own virtual environment).
- It is run in its plain-diff mode (`--diff-file`), not with a PR URL: the app writes the masked
  diff and the changed files at the head into a private temporary folder. PR-Agent then never
  contacts GitHub, needs no token, and has nothing to post to.
- Two things found on the way: the diff file must have LF line endings (CRLF fails to parse
  with "Hunk is longer than expected"), and plain-diff mode reads files for context from its
  working directory, so it must run in that private folder. Some settings
  (`fallback_models`) are refused as arguments and go in a config file passed with
  `--extra_config_url`.
- Its JSON has file and lines but no quoted code, severity or heading, and reports token usage
  (prompt and completion totals). The recorded output is kept in
  `tests/fixtures/pr_agent_0_50_0_review.json` as a contract test.
- Live on sandbox PR #1: 4 findings in about 30 seconds for $0.014; all merged with the
  specialists' findings on the same lines.
