import { useEffect, useRef, useState } from "react";

import { api } from "../api";
import { capitalise, errorMessage, locationLabel, verifierHeading, verifierNote } from "../lib/format";
import { navigate } from "../lib/hooks";
import type { Finding, RelatedSide } from "../types";
import { ConfidenceBadge, SeverityBadge } from "./Badges";
import { Icon } from "./Icon";
import { InlineText } from "./InlineText";
import { Markdown } from "./Markdown";
import { RuleForm } from "./RuleForm";

interface Props {
  finding: Finding;
  onChanged: () => void;
  onShowInDiff?: (finding: Finding) => void;
  /** Called after this card dismissed its finding, so the page can ask why or undo. */
  onDismissed?: (finding: Finding) => void;
  compact?: boolean;
  /** The keyboard cursor is on this card (n / p on the Assessment tab). */
  current?: boolean;
}

const FIX_IN = {
  this: "the fix most likely belongs in this PR",
  other: "the fix most likely belongs in that PR",
  both: "both sides need a change",
} as const;

function OtherSide({ related }: { related: RelatedSide }) {
  const lines = related.start_line === related.end_line ? `${related.start_line}` : `${related.start_line}-${related.end_line}`;
  return (
    <div className="evidence other-side" data-testid="other-side">
      <div className="evidence-head">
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
        <span className="sub small">
          ({FIX_IN[related.fix_in]}
          {!related.anchored && "; the quoted code was not found there"})
        </span>
      </div>
      {related.quote && <pre>{related.quote}</pre>}
    </div>
  );
}

const VERIFIER_ICON = { confirmed: "shield-check", plausible: "half-circle", refuted: "x-circle" } as const;

