import type {
  AgentView,
  Draft,
  Finding,
  PrDetail,
  PrUpdateDetail,
  ProbeFunction,
  ProbePanel,
  ProbeResult,
  ProbeRunView,
  ProbeTargetView,
  ProbeView,
} from "./types";

export function makeFinding(overrides: Partial<Finding> = {}): Finding {
  return {
    id: 1,
    category: "security",
    severity: "high",
    confidence: "likely",
    confidence_basis: "quoted code found at the anchored lines",
    title: "SQL injection through sort",
    why_it_matters: "Callers can inject SQL.",
    detail: "Use an **allow-list**.",
    path: "api.py",
    side: "RIGHT",
    start_line: 6,
    end_line: 6,
    in_diff: true,
    anchor_status: "exact",
    evidence: [],
    assumptions: ["sort comes from the query string"],
    suggested_fix: null,
    sources: [{ agent: "security", agent_version: 1 }],
    verification: { status: "not_run" },
    below_strictness: false,
    state: "open",
    change: null,
    change_reason: null,
    ...overrides,
  };
}

export function makeDraft(overrides: Partial<Draft> = {}): Draft {
  return {
    id: 10,
    source_finding_id: 1,
    origin: "finding",
    path: "api.py",
    side: "RIGHT",
    start_line: 6,
    end_line: 6,
    generated_body: "Use an allow-list.",
    body: "Use an allow-list.",
    edited: false,
    suggestion_code: null,
    severity: "high",
    category: "security",
    state: "draft",
    outdated_reason: null,
    ...overrides,
  };
}

export function makeAgent(overrides: Partial<AgentView> = {}): AgentView {
  return {
    slug: "security",
    adjustable: false,
    name: "Security",
    version: 1,
    status: "done",
    required: true,
    error: null,
    selected_by: "rule",
    selection_reason: "always runs",
    categories_checked: ["security"],
    files_examined: ["api.py"],
    files_skipped: [],
    files_carried: [],
    carried_from_run_id: null,
    cost_usd: 0.05,
    ...overrides,
  };
}

export function makeDetail(overrides: Partial<PrDetail> = {}): PrDetail {
  return {
    pr: {
      id: 1,
      repo: "acme/shop",
      number: 1,
      url: "https://github.com/acme/shop/pull/1",
      title: "Sortable orders",
      author: "alice",
      state: "open",
      draft: false,
      my_status: "analysed",
      priority: "normal",
      due_on: null,
      tags: [],
      verdict: "careful_look",
      severity_counts: { high: 1 },
      risk_score: 42,
      queue_position: null,
      ci_status: "success",
      additions: 5,
      deletions: 1,
      changed_files: 2,
      updated_at: null,
      run: null,
      job: null,
      body: "",
      base_ref: "main",
      head_ref: "feature",
      head_sha: "a".repeat(40),
      last_reviewed_sha: null,
      review_body: "Two problems.",
      agent_overrides: { add: [], remove: [] },
      update: null,
      checked_at: null,
      check_error: null,
      intake_at: null,
      review_note: "",
      feature: null,
    },
    done_run: {
      id: 1,
      status: "done",
      stage: "verdict",
      error: null,
      verdict: "careful_look",
      verdict_reason: "An unverified high finding.",
      summary: "Adds sorting.",
      cost_usd: 0.12,
      created_at: null,
      finished_at: null,
    },
    risk: [{ reason: "1 open finding(s)", points: 15 }],
    repo_id: 1,
    review_plan: null,
    context_used: { conventions_read: ["CONTRIBUTING.md"], knowledge_notes: 2, checklists_used: ["Python", "SQL"] },
    explanation: {
      why: "Lets clients sort orders.",
      how: "Reads a sort parameter.",
      walkthrough: [
        { path: "api.py", summary: "Adds sorting." },
        { path: "package-lock.json", summary: "", skipped: "lock file" },
      ],
      error: null,
    },
    snapshot: null,
    headings: [],
    agents: [],
    linked_findings: [],
    strictness: {
      name: "strict",
      label: "Strict",
      description: "Everything, nits included, and nits are drafted.",
      min_severity: "nit",
      min_confidence: "speculative",
      draft_nits: true,
    },
    merge: null,
    findings: [makeFinding()],
    threads: [],
    drafts: [],
    posted_reviews: [],
    ...overrides,
  };
}

