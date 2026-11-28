import { type ReactNode, useState } from "react";

import { followUpApi } from "../api";
import {
  breakdown,
  JOB_LABELS,
  jobBusy,
  POINT_LABELS,
  POINT_TONES,
  remainingLabel,
  STATUS_LABELS,
  STATUS_TONES,
  VERDICT_LABELS,
  VERDICT_TONES,
  type Tone,
} from "../lib/followUp";
import { errorMessage, locationLabel } from "../lib/format";
import type { PointsView, PostedThreadView, PrDetail } from "../types";
import { SeverityBadge } from "./Badges";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";

function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`fu-pill is-${tone}`}>{children}</span>;
}

/** Runs an action, keeping its error for the card that started it. */
function useAction(onChanged: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const act = async (action: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true);
    setError(null);
    try {
      await action();
      onChanged();
      return true;
    } catch (err: unknown) {
      setError(errorMessage(err));
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, act };
}

function ThreadCard({ thread }: { thread: PostedThreadView }) {
  const check = thread.reply_check;
  return (
    <li className={`card card-pad stack fu-thread is-${thread.status}`} data-testid={`fu-thread-${thread.id}`}>
      <div className="row wrap fu-thread-head">
        <a href={thread.html_url} target="_blank" rel="noopener noreferrer" className="mono small">
          {locationLabel(thread.path, thread.start_line ?? thread.line, thread.line)}
        </a>
        <Pill tone={STATUS_TONES[thread.status]}>{STATUS_LABELS[thread.status]}</Pill>
        {thread.severity && <SeverityBadge severity={thread.severity} />}
        {thread.reply_waiting && <Pill tone="warn">reply waiting</Pill>}
      </div>
      <p className="xs muted">{thread.reason}</p>
      <div className="fu-comment">
        <Markdown text={thread.body} />
      </div>
      {thread.replies.length > 0 && (
        <ol className="stack fu-replies" aria-label="Replies">
          {thread.replies.map((r) => (
            <li key={r.id} className={`fu-reply-item${r.from_you ? " is-you" : ""}`}>
              <span className="small">
                <b>{r.from_you ? "You" : r.author}</b>
              </span>
              <Markdown text={r.body} />
            </li>
          ))}
        </ol>
      )}
      {check && (
        <div className={`fu-check is-${VERDICT_TONES[check.verdict]}`} data-testid="reply-check">
          <b className="small">{VERDICT_LABELS[check.verdict]}</b>
          <Markdown text={check.reason} />
        </div>
      )}
    </li>
  );
}

function PointsResult({ points }: { points: PointsView }) {
  return (
    <li className="stack fu-points-run" data-testid={`points-${points.id}`}>
      <span className="xs muted">
        {points.status === "done"
          ? `Checked ${points.finished_at ? new Date(points.finished_at).toLocaleString() : ""}`
          : points.status === "failed"
            ? `Could not check: ${points.error ?? "unknown error"}`
            : "Checking against the code…"}
      </span>
      {points.status === "done" ? (
        <ul className="stack">
          {points.results.map((r) => (
            <li key={r.point} className="stack fu-point">
              <span className="row wrap">
                <Pill tone={POINT_TONES[r.verdict]}>{POINT_LABELS[r.verdict]}</Pill>
                <b className="small">{r.text}</b>
              </span>
              <span className="small">{r.reason}</span>
              {r.finding_id !== null && (
                <span className="xs muted">Added as a finding, with a comment selected for your next post.</span>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <pre className="small fu-points-text">{points.text}</pre>
      )}
    </li>
  );
}

function PointsBox({ detail, onChanged }: { detail: PrDetail; onChanged: () => void }) {
  const [text, setText] = useState("");
  const { busy, error, act } = useAction(onChanged);
  const points = detail.follow_up.points;
  const checking = points.some((p) => p.status === "queued" || p.status === "running");
  const analysed = detail.done_run !== null;
  return (
    <section className="card card-pad stack fu-points" aria-labelledby="fu-points-title">
      <h3 id="fu-points-title">Your own points</h3>
      <p className="xs muted">
        One point per line: a doubt, a rule, or a place to look. Each is checked against the latest analysis with the code
        tools. A point that holds becomes a finding, with a comment selected for your next post.
      </p>
      <textarea
        className="textarea"
        aria-label="Points to check"
        rows={4}
        placeholder={"Is the empty list handled?\nEvery new endpoint checks the user's permission."}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
        }}
      />
      <div className="row wrap">
        <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={busy || checking || !analysed || !text.trim()}
          onClick={() =>
            void act(() => followUpApi.checkPoints(detail.pr.id, text)).then((ok) => {
              if (ok) setText("");
            })
          }
        >
          <Icon name="search" size="sm" />
          {checking ? "Checking…" : "Check these points"}
        </button>
        {!analysed && <span className="xs muted">Analyse the PR first.</span>}
      </div>
      {error && <p className="error small">{error}</p>}
      {points.length > 0 && (
        <ul className="stack fu-points-list">
          {points.map((p) => (
            <PointsResult key={p.id} points={p} />
          ))}
        </ul>
      )}
    </section>
  );
}

interface Props {
  detail: PrDetail;
  onChanged: () => void;
}

export function FollowUpPanel({ detail, onChanged }: Props) {
  const view = detail.follow_up;
  const job = view.status;
  const busyJob = jobBusy(job?.status);
  const { busy, error, act } = useAction(onChanged);
  const counts = view.counts;
  return (
    <div className="stack fu-panel">
      <section className="card card-pad stack fu-head" aria-labelledby="fu-title">
        <div className="row wrap">
          <h2 id="fu-title">Follow-up</h2>
          {counts && (
            <span className="fu-remaining" data-testid="fu-remaining">
              {remainingLabel(counts)}
            </span>
          )}
          {counts && (
            <button
              type="button"
              className="btn btn-primary push-end"
              disabled={busy || busyJob}
              onClick={() => void act(() => followUpApi.start(detail.pr.id))}
            >
              <Icon name="refresh" />
              {busyJob ? "Following up…" : "Follow-up review"}
            </button>
          )}
        </div>
        {counts ? (
          <>
            <p className="small">{breakdown(counts)}</p>
            <p className="xs muted">
              The follow-up review looks for new commits and analyses them, reads the author&apos;s replies, and asks the
              model whether each reply holds. Your comments and the replies are sent to the model. Nothing is posted.
            </p>
          </>
        ) : (
          <p className="small muted">
            Nothing posted yet. Once you post a review, this tab shows what happened to each comment: fixed, still open, or
            answered.
          </p>
        )}
        {job && (
          <p className={`small${job.status === "failed" ? " error" : ""}`} role="status">
            {JOB_LABELS[job.status]}
            {job.status === "done" && job.checked !== undefined && ` · ${job.checked} repl${job.checked === 1 ? "y" : "ies"} checked`}
            {job.status === "done" && job.cost_usd ? ` · $${job.cost_usd.toFixed(3)}` : ""}
            {job.status === "failed" && job.error ? `: ${job.error}` : ""}
          </p>
        )}
        {error && <p className="error small">{error}</p>}
      </section>

      {view.comments.length > 0 && (
        <ul className="stack fu-threads" aria-label="Your posted comments">
          {view.comments.map((c) => (
            <ThreadCard key={c.id} thread={c} />
          ))}
        </ul>
      )}

      <PointsBox detail={detail} onChanged={onChanged} />
    </div>
  );
}
