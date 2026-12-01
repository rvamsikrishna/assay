// Shapes returned by the backend (src/assay/web/views.py and api.py).

export type Severity = "critical" | "high" | "medium" | "low" | "nit";
export type Confidence = "confirmed" | "likely" | "speculative";
export type Side = "LEFT" | "RIGHT";
export type Verdict = "needs_changes" | "careful_look" | "safe";
export type Priority = "urgent" | "high" | "normal" | "low";
export type ReviewEvent = "COMMENT" | "APPROVE" | "REQUEST_CHANGES";

export interface RunView {
  id: number;
  /**
   * waiting: a large PR's analysis waits for a go-ahead; cancelled: skipped at that point, or
   * stopped while paused; paused: stopped by the plan's usage limit until it resets.
   */
  status: "queued" | "running" | "waiting" | "paused" | "done" | "failed" | "cancelled";
  stage: string;
  error: string | null;
  verdict: Verdict | null;
  verdict_reason: string | null;
  summary: string | null;
  cost_usd: number;
  /** Estimated before any model call; null for runs from before estimates. */
  estimate?: {
    usd: number;
    pack_tokens: number;
    agents: number;
    verifications: number;
    /** The review effort's extra calls: a plan, and second rounds for this many agents. */
    plan?: boolean;
    second_rounds?: number;
    /** A large PR reviewed in groups: how many, and whether a small model call groups the files. */
    groups?: number;
    grouping?: boolean;
  } | null;
  cost_cap?: number | null;
  /** The run stopped calling models because it reached its cap. */
  cap_reached?: boolean;
  /** While paused: when it carries on (ISO time) and the stage it stopped in. */
  paused?: { until: string; stage: string } | null;
  /** A re-analysis that reviewed only what changed since an earlier run. */
  incremental?: {
    baseline_run_id: number;
    changed: string[];
    unchanged_count: number;
  } | null;
  /** Findings compared with the analysis before: counts. */
  tracking?: {
    new: number;
    still_open: number;
    fixed: number;
    rechecked: number;
  } | null;
  /** A large PR reviewed in groups of related files; null when it fit one review. */
  groups?: RunGroups | null;
  created_at: string | null;
  finished_at: string | null;
  /** Every stage in order, with its state and times; stages run before times were kept have none. */
  stages?: StageView[];
  /** Counts for the summary line while the run is running; null otherwise. */
  progress?: RunProgress | null;
}

export type StageState = "done" | "running" | "pending" | "failed" | "skipped";

export interface StageView {
  name: string;
  state: StageState;
  started_at: string | null;
  finished_at: string | null;
}

export interface RunProgress {
  agents_done: number;
  agents_total: number;
  verify_done: number;
  verify_total: number;
}

export type UpdateKind = "new_commits" | "force_push" | "retargeted";
export type RangeDiffCounts = Record<"unchanged" | "changed" | "added" | "removed", number>;

/** What changed on GitHub since the last finished analysis (src/assay/updates.py). */
export interface PrUpdate {
  kind: UpdateKind;
  from_head: string;
  to_head: string;
  from_base_ref: string | null;
  to_base_ref: string | null;
  /** The PR's merge base moved: the base was merged in, or the branch was rebased. */
  base_moved: boolean;
  commit_count: number;
  commit_count_capped: boolean;
  /** Files whose change in the PR is different now; base-only changes are not counted. */
  file_count: number;
  range_diff_counts: RangeDiffCounts | null;
  detected_at: string | null;
}

export interface PrUpdateDetail extends PrUpdate {
  commits: { sha: string; author: string; subject: string }[];
  files: string[];
  range_diff: {
    counts: RangeDiffCounts;
    pairs: [string, string][];
    text: string;
    truncated: boolean;
  } | null;
}

export interface PrSummary {
  id: number;
  repo: string;
  number: number;
  url: string;
  title: string;
  author: string;
  state: string;
  draft: boolean;
  my_status: string;
  priority: Priority;
  /** The day you mean to have reviewed it by, YYYY-MM-DD. */
  due_on: string | null;
  /** Your tags, normalised: lower case, single spaces. */
  tags: string[];
  verdict: Verdict | null;
  severity_counts: Partial<Record<Severity, number>>;
  /** 0-100, rule-based; null until analysed. */
  risk_score: number | null;
  /** Place among analyses waiting to start; null when not waiting. */
  queue_position: number | null;
  ci_status: string | null;
  additions: number;
  deletions: number;
  changed_files: number;
  updated_at: string | null;
  run: RunView | null;
  job: string | null;
  update: PrUpdate | null;
  /** Last time the app looked for new commits; null before the first check. */
  checked_at: string | null;
  check_error: string | null;
  /** When the app added it because your review was requested; null if you added it. */
  intake_at: string | null;
  /** What you asked the reviewers to focus on for this PR; used from the next analysis. */
  review_note: string;
  /** The feature the PR is reviewed with, if any. */
  feature: FeatureBrief | null;
  /** Your posted comments in numbers; null before you post any (src/assay/follow_up). */
  follow_up: FollowUpBrief | null;
}

/** Where a comment you posted stands (src/assay/follow_up/ledger.py). */
export type CommentStatus = "fixed" | "open" | "changed" | "waiting" | "settled";

/** The follow-up job's progress; analysing while it waits for the new commits' analysis. */
export type FollowUpJobStatus = "queued" | "running" | "analysing" | "done" | "failed";

