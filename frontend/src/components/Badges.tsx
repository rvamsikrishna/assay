import { SEVERITY_ORDER } from "../lib/format";
import type { Confidence, Severity, Verdict } from "../types";

const VERDICT_LABEL: Record<Verdict, string> = {
  needs_changes: "Needs changes",
  careful_look: "Needs a careful look",
  safe: "Safe to approve",
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <span className={`badge sev-${severity}`}>{severity}</span>;
}

export function ConfidenceBadge({ confidence }: { confidence: Confidence }) {
  return (
    <span className={`badge conf-${confidence}`} title="How sure the app is">
      {confidence}
    </span>
  );
}

export function VerdictBadge({ verdict }: { verdict: Verdict | null }) {
  if (verdict === null) return <span className="badge verdict-none">Not assessed</span>;
  return <span className={`badge verdict-${verdict}`}>{VERDICT_LABEL[verdict]}</span>;
}

export function RiskBadge({ score, title }: { score: number | null; title?: string }) {
  if (score === null) return <span className="muted">—</span>;
  const level = score >= 60 ? "high" : score >= 30 ? "medium" : "low";
  return (
    <span className={`risk risk-${level}`} title={title ?? "Risk ranking: rule-based, 0-100"}>
      {score}
    </span>
  );
}

export function SeverityCounts({ counts }: { counts: Partial<Record<Severity, number>> }) {
  const present = SEVERITY_ORDER.filter((s) => (counts[s] ?? 0) > 0);
  if (present.length === 0) return <span className="muted">none</span>;
  return (
    <span className="counts">
      {present.map((s) => (
        <span key={s} className={`count sev-${s}`} title={s}>
          {counts[s]} {s}
        </span>
      ))}
    </span>
  );
}

// The stage a run records is the last one it finished; show what it is doing now.
const NEXT_STEP: Record<string, string> = {
  "": "fetching the PR",
  ingest: "reviewing",
  review: "checking findings",
  anchor: "deciding the verdict",
};

interface RunStateProps {
  status: string | undefined;
  stage: string | undefined;
  job: string | null;
  queuePosition?: number | null;
}

export function RunState({ status, stage, job, queuePosition = null }: RunStateProps) {
  if (job === "generate_review") return <span className="state running">writing review…</span>;
  if (status === "queued") {
    return <span className="state queued">{queuePosition ? `queued (#${queuePosition})` : "queued"}</span>;
  }
  if (status === "running") {
    return <span className="state running">{NEXT_STEP[stage ?? ""] ?? "running"}…</span>;
  }
  if (status === "waiting") return <span className="state waiting">waiting for your go-ahead</span>;
  if (status === "cancelled") return <span className="state">skipped</span>;
  if (status === "failed") return <span className="state failed">failed</span>;
  if (status === "done") return <span className="state done">analysed</span>;
  return <span className="state">—</span>;
}
