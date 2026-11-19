import { useState } from "react";

import { api } from "../api";
import { errorMessage, locationLabel } from "../lib/format";
import { navigate } from "../lib/hooks";
import type { Finding, RelatedSide } from "../types";
import { ConfidenceBadge, SeverityBadge } from "./Badges";
import { Markdown } from "./Markdown";
import { RuleForm } from "./RuleForm";

interface Props {
  finding: Finding;
  onChanged: () => void;
  onShowInDiff?: (finding: Finding) => void;
  compact?: boolean;
}

const FIX_IN = {
  this: "the fix most likely belongs in this PR",
  other: "the fix most likely belongs in that PR",
  both: "both sides need a change",
} as const;

function OtherSide({ related }: { related: RelatedSide }) {
  const lines = related.start_line === related.end_line ? `${related.start_line}` : `${related.start_line}-${related.end_line}`;
  return (
    <div className="other-side" data-testid="other-side">
      <strong>Other side:</strong>{" "}
      <a
        href={`/prs/${related.pr_id}`}
        onClick={(e) => {
          e.preventDefault();
          navigate(`/prs/${related.pr_id}`);
        }}
      >
        {related.repo}#{related.number}
      </a>{" "}
      <span className="mono small">
        {related.path}:{lines}
      </span>{" "}
      <span className="muted small">
        ({FIX_IN[related.fix_in]}
        {!related.anchored && "; the quoted code was not found there"})
      </span>
      {related.quote && <pre className="code">{related.quote}</pre>}
    </div>
  );
}

export function FindingCard({ finding, onChanged, onShowInDiff, compact = false }: Props) {
  const speculative = finding.confidence === "speculative";
  const [open, setOpen] = useState(!speculative && !compact);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dismissed = finding.state === "dismissed";
  const rejected = finding.state === "rejected";
  const suppressed = finding.state === "suppressed";
  const [ruling, setRuling] = useState(false);
  const verification = finding.verification;
  const decided = ["confirmed", "plausible", "refuted"].includes(verification.status);
  const reRated = decided && verification.original_severity && verification.original_severity !== finding.severity;

  const toggleDismiss = async (): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      await api.setFindingState(finding.id, dismissed || rejected || suppressed ? "open" : "dismissed");
      onChanged();
    } catch (err: unknown) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const classes = ["finding", `sev-border-${finding.severity}`];
  if (speculative) classes.push("speculative");
  if (dismissed || rejected || suppressed) classes.push("dismissed");

  return (
    <article className={classes.join(" ")} data-testid={`finding-${finding.id}`}>
      <header className="finding-head">
        <button
          type="button"
          className="link-button finding-title"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          {finding.title}
        </button>
        <span className="finding-badges">
          <SeverityBadge severity={finding.severity} />
          <ConfidenceBadge confidence={finding.confidence} />
          {new Set(finding.sources.map((s) => s.agent)).size > 1 && (
            <span className="badge corroborated" title="Raised independently by more than one check">
              corroborated
            </span>
          )}
          {dismissed && <span className="badge">dismissed</span>}
          {rejected && <span className="badge">rejected</span>}
          {reRated && (
            <span className="badge" title="Severity changed by the verifier">
              was {verification.original_severity}
            </span>
          )}
          {finding.state === "converted" && <span className="badge">drafted</span>}
          {finding.change === "new" && (
            <span className="badge change-new" title="Not raised by the analysis before this one">
              new
            </span>
          )}
          {finding.change === "still_open" && (
            <span className="badge" title="Raised by the analysis before this one too">
              still open
            </span>
          )}
          {finding.change === "fixed" && <span className="badge change-fixed">fixed</span>}
        </span>
      </header>
      {finding.change_reason && <p className="small muted change-reason">{finding.change_reason}</p>}
      <div className="finding-meta">
        {finding.anchor_status === "unanchored" ? (
          <span className="warn" title={finding.confidence_basis}>
            unanchored: quoted code not found in {finding.path ?? "the file"}
          </span>
        ) : onShowInDiff && finding.in_diff ? (
          <button
            type="button"
            className="link-button mono"
            onClick={() => {
              onShowInDiff(finding);
            }}
          >
            {locationLabel(finding.path, finding.start_line, finding.end_line)}
          </button>
        ) : (
          <span className="mono">
            {locationLabel(finding.path, finding.start_line, finding.end_line)}
            {!finding.in_diff && " (outside the diff)"}
          </span>
        )}
        <span className="muted"> · {finding.sources.map((s) => s.agent).join(", ")}</span>
      </div>
      {open && (
        <div className="finding-body">
          {finding.why_it_matters && <p className="why">{finding.why_it_matters}</p>}
          {finding.detail && <Markdown text={finding.detail} />}
          {finding.assumptions.length > 0 && (
            <div className="assumptions">
              <strong>Assumes:</strong>
              <ul>
                {finding.assumptions.map((a) => (
                  <li key={a}>{a}</li>
                ))}
              </ul>
            </div>
          )}
          {finding.suggested_fix && (
            <div className="suggested-fix">
              <strong>Suggested fix</strong>
              <pre className="code">{finding.suggested_fix.code}</pre>
            </div>
          )}
          {finding.related && <OtherSide related={finding.related} />}
          <p className="basis muted">Confidence: {finding.confidence_basis}</p>
          {decided && verification.notes && (
            <div className="verification">
              <strong>Verifier ({verification.status}):</strong> {verification.notes}
              {(verification.evidence ?? []).map((e) => (
                <div key={`${e.path}:${e.start_line}`} className="evidence">
                  <span className="mono small">
                    {e.path}:{e.start_line === e.end_line ? e.start_line : `${e.start_line}-${e.end_line}`}
                    {e.version === "base" && " (base)"}
                  </span>
                  <pre className="code">{e.quote}</pre>
                </div>
              ))}
            </div>
          )}
          {finding.rule && (
            <p className="small muted" data-testid="rule-note">
              {suppressed
                ? `Hidden by your rule: ${finding.rule.description}.`
                : `Matches your rule (${finding.rule.description}), but shown: it was confirmed ${finding.severity}.`}
            </p>
          )}
          {finding.state !== "fixed" && (
            <div className="actions">
              <button type="button" onClick={() => void toggleDismiss()} disabled={busy}>
                {suppressed ? "Show anyway" : dismissed || rejected ? "Reopen" : "Dismiss"}
              </button>
              {!dismissed && !rejected && !suppressed && !ruling && (
                <button
                  type="button"
                  onClick={() => {
                    setRuling(true);
                  }}
                >
                  Don't raise this here again…
                </button>
              )}
              {error && <span className="error">{error}</span>}
            </div>
          )}
          {ruling && (
            <RuleForm
              finding={finding}
              onDone={() => {
                setRuling(false);
                onChanged();
              }}
              onCancel={() => {
                setRuling(false);
              }}
            />
          )}
        </div>
      )}
    </article>
  );
}