export interface FollowUpCounts {
  posted: number;
  /** Not fixed and not settled. */
  remaining: number;
  fixed: number;
  open: number;
  changed: number;
  waiting: number;
  settled: number;
  /** Threads the author answered last, on comments not fixed or settled. */
  replies_waiting: number;
  /** Of those, the ones the model has not read yet. */
  replies_unchecked: number;
}

export interface FollowUpBrief extends FollowUpCounts {
  status: FollowUpJobStatus | null;
}

export type ReplyVerdict = "reply_holds" | "comment_stands" | "partly" | "failed";

export interface PostedThreadView {
  id: number;
  review_id: number;
  posted_at: string | null;
  path: string;
  side: Side;
  line: number;
  start_line: number | null;
  html_url: string;
  /** As posted, badges included. */
  body: string;
  status: CommentStatus;
  reason: string;
  severity: Severity | null;
  finding_id: number | null;
  settled: "reply_accepted" | "dropped" | null;
  replies: {
    id: number;
    author: string;
    body: string;
    html_url: string;
    created_at: string | null;
    from_you: boolean;
  }[];
  reply_waiting: boolean;
  reply_unchecked: boolean;
  reply_check: {
    verdict: ReplyVerdict;
    reason: string;
    suggested_reply: string;
    reply_id: number | null;
    head_sha: string;
    checked_at: string;
  } | null;
  /** Your answers in the thread: one waiting to go out (selected) and the ones posted. */
  my_replies: { id: number; body: string; state: "selected" | "posted"; html_url: string; posted_at: string | null }[];
}

export type PointVerdict = "holds" | "does_not_hold" | "unclear";

export interface PointsView {
  id: number;
  run_id: number | null;
  text: string;
  status: "queued" | "running" | "done" | "failed";
  results: { point: number; text: string; verdict: PointVerdict; reason: string; finding_id: number | null }[];
  error: string | null;
  cost_usd: number;
  created_at: string;
  finished_at: string | null;
}

export interface FollowUpView {
  status: {
    status: FollowUpJobStatus;
    requested_at?: string;
    finished_at?: string;
    checked?: number;
    error?: string | null;
    cost_usd?: number;
    run_id?: number;
  } | null;
  counts: FollowUpCounts | null;
  /** A suggested review type and why; event null when new commits need analysing first. */
  readiness: { event: ReviewEvent | null; reasons: string[] } | null;
  new_since_review: {
    id: number;
    title: string;
    severity: Severity;
    confidence: Confidence;
    path: string | null;
    start_line: number | null;
  }[];
  comments: PostedThreadView[];
  points: PointsView[];
}

/** A feature is one change split across PRs; a batch is the same change in several repositories. */
export type FeatureKind = "feature" | "batch";

/** A PR's feature, as the list and the PR page show it. */
export interface FeatureBrief {
  id: number;
  label: string;
  kind: FeatureKind;
  member_count: number;
  note: string;
}

/** A PR of a feature, on the feature page. */
export interface FeatureMember extends PrSummary {
  /** The model's one-paragraph summary from the latest finished analysis. Untrusted text. */
  summary: string | null;
  verdict_reason: string | null;
  /** Other PRs of the feature changed since this one was last checked against them. */
  needs_cross_check: boolean;
  review_body: string;
  drafts: Draft[];
}

/** A contract finding on one PR of a feature, about how it fits with another. */
export interface CrossFinding extends Finding {
  pr_id: number;
  pr_label: string;
}

/** The model's overview of a feature. Every text field is untrusted model output. */
export interface FeatureOverview {
  /** The kind the overview was written for. */
  kind: FeatureKind;
  summary: string;
  /** A feature's merge order and flow across services. */
  order: { pr: string; reason: string }[];
  flow: { from_repo: string; to_repo: string; what: string }[];
  /** A batch's change in each PR, and the PRs that differ from the rest. */
  changes: { pr: string; what: string }[];
  outliers: { text: string; prs: string[] }[];
  risks: { text: string; prs: string[] }[];
  /** Where a part of one PR's diagram reaches a part of another's, by PR label and node id. */
  links: FeatureLink[];
  error: string | null;
  written_at: string | null;
  /** Written from analyses that are no longer each PR's latest. */
  stale: boolean;
  /** Being written now. */
  writing: boolean;
}

export interface FeatureLink {
  from_pr: string;
  from_node: string;
  to_pr: string;
  to_node: string;
  kind: DiagramEdge["kind"];
  what: string;
}

/** A PR of a feature, as the switcher above the feature and PR pages shows it. */
export interface FeatureTab {
  id: number;
  repo: string;
  number: number;
  title: string;
  risk_score: number | null;
  verdict: Verdict | null;
  /** The latest analysis's status; null before the first. */
  status: RunView["status"] | null;
}

/** One PR's diagram in the feature's joined diagram; null when it has none to draw. */
export interface FeatureLane {
  pr_id: number;
  label: string;
  repo: string;
  diagram: DiagramView | null;
}

/** A line between two PRs' diagrams: from the overview, or a finding about how they fit. */
export interface FeatureDiagramLink {
  from_pr_id: number;
  from_node: string;
  to_pr_id: number;
  to_node: string;
  kind: DiagramEdge["kind"] | "mismatch";
  /** Untrusted model output. */
  what: string;
  finding: { id: number; severity: Severity; title: string } | null;
}

