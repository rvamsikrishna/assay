// The backend API. Every call carries the per-session token the server put in index.html.

import type {
  DismissReason,
  AgentChanges,
  AgentDetail,
  AgentList,
  CostReport,
  NewAgent,
  Spending,
  Trial,
  TrialList,
  ChatContext,
  CommitInfo,
  Note,
  RelatedView,
  RepoDetail,
  ReviewDefaults,
  ReviewDefaultsView,
  RepoSummary,
  ServiceLinkView,
  ChatView,
  DiffResponse,
  FeatureDetail,
  FeatureKind,
  FeatureReviewPreview,
  FeatureReviewResult,
  FileContent,
  PrDetail,
  PrSummary,
  Priority,
  ReviewEvent,
  ReviewPlanResponse,
  GitHubCliStatus,
  GitHubOwnerSecrets,
  SecretCheck,
  SecretKind,
  SecretsView,
  Side,
  UpdateSettings,
  ModelSource,
  ModelsView,
  RepoModelsView,
  IntakeSettings,
  DismissalRuleView,
  NewRule,
  ProbeFields,
  ProbePanel,
  ProbeRunView,
  ProbeStub,
  ProbeTargetView,
  ProbeView,
  ProbingSettings,
} from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly problems: string[] = [],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export function readToken(doc: Document = document): string {
  const meta = doc.querySelector<HTMLMetaElement>('meta[name="assay-token"]');
  return meta?.content ?? "";
}

let token = "";

export function setToken(value: string): void {
  token = value;
}

export function getToken(): string {
  return token;
}

function describe(detail: unknown, fallback: string): { message: string; problems: string[] } {
  if (typeof detail === "string") return { message: detail, problems: [] };
  if (detail && typeof detail === "object" && "problems" in detail) {
    const problems = detail.problems;
    if (Array.isArray(problems)) {
      const list = problems.map(String);
      return { message: list.join(" "), problems: list };
    }
  }
  if (Array.isArray(detail)) return { message: "The request was not valid.", problems: [] };
  return { message: fallback, problems: [] };
}

