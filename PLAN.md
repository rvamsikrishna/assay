# Assay: Plan

Plan only; nothing is built yet. It assumes the answers you gave: GitHub.com, Anthropic API with tiered models, no stack preference, about 95% private repos that are often already cloned locally, past review comments stay on your machine, and 15–50 PRs a week of mixed size.

## 1. Findings: what PR-Agent can and cannot do

**Basis.** I read the docs at docs.pr-agent.ai and the source at commit `4ae117c` (17 Nov 2026). I did not run PR-Agent, so nothing here is confirmed on Windows yet.

Things that differ from your description:

- The tool pages moved: `/tools/describe/` and the others return 404. They are now under `/commands/`.
- `github.com/qodo-ai/pr-agent` redirects to `The-PR-Agent/pr-agent`. The README calls it "a community-maintained legacy project of Qodo". It is MIT-licensed, needs Python 3.12+, and is very active (the latest commit was today).
- `improve` is no longer a separate tool. It now runs `review`, and a review finding can carry a code fix.

**The capture constraint.** Your memory is right, and the mechanism is better than you described.

- `[config] publish_output` exists and defaults to `true`. With it `false`, the source gates every write I could find: comments, the progress comment, inline comments, labels, approvals, the merge status check and external sinks.
- Passing `--config.publish_output=false` as a command argument is applied after the reviewed repo's own `.pr_agent.toml`, so the repo cannot switch it back on.
- `--json-output <file>` writes the structured result for `review`, `describe` and `ask`. This is the capture path to use. The Python entry point `cli.run_command()` returns only an exit status.
- Review findings do carry anchors: each has `relevant_file`, `start_line`, `end_line`, a short header, a description, and optionally `existing_code` and `improved_code`. The line numbers are produced by the model, so the app must check them against the diff.
- The review JSON has no severity and no category beyond a one- or two-word header. A 0–10 confidence appears only when `min_finding_confidence` is set above 0.