export interface FeatureDiagram {
  lanes: FeatureLane[];
  links: FeatureDiagramLink[];
}

export interface FeatureDetail {
  id: number;
  name: string;
  /** The name, else a ticket the PRs share, else the first PR's title. */
  label: string;
  note: string;
  kind: FeatureKind;
  relation: "cross-service" | "stacked" | "batch";
  formed_by: "suggested" | "manual";
  created_at: string;
  verdict: Verdict | null;
  risk_score: number | null;
  counts: {
    members: number;
    analysed: number;
    running: number;
    needs_changes: number;
  };
  members: FeatureMember[];
  cross_findings: CrossFinding[];
  /** Every PR's findings, as each PR's page shows them, worst first; not the cross findings. */
  findings: CrossFinding[];
  overview: FeatureOverview;
  /** The PRs' diagrams joined up; null for a batch. */
  diagram: FeatureDiagram | null;
}

export interface Finding {
  id: number;
  category: string;
  severity: Severity;
  confidence: Confidence;
  confidence_basis: string;
  title: string;
  why_it_matters: string;
  detail: string;
  path: string | null;
  side: Side | null;
  start_line: number | null;
  end_line: number | null;
  in_diff: boolean;
  anchor_status: "exact" | "relocated" | "unanchored";
  evidence: {
    path: string;
    start_line: number | null;
    end_line: number | null;
    quote: string;
  }[];
  assumptions: string[];
  suggested_fix: { start_line: number; end_line: number; code: string } | null;
  sources: { agent: string; agent_version?: number }[];
  /** The verification pass: status is confirmed, plausible, refuted, failed, not_run or deterministic. */
  verification: {
    status: string;
    notes?: string;
    reason?: string;
    error?: string | null;
    original_severity?: Severity;
    evidence?: {
      path: string;
      version: "head" | "base";
      start_line: number;
      end_line: number;
      quote: string;
    }[];
    /** A protected subject the verifier named (memory_safety, concurrency, ...); absent on older records. */
    subject?: string;
    /** Set when the app overruled a refutation of a protected subject: what the verifier said, and why it was kept. */
    verifier_said?: string;
    kept?: string;
    /** "screen" when screening set the finding aside before any check; "together" when checked with others. */
    method?: string;
  };
  state: "open" | "dismissed" | "rejected" | "converted" | "fixed" | "outdated" | "suppressed" | "folded";
  dismiss_reason: DismissReason | "";
  /** You picked it for your review: its draft is written included, whatever the strictness. */
  shortlisted: boolean;
  /** The dismissal rule that hid it (suppressed), or matched it but left a confirmed high finding shown. */
  rule?: { id: number; description: string } | null;
  /** Compared with the analysis before this one; null on a PR's first analysis. */
  change: "new" | "still_open" | "fixed" | null;
  /** Why it is fixed or still open, when that was re-checked after new commits. */
  change_reason: string | null;
  /** Below the repository's strictness: hidden unless asked for. */
  below_strictness: boolean;
  /** A contract finding's counterpart in a linked PR. */
  related?: RelatedSide | null;
}

export interface RelatedSide {
  repo: string;
  pr_id: number;
  number: number;
  path: string;
  start_line: number;
  end_line: number;
  quote: string;
  /** Whether the quoted code was found in that PR at its head. */
  anchored: boolean;
  in_diff: boolean;
  /** Where the fix most likely belongs: the PR the finding is on, the other one, or both. */
  fix_in: "this" | "other" | "both";
}

export interface Thread {
  id: number;
  in_reply_to_id: number | null;
  author: string;
  path: string;
  side: Side | null;
  line: number | null;
  start_line: number | null;
  original_line: number | null;
  body: string;
  html_url: string;
  created_at: string | null;
}

export interface Draft {
  id: number;
  source_finding_id: number | null;
  origin: "finding" | "review_generation" | "manual";
  path: string | null;
  side: Side | null;
  start_line: number | null;
  end_line: number | null;
  generated_body: string;
  body: string;
  edited: boolean;
  suggestion_code: string | null;
  severity: Severity | null;
  category: string | null;
  state: "draft" | "selected" | "discarded" | "posted" | "outdated";
  /** Why an outdated draft can no longer be posted. */
  outdated_reason: string | null;
}

export interface Heading {
  slug: string;
  label: string;
  state: "findings" | "clean" | "not_checked" | "partial";
  reason: string;
  finding_count: number;
  files_examined: string[];
}

export interface AgentStats {
  raised: number;
  drafted: number;
  posted: number;
  dismissed: number;
  rejected: number;
  /** Drafted out of drafted plus dismissed; null before any decision. */
  accept_rate: number | null;
  /** Posted comments whose lines changed or whose thread was resolved. */
  addressed: number;
  /** Posted comments where the author's reply held. */
  pushed_back: number;
  /** Addressed out of its posted comments; null before any was posted. */
  address_rate: number | null;
  /** Dismissals by the reason you gave. */
  dismissed_because: Partial<Record<DismissReason, number>>;
  cost_usd: number;
  /** Its spend over its addressed comments: the number to judge a change by. */
  cost_per_addressed: number | null;
}

