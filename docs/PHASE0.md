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

## Still open (needs your tokens)

These were checked with your `gh` login standing in. They need repeating with the fine-grained tokens:

1. Fine-grained tokens work for `rvamsikrishna/prwb-sandbox` (`uv run prwb secrets check`).
2. The read token can fetch over git (`Contents: read`) and read PRs, comments, checks and statuses.
3. The read token **cannot** post (try posting with it once; GitHub should return 403).
4. Your organisation allows fine-grained tokens for the work repos (risk 2 in the plan).

## Not started

PR-Agent (Phase 3) is not installed or tested; nothing in Phases 1–2 depends on it.