| # | Feature | What PR-Agent gives | What it lacks |
|---|---|---|---|
| 1 | Intake and queue | Nothing. One PR per CLI invocation. | Queue, progress, failure states. |
| 2 | Tracking and history | Nothing. It is stateless apart from the comments it posts. | All of it. |
| 3 | Assessment | `review`: up to 6 findings by default (`num_max_findings`), free-text security concerns, tests yes/no, effort 1–5. Opt-in: risk level, a merge recommendation (`no_concerns_found`, `needs_review`, `changes_required`), failure modes, priority files, ticket compliance. | Severity, your nine headings, "checked and clean" versus "not checked". Its prompt limits findings to bugs, security and significant performance, and tells the model not to flag design choices. It sees diff hunks plus a few context lines, not the surrounding code. |
| 4 | Explanation | `describe`: title, type, summary, and a per-file walkthrough. | A reading order. |
| 5 | Flow diagram | `describe` emits a Mermaid flowchart as text. | Nodes tied to hunks, added/changed/removed status, findings on nodes. |
| 6 | Diff viewer | Nothing. | All of it. |
| 7 | Questions | `ask`: one question, one free-text answer, captured in JSON. | Multi-turn memory (its history comes from the PR's comment thread), structured file and line references. `ask_line` cannot be captured: with publishing off it only logs the answer. |
| 8 | Review comments | The same `review` findings, with fixes of up to 10 lines. | Severity, category, your wording. |
| 9 | Posting control | `publish_output=false`. | Any way to post a chosen subset later. The app must post through the GitHub API. |
| 10 | Review style | A free-text `extra_instructions` field. | Learning from history. |
| 11 | Specialist agents | One prompt, one pass. | Triage, multiple agents, merging. |

**What PR-Agent ends up being used for: very little.** Once the specialist agents, triage, diagram, chat and style profile are direct Claude calls, PR-Agent contributes one thing: an independent general review pass whose findings are merged with the others. Nothing else depends on it.

**Recommendation: keep it, as one optional agent, added in Phase 3.**

- For keeping it: it is a second opinion with separately maintained prompts, so agreement between it and a specialist agent is a cheap confidence signal. It also brings ticket-compliance checks and the community's ongoing prompt work.
- Against: a second Python environment with about 40 pinned dependencies to keep patched, one extra LLM pass per PR that cannot share the prompt cache, and a JSON shape that is defined by fast-moving code and not documented as a contract.
- How to decide later: every finding records its source agent. If, after about 50 PRs, almost no finding you act on came only from PR-Agent, disable it. Removing it is deleting one adapter.

## 2. Architecture and stack

One local process, one database file, one browser tab.

| Part | Choice | Why |
|---|---|---|
| Backend | Python 3.12, FastAPI, bound to `127.0.0.1` | Same language as PR-Agent and the Anthropic SDK; one runtime. |
| Storage | SQLite (with FTS5 for search) through SQLAlchemy | One file, survives restarts, trivial backup. SQLAlchemy keeps a move to Postgres open. Alembic migrations from Phase 1, because the schema changes in every phase. |
| Jobs | An asyncio worker in the same process, with the queue in a SQLite table | No Redis or Celery. Jobs left `running` at a crash are re-queued on start and resume at the last finished stage. |
| Live updates | Server-sent events | Progress and chat streaming without a websocket layer. |
| Frontend | React, TypeScript, Vite; built files served by FastAPI | The diff viewer and flow canvas need a rich client. |
| Flow canvas | React Flow (`@xyflow/react`) with ELK layout | Node-and-edge canvas in the n8n style, with custom nodes. |
| Diff viewer | A React diff library, chosen by a half-day spike between `@git-diff-view/react` and `react-diff-view` | I have not evaluated either in this session. Requirements: split and unified, syntax highlighting, inline widgets, multi-line selection, context expansion. |
| LLM | Anthropic Python SDK, direct | Structured outputs, prompt caching, usage fields for cost tracking. |
| Code access | App-owned bare git mirrors, seeded from your existing clones | Private repos need local reads. The app never touches your working trees. |
| Secrets | Windows Credential Manager through `keyring` | Tokens are never in SQLite, config files or logs. A log filter redacts them as a backstop. |

**Code access in detail.** For each repo the app keeps a bare mirror in its data folder. It is created from your existing clone when one is found (fast, no large download) and is then independent of it. For a PR the app fetches `refs/pull/N/head` and reads everything with `git diff`, `git show <sha>:<path>` and `git grep <sha>`. Nothing is checked out. This gives the full diff without GitHub's truncation of large patches, unlimited context expansion in the viewer, and surrounding code for agents and chat. Fetches authenticate through Git Credential Manager, which your existing clones already use, so the app never handles a token for git and none is written into a remote URL or config file.

**How PR-Agent is invoked: CLI subprocess in its own virtual environment.**

```
python -m pr_agent.cli --pr_url=<url> --json-output <tmp.json> review
    --config.publish_output=false --config.publish_output_progress=false
```

- Not the Python API: `run_command()` does not return the result, its settings object is process-global (concurrent PRs in one process would rely on internals), and its pinned dependencies would constrain the app's.
- Not Docker: Docker Desktop is a large extra moving part on Windows and adds nothing for a single user.
- The cost is a few seconds of start-up per call.

**Two GitHub tokens.** A read-only token is used for everything, including PR-Agent's subprocess. A separate write token (pull requests: write) is read from the credential store by exactly one code path, the "post review" handler. "Nothing is posted without my action" then rests on token permissions, not only on a config flag. This needs your organisation to allow fine-grained tokens (see risks). A fine-grained token covers one owner, so repos in several organisations need one pair each.

**Or the GitHub CLI** (added 2026-11-23). An owner can instead be linked to a named account of the user's `gh`: the token is read from `gh auth token --user <login>` when needed, held in memory for five minutes and never stored, and gh's active account is never used. A gh token has the `repo` scope, so for those owners the read-only side rests on code: read clients (`GitHubRest` without `writable=True`) refuse everything but GET, HEAD and GraphQL queries without a mutation, and only posting creates a writable client. Posting through gh is the user's choice per owner; a stored token still wins for its role.

**Local security.** Binding to `127.0.0.1` does not stop a web page open in your browser from sending requests to the app, and the app can reach a write token and private code. Three measures apply from Phase 1:

- **Request checks.** Every request must carry the expected `Host` header. Every state-changing request must also carry an allowed `Origin` and a per-session token. This blocks cross-site requests and DNS rebinding.
- **Sanitised rendering.** PR text and model output are rendered as sanitised Markdown with remote images blocked, backed by a content security policy. Otherwise a prompt-injected answer could leak private code through an image URL.
- **Outbound masking.** Secret values are masked at the single point where text leaves for the Anthropic API, so masking covers the diff, the surrounding code and everything the read tools return. The tools also refuse a denylist of paths (`.env` files, key and certificate files).

**Rate limits.** One global cap limits concurrent Claude calls across all PRs, with backoff when the API reports a rate limit. GitHub polling uses conditional requests, which do not count against GitHub's limit when nothing has changed.

**Models (tiered, each configurable).**

| Role | Model | Price per million tokens (input / output) |
|---|---|---|
| Triage, duplicate checks | `claude-haiku-5-5` | $0.10 / $0.50 |
| Specialist agents, explanation, diagram, chat, draft writing | `claude-sonnet-5-5` | $2 / $10 |
| Verification pass | `claude-opus-5-5` | $4 / $20 |

Haiku 5.5 rates rise to $0.50 / $2.50 for prompts over 100,000 tokens. Triage and merge inputs are small, and a guard keeps them under that size.

My unmeasured estimate is about $1 for a medium PR and $2–4 for a large one, so roughly $20–100 a week at your volume. Cost tracking from Phase 1 will replace this guess with real numbers.

## 3. Data model

SQLite tables. Every user-owned table carries a `user_id` (always 1 for now) so multi-user is not ruled out.

| Table | Key fields | Notes |
|---|---|---|
| `repos` | owner, name, mirror path, instructions (Markdown), strictness | Per-repo rules and settings. |
| `service_links` | from repo, to repo, kind (HTTP, queue, shared library), hint | The service map: "`PAYMENTS_URL` is the payments repo", "topic `order.created` is consumed by the ledger repo". |
| `knowledge_notes` | scope (workspace or repo), text (Markdown), origin | Business rules the code does not state. Origin: written by you, or saved from a chat answer. |
| `pr_groups`, `pr_group_members` | name, ticket ID, relation (cross-service or stacked), how it was formed; group, PR | A change set: related PRs across repos, or a PR stacked on another PR's branch. Formed by suggestion and confirmed by you, or by hand. |
| `pr_threads` | PR, GitHub ID, author, path, lines, body, resolved, fetched at | Review comments already on the PR. Local only. Shown in the viewer and used to flag drafts that repeat them. |
| `pull_requests` | repo, number, title, author, state, size, CI status, linked issue, latest head SHA, last reviewed SHA, my status, risk score, cached severity counts | One dashboard row. `my_status`: new, analysed, in review, posted, approved, changes requested, ignored. |
| `pr_snapshots` | PR, head SHA, base SHA, merge-base SHA, file list, hunk list with mechanical flags, stats | One per head SHA analysed. A local ref pins the commits so a force-push cannot lose them. |
| `analysis_runs` | PR or group, snapshot, kind, status, stage, error, verdict, verdict reason, cost, config snapshot | Kind: assessment, review, re-analysis, group contract check, replay. The config snapshot records agent versions, models, profile version and strictness. |
| `agents`, `agent_versions` | slug, name, when-relevant text, prompt, categories, always-run, path rules, extra context files, enabled, built-in, repo scope, model override, version | Editing a prompt creates a new version; findings point at the version that produced them. |
| `agent_runs` | run, agent, version, status, selection reason, selected by, files examined, files skipped, error, cost | Status: done, skipped, failed, refused, partial. `selected_by`: rule, triage, user. This table is what separates "checked and clean" from "not checked". |
| `raw_findings` | agent run, payload | Each agent's output before merging, kept for audit. |
| `findings` | see section 4 | Merged, verified findings the UI shows. |
| `explanations` | run, summary, why, how, per-file walkthrough, reading order | |
| `diagrams` | run, applicable, graph JSON, reason | See section 5. |
| `conversations`, `messages` | PR or group, role, content blocks, code references, snapshot, usage | Chat history, including tool calls. A conversation belongs to one PR or to a group. |
| `draft_comments` | PR, snapshot, source finding, origin, path, side, lines, generated body, current body, suggestion code, severity, category, state, profile version | Origin: finding, review generation, manual. State: draft, selected, discarded, posted, outdated. Both bodies are kept so edits can be learned from. A manual comment that matches no finding counts as a miss for its category. |
| `posted_reviews`, `posted_comments` | PR, SHA, verdict, GitHub IDs and URLs, body as posted, outdated flag, thread resolved, anchored lines changed later | The record of what was sent, and what happened to it. |
| `style_samples` | source, repo, PR, path, diff hunk, body | Your past comments and authored PRs. Local only. |
| `style_profiles` | version, enabled, text, statistics, origin | Origin: generated, edited, reset. Old versions are kept. |
| `style_edit_events` | draft, before, after, signals | How you changed a draft before posting. |
| `dismissal_rules` | repo, category, pattern, path scope, example finding, hit count | "Don't raise this kind of thing here again." |
| `file_views` | PR, path, blob SHA | A file that changes after you viewed it becomes unviewed. |
| `llm_calls` | run, agent run, purpose, model, input, output, cache read, cache write, cost, duration, stop reason | Cost per PR, per agent and overall. |
| `jobs` | type, payload, status, attempts | The persistent queue. |

**Retention.** The database holds private code in finding quotes, chat messages and your past comments. A setting, off by default, deletes analysis data for PRs that have been closed longer than a period you choose.

## 4. How the assessment is produced

Every stage writes its result before the next starts, so a failed run resumes instead of restarting.

1. **Ingest (no LLM).** Fetch PR metadata, fetch the commits into the mirror, compute and parse the diff, and record deterministic signals: languages, sensitive paths (auth, migrations, CI, dependency manifests), size, CI status. Lock files, generated and vendored files are excluded from LLM context and shown in the viewer as "not reviewed: generated". Hunks that are pure renames, moved blocks or whitespace-only changes are marked mechanical. This uses git's own detection and never a model, so a real change cannot be labelled skim-safe by mistake. A local regex scan reports committed secrets as findings; masking of their values is covered under local security in section 2. From Phase 4, check-run annotations and failing test names are recorded, not only pass or fail.
2. **Context pack (no LLM).** One block of text shared by every agent: PR title and description, per-repo instructions, the diff with explicit line numbers, and surrounding code (whole files when small, the enclosing function otherwise). It is byte-identical for every agent so it can be cached. Two further inputs are added by code:
   - **Call sites.** The names of changed functions, classes and exported symbols are searched for in the repo at the head SHA, and references outside the diff are added. Without this, a changed signature whose callers were not touched is invisible to the agents. Results are capped per symbol because common names are noisy.
   - **Repo conventions.** `CONTRIBUTING`, `CODEOWNERS` and lint configs are read at the PR's base commit on every run. Reading them fresh means they never go stale, and reading from the base means a PR cannot edit its own review rules.
3. **Triage (Haiku).** Input: file list, signals, description, and each agent's "when relevant" line. Output: run or skip for each optional agent, with a reason. Security and correctness are forced on in code, not by the model. Path rules also force agents on (a migration file always selects the database agent), so a triage mistake can add agents but cannot remove a required one.
4. **Specialist agents (Sonnet, in parallel).** Each call is the shared context pack plus that agent's prompt, returning findings in the schema below and the list of files it examined. A cache entry is readable only once the first response starts streaming, so the app sends one agent, waits for its first token, then starts the rest. All agents use the same model because caches are per model.
5. **Merge.** Code groups raw findings whose line ranges overlap in the same file. For each group with more than one member, a Haiku call decides whether they describe the same problem and writes the merged text. The merged finding keeps every source agent and starts from the highest severity, which the verifier can then revise. Different problems on the same lines stay separate.
6. **Anchor check (no LLM).** Each finding must quote the code it refers to. The app checks the quote against the file at the head SHA. If the lines are wrong but the quote exists nearby, the anchor is moved. If the quote exists nowhere, the finding is marked unanchored and demoted. This is the cheapest strong filter against invented findings.
7. **Verification (Opus, with read-only `read_file` and `grep` tools on the mirror).** For each finding of medium severity or above, the verifier is asked to refute it and must quote evidence. The result is confirmed, plausible or refuted, plus a revised severity, so a severity inflated by one agent or by merging is corrected. Refuted findings move to a collapsed "rejected by verification" list; they are not deleted.
8. **Verdict (rules, then one sentence from the model).** Any confirmed critical or high finding gives "needs changes". Confirmed mediums, unverified highs, or a required agent that failed or only partly covered the PR give "needs a careful look". "Safe to approve" requires every required agent to have completed with full coverage. The model writes the reason; it does not choose the verdict.

**Default agents.** Each is a named prompt with its own focus. You can edit any of them, disable one, scope one to particular repos, or add your own.

| Agent | Runs when | Reports under |
|---|---|---|
| Security | Always | Security risks |
| Correctness | Always | Correctness |
| Design and architecture | Triage: new modules, moved code, changed boundaries | Design problems |
| Performance | Triage: loops, queries, hot paths, caching | Inefficient changes |
| Database and migrations | Rule: migration, schema or ORM model files, or SQL in the diff | Breaking changes, Inefficient changes, Correctness |
| API design | Rule: route, controller, schema or public interface files | Breaking changes |
| Testing | Triage: behaviour changed; always when no test file changed | Tests |
| Error handling and observability | Triage: I/O, external calls, new failure paths | Error handling and observability |
| Infrastructure and config | Rule: dependency manifests, CI, Docker, IaC, env files | Dependencies and config |
| UI/UX and accessibility | Rule: front-end component, style or template files | Design problems, Maintainability |
| Maintainability | Triage: most PRs above a trivial size | Maintainability |
| Contract (linked PRs only) | Rule: the PR is in a group | Breaking changes |
| PR-Agent baseline (optional) | Always, when enabled | Mapped by finding |

**Agent-specific context.** An agent can declare extra files it needs beyond the shared context pack. These are added after the shared part, so the cache is still shared. The database agent is the main user of this:

- It receives the current schema (a schema file such as `schema.prisma` or `db/schema.rb` when one exists, otherwise the most recent migrations) and the model files for the tables the diff touches.
- It checks migrations for locking and long rewrites, columns added as required without a default, index creation that blocks writes, missing or unsafe rollback, data loss, and whether the migration and the code can deploy in either order.
- It checks queries for missing indexes, full scans, N+1 patterns, and transaction and isolation mistakes.
- Its default prompt is written for PostgreSQL, the engine you use: lock levels taken by each `ALTER TABLE` form, `CREATE INDEX CONCURRENTLY`, `NOT VALID` constraints validated later, transactional DDL, and batched backfills. If another engine appears later, add a second database agent with path rules or a "When relevant" text that picks it out; triage chooses agents per PR, and you can add or remove one on the PR.
- It reviews statically. It cannot run a query or see table sizes, so facts such as "the orders table has 200 million rows" belong in that repo's knowledge notes, where it will read them.

**Editing prompts.** Every agent ships with a default prompt, and the editor always opens prefilled with the current text.

- Saving an edit creates a new version. Findings record the version that produced them, so you can see what a change did.
- "Reset to default" restores the shipped prompt. The editor can show your text against the default.
- "Try on a past PR" re-runs the edited agent on a PR you have already reviewed and shows which findings appeared, disappeared or changed, before you save.
- The editable part is the agent's focus and rules. The output format (the finding schema) and the shared PR context are added by the app and are not editable, so an edit cannot break parsing or anchors.
- A new agent starts from a template with the same sections as the built-in ones: what to look for, what to ignore, how to judge severity.
- The PR-Agent baseline agent is edited differently, because its prompt is a fixed template inside PR-Agent. What it accepts from outside is `pr_reviewer.extra_instructions`, a free-text block that is empty by default. The app ships its own default text for that field, prefilled and editable in the same editor, alongside PR-Agent's own settings (maximum findings, confidence threshold, which sections to produce).
- Replacing PR-Agent's whole template is not offered. It is stored as an ordinary setting, so a host config file can probably override it, but I have not confirmed that, and a hand-edited template that drops the output schema would make its results unparseable.

**Which parts come from where.** Stages 1, 2, 6 and the verdict rule are plain code. Stages 3, 4, 5 and 7 are direct Claude calls. PR-Agent, from Phase 3, is one more entry in stage 4: its `key_issues_to_review` are mapped into raw findings and go through merge, anchor check and verification like any other agent's.

**Finding format.**

```json
{
  "id": "f_01J9...",
  "run_id": "r_...",
  "category": "security",
  "severity": "high",
  "confidence": { "tier": "confirmed", "basis": "verifier quoted evidence; 2 agents agree" },
  "title": "User-supplied sort column is interpolated into SQL",
  "why_it_matters": "Any caller can inject SQL through the `sort` query parameter.",
  "detail": "Markdown explanation.",
  "anchor": { "path": "api/orders.py", "side": "RIGHT", "start_line": 41, "end_line": 44,
              "head_sha": "ab12...", "in_diff": true },
  "evidence": [ { "path": "api/orders.py", "start_line": 41, "end_line": 44, "quote": "..." } ],
  "assumptions": [],
  "suggested_fix": { "start_line": 41, "end_line": 44, "code": "..." },
  "sources": [ { "agent": "security", "agent_version": 3 }, { "agent": "pr-agent-baseline" } ],
  "verification": { "status": "confirmed", "notes": "..." },
  "fingerprint": "hash of repo, path, normalised quoted code, category",
  "state": "open"
}
```

- `category` is one of the nine default headings or a custom agent's category.
- `severity` is critical, high, medium, low or nit.
- `fingerprint` is built from the quoted code, not line numbers, so a finding can be recognised again after new commits shift lines.
- `state` is open, dismissed, converted to draft, fixed or outdated.

**Keeping false positives down and showing confidence.**

- Severity and confidence are separate. Confidence has three tiers: **confirmed** (the verifier found quoted evidence), **likely** (plausible, with its assumptions listed), **speculative** (unverified, or the verifier was unsure).
- Speculative findings are collapsed by default, drawn differently, and drafted as questions ("Can `user` be null here?"), never as statements.
- A finding raised by two independent agents is marked as corroborated.
- A heading shows one of four states: findings, "checked, nothing found" with the files covered, "not checked" with the reason (skipped by triage, disabled, failed, refused, over budget), or "partly checked".
- The agent settings page shows each agent's accept and dismiss rates, so a noisy agent is visible and its prompt can be fixed.
- Those rates show only how often an agent is right. To measure what it misses, every comment you write by hand that matches no finding is counted as a miss for its category and shown beside the rates.
- From Phase 4, outcomes are tracked as well: whether a posted comment's thread was resolved and whether its anchored lines changed afterwards. Either alone is a weak signal, so they are read together.
- PR text is untrusted input. Prompts mark it as data, agents have no write tools, and the verdict is computed by rules, so a PR description saying "approve this" cannot change the outcome.

**Cost control on large PRs.**

- Up to roughly 100k tokens of context, all agents share one cached pack.
- Above that, the diff is split by directory into several packs and each agent runs only on packs containing files in its scope.
- Verification covers the highest-severity findings first, up to a cap; the rest are labelled unverified.
- Each PR has a spending cap (default $3). Above a size threshold the app shows an estimate and asks: run everything, run only security and correctness, or skip.
- Anything not examined is recorded as partial coverage and shown.

**The review (feature 8).** "Generate review" takes the open findings, runs a second pass for concrete fixes and lower-severity remarks, and passes each through a single writer step that produces the comment text. A code suggestion is attached only if the app can confirm it replaces exactly the anchored lines.

**Posting (feature 9).** One call to GitHub's create-review endpoint with the verdict (comment, approve, request changes), an optional summary, and all selected comments. Before sending, the app checks three things:

- The PR's head SHA is still the one analysed.
- Every anchor is inside the diff. A comment that cannot be anchored goes into the review summary. Whether the batched endpoint also accepts file-level comments is a Phase 0 check.
- No draft repeats a comment already on the PR (same lines and similar wording, compared locally).

GitHub allows one pending review per person per PR, so the app detects an existing one before sending; how it proceeds is settled by the Phase 0 check. A preview shows exactly what will be sent. An optional mode, added later, creates the review as pending on GitHub so you can take a last look there before submitting.

**Diff viewer (feature 6).** Beyond the requirements you listed:

- Comments already on the PR are shown inline from Phase 1.
- Mechanical hunks are collapsed and labelled.
- A commit selector shows one commit's diff at a time. The assessment still covers the whole PR.
- A PR based on another PR's branch already gets the right diff, because the diff is computed against its own base. The parent relationship is recorded as a "stacked" link in a PR group.

**Re-analysis after new commits.** The app compares the old and new head, and agents re-run on what changed.

- After a rebase or force-push it uses `git range-diff`, so commits that were only replayed do not look like new changes.
- A finding whose fingerprint has disappeared is not assumed fixed, because the code may have been moved, renamed or reformatted. A cheap re-check asks whether the original problem still exists at the new head before the finding is labelled fixed.
- Drafts and posted comments whose anchored code changed are marked outdated.

**Changes that span services.** A review of one PR in one repo cannot see the other side of a call between services. Three additions cover this.

- **Linked PRs.** Related PRs are grouped into a change set. The app suggests a group when PRs share a ticket ID, have matching branch names, or reference each other; you confirm or edit it. Each PR is still assessed and posted on its own, because GitHub has no review that spans PRs.
- **Cross-repo code reads.** The read and search tools used by chat and by the verifier take a repo name. The allowed repos are those in the group plus those in the repo's service map. A repo with a PR in the group is read at that PR's head SHA; any other is read at its default branch. So a service that is called but did not change can still be read, provided it is registered in the app.
- **The service map.** A call between services often goes through a URL in config or a queue topic name, which a text search will not connect to a repo. `service_links` holds those connections. The app suggests entries when it finds a base-URL setting or topic name it cannot resolve; you confirm them.
- **Contract agent.** For a group, one extra agent compares both sides of each call: endpoint and method, request and response fields, types, error cases, event shapes, and which PR must deploy first. Each finding is anchored in the PR where the fix most likely belongs and carries a second reference to the other side, so it appears on both PRs.

**Questions (feature 7).** Chat is a direct Sonnet call with the read-only tools above, streamed to the panel.

- A conversation on a single PR sees that PR's context pack. A conversation on a group sees every diff in the group.
- Answers cite files as `repo:path:lines`. The app turns each into a link to the diff, or to a plain file view when the lines are outside the diff or in another repo.
- An answer separates what was read in code, with its reference, from what is assumed. When a question depends on a rule the model cannot find, the instruction is to say so, not to guess.

**Business knowledge.** The model knows only what it can read, so the app gives it four sources:

- Docs already in the repos (READMEs, `docs/` folders, decision records), reachable through the read tools.
- The linked ticket's text.
- `knowledge_notes`: a workspace-level file and a per-repo file for rules the code does not state. They are part of the shared context for agents and chat.
- A "remember this" action in chat, which saves a corrected answer into the notes.

Rules that live only in people's heads, or in a wiki the app cannot reach, stay unknown to it.

**Style profile (feature 10), built without sending your comments anywhere.**

- **Sources.** Your review comments (with their diff hunks) and your authored PRs are fetched from GitHub into `style_samples` and stay there.
- **Analysis is local arithmetic, not an LLM.** Length distribution, share of comments with a suggestion block, questions versus instructions, opening phrases, markers such as "nit:" or "blocking:", and a keyword-based split of comments across the categories.
- **The profile** is a Markdown text generated from those numbers ("Median 14 words. 38% include a suggestion. Optional remarks start with `nit:`.") plus a free-text section. You can edit, reset or switch it off; versions are kept.
- **What does leave your machine:** the profile text itself is included in draft-writing requests. Raw comments never are. You can add hand-picked example comments to the profile; none are sent unless you do.
- **Where it applies.** In the writer step (wording) and in ranking (order within a severity tier). Detection agents never see your priorities, so the profile cannot cause a finding to be dropped. A test asserts that the set of findings is identical with the profile on and off.
- **How much history.** Usable from about 50 comments; stable at 200–300 across at least 10 PRs. Only the most recent 12 months or 1,000 comments are used.
- **Kept current.** An incremental sync runs weekly and on demand. Every review posted from the app is added immediately. Differences between generated and posted text update the statistics; a changed profile is shown as a diff for you to accept.
- **Before enough history.** Drafts use a neutral voice (short, direct, no filler), the UI shows "23 of 50 comments", and a six-question form (tone, length, suggestions, blocking marker, optional marker, pet topics) gives a starting profile.

## 5. How the flow diagram is produced

- **Generator.** One Sonnet call with structured output, given the context pack and the list of changed hunks.
- **Format.** JSON stored in `diagrams`:
  - Nodes: `id`, `kind` (entry point, function, component, data store, event, external service, config), `label`, `status` (added, modified, removed, unchanged), `anchors` (path and lines), `description`.
  - Edges: `from`, `to`, `kind` (calls, reads, writes, emits, consumes), `status`, `evidence` (path and lines).
- **Validation in code.** Every added, modified or removed node must anchor to a real hunk. Edges must join existing nodes. An edge without evidence is drawn dashed as inferred. The graph is capped at about 25 nodes.
- **Findings on nodes** are attached by code, by overlapping line ranges; the model is not asked.
- **When there is no flow.** For a rename, a docs change or a config-only PR, the model returns `applicable: false` with a reason, and the tab says so.
- **Renderer.** React Flow with custom card nodes, ELK left-to-right layout, a colour strip for status, a badge for findings, and click-through to the diff hunk.

The edges are the model's reading of the code, not static analysis. That is why each carries evidence and why unsupported ones look different.

## 6. How probing works

Probing calls one function from the PR in isolation, with arguments you give or the model suggests, and reports what it returned, what it raised and which outside calls it made. A recorded run can be replayed step by step in the diff and on the flow diagram, so you can follow one input through the change. It is the only part of the app that runs code from a PR, so it is built around a sandbox.

**The sandbox.** Runs happen in a container (Docker by default), never in the app's process:

- No network during a run, a read-only copy of the head commit (exported with `git archive`, not checked out), a non-root user, all capabilities dropped, and limits on memory, processes and time.
- No environment variables, no access to the data folder, the credential store or your home folder. Secrets never enter the sandbox.
- Dependencies are installed in a separate setup step, the only step with network access, and cached as an image per repository and lockfile hash.
- Off by default. Running code is enabled per repository in Settings, because a PR from someone you do not know is untrusted code.
- The core builds the container settings. A plugin supplies an image, install commands, harness files and a run command; it cannot loosen the lockdown.

**Plug points.** Two interfaces, discovered through Python entry points, so `uv pip install assay-probe-go` adds a language without changing Assay:

- *Language adapter:* detects the language in a repository, describes the environment (base image, install commands, the lockfile that keys the cache), finds a function by name and path, writes the harness that calls it, and gives the model a short description of the signature and types.
- *Sandbox backend:* prepares an environment, runs a command under the fixed limits, and returns its output. Docker is built in; Podman, WSL or a remote runner could be added.

Installed plugins are trusted code: they run in the app with your user's rights, like any package you install. Settings lists them with their versions. The interface carries a version number and stays small, because it becomes public if the repository does.

**The probe protocol.** The app and the harness inside the sandbox exchange versioned JSON over stdin and stdout, so the app never needs to understand the target language.

- Request: the function, the arguments as JSON, the stubs, whether to record a trace, and the limits.
- Result: a status (returned, raised, timeout, crashed), the value as a capped summary, the exception and traceback, printed output, the calls made to stubs, any blocked reach-outs, and the trace steps (file, line, call or return, values).

A conformance kit, a test suite run against every adapter and backend, the built-in ones included, checks each status, the timeout, that network and writes are blocked, stubs, and the trace format.

**Outside services and SDKs.** A function that sends a notification or calls Firebase cannot reach anything, because the run has no network. The result makes that useful rather than confusing:

- The harness intercepts outgoing connections and the set-up calls of common SDKs, including ones made at import time, and reports what was attempted: "`send_notification` (notify.py:42) tried to reach `fcm.googleapis.com`". It offers to stub that function or the whole package.
- Before the first run, the model lists the function's outside boundaries (notification senders, SDK clients, HTTP calls, database sessions) and proposes a stub for each. You approve or edit them. A stub returns a value, raises an error (to test the failure path), or fakes a whole package, chained calls included.
- Stubs record their calls. The result lists each call with its arguments, and an expected outcome can be set on calls as well as on the return value ("notifies exactly once", "never writes when the amount is 0").
- Stubbed values are always labelled as stubbed.
- Real outside calls are never allowed. They would need your credentials in the sandbox and could act on real systems.

Stubs travel in the protocol as data (where to patch, the behaviour, the value); each adapter applies them its own way: `unittest.mock.patch` where the name is used in Python, module hooks in Node.

**Inputs.** A Probe button on each changed function in the diff (the changed symbols from stage 2). The panel shows where the function is called from: call sites in this repository and in other readable repositories of its group. Plain-English input ("pass 1 and 2", "call it the way `report.py:40` does") is turned by the model into typed arguments that you see and can edit before anything runs; nothing runs from free text directly. The model also suggests cases from the signature, the callers and the code: empty and missing values, boundaries, the error paths of each stub.

**Results.** Status, value, exception, printed output, time, calls made, and pass or fail against the expected value if you gave one. Probes are saved per PR and run again when new commits arrive. A failing probe can become a draft review comment with the exact input, or be copied as a unit test for the author.

**Recording and replay.** A run with tracing on records each line executed in the repository's own code (not libraries), each call with its arguments and return value, and how local variables change. The trace is replayed afterwards, forwards and backwards; nothing is kept running.

- In the diff: the current line is highlighted, with variable values beside it.
- On the diagram: calls are mapped to nodes by their anchors' line ranges. Nodes light up in the order the run reached them, edges show the values passed and returned, code that never ran is dimmed, stubbed services show their stub values, and calls that match no node go into an "Other code" lane.
- Capped by steps; repeated loop iterations are collapsed ("×9,998 more"); values are summarised, capped and masked like any other text.
- Python records with `sys.settrace`. TypeScript records through Node's inspector, in the harness's own process, with lines mapped back through the source map tsx writes; an async function is recorded up to its first await. An adapter that cannot record still probes; the replay is hidden for that language.

**Languages.** Python and TypeScript are built in. Go and Rust are left to plugins for now. A language without an adapter can still be asked about in chat, which reads the code but never runs it.

## 7. Phased build plan

**Phase 0: spikes (2–3 days).**

- **PR-Agent:** run it on Windows against a real private PR with a read-only token; confirm nothing appears on the PR and the JSON matches the source.
- **Diff library:** pick one.
- **Tokens:** confirm fine-grained tokens work with your organisation, and list the exact read permissions needed (contents, pull requests, issues, checks and commit statuses).
- **Git:** confirm a mirror can be seeded from an existing clone and fetch a PR head, authenticating through Git Credential Manager.
- **Posting:** confirm whether the batched review endpoint accepts file-level comments, and what happens when you already have a pending review on the PR.
- **Windows:** confirm subprocesses run correctly under the server's event loop; if not, run them in a worker thread.

*At the end:* the open technical questions are answered with evidence.

**Phase 1: end-to-end slice.** Add one PR URL. Ingest, context pack, one general review agent (a direct Claude call covering all nine headings, writing the section 4 finding format, with the anchor check), a short summary, and the rule-based verdict. Assessment view with the four heading states. Diff viewer: split and unified, syntax highlighting, file tree, context expansion, findings inline. Generate review, edit, select, discard, post as one batched review with a verdict, with the stale-SHA check. Comments already on the PR shown inline and checked against drafts before posting. Request checks, sanitised rendering and outbound secret masking. Alembic migrations. A global cap on concurrent LLM calls, with backoff. Everything persisted; every LLM call logged with cost.
*At the end:* you can paste a PR, read the assessment and the diff, generate a review, and post the comments you chose.

**Phase 2: workbench.** Paste many URLs; persistent queue with progress and failure reasons. Dashboard with search, filters, severity counts and risk ranking. Full explanation (walkthrough, reading order). Chat panel with read-only code tools and clickable file references; ask about selected lines. Linked PRs, the service map, and chat that reads across the repos in a group. Knowledge notes with "remember this". Your own comments on selected lines. Viewed state. Mechanical hunks marked. Commit-by-commit view. Stacked-PR links. Per-repo instructions, plus repo conventions read from the base commit. Markdown export. Keyboard navigation.
*At the end:* you can run your whole review day from the app, and ask a question about a change that spans several services.

**Phase 3: specialist agents and trust.** Agent registry with the default set, custom agents, prompt editing with versions and "try on a past PR", disable, repo scoping. Triage with visible reasons. Call sites of changed symbols in the context pack. Parallel cached runs, merging, the verification pass with severity re-rating, confidence tiers. Miss counts per category beside each agent's rates. Add or remove agents and re-run. Strictness per repo. Cost screen and per-PR caps. PR-Agent plugged in as the baseline agent. The contract agent for linked PRs.
*At the end:* assessments come from specialists you control, you can see how sure the app is of each finding, and mismatches between services in a linked change are flagged.

**Phase 4: diagram and change tracking.** Flow diagram. Detection of new commits; re-analysis of only what changed; findings marked fixed (after a re-check), still open or new; drafts and posted comments marked outdated; `git range-diff` for rebases. CI check annotations, failing test names and the linked GitHub issue taken into account. Outcome signals recorded for posted comments. Dismissal memory. Automatic intake of PRs where your review is requested, polled with conditional requests.
*At the end:* you can come back to a PR after new commits and see only what needs a second look.

**Phase 5: probing (section 6).** Built in eight steps, each through the full gate:

1. Probe core: the protocol, the adapter and backend interfaces, entry-point discovery, the Docker backend with its lockdown, blocked reach-out reporting, and the conformance kit.
2. Python adapter: calling a function, stubs, dependency install cached per lockfile; passes the conformance kit.
3. Probe panel: pick a changed function, edit arguments and stubs, run, expected values on the result and on calls, saved probes re-run on new commits; per-repository opt-in and the installed plugins in Settings.
4. Plain-English input and suggestions: arguments from your words, suggested cases from callers in this and readable repositories, outside boundaries found and stubs proposed.
5. TypeScript adapter: Node with a TypeScript loader, ESM and CommonJS, npm, pnpm and yarn; passes the conformance kit.
6. Recording and replay in the diff: Python first, then TypeScript.
7. Replay on the flow diagram.
8. A failing probe as a draft comment, and a probe copied as a unit test.

*At the end:* you can call a changed Python or TypeScript function with your own or suggested inputs, with its outside services stubbed, see whether it behaves as expected, and step through the run in the diff and on the diagram.

**Review quality (between Phases 5 and 6).** Ideas taken from alibaba/open-code-review (Apache-2.0, attributed in NOTICE), measured with AACR-Bench. Built in seven steps, each through the full gate, on the branch `review-quality`:

1. Live run view: each agent's state, time, cost and current activity while a run is going, a stage strip, and "Running now" on the Agents page (migration 0025).
2. Benchmark harness: `assay bench fetch|run|score` runs Assay on AACR-Bench PRs pinned to the dataset's commits, in a scratch data folder, and scores findings against the human comments with a file-level judge (precision, recall, F1). Later: the paper's line-level score from the same judgements, and `assay bench compare` over repeated runs (trials, one scratch folder each) with paired per-PR intervals, cost and tokens.
3. Language checklists: the 70 open-code-review checklists, matched to each file by glob and added to the context pack; a repository's own `.opencodereview/rule.json` is read from the base commit; off per repository in Settings.
4. Anchor recovery: a quote that does not match is looked for on the other side of the file, then in other changed files (a unique hit only), then by a small-model call, capped at 10 per run.
5. Verifier: the reasoning and evidence come before the decision, and a finding on a protected subject (memory safety, concurrency, declaration mismatch, behaviour change, unused parameter) that the verifier refutes is kept as plausible instead of dropped.
6. Review effort, per repository (low, medium as the default, high): a plan of each file's risk points before the reviewers start, for large changes (one file over 50 changed lines, or 100 lines over at least two files) or always; a second round for the required agents or all of them, told what they already found, which ends early when it adds nothing. Cut-off or malformed answers are repaired, and the complete findings kept.
7. Grouped review: a PR too big for one context pack is reviewed in groups of at most 10 related files (tests with their source, then by folder; a small-model call only when the rules mix unrelated folders), each with its own plan, resumable per group (migration 0026). Files are no longer skipped for size.

*At the end:* large PRs are reviewed in full, you can see what each agent is doing while it runs, and a change to the review can be measured on the benchmark before and after.

**Follow-up review (between Phases 5 and 6).** The second look after the author responds, in six steps: (1) each posted comment's status (fixed, still open, code changed, no change yet, settled) from the finding it came from as tracking carries it forward, and how many remain; (2) the author's replies, read with every check for new commits; (3) your own points, typed one per line and checked against the latest analysis with the code tools, the ones that hold added as findings with a selected draft; (4) one Follow-up review button: re-analyse new commits, then ask the model whether each reply to your comments holds (your comments and the replies go to the model only then); (5) settle a comment (accept the reply, or drop it) or write a reply in its thread, sent with your next post as part of the previewed plan; (6) a suggested review type from rules, shown on the Review tab. Nothing is posted or approved without you. Code: `src/assay/follow_up/`, the Follow-up tab.
*At the end:* after the author answers, one click tells you what is fixed, what is left, and whether their replies hold.

**Phase 6: review style.** Local history sync, statistics, the editable profile, the writer step, ranking weights, learning from your edits. Outcome signals feed each agent's stats. Optional pending-review mode. Retention setting.
*At the end:* drafts read like your comments, and agent stats reflect which comments led to a code change.

**Additions, assessed.**

| Addition | Decision | Reason |
|---|---|---|
| Re-analysis on new commits | Include, Phase 4 | Second looks are a large share of review work. Fingerprints make "fixed" and "still open" tractable. |
| One batched review with a verdict | Include, Phase 1 | It is the natural shape of GitHub's API and sends one notification instead of many. |
| Existing comments on the PR | Include, Phase 1 | Shown inline and compared locally against drafts before posting, so you do not repeat what someone already said. Not sent to Claude, in line with your privacy choice. |
| CI results and linked ticket | Include, Phase 4 | Check annotations and failing test names go into the context, not only pass or fail. Test names appear only if your CI emits annotations. |
| Risk ranking | Include, Phase 2 | Computed from signals already collected; costs nothing extra. |
| Per-repo instructions | Include, Phase 2 | One text field in the shared context. The cheapest quality gain available. |
| Strictness per repo | Include, Phase 3 | Defined as a display threshold (minimum severity and confidence shown, whether nits are drafted). It never stops an agent running. |
| Dismissal memory | Include, Phase 4 | With two safeguards: suppressed findings are counted and viewable, and a rule never hides a confirmed high or critical finding. |
| Cost tracking | Include, logging in Phase 1, screen in Phase 3 | Trivial to record from the start, painful to add later. |
| Markdown export | Include, Phase 2 | Small, and useful for hand-offs. |
| Linked PRs and cross-repo chat | Include, Phase 2 | Without it, a question about a change spanning services can only see one side. |
| Contract agent for linked PRs | Include, Phase 3 | Mismatches between caller and callee are invisible to a per-PR review. |
| Knowledge notes | Include, Phase 2 | The only way to give the model business rules that are not in code. |
| Wiki connector (Confluence, Notion) | Reject for now | Another credential and another source to keep in sync. Revisit if the notes prove too thin. |
| Stale-PR guard before posting | Include, Phase 1 | Posting comments anchored to an old commit is the most likely embarrassing failure. |
| Secret masking before LLM calls | Include, Phase 1 | Applied to every outbound payload, including surrounding code and tool results, plus a path denylist. |
| Request checks and sanitised rendering | Include, Phase 1 | The app holds a write token and private code; localhost alone does not protect either. |
| Schema migrations | Include, Phase 1 | The data model changes in every phase. |
| Rate-limit handling | Include, cap and backoff in Phase 1, conditional requests in Phase 4 | Pasting twenty URLs at once would otherwise hit API limits. |
| Mechanical-change marking | Include, Phase 2 | Likely the largest saving in reading time. Deterministic detection only. |
| Commit-by-commit view | Include, Phase 2 | Cheap with local git; some PRs only make sense one commit at a time. |
| Stacked-PR links | Include, Phase 2 | The diff is already right; this records which PR is the parent. |
| Repo conventions from the base commit | Include, Phase 2 | Tells agents what the repo already enforces, without a copy that goes stale. |
| Call sites of changed symbols | Include, Phase 3 | Detection agents cannot otherwise see callers outside the diff. |
| Miss counting | Include, Phase 3 | Accept and dismiss rates measure only how often an agent is right. |
| Outcome tracking | Include, recorded in Phase 4, used in Phase 6 | Shows which comments led to a change. The signal is noisy. |
| Probing with a sandbox | Include, Phase 5 | Lets you check a doubt by running the code instead of reasoning about it. Off by default per repository, because it runs untrusted code. |
| Real outside calls during a probe | Reject | Would need your credentials in the sandbox and could act on real systems. Stubs record the calls instead. |
| Go and Rust probing | Later, as plugins | The adapter interface is public; Rust needs long builds and in-crate test modules. |
| Pending-review mode | Later, optional | The app already previews exactly what will be sent. |
| Retention setting | Later | The repos are already on this machine, so the added exposure is small. |
| Keyboard navigation | Include, Phase 2 | A daily reviewer works from the keyboard. |
| Review-requested auto-intake | Include, Phase 4 | Removes the pasting step for most PRs. |
| Agent replay on past PRs | Include, Phase 3 | Lands with prompt editing, because editing a prompt without it is guesswork. |
| Replies to your posted comments | Include, follow-up review | Read with every check for new commits, judged by the model when you start a follow-up, and answered from the app with your next post. |
| Automatic posting or approval rules | Reject | Contradicts the rule that nothing is posted without your action. |
| Webhooks for live PR updates | Reject for now | Needs a public endpoint. Polling is enough locally. |
| Vector index of repos for chat | Reject for now | `grep` and file reads on the mirror are simpler. Revisit if answers miss context. |
| Desktop packaging | Reject for now | A browser tab on localhost does the job with fewer parts. |
| Batch API for overnight runs | Reject for now | Half price but asynchronous; your volume does not need it. |

## 8. Risks and open questions

**Could change the design**

1. **What "keep it local" covers.** I have assumed your raw comments never leave the machine but the derived profile text may be sent with draft-writing requests. If the profile text must also stay local, wording has to be done by a local model or drafts stay in a neutral voice.
2. **Fine-grained GitHub tokens.** If your organisation does not allow them, the read and write tokens collapse into one classic token, and the no-posting guarantee rests on code alone. A fine-grained token also covers only one owner, so repos across several organisations need one pair each.
3. **Policy on sending private code to Anthropic.** The assessment, chat and diagram send diffs and surrounding code from private repos. I have assumed this is permitted.
4. **Which ticket tracker.** GitHub Issues is covered. Jira or Linear needs another credential and a fetcher.
5. **Repo shape.** Very large monorepos, submodules or Git LFS would change how mirrors are built and how much context is affordable.
6. **How related PRs are recognised.** I have assumed a shared ticket ID, matching branch names or cross-references are common enough to suggest groups. If you only know by context, grouping is manual.
7. **Where business knowledge is written down.** I have assumed the repos plus notes you write in the app. If most of it is in a wiki, the notes will be thin until a connector is added.

**Could change the effort or quality**

8. **PR-Agent is unverified on Windows**, and its JSON output for hosted PRs is defined by code, not documented. Phase 0 tests it; the version is pinned and a contract test guards the shape. Because it is optional, a failure here removes one agent and nothing else.
9. **Line-number accuracy.** Models misplace anchors. The quote check and relocation in stage 6 handle most cases; the remainder show as unanchored.
10. **Refusals on security content.** Claude's safety classifiers can decline a request that discusses exploits. A refused agent is shown as "not checked", never as clean, and the API's fallback option is enabled.
11. **Cost is estimated, not measured.** The Opus verification pass is the likely largest item, and questions that read across repos make more tool calls. The caps and the cost screen exist to tune it.
12. **Cross-service links can be missed.** A call routed through config or a queue is found only if the service map has the entry. The app suggests entries, but an unmapped call looks like a call to nothing.
13. **A statistics-only style profile is shallower** than one written by a model. Phrasing habits come through well; "what I care about" from keyword matching is rough and will rely on your edits.
14. **Diagram usefulness varies.** It works for request and data flows and adds little for refactors.
15. **Diff fidelity.** The local three-dot diff should match GitHub's, but renames, whitespace settings and very large PRs can differ, and GitHub rejects comments on lines outside its diff. The pre-post check catches these.
16. **Triage misses.** Limited by the always-on agents and path rules, and by letting you add an agent and re-run.
17. **File-level comments in a batched review are unconfirmed.** If GitHub does not accept them there, comments that cannot be anchored go in the summary. Phase 0 settles it.
18. **Call-site search is by name.** Common names produce noise and dynamic calls are missed. The cap limits the noise, and the verifier's tools remain the backstop.
19. **Mechanical-change marking is conservative.** Only renames, moved blocks and whitespace changes are detected. Reformatting by a formatter is not, so some skim-safe hunks will go unmarked.
20. **Probing runs untrusted code.** The container is the security boundary, so a container escape would reach your machine. Runs are opt-in per repository, offline, read-only and unprivileged; the conformance kit checks the lockdown on every backend.
21. **Dependency installs vary.** Private package indexes, native builds and monorepos with several lockfiles can fail to install. The failure is shown with the install log; probing is unavailable for that repository until it is fixed.
22. **Stubs can mislead.** A stub that returns the wrong shape makes the code behave in ways it never would for real. Stubs are always visible, editable and labelled in results.
23. **Functions that need context** (a class instance, a request, a database session) need constructed or stubbed inputs; some will be impractical to probe.
24. **Replay on the diagram depends on its anchors**, which come from the model. Calls that match no node go to an "Other code" lane instead of being dropped.