export interface AgentSummary {
  /** Over each PR's latest assessment. */
  stats: AgentStats;
  /** Hand-written comments under this agent's headings that no finding covered. */
  misses: Record<string, number>;
  slug: string;
  name: string;
  built_in: boolean;
  enabled: boolean;
  /** Security and correctness: always run, cannot be disabled. */
  required: boolean;
  always_run: boolean;
  categories: string[];
  when_relevant: string;
  /** Model override; null means the default specialist model. */
  model: string | null;
  version: number;
  /** A built-in agent whose prompt differs from the shipped one. */
  modified: boolean;
  /** Rules that force the agent on, as sentences. */
  rules: string[];
  /** A custom agent's path rules, as regular expressions. */
  path_rules: string[];
  extra_context: string[];
  /** Review efforts at which the agent is asked in the combined call, on the combined model. */
  together_at: string[];
  /** Running analyses where this agent is at work now. */
  running_on?: {
    pr_id: number;
    run_id: number;
    label: string;
    title: string;
  }[];
}

export interface AgentVersionView {
  version: number;
  origin: "default" | "edited" | "reset" | "created";
  created_at: string;
  prompt: string;
}

export interface AgentDetail extends AgentSummary {
  prompt: string;
  default_prompt: string | null;
  versions: AgentVersionView[];
}

export interface AgentList {
  /** installed: the version in the app's environment, "custom" when configured, null when absent. */
  pr_agent: { installed: string | null; expected: string };
  agents: AgentSummary[];
  misses: Record<string, number>;
  template: string;
  models: string[];
  default_model: string;
  /** The model of the call that asks several agents together. */
  combined_model: string;
  /** Input price per million tokens, by model. */
  input_prices: Record<string, number>;
  /** Whether reviewers are asked together at all. */
  combines: boolean;
  categories: Record<string, string>;
}

export interface TrialItem {
  title: string;
  category: string;
  severity: Severity;
  path: string | null;
  side: Side | null;
  start_line: number | null;
  end_line: number | null;
  anchored: boolean;
  why_it_matters: string;
}

export interface TrialResult {
  appeared: TrialItem[];
  disappeared: TrialItem[];
  changed: { before: TrialItem; after: TrialItem; differences: string[] }[];
  unchanged: TrialItem[];
  /** Whether the agent ran in the assessment compared with. */
  baseline_ran: boolean;
  baseline_version: number | null;
  dropped: number;
}

export interface Trial {
  id: number;
  pr_id: number;
  pr: string;
  status: "queued" | "running" | "done" | "failed";
  error: string | null;
  prompt: string;
  /** Empty until the trial is done. */
  result: Partial<TrialResult>;
  cost_usd: number;
  created_at: string;
}

export interface TrialList {
  trials: Trial[];
  /** PRs with a finished assessment to compare with. */
  prs: { id: number; label: string }[];
}

export interface Spending {
  cap_usd: number;
  ask_above_usd: number;
}

export interface CiAnnotation {
  path: string;
  start_line: number | null;
  end_line: number | null;
  level: string;
  title: string;
  message: string;
}

export interface CiReport {
  status: "failure" | "pending" | "success" | "none" | "unknown";
  total: number;
  failed: {
    name: string;
    /** check: a check run; status: a commit status; actions: a GitHub Actions job. */
    kind: "check" | "status" | "actions";
    conclusion: string;
    url: string;
    title: string;
    summary: string;
    annotations: CiAnnotation[];
    /** Actions jobs: the end of the failed step's log. */
    log?: string;
  }[];
  pending: string[];
  problem: string | null;
}

export interface LinkedIssue {
  repo: string;
  number: number;
  title: string;
  state: string;
  url: string;
  body: string;
  labels: string[];
}

export interface DiagramLocation {
  path: string;
  start_line: number;
  end_line: number;
}

export type ChangeStatus = "added" | "modified" | "removed" | "unchanged";

export interface DiagramNode {
  id: string;
  kind: "entry_point" | "function" | "component" | "data_store" | "event" | "external_service" | "config";
  label: string;
  status: ChangeStatus;
  description: string;
  anchors: DiagramLocation[];
  /** What the model said when the code did not bear it out (the node is shown as unchanged). */
  claimed_status?: ChangeStatus;
  /** Open findings at the node's lines, worst first. */
  findings: { id: number; severity: Severity; title: string }[];
}

export interface DiagramEdge {
  from: string;
  to: string;
  kind: "calls" | "reads" | "writes" | "emits" | "consumes";
  status: ChangeStatus;
  evidence: DiagramLocation[];
  /** No evidence in the code: the model's inference, drawn dashed. */
  inferred: boolean;
}

/** The flow diagram (src/assay/pipeline/diagram.py). */
export interface DiagramView {
  applicable: boolean;
  reason: string;
  error: string | null;
  nodes: DiagramNode[];
  edges: DiagramEdge[];
  dropped: {
    nodes?: number;
    edges?: number;
    locations?: number;
    statuses?: number;
  };
}

/** "Don't raise this here again" (src/assay/rules.py). */
export interface DismissalRuleView {
  id: number;
  /** owner/name, or null for every repository. */
  repo: string | null;
  repo_id: number | null;
  category: string | null;
  path_glob: string | null;
  pattern: string | null;
  reason: string;
  example_title: string;
  enabled: boolean;
  hits: number;
  last_hit_at: string | null;
  description: string;
}

export interface NewRule {
  all_repos: boolean;
  same_category: boolean;
  path_glob: string | null;
  pattern: string | null;
  reason: string;
}

export type ModelRole = "small" | "specialist" | "combined" | "verifier" | "advisor" | "deep";