export function makeUpdate(overrides: Partial<PrUpdateDetail> = {}): PrUpdateDetail {
  return {
    kind: "new_commits",
    from_head: "a".repeat(40),
    to_head: "b".repeat(40),
    from_base_ref: "main",
    to_base_ref: "main",
    base_moved: false,
    commit_count: 2,
    commit_count_capped: false,
    file_count: 1,
    range_diff_counts: null,
    detected_at: "2026-11-19T10:00:00+00:00",
    commits: [
      { sha: "c".repeat(40), author: "alice", subject: "Validate sort" },
      { sha: "d".repeat(40), author: "alice", subject: "Add test" },
    ],
    files: ["api.py"],
    range_diff: null,
    ...overrides,
  };
}

export function makeProbeResult(overrides: Partial<ProbeResult> = {}): ProbeResult {
  return {
    protocol: 1,
    status: "raised",
    phase: "call",
    value: null,
    exception: { type: "ZeroDivisionError", message: "division by zero", traceback: "  File \"app/metrics.py\", line 5", where: { path: "app/metrics.py", line: 5 } },
    stdout: "",
    stderr: "",
    duration_ms: 12,
    calls: [],
    blocked: [],
    trace: null,
    has_trace: false,
    ...overrides,
  };
}

export function makeProbeRun(overrides: Partial<ProbeRunView> = {}): ProbeRunView {
  return {
    id: 31,
    probe_id: 21,
    head_sha: "a".repeat(40),
    status: "done",
    result: makeProbeResult(),
    verdict: "fail",
    reasons: ["Expected 0, got ZeroDivisionError."],
    request: {
      language: "python",
      path: "app/metrics.py",
      function: "metric_0_1",
      args: [[]],
      kwargs: {},
      receiver: null,
      stubs: [],
      expect: { kind: "returns", value: 0, calls: [] },
      trace: false,
    },
    environment: "Python 3.12, no dependencies found",
    error: null,
    log: "",
    created_at: "2026-11-21T10:00:00+00:00",
    finished_at: "2026-11-21T10:00:01+00:00",
    ...overrides,
  };
}

export function makeProbe(overrides: Partial<ProbeView> = {}): ProbeView {
  return {
    id: 21,
    target_id: 11,
    label: "empty rows",
    args: [[]],
    kwargs: {},
    receiver: null,
    stubs: [],
    expect: { kind: "returns", value: 0, calls: [] },
    origin: "suggested",
    note: "An empty list divides by zero.",
    trace: false,
    last_run: null,
    stale: false,
    ...overrides,
  };
}

export function makeProbeTarget(overrides: Partial<ProbeTargetView> = {}): ProbeTargetView {
  return {
    id: 11,
    path: "app/metrics.py",
    qualname: "metric_0_1",
    language: "python",
    stubs: [],
    notes: "",
    callers: [],
    suggest_state: "none",
    suggest_error: null,
    typed_error: null,
    typing: false,
    probes: [],
    ...overrides,
  };
}

export function makeProbeFunction(overrides: Partial<ProbeFunction> = {}): ProbeFunction {
  return {
    path: "app/metrics.py",
    qualname: "metric_0_1",
    name: "metric_0_1",
    line: 5,
    end_line: 6,
    signature: "def metric_0_1(rows):",
    language: "python",
    doc: "",
    blocked: "",
    changed: true,
    callers: [{ path: "app/report.py", line: 40, text: "metric_0_1(rows)" }],
    ...overrides,
  };
}

export function makeProbePanel(overrides: Partial<ProbePanel> = {}): ProbePanel {
  return {
    repo_id: 4,
    enabled: true,
    backend: { name: "docker", label: "Docker", ok: true, detail: "Docker 28.3.3" },
    head_sha: "a".repeat(40),
    languages: { python: { label: "Python", can_trace: true } },
    functions: [makeProbeFunction()],
    targets: [],
    ...overrides,
  };
}