export function FindingCard({ finding, onChanged, onShowInDiff, onDismissed, compact = false, current = false }: Props) {
  const speculative = finding.confidence === "speculative";
  const [open, setOpen] = useState(!speculative && !compact);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const card = useRef<HTMLElement>(null);
  const dismissed = finding.state === "dismissed";
  const rejected = finding.state === "rejected";
  // Hidden by a rule, or listed under Test gaps: both can be shown anyway.
  const suppressed = finding.state === "suppressed" || finding.state === "folded";
  const [ruling, setRuling] = useState(false);
  const verification = finding.verification;
  const decided = verification.status === "confirmed" || verification.status === "plausible" || verification.status === "refuted";
  const reRated = decided && verification.original_severity && verification.original_severity !== finding.severity;
  const agents = new Set(finding.sources.map((s) => s.agent));

  useEffect(() => {
    if (current) card.current?.scrollIntoView({ block: "nearest" });
  }, [current]);

  const toggleDismiss = async (): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      const reopening = dismissed || rejected || suppressed;
      await api.setFindingState(finding.id, reopening ? "open" : "dismissed");
      if (!reopening) onDismissed?.(finding);
      onChanged();
    } catch (err: unknown) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const classes = ["finding"];
  if (compact) classes.push("is-compact");
  if (speculative) classes.push("is-speculative");
  if (dismissed || rejected || suppressed) classes.push("is-dismissed");
  if (current) classes.push("is-current");
  const location = locationLabel(finding.path, finding.start_line, finding.end_line);
  const evidence = verification.evidence ?? [];
  const verifierText = verifierNote(verification);
  const showVerifier = decided && Boolean(verifierText);

  return (
    <article ref={card} className={classes.join(" ")} data-testid={`finding-${finding.id}`}>
      <div className="finding-rank">
        <SeverityBadge severity={finding.severity} />
        <ConfidenceBadge
          confidence={finding.confidence}
          by={
            verification.status === "deterministic"
              ? "scan"
              : verification.status === "confirmed"
                ? "verifier"
                : undefined
          }
        />
        {agents.size > 1 && (
          <span className="xs sub" title="Raised independently by more than one check">
            {agents.size} checks agree
          </span>
        )}
      </div>
      <div className="finding-main">
        <div className="stack finding-head">
          <h3 className="finding-title">
            <button
              type="button"
              className="linkbtn"
              aria-expanded={open}
              onClick={() => {
                setOpen(!open);
              }}
            >
              <InlineText text={finding.title} />
            </button>
          </h3>
          <div className="finding-meta">
            {finding.anchor_status === "unanchored" ? (
              <span className="row state-warn" title={finding.confidence_basis}>
                <Icon name="unlink" size="sm" />
                Unanchored: quoted code not found in {finding.path ?? "the file"}
              </span>
            ) : onShowInDiff && finding.in_diff ? (
              <button
                type="button"
                className="linkbtn loc"
                onClick={() => {
                  onShowInDiff(finding);
                }}
              >
                {location}
              </button>
            ) : (
              <span className="loc">
                {location}
                {!finding.in_diff && " (outside the diff)"}
              </span>
            )}
            <span>raised by</span>
            {[...agents].map((agent) => (
              <span key={agent} className="tag">
                {agent}
              </span>
            ))}
            {dismissed && <span className="tag">dismissed</span>}
            {rejected && <span className="tag">rejected</span>}
            {reRated && (
              <span className="tag" title="Severity changed by the verifier">
                was {verification.original_severity}
              </span>
            )}
            {finding.state === "converted" && <span className="tag">drafted</span>}
            {finding.change === "new" && (
              <span className="tag tag-info" title="Not raised by the analysis before this one">
                new
              </span>
            )}
            {finding.change === "still_open" && (
              <span className="tag" title="Raised by the analysis before this one too">
                still open
              </span>
            )}
            {finding.change === "fixed" && <span className="tag tag-ok">fixed</span>}
          </div>
          {finding.change_reason && <p className="xs muted">{finding.change_reason}</p>}
        </div>
        {open && (
          <>
            {finding.why_it_matters && (
              <p className="finding-impact">
                <InlineText text={finding.why_it_matters} />
              </p>
            )}
            {finding.detail && (
              <div className="finding-detail">
                <Markdown text={finding.detail} />
              </div>
            )}
            {(showVerifier || finding.suggested_fix) && (
              <div className={`evidence-grid${showVerifier && finding.suggested_fix ? " is-pair" : ""}`}>
                {showVerifier && (
                  <div className="evidence verification">
                    <div className="evidence-head">
                      <Icon
                        name={VERIFIER_ICON[verification.status as keyof typeof VERIFIER_ICON]}
                        size="sm"
                        className={verification.status === "confirmed" ? "state-ok" : verification.status === "refuted" ? "state-error" : ""}
                      />
                      <b>{verifierHeading(verification)}</b>
                      <span className="sub">
                        <InlineText text={verifierText} />
                      </span>
                    </div>
                    {evidence.map((e) => (
                      <div key={`${e.path}:${e.start_line}`} className="evidence-quote">
                        <span className="loc">
                          {e.path}:{e.start_line === e.end_line ? e.start_line : `${e.start_line}-${e.end_line}`}
                          {e.version === "base" && " (base)"}
                        </span>
                        <pre>{e.quote}</pre>
                      </div>
                    ))}
                  </div>
                )}
                {finding.suggested_fix && (
                  <div className="evidence suggested-fix">
                    <div className="evidence-head">
                      <b>Suggested fix</b>
                    </div>
                    <pre>{finding.suggested_fix.code}</pre>
                  </div>
                )}
              </div>
            )}
            {finding.assumptions.length > 0 && (
              <details className="assumptions" open>
                <summary className="small">
                  <Icon name="chevron-right" size="sm" className="disclosure-icon" />
                  Assumes {finding.assumptions.length} thing{finding.assumptions.length === 1 ? "" : "s"}
                </summary>
                <ul className="small sub">
                  {finding.assumptions.map((a) => (
                    <li key={a}>
                      <InlineText text={a} />
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {finding.related && <OtherSide related={finding.related} />}
            <p className="xs muted">Why we believe it: {finding.confidence_basis}</p>
            {finding.rule && (
              <p className="small muted" data-testid="rule-note">
                {suppressed
                  ? `Hidden by your rule: ${finding.rule.description}.`
                  : `Matches your rule (${finding.rule.description}), but shown: it was confirmed ${finding.severity}.`}
              </p>
            )}
            {finding.state !== "fixed" && (
              <div className="finding-actions">
                {!dismissed && !rejected && !suppressed && <ShortlistButton finding={finding} onChanged={onChanged} />}
                <button type="button" className="btn btn-sm" onClick={() => void toggleDismiss()} disabled={busy}>
                  {suppressed ? "Show anyway" : dismissed || rejected ? "Reopen" : "Dismiss"}
                </button>
                {!dismissed && !rejected && !suppressed && !ruling && (
                  <button
                    type="button"
                    className="btn btn-sm btn-quiet"
                    onClick={() => {
                      setRuling(true);
                    }}
                  >
                    Don't raise this here again…
                  </button>
                )}
                {error && <span className="error small">{error}</span>}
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
          </>
        )}
      </div>
    </article>
  );
}

/**
 * Pick a finding for your review while reading it, or drop it. Its draft is written included
 * (or, if written already, is included at once), whatever the repository's strictness.
 */
export function ShortlistButton({ finding, onChanged, small = false }: { finding: Finding; onChanged: () => void; small?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const on = finding.shortlisted;
  const toggle = (): void => {
    setBusy(true);
    setError(null);
    api.shortlistFinding(finding.id, !on).then(
      () => {
        setBusy(false);
        onChanged();
      },
      (err: unknown) => {
        setBusy(false);
        setError(errorMessage(err));
      },
    );
  };
  return (
    <>
      <button
        type="button"
        className={`${small ? "linkbtn xs" : "btn btn-sm"} shortlist${on ? " is-on" : ""}`}
        aria-pressed={on}
        aria-label={`Shortlist for the review: ${finding.title}`}
        title={on ? "In your review: its comment is included. Click to drop it." : "Put this in your review: its comment is written included."}
        disabled={busy}
        onClick={toggle}
      >
        <Icon name={on ? "check" : "plus"} size="sm" />
        {on ? "Shortlisted" : "Shortlist"}
      </button>
      {error && <span className="error xs">{error}</span>}
    </>
  );
}

interface AnnotationProps {
  finding: Finding;
  onChanged: () => void;
  /** Tells the diff a finding was dismissed or reopened from its row, so it can stay for an undo. */
  onDismissedHere?: (id: number, dismissed: boolean) => void;
}

/**
 * One line under a diff line: severity, confidence, who raised it; the card opens on demand.
 * Dismiss works from the line itself; a finding dismissed here stays as a one-line note with
 * Undo while you are on the diff.
 */
export function FindingAnnotation({ finding, onChanged, onDismissedHere }: AnnotationProps) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dismissed = finding.state === "dismissed";
  const setDismissed = async (value: boolean): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      await api.setFindingState(finding.id, value ? "dismissed" : "open");
      onDismissedHere?.(finding.id, value);
      onChanged();
    } catch (err: unknown) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  if (dismissed) {
    return (
      <div className="annot is-dismissed" data-testid={`finding-${finding.id}`}>
        <span className="xs muted">Dismissed</span>
        <span className="small annot-title muted">
          <InlineText text={finding.title} />
        </span>
        <button
          type="button"
          className="linkbtn xs"
          disabled={busy}
          aria-label={`Undo dismissing: ${finding.title}`}
          onClick={() => void setDismissed(false)}
        >
          Undo
        </button>
        {error && <span className="error xs">{error}</span>}
      </div>
    );
  }
  if (open) {
    return (
      <div className="annot-open">
        <FindingCard finding={finding} onChanged={onChanged} compact />
        <button
          type="button"
          className="linkbtn xs"
          onClick={() => {
            setOpen(false);
          }}
        >
          Close
        </button>
      </div>
    );
  }
  return (
    <div
      className={`annot${finding.confidence === "speculative" ? " is-speculative" : ""}${finding.shortlisted ? " is-shortlisted" : ""}`}
      data-testid={`finding-${finding.id}`}
    >
      <SeverityBadge severity={finding.severity} />
      <span className="xs sub">{capitalise(finding.confidence)}</span>
      <span className="small annot-title">
        <InlineText text={finding.title} />
      </span>
      <span className="xs muted">{[...new Set(finding.sources.map((s) => s.agent))].join(", ")}</span>
      <button
        type="button"
        className="linkbtn xs"
        aria-expanded={false}
        aria-label={`Details: ${finding.title}`}
        onClick={() => {
          setOpen(true);
        }}
      >
        Details
      </button>
      <ShortlistButton finding={finding} onChanged={onChanged} small />
      <button
        type="button"
        className="linkbtn xs"
        disabled={busy}
        aria-label={`Dismiss: ${finding.title}`}
        title="Not a problem here: set it aside (reopen it from the Assessment tab)"
        onClick={() => void setDismissed(true)}
      >
        Dismiss
      </button>
      {error && <span className="error xs">{error}</span>}
    </div>
  );
}