/** A role's model: the one in use, what it would be without a choice, and whether one was made. */
export interface RoleModel {
  model: string;
  default: string;
  chosen: boolean;
}

/** The model for each role (GET /api/settings/models). */
export interface ModelsView {
  roles: Record<ModelRole, RoleModel>;
  suggestions: string[];
}

/** The roles a repository can give a model of its own; small tasks are the same everywhere. */
export type RepoModelRole = Exclude<ModelRole, "small">;

/** A repository's models (GET /api/repos/{id}/models): default is Settings > Models' model. */
export interface RepoModelsView {
  roles: Record<RepoModelRole, RoleModel>;
  suggestions: string[];
}

/** Where model requests go: an Anthropic API key, or the user's own Claude Code. */
export interface ModelSource {
  source: "api" | "claude_code";
  api_key_set: boolean;
  /** The `claude` command was found on PATH. */
  claude_code_found: boolean;
}

export interface UpdateSettings {
  /** How often open PRs are checked for new commits; 0 means never. */
  poll_minutes: number;
}

export interface IntakeStatus {
  checked_at: string;
  /** Open PRs requesting your review that the search returned. */
  found: number;
  added: { pr_id: number; run_id: number; repo: string; number: number }[];
  /** Why the others were not added: known, draft, not_listed, no_token, later. */
  skipped: Partial<Record<string, number>>;
  errors: string[];
}

export interface IntakeSettings {
  enabled: boolean;
  /** owner/name; empty means every repository your tokens can read. */
  repos: string[];
  /** Owners with a GitHub token: the search runs once with each. */
  owners: string[];
  status: IntakeStatus | null;
}

/**
 * Tokens as the API counts them: input is the part neither read from nor written to the cache,
 * so the four add up to the total.
 */
export interface TokenCounts {
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
  total: number;
}

/** The tokens of a finished analysis, in all and per model (largest first). */
export interface TokenUsage extends TokenCounts {
  by_model: (TokenCounts & { model: string })[];
}

export interface CostReport {
  totals: {
    today: number;
    last_7_days: number;
    last_30_days: number;
    all_time: number;
  };
  /** By where calls went: "api" (billed to the key) or "claude_code" (estimated plan usage). */
  by_source?: Partial<Record<"api" | "claude_code", { cost: number; calls: number }>>;
  by_pr: {
    pr_id: number;
    label: string;
    title: string;
    runs: number;
    analyses: number;
    chat: number;
    trials: number;
    total: number;
    /** Tokens of the PR's analyses; chat and trial calls are not tied to a run. */
    analysis_tokens: number;
  }[];
  by_agent: {
    agent: string;
    runs: number;
    reviews: number;
    trials: number;
    average: number | null;
    total: number;
  }[];
  by_purpose: { purpose: string; cost: number; calls: number; tokens: TokenCounts }[];
  by_model: { model: string; cost: number; calls: number; tokens: TokenCounts }[];
  /** The last 30 days, oldest first, in UTC. */
  daily: { day: string; cost: number }[];
}

export interface AgentChanges {
  name?: string;
  when_relevant?: string;
  enabled?: boolean;
  always_run?: boolean;
  categories?: string[];
  path_rules?: string[];
  /** Empty string: back to the default model. */
  model?: string;
}

export interface NewAgent {
  name: string;
  when_relevant: string;
  categories: string[];
  prompt: string;
  path_rules: string[];
  always_run: boolean;
}

export interface CallSite {
  symbol: string;
  defined_in: string;
  total: number;
  too_common: boolean;
  hits: { path: string; line: number; text: string }[];
}

/** The groups a large PR was reviewed in (src/assay/pipeline/grouping.py). Labels may be model text. */
export interface RunGroups {
  /** "rules" or "model": who chose the groups. */
  method: string;
  reason: string;
  groups: {
    label: string;
    files: string[];
    /** A part of one file too large for a group: which part of how many. */
    part: { part: number; parts: number } | null;
  }[];
}

export interface AgentView {
  slug: string;
  /** Can be added to or removed from this PR (registry agents except the required ones). */
  adjustable: boolean;
  name: string;
  /** Prompt version that ran. */
  version: number;
  /** queued and running only while the run is live (live_agents). */
  status: "queued" | "running" | "done" | "skipped" | "failed" | "refused" | "partial";
  required: boolean;
  error: string | null;
  /** Who decided whether it ran: a rule, triage, settings or the user. */
  selected_by: string;
  selection_reason: string;
  categories_checked: string[] | null;
  files_examined: string[];
  files_skipped: { path: string; reason: string }[];
  /** Re-analysis: files whose earlier results this agent kept without reading them again. */
  files_carried: string[];
  carried_from_run_id: number | null;
  cost_usd: number;
  /** Tokens of this agent's calls in the finished analysis; not on live_agents. */
  tokens?: TokenCounts;
  /** A large PR reviewed in groups: groups this agent has finished, of how many. */
  group_progress?: { done: number; total: number } | null;
}

export interface ActivityLine {
  at: string;
  text: string;
}

/** An agent of the latest run as it stands, while it runs and after. */
export interface LiveAgentView extends AgentView {
  started_at: string | null;
  finished_at: string | null;
  /** Seconds from start to finish, or to when the page was built while it runs. */
  elapsed_seconds: number | null;
  model: string | null;
  input_tokens: number;
  output_tokens: number;
  /** The latest steps, oldest first. */
  activity: ActivityLine[];
  latest_activity: string | null;
}

