import type { CSSProperties } from "react";

import { capitalise, riskLevel, SEVERITY_ORDER, verdictTone } from "../lib/format";
import { navigate } from "../lib/hooks";
import { pausedLabel } from "../lib/pause";
import { runSummary } from "../lib/runProgress";
import type { Confidence, RunProgress, Severity, StageView, Verdict } from "../types";
import { Icon, type IconName } from "./Icon";

// Severity, confidence and verdict each carry a glyph and a word; colour is the third signal.
const SEVERITY_ICON: Record<Severity, IconName> = {
  critical: "octagon",
  high: "triangle",
  medium: "diamond",
  low: "circle",
  nit: "dot",
};

const CONFIDENCE_ICON: Record<Confidence, IconName> = {
  confirmed: "shield-check",
  likely: "half-circle",
  speculative: "dashed-circle",
};

const VERDICT: Record<Verdict, { label: string; icon: IconName }> = {
  needs_changes: { label: "Needs changes", icon: "x-circle" },
  careful_look: { label: "Needs a careful look", icon: "eye" },
  safe: { label: "Safe to approve", icon: "check-circle" },
};

export function SeverityBadge({ severity, count }: { severity: Severity; count?: number }) {
  const described = count === undefined ? undefined : `${count} ${severity} finding${count === 1 ? "" : "s"}`;
  return (
    <span className={`badge sev-${severity}`} aria-label={described} title={described}>
      <Icon name={SEVERITY_ICON[severity]} />
      {count ?? capitalise(severity)}
    </span>
  );
}

/** How sure the app is. "Confirmed" says by what: the verifier read the code, or a scan matched. */
export function ConfidenceBadge({ confidence, by }: { confidence: Confidence; by?: "verifier" | "scan" | undefined }) {
  const label =
    confidence === "confirmed" && by ? `Confirmed by ${by === "scan" ? "a scan" : "the verifier"}` : capitalise(confidence);
  return (
    <span className={`conf conf-${confidence}`} title="How sure the app is">
      <Icon name={CONFIDENCE_ICON[confidence]} />
      {label}
    </span>
  );
}

export function VerdictBadge({ verdict, compact = false }: { verdict: Verdict | null; compact?: boolean }) {
  if (verdict === null) {
    return compact ? (
      <span className="verdict verdict-none verdict-compact" title="Not assessed">
        <Icon name="dashed-circle" />
        <span className="sr-only">Not assessed</span>
      </span>
    ) : (
      <span className="verdict verdict-none">Not assessed</span>
    );
  }
  const { label, icon } = VERDICT[verdict];
  if (compact) {
    // The glyph alone, for tight rows; the word stays for screen readers and on hover.
    return (
      <span className={`verdict verdict-${verdictTone(verdict)} verdict-compact`} title={label}>
        <Icon name={icon} />
        <span className="sr-only">{label}</span>
      </span>
    );
  }
  return (
    <span className={`verdict verdict-${verdictTone(verdict)}`}>
      <Icon name={icon} />
      {label}
    </span>
  );
}

/** The rule-based 0-100 ranking: the number, with a meter under it. */
export function RiskBadge({ score, title, large = false }: { score: number | null; title?: string; large?: boolean }) {
  if (score === null) {
    return (
      <span className="risk risk-none" title="Not ranked yet" style={{ "--risk": "0%" } as CSSProperties}>
        —
      </span>
    );
  }
  return (
    <span
      className={`risk risk-${riskLevel(score)}${large ? " risk-xl" : ""}`}
      title={title ?? "Risk ranking: rule-based, 0-100"}
      style={{ "--risk": `${Math.min(100, Math.max(0, score))}%` } as CSSProperties}
    >
      {score}
    </span>
  );
}

/** One badge per severity; with `href`, each is a link to the first finding of that severity. */
export function SeverityCounts({
  counts,
  href,
}: {
  counts: Partial<Record<Severity, number>>;
  href?: (severity: Severity) => string;
}) {
  const present = SEVERITY_ORDER.filter((s) => (counts[s] ?? 0) > 0);
  if (present.length === 0) return <span className="muted small">none</span>;
  return (
    <span className="row wrap counts">
      {present.map((s) => {
        const badge = <SeverityBadge key={s} severity={s} count={counts[s] ?? 0} />;
        if (!href) return badge;
        const count = counts[s] ?? 0;
        const label = `${count} ${s} finding${count === 1 ? "" : "s"}: open ${count === 1 ? "it" : "the first"}`;
        return (
          <a
            key={s}
            href={href(s)}
            className="badge-link"
            aria-label={label}
            onClick={(e) => {
              e.preventDefault();
              navigate(href(s));
            }}
          >
            {badge}
          </a>
        );
      })}
    </span>
  );
}

interface RunStateProps {
  status: string | undefined;
  stage: string | undefined;
  /** Stage states and counts, for "Reviewing: 3 of 6 agents done" while it runs. */
  stages?: StageView[] | undefined;
  progress?: RunProgress | null | undefined;
  job: string | null;
  queuePosition?: number | null;
  /** When a paused run carries on (RunView.paused). */
  pausedUntil?: string | null | undefined;
}

export function RunState({ status, stage, stages, progress, job, queuePosition = null, pausedUntil = null }: RunStateProps) {
  if (job === "generate_review") return <span className="run-state state-info">Writing review…</span>;
  if (status === "queued") {
    return <span className="run-state muted">{queuePosition ? `Queued (#${queuePosition})` : "Queued"}</span>;
  }
  if (status === "running") {
    return <span className="run-state state-info">{runSummary({ status, stage: stage ?? "", stages, progress })}…</span>;
  }
  if (status === "waiting") return <span className="run-state state-warn">Waiting for your go-ahead</span>;
  if (status === "paused") {
    return (
      <span className="run-state state-warn" title="The usage limit was reached. It carries on by itself.">
        {pausedLabel(pausedUntil)}
      </span>
    );
  }
  if (status === "cancelled") return <span className="run-state muted">Skipped</span>;
  if (status === "failed") {
    return (
      <span className="run-state state-error">
        <Icon name="x-circle" size="sm" />
        Failed
      </span>
    );
  }
  if (status === "done") {
    return (
      <span className="run-state state-ok">
        <Icon name="check" size="sm" />
        Analysed
      </span>
    );
  }
  return <span className="run-state muted">—</span>;
}