async function failure(response: Response): Promise<ApiError> {
  const detail: unknown = await response.json().then(
    (data: { detail?: unknown }) => data.detail,
    () => null,
  );
  const { message, problems } = describe(detail, `${response.status} ${response.statusText}`);
  return new ApiError(response.status, message, problems);
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = {
    method,
    headers: {
      "x-assay-token": token,
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
  };
  if (body !== undefined) init.body = JSON.stringify(body);
  const response = await fetch(path, init);
  if (!response.ok) throw await failure(response);
  return (await response.json()) as T;
}

/** A Markdown document and the file name the server suggests for it. */
export interface MarkdownExport {
  filename: string;
  text: string;
}

async function requestMarkdown(path: string): Promise<MarkdownExport> {
  const response = await fetch(path, { headers: { "x-assay-token": token } });
  if (!response.ok) throw await failure(response);
  const disposition = response.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "review.md";
  return { filename, text: await response.text() };
}

export const api = {
  listPrs: () => request<PrSummary[]>("GET", "/api/prs"),
  /** Links to analyse, with what you typed besides them; `feature` reviews them as one change. */
  addPrs: (
    urls: string[],
    options: {
      note?: string;
      feature?: boolean;
      featureName?: string;
      kind?: FeatureKind;
    } = {},
  ) =>
    request<{
      added: { pr_id: number; run_id: number }[];
      errors: { url: string; error: string }[];
      feature_id: number | null;
    }>("POST", "/api/prs", {
      urls,
      note: options.note ?? "",
      feature: options.feature ?? false,
      feature_name: options.featureName ?? "",
      kind: options.kind ?? "feature",
    }),
  getPr: (id: number) => request<PrDetail>("GET", `/api/prs/${id}`),
  exportMarkdown: (id: number) => requestMarkdown(`/api/prs/${id}/export.md`),
  setStatus: (id: number, myStatus: string) => request<unknown>("PATCH", `/api/prs/${id}`, { my_status: myStatus }),
  setPriority: (id: number, priority: Priority) => request<unknown>("PATCH", `/api/prs/${id}`, { priority }),
  /** null clears the date. */
  setDue: (id: number, dueOn: string | null) => request<unknown>("PATCH", `/api/prs/${id}`, { due_on: dueOn }),
  /** The whole list; it replaces the PR's tags. */
  setTags: (id: number, tags: string[]) => request<{ tags: string[] }>("PATCH", `/api/prs/${id}`, { tags }),
  /** What the reviewers should focus on in this PR, from the next analysis. */
  setReviewNote: (id: number, reviewNote: string) =>
    request<{ review_note: string }>("PATCH", `/api/prs/${id}`, {
      review_note: reviewNote,
    }),
  /** The tags on your PRs, most used first. */
  listTags: () => request<{ tag: string; count: number }[]>("GET", "/api/tags"),
  /** After an earlier analysis, only what changed is reviewed unless `full`. */
  analyse: (id: number, full = false) =>
    request<{ run_id: number }>("POST", `/api/prs/${id}/analyse${full ? "?full=true" : ""}`),
  /** Stop an analysis paused by the usage limit, so it does not carry on after the reset. */
  cancelRun: (prId: number, runId: number) => request<{ status: string }>("POST", `/api/prs/${prId}/runs/${runId}/cancel`),
  checkPr: (id: number) => request<{ job_id: number }>("POST", `/api/prs/${id}/check`),
  checkAll: () => request<{ job_id: number }>("POST", "/api/prs/check"),
  /** The PR diff; or one commit's changes; or what changed since an earlier analysed head. */
  getDiff: (id: number, commit: string | null = null, since: string | null = null) =>
    request<DiffResponse>(
      "GET",
      `/api/prs/${id}/diff${commit ? `?commit=${commit}` : since ? `?since=${since}` : ""}`,
    ),
  getCommits: (id: number) => request<CommitInfo[]>("GET", `/api/prs/${id}/commits`),
  setViewed: (id: number, path: string, viewed: boolean) =>
    request<unknown>("POST", `/api/prs/${id}/viewed`, { path, viewed }),
  getFile: (id: number, path: string, side: Side) =>
    request<FileContent>("GET", `/api/prs/${id}/file?path=${encodeURIComponent(path)}&side=${side}`),
  setFindingState: (id: number, state: "open" | "dismissed", reason: DismissReason | "" = "") =>
    request<unknown>("POST", `/api/findings/${id}`, { state, reason }),
  /** Draft comments from the findings; with `shortlist`, only from the ones you picked. */
  generateReview: (id: number, shortlist = false) =>
    request<unknown>("POST", `/api/prs/${id}/review/generate${shortlist ? "?shortlist=true" : ""}`),
  /** Pick a finding for your review, or drop it; its draft, if any, follows. */
  shortlistFinding: (id: number, shortlisted: boolean) =>
    request<{ id: number; shortlisted: boolean }>("PUT", `/api/findings/${id}/shortlist`, { shortlisted }),
  addDraft: (
    id: number,
    draft: { path: string; side: Side; start_line: number; end_line: number; body: string; category?: string },
  ) =>
    request<{ id: number }>("POST", `/api/prs/${id}/drafts`, draft),
  patchDraft: (
    id: number,
    patch: { body?: string; state?: "draft" | "selected" | "discarded"; clear_suggestion?: boolean },
  ) => request<unknown>("PATCH", `/api/drafts/${id}`, patch),
  setReviewBody: (id: number, body: string) => request<unknown>("PUT", `/api/prs/${id}/review-body`, { body }),
  previewReview: (id: number, event: ReviewEvent, body: string) =>
    request<ReviewPlanResponse>("POST", `/api/prs/${id}/review/preview`, { event, body }),
  postReview: (id: number, event: ReviewEvent, body: string, expectedPlan: string, allowDuplicates: boolean) =>
    request<PostResponse>("POST", `/api/prs/${id}/review/post`, {
      event,
      body,
      expected_plan: expectedPlan,
      allow_duplicates: allowDuplicates,
    }),
};

/** What a post sent: the review (null with only replies) and your replies. */
export interface PostResponse {
  id: number | null;
  html_url: string;
  github_review_id: number | null;
  replies_posted: number;
  reply_errors: string[];
}

export const followUpApi = {
  /** Re-analyse new commits if any, read the replies, and ask whether each one holds. */
  start: (prId: number) => request<{ status: unknown }>("POST", `/api/prs/${prId}/follow-up`),
  checkPoints: (prId: number, text: string) => request<{ id: number }>("POST", `/api/prs/${prId}/points`, { text }),
  settle: (commentId: number, settled: "reply_accepted" | "dropped" | null) =>
    request<{ settled: string | null }>("PUT", `/api/posted-comments/${commentId}/settled`, { settled }),
  /** Your reply waiting to go out in the comment's thread; empty discards it. */
  saveReply: (commentId: number, body: string) =>
    request<{ reply: { id: number; body: string; state: string } | null }>(
      "PUT",
      `/api/posted-comments/${commentId}/reply`,
      { body },
    ),
};

export const chatApi = {
  get: (id: number) => request<ChatView>("GET", `/api/prs/${id}/chat`),
  ask: (id: number, question: string, context: ChatContext | null, newConversation: boolean) =>
    request<{ conversation_id: number }>("POST", `/api/prs/${id}/chat`, {
      question,
      context,
      new_conversation: newConversation,
    }),
};

export const contextApi = {
  repos: () => request<RepoSummary[]>("GET", "/api/repos"),
  repo: (id: number) => request<RepoDetail>("GET", `/api/repos/${id}`),
  setInstructions: (id: number, instructions: string) =>
    request<unknown>("PUT", `/api/repos/${id}`, { instructions }),
  /** "default" puts the repository back on the default for that setting. */
  setStrictness: (id: number, strictness: string) => request<unknown>("PUT", `/api/repos/${id}`, { strictness }),
  setChecklists: (id: number, checklists: boolean | "default") =>
    request<unknown>("PUT", `/api/repos/${id}`, { checklists }),
  setEffort: (id: number, effort: string) => request<unknown>("PUT", `/api/repos/${id}`, { effort }),
  setTestFiles: (id: number, testFiles: boolean | "default") =>
    request<unknown>("PUT", `/api/repos/${id}`, { test_files: testFiles }),
  workspaceNotes: () => request<Note[]>("GET", "/api/notes"),
  addNote: (repoId: number | null, text: string, origin: "written" | "chat" = "written") =>
    request<Note>("POST", "/api/notes", { repo_id: repoId, text, origin }),
  editNote: (id: number, text: string) => request<Note>("PATCH", `/api/notes/${id}`, { text }),
  deleteNote: (id: number) => request<unknown>("DELETE", `/api/notes/${id}`),
};

export const relatedApi = {
  get: (prId: number) => request<RelatedView>("GET", `/api/prs/${prId}/related`),
  link: (prIds: number[], relation: "cross-service" | "stacked", formedBy: "suggested" | "manual") =>
    request<unknown>("POST", "/api/groups", { pr_ids: prIds, relation, formed_by: formedBy }),
  leave: (prId: number) => request<unknown>("DELETE", `/api/prs/${prId}/group`),
  serviceLinks: () => request<ServiceLinkView[]>("GET", "/api/service-links"),
  addServiceLink: (link: { from_repo: string; to_repo: string; kind: ServiceLinkView["kind"]; hint: string }) =>
    request<ServiceLinkView>("POST", "/api/service-links", link),
  deleteServiceLink: (id: number) => request<unknown>("DELETE", `/api/service-links/${id}`),
};

export const featuresApi = {
  get: (id: number) => request<FeatureDetail>("GET", `/api/features/${id}`),
  save: (id: number, details: { name?: string; note?: string; kind?: FeatureKind }) =>
    request<{ id: number; name: string; note: string; kind: FeatureKind }>("PATCH", `/api/features/${id}`, details),
  /** Analyse every PR again; after an earlier analysis only what changed, unless `full`. */
  analyse: (id: number, full = false) =>
    request<{ run_ids: number[] }>("POST", `/api/features/${id}/analyse${full ? "?full=true" : ""}`),
  addMembers: (id: number, urls: string[]) =>
    request<{ added: number[]; errors: { url: string; error: string }[] }>("POST", `/api/features/${id}/members`, {
      urls,
    }),
  writeOverview: (id: number) => request<{ queued: boolean }>("POST", `/api/features/${id}/overview`),
  generateDrafts: (id: number) => request<{ pr_ids: number[] }>("POST", `/api/features/${id}/review/generate`),
  /** Every chosen PR's review as it would be sent, checked against GitHub. Nothing is posted. */
  previewReviews: (id: number, reviews: { pr_id: number; event: ReviewEvent; body: string }[]) =>
    request<{ reviews: FeatureReviewPreview[] }>("POST", `/api/features/${id}/reviews/preview`, { reviews }),
  /** Posts the previewed reviews; refused, with nothing posted, unless each still matches its preview. */
  postReviews: (
    id: number,
    reviews: { pr_id: number; event: ReviewEvent; body: string; expected_plan: string; allow_duplicates: boolean }[],
  ) => request<{ results: FeatureReviewResult[] }>("POST", `/api/features/${id}/reviews/post`, { reviews }),
};

export const agentsApi = {
  list: () => request<AgentList>("GET", "/api/agents"),
  get: (slug: string) => request<AgentDetail>("GET", `/api/agents/${encodeURIComponent(slug)}`),
  update: (slug: string, changes: AgentChanges) =>
    request<AgentDetail>("PATCH", `/api/agents/${encodeURIComponent(slug)}`, changes),
  savePrompt: (slug: string, prompt: string) =>
    request<AgentDetail>("POST", `/api/agents/${encodeURIComponent(slug)}/prompt`, { prompt }),
  reset: (slug: string) => request<AgentDetail>("POST", `/api/agents/${encodeURIComponent(slug)}/reset`),
  create: (agent: NewAgent) => request<AgentDetail>("POST", "/api/agents", agent),
  remove: (slug: string) => request<unknown>("DELETE", `/api/agents/${encodeURIComponent(slug)}`),
  clearModels: () => request<{ cleared: number }>("POST", "/api/agents/clear-models"),
  costs: () => request<CostReport>("GET", "/api/costs"),
  trials: (slug: string) => request<TrialList>("GET", `/api/agents/${encodeURIComponent(slug)}/trials`),
  startTrial: (slug: string, prId: number, prompt: string) =>
    request<Trial>("POST", `/api/agents/${encodeURIComponent(slug)}/trials`, { pr_id: prId, prompt }),
  setForPr: (prId: number, overrides: { add: string[]; remove: string[] }) =>
    request<{ add: string[]; remove: string[] }>("PUT", `/api/prs/${prId}/agents`, overrides),
};

export const spendingApi = {
  get: () => request<Spending>("GET", "/api/settings/spending"),
  save: (spending: Spending) => request<Spending>("PUT", "/api/settings/spending", spending),
  decide: (prId: number, runId: number, choice: "all" | "required" | "skip") =>
    request<{ status: string }>("POST", `/api/prs/${prId}/runs/${runId}/decision`, { choice }),
};

export const rulesApi = {
  list: () => request<DismissalRuleView[]>("GET", "/api/rules"),
  /** Make a rule from a finding; the finding is dismissed. */
  create: (findingId: number, rule: NewRule) =>
    request<DismissalRuleView>("POST", `/api/findings/${findingId}/rule`, rule),
  update: (
    id: number,
    changes: {
      enabled?: boolean;
      path_glob?: string;
      pattern?: string;
      reason?: string;
    },
  ) => request<DismissalRuleView>("PATCH", `/api/rules/${id}`, changes),
  remove: (id: number) => request<unknown>("DELETE", `/api/rules/${id}`),
};

export const intakeApi = {
  get: () => request<IntakeSettings>("GET", "/api/settings/intake"),
  save: (settings: { enabled: boolean; repos: string[] }) =>
    request<IntakeSettings>("PUT", "/api/settings/intake", settings),
};

export const reviewDefaultsApi = {
  get: () => request<ReviewDefaultsView>("GET", "/api/settings/review-defaults"),
  save: (changes: Partial<ReviewDefaults>) =>
    request<ReviewDefaultsView>("PUT", "/api/settings/review-defaults", changes),
};

export const repoModelsApi = {
  get: (repoId: number) => request<RepoModelsView>("GET", `/api/repos/${repoId}/models`),
  /** By role; null or empty follows Settings > Models. */
  save: (repoId: number, models: Record<string, string | null>) =>
    request<RepoModelsView>("PUT", `/api/repos/${repoId}/models`, { models }),
};

export const modelsApi = {
  get: () => request<ModelsView>("GET", "/api/settings/models"),
  /** By role; null goes back to the default. */
  save: (models: Record<string, string | null>) => request<ModelsView>("PUT", "/api/settings/models", { models }),
};

export const secretsApi = {
  list: () => request<SecretsView>("GET", "/api/secrets"),
  save: (kind: SecretKind, value: string, owner: string | null) =>
    request<{ masked: string; warnings: string[] }>("PUT", `/api/secrets/${kind}`, { owner, value }),
  remove: (kind: SecretKind, owner: string | null) =>
    request<{ deleted: boolean }>(
      "DELETE",
      `/api/secrets/${kind}${owner ? `?owner=${encodeURIComponent(owner)}` : ""}`,
    ),
  check: (kind: SecretKind, owner: string | null) =>
    request<SecretCheck>("POST", `/api/secrets/${kind}/check`, { owner }),
  githubCli: () => request<GitHubCliStatus>("GET", "/api/secrets/github-cli"),
  githubCliOwners: (account: string) =>
    request<{ owners: string[] }>("GET", `/api/secrets/github-cli/${encodeURIComponent(account)}/owners`),
  linkGithubCli: (owner: string, account: string, post: boolean) =>
    request<GitHubOwnerSecrets>("PUT", "/api/secrets/github-cli", { owner, account, post }),
  unlinkGithubCli: (owner: string) =>
    request<{ deleted: boolean }>("DELETE", `/api/secrets/github-cli?owner=${encodeURIComponent(owner)}`),
};

export const modelSourceApi = {
  get: () => request<ModelSource>("GET", "/api/settings/model-source"),
  save: (source: ModelSource["source"]) => request<ModelSource>("PUT", "/api/settings/model-source", { source }),
  /** A tiny call to each model the app uses. */
  test: () =>
    request<{
      ok: boolean;
      models: { model: string; ok: boolean; error: string | null }[];
    }>("POST", "/api/settings/model-source/test"),
};

export const updatesApi = {
  get: () => request<UpdateSettings>("GET", "/api/settings/updates"),
  save: (settings: UpdateSettings) => request<UpdateSettings>("PUT", "/api/settings/updates", settings),
};

export const probeApi = {
  panel: (prId: number) => request<ProbePanel>("GET", `/api/prs/${prId}/probe`),
  /** Start probing a function of the PR (or get the one already started). */
  addTarget: (prId: number, path: string, qualname: string) =>
    request<ProbeTargetView>("POST", `/api/prs/${prId}/probe/targets`, { path, qualname }),
  /** The stubs new probes of the function start with. */
  setStubs: (targetId: number, stubs: ProbeStub[]) =>
    request<ProbeTargetView>("PUT", `/api/probe-targets/${targetId}/stubs`, { stubs }),
  suggest: (targetId: number) => request<{ queued: boolean }>("POST", `/api/probe-targets/${targetId}/suggest`),
  /** Your words, turned into a probe to check; it is not run. */
  interpret: (targetId: number, text: string) =>
    request<{ queued: boolean }>("POST", `/api/probe-targets/${targetId}/interpret`, { text }),
  addProbe: (targetId: number, fields: ProbeFields) =>
    request<ProbeView>("POST", `/api/probe-targets/${targetId}/probes`, fields),
  updateProbe: (id: number, fields: ProbeFields) => request<ProbeView>("PATCH", `/api/probes/${id}`, fields),
  deleteProbe: (id: number) => request<unknown>("DELETE", `/api/probes/${id}`),
  run: (id: number) => request<ProbeRunView>("POST", `/api/probes/${id}/run`),
  runAll: (targetId: number) => request<{ queued: number }>("POST", `/api/probe-targets/${targetId}/run`),
  /** One run in full, with its trace. */
  getRun: (runId: number) => request<ProbeRunView>("GET", `/api/probe-runs/${runId}`),
  asTest: (runId: number) =>
    request<{ language: string; filename: string; code: string }>("GET", `/api/probe-runs/${runId}/test`),
  asDraft: (runId: number) =>
    request<{ id: number; path: string; line: number }>("POST", `/api/probe-runs/${runId}/draft`),
  settings: () => request<ProbingSettings>("GET", "/api/probing"),
  chooseBackend: (backend: string) => request<ProbingSettings>("PUT", "/api/probing", { backend }),
  /** Allow, or stop, running this repository's code in the sandbox. */
  setRepo: (repoId: number, enabled: boolean) =>
    request<{ id: number; enabled: boolean }>("PUT", `/api/repos/${repoId}/probing`, { enabled }),
};

export function eventsUrl(since: number): string {
  return `/api/events?token=${encodeURIComponent(token)}&since=${since}`;
}