export interface ReviewPlanView {
  written: boolean;
  level: string;
  /** Why Auto chose the level; empty when it was chosen in settings. */
  auto: string;
  /** Auto's choice of a stronger model for some reviewers on a risky PR; null when none. */
  deep?: { model: string; agents: string[]; reason: string } | null;
  reason: string;
  /** Model text: shown as plain text. */
  summary: string;
  risks: { path: string; risk: string; severity: "high" | "medium" | "low" }[];
}

export interface PrDetail {
  pr: PrSummary & {
    body: string;
    base_ref: string;
    head_ref: string;
    head_sha: string | null;
    last_reviewed_sha: string | null;
    review_body: string;
    /** Agents you added to or removed from this PR; applied by the next analysis. */
    agent_overrides: { add: string[]; remove: string[] };
    update: PrUpdateDetail | null;
  };
  done_run: RunView | null;
  /** The tokens of done_run's model calls; null before the first finished analysis. */
  token_usage?: TokenUsage | null;
  risk: { reason: string; points: number }[];
  repo_id: number;
  /** The PRs of its feature, this one included; empty outside a feature. */
  feature_members: FeatureTab[];
  /** Context the finished review had beyond the PR itself. */
  context_used: {
    conventions_read: string[];
    knowledge_notes: number;
    checklists_used: string[];
  };
  /** The plan written before the reviewers started, or why there was none; null for older runs. */
  review_plan: ReviewPlanView | null;
  /** The flow diagram of the latest analysis; null before one was drawn. */
  diagram?: DiagramView | null;
  explanation: {
    why: string;
    how: string;
    /** Files in reading order; skipped ones last, with the reason. */
    walkthrough: { path: string; summary: string; skipped?: string }[];
    /** Does it do what it says: what the description and linked issues claim, checked. */
    claims: { claim: string; status: "done" | "partly" | "missing" | "unclear"; where: string }[];
    /** Changes neither the description nor a linked issue mentions. */
    beyond: string[];
    error: string | null;
  } | null;
  snapshot: {
    id: number;
    head_sha: string;
    merge_base_sha: string;
    /** Paths of the files in the diff. */
    paths: string[];
    /** References outside the diff to the functions and classes the PR changes. */
    call_sites?: CallSite[];
    /** The head the analysis before this one looked at; null on the first. */
    previous_head_sha?: string | null;
    signals: {
      languages?: string[];
      sensitive?: Record<string, string[]>;
      generated?: Record<string, string>;
      size?: string;
      ci_status?: string | null;
      /** What CI reported on the analysed commit (src/assay/github/ci.py). */
      ci?: CiReport | null;
      linked_issues?: LinkedIssue[];
      linked_issues_problem?: string | null;
    };
    stats: { files?: number; additions?: number; deletions?: number };
  } | null;
  headings: Heading[];
  agents: AgentView[];
  /** The latest run's agents, live while it runs; the same agents as `agents` once it is done. */
  live_agents?: LiveAgentView[];
  /** Contract findings raised on a linked PR whose other side is in this one. */
  linked_findings: (Finding & {
    from_pr: { id: number; label: string; title: string };
  })[];
  /** The repository's strictness: what is shown and drafted. */
  strictness: StrictnessLevel;
  /** How overlapping findings from different checks were merged; null before Phase 3 runs. */
  merge: {
    same_code: number;
    groups: number;
    merged: number;
    error: string | null;
  } | null;
  findings: Finding[];
  threads: Thread[];
  drafts: Draft[];
  /** The follow-up review: your comments since posting, and your own points. */
  follow_up: FollowUpView;
  posted_reviews: {
    id: number;
    event: ReviewEvent;
    html_url: string;
    head_sha: string;
    posted_at: string | null;
    comment_count: number;
    /** Comments whose lines changed in later commits. */
    outdated_count: number;
    /** What happened to each comment since it was posted (src/assay/outcomes.py). */
    comments?: PostedCommentView[];
  }[];
}

export interface PostedCommentView {
  id: number;
  path: string;
  side: Side;
  line: number;
  start_line: number | null;
  html_url: string;
  body: string;
  outdated: boolean;
  /** null until the thread has been read. */
  resolved: boolean | null;
  /** null until checked: whether the commented lines changed after posting. */
  lines_changed: boolean | null;
  replies: number;
}

export type LineKind = "context" | "add" | "del";
// [kind, text, old line number, new line number, no newline at end]
export type DiffLineTuple = [LineKind, string, number | null, number | null, boolean];

export interface DiffHunk {
  /** Skim-safe hunk, detected by rules: whitespace-only or moved unchanged. */
  mechanical?: "whitespace" | "moved" | null;
  old_start: number;
  old_lines: number;
  new_start: number;
  new_lines: number;
  section: string;
  lines: DiffLineTuple[];
}

export interface DiffFileData {
  old_path: string | null;
  new_path: string | null;
  status: "added" | "deleted" | "modified" | "renamed" | "copied";
  binary: boolean;
  similarity: number | null;
  old_mode: string | null;
  new_mode: string | null;
  additions: number;
  deletions: number;
  hunks: DiffHunk[];
}

export interface DiffResponse {
  snapshot_id: number;
  head_sha: string;
  merge_base_sha: string;
  /** Set when showing one commit's own changes. */
  commit: string | null;
  /** Set when showing what changed since an earlier analysed head. */
  since?: string | null;
  files: DiffFileData[];
  /** Files marked viewed whose content has not changed since. */
  viewed_paths: string[];
}

export interface CommitInfo {
  sha: string;
  author: string;
  date: string;
  subject: string;
}

export interface FileContent {
  path: string;
  side: Side;
  binary: boolean;
  lines: string[];
  language: string | null;
}

export interface Note {
  id: number;
  repo_id: number | null;
  text: string;
  origin: "written" | "chat";
  updated_at: string;
}

export interface RepoSummary {
  id: number;
  full_name: string;
  has_instructions: boolean;
  note_count: number;
  pr_count: number;
}

/** How much work a review does (src/assay/review/effort.py). */
export interface EffortLevel {
  /** auto picks one of the others for each PR, from its size and the areas it touches. */
  name: "low" | "medium" | "high" | "auto";
  label: string;
  description: string;
}

export interface StrictnessLevel {
  name: "strict" | "standard" | "relaxed";
  label: string;
  description: string;
  min_severity: Severity;
  min_confidence: Confidence;
  draft_nits: boolean;
}

/** How every repository is reviewed unless it chooses otherwise (Settings > Reviews). */
export interface ReviewDefaults {
  /** Added before each repository's own instructions. */
  instructions: string;
  strictness: StrictnessLevel["name"];
  effort: EffortLevel["name"];
  checklists: boolean;
  test_files: boolean;
}

export interface ReviewDefaultsView extends ReviewDefaults {
  strictness_levels: StrictnessLevel[];
  effort_levels: EffortLevel[];
}

export interface RepoDetail {
  id: number;
  full_name: string;
  /** The repository's own instructions; the default ones are in defaults. */
  instructions: string;
  /** What reviews of the repository use: its own choice, else the default. */
  strictness: StrictnessLevel["name"];
  strictness_levels: StrictnessLevel[];
  checklists: boolean;
  test_files: boolean;
  effort: EffortLevel["name"];
  effort_levels: EffortLevel[];
  /** What the repository chose itself; null follows the default. */
  own: {
    strictness: StrictnessLevel["name"] | null;
    effort: EffortLevel["name"] | null;
    checklists: boolean | null;
    test_files: boolean | null;
  };
  defaults: ReviewDefaults;
  notes: Note[];
}

export interface PrBrief {
  id: number;
  repo: string;
  number: number;
  title: string;
  url: string;
  head_ref: string;
  base_ref: string;
  state: string;
  verdict: Verdict | null;
  my_status: string;
  is_current: boolean;
}

export interface ServiceLinkView {
  id: number;
  from_repo: string;
  to_repo: string;
  kind: "http" | "queue" | "library";
  hint: string;
}

export interface RelatedView {
  group: {
    id: number;
    relation: string;
    formed_by: string;
    members: PrBrief[];
  } | null;
  suggestions: {
    pr: PrBrief;
    relation: "cross-service" | "stacked";
    reasons: string[];
  }[];
  references: {
    kind: "http" | "queue";
    value: string;
    path: string;
    line: number;
    mapped: boolean;
  }[];
  service_links: ServiceLinkView[];
}

export interface ChatContext {
  path: string;
  side: Side;
  start_line: number;
  end_line: number;
}

export interface ChatItem {
  kind: "question" | "answer" | "activity";
  text: string;
  context?: ChatContext | null;
  cost_usd?: number;
}

export interface ChatView {
  conversation_id: number | null;
  items: ChatItem[];
  pending: boolean;
  error: string | null;
  head_sha?: string | null;
  /** Newer analysed code exists; the next question starts a fresh conversation. */
  stale: boolean;
  cost_usd?: number;
}

export interface ReviewPlanResponse {
  /** False when only your replies would be sent: no review is created. */
  creates_review: boolean;
  /** Your replies in earlier threads, sent in the same post. */
  replies: { reply_id: number; path: string; line: number; body: string }[];
  payload: {
    commit_id: string;
    event: ReviewEvent;
    body: string;
    comments: {
      path: string;
      body: string;
      line: number;
      side: Side;
      start_line?: number;
    }[];
  };
  /** Identity of exactly what would be sent; posting must quote it. */
  fingerprint: string;
  problems: string[];
  moved_to_body: number[];
  duplicates: {
    draft_id: number;
    thread_author: string;
    thread_url: string;
    similarity: number;
  }[];
}

/** Settings > Credentials: what the OS credential store holds, masked. Values never come back. */
export type SecretKind = "github-read" | "github-write" | "anthropic";

/** An owner whose GitHub access comes from an account of the user's GitHub CLI (gh). */
export interface GitHubCliLink {
  account: string;
  /** Whether posting may use the gh token when no write token is stored. */
  post: boolean;
}

export interface GitHubOwnerSecrets {
  owner: string;
  /** Masked stored tokens; a stored token wins over the gh link for its role. */
  read: string | null;
  write: string | null;
  cli: GitHubCliLink | null;
}

export interface SecretsView {
  /** "Windows Credential Manager", "macOS Keychain", ... */
  store: string;
  github: GitHubOwnerSecrets[];
  anthropic: string | null;
}

export interface GitHubCliAccount {
  login: string;
  /** gh's active account; Assay never relies on it. */
  active: boolean;
  /** False when gh's login for the account is broken. */
  ok: boolean;
  scopes: string[];
}

export interface GitHubCliStatus {
  /** Installed and new enough. */
  available: boolean;
  version: string | null;
  accounts: GitHubCliAccount[];
  error: string | null;
}

export interface SecretCheck {
  ok: boolean;
  results: { name: string; ok: boolean; detail: string }[];
}

/** Probing (PLAN.md section 6): call a function from the PR in a sandbox. */
export type ProbeBehaviour = "return" | "raise" | "fake";

export interface ProbeStub {
  target: string;
  behaviour: ProbeBehaviour;
  value: unknown;
}

export interface ProbeExpect {
  kind: "any" | "returns" | "raises";
  value?: unknown;
  type?: string;
  calls: { stub: string; times: number }[];
}

export interface ProbeWhere {
  path: string;
  line: number;
}

export interface TraceStep {
  kind: "call" | "line" | "return" | "exception";
  path: string;
  line: number;
  function: string;
  depth: number;
  values: Record<string, string>;
  value?: string;
}

export interface ProbeTrace {
  steps: TraceStep[];
  truncated: boolean;
  collapsed: { path: string; line: number; count: number }[];
}

export interface ProbeResult {
  protocol: number;
  status: "returned" | "raised" | "timeout" | "crashed";
  phase: "start" | "load" | "call";
  value: {
    repr: string;
    type: string;
    has_json: boolean;
    json: unknown;
  } | null;
  exception: {
    type: string;
    message: string;
    traceback: string;
    where: ProbeWhere | null;
  } | null;
  stdout: string;
  stderr: string;
  duration_ms: number;
  calls: { stub: string; call: string }[];
  blocked: {
    host: string;
    port: number | null;
    via: string;
    where: ProbeWhere | null;
    function: string;
  }[];
  /** Left out of the Probe tab's data; fetch the run for it. */
  trace: ProbeTrace | null;
  has_trace: boolean;
}

export interface ProbeRequestCopy {
  language: string;
  path: string;
  function: string;
  args: unknown[];
  kwargs: Record<string, unknown>;
  receiver: { $expr: string } | null;
  stubs: ProbeStub[];
  expect: ProbeExpect;
  trace: boolean;
}

export interface ProbeRunView {
  id: number;
  probe_id: number;
  head_sha: string;
  status: "queued" | "running" | "done" | "failed";
  result: ProbeResult | null;
  verdict: "pass" | "fail" | null;
  reasons: string[];
  request: ProbeRequestCopy;
  environment: string;
  error: string | null;
  /** The environment's install log, when it failed; only in a fetched run. */
  log: string;
  created_at: string;
  finished_at: string | null;
}

export interface ProbeView {
  id: number;
  target_id: number;
  label: string;
  args: unknown[];
  kwargs: Record<string, unknown>;
  receiver: { $expr: string } | null;
  stubs: ProbeStub[];
  expect: ProbeExpect;
  origin: "manual" | "typed" | "suggested";
  note: string;
  trace: boolean;
  last_run: ProbeRunView | null;
  /** Last run at an older commit than the one under review. */
  stale: boolean;
}

export interface ProbeCaller {
  repo?: string;
  path: string;
  line: number;
  text: string;
}

export interface ProbeTargetView {
  id: number;
  path: string;
  qualname: string;
  language: string;
  stubs: ProbeStub[];
  notes: string;
  callers: ProbeCaller[];
  suggest_state: "none" | "working" | "done" | "failed";
  suggest_error: string | null;
  typed_error: string | null;
  typing: boolean;
  probes: ProbeView[];
}

export interface ProbeFunction {
  path: string;
  qualname: string;
  name: string;
  line: number;
  end_line: number;
  signature: string;
  language: string;
  doc: string;
  /** Why it cannot be probed; empty when it can. */
  blocked: string;
  changed: boolean;
  callers: ProbeCaller[];
}

export interface ProbePanel {
  repo_id: number;
  enabled: boolean;
  backend: { name: string; label: string; ok: boolean; detail: string };
  head_sha: string | null;
  languages: Record<string, { label: string; can_trace: boolean }>;
  functions: ProbeFunction[];
  targets: ProbeTargetView[];
}

/** The fields of a probe you can set; left out means unchanged. */
export interface ProbeFields {
  label?: string;
  args?: unknown[];
  kwargs?: Record<string, unknown>;
  receiver?: { $expr: string } | null;
  stubs?: ProbeStub[];
  expect?: ProbeExpect;
  trace?: boolean;
  clear_receiver?: boolean;
}

export interface ProbingSettings {
  backend: string;
  plugins: {
    kind: "adapter" | "backend";
    name: string;
    label: string;
    version: string;
    source: string;
    ok?: boolean;
    detail?: string;
    isolated?: boolean;
  }[];
  problems: string[];
  repos: { id: number; full_name: string; enabled: boolean }[];
}

/** One PR's review in a preview of all the feature's reviews; plan is null if it could not be made. */
export interface FeatureReviewPreview {
  pr_id: number;
  label: string;
  plan: ReviewPlanResponse | null;
  problems: string[];
}

export interface FeatureReviewResult {
  pr_id: number;
  label: string;
  html_url: string;
  error: string | null;
}

/** Why a finding was dismissed: the cheapest signal of what to flag less. */
export type DismissReason = "wrong" | "not_worth_raising" | "duplicate" | "style";
