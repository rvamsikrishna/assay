import { type ReactNode, useState } from "react";

import { followUpApi } from "../api";
import {
  breakdown,
  JOB_LABELS,
  jobBusy,
  POINT_LABELS,
  POINT_TONES,
  remainingLabel,
  replyStart,
  STATUS_LABELS,
  STATUS_TONES,
  VERDICT_LABELS,
  VERDICT_TONES,
  waitingReply,
  type Tone,
} from "../lib/followUp";
import { errorMessage, locationLabel, REVIEW_EVENTS } from "../lib/format";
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

/** Your reply in the thread: saved here, sent with your next post from the Review tab. */
function ReplyBox({ thread, onChanged }: { thread: PostedThreadView; onChanged: () => void }) {
  const waiting = waitingReply(thread);
  const [text, setText] = useState(() => replyStart(thread));
  const { busy, error, act } = useAction(onChanged);
  const where = `${thread.path} line ${thread.line}`;
  return (
    <div className="stack fu-reply">
      <label className="field-label" htmlFor={`fu-reply-${thread.id}`}>
        {`Your reply on ${where}`}
      </label>
      <textarea
        id={`fu-reply-${thread.id}`}
        className="textarea"
        rows={3}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
        }}
      />
      <div className="row wrap">
        <button
          type="button"
          className="btn btn-sm"
          disabled={busy || !text.trim() || text.trim() === waiting?.body}
          onClick={() => void act(() => followUpApi.saveReply(thread.id, text))}
        >
          Save reply
        </button>
        {waiting && (
          <button
            type="button"
            className="btn btn-sm btn-quiet"
            disabled={busy}
            onClick={() =>
              void act(() => followUpApi.saveReply(thread.id, "")).then((ok) => {
                if (ok) setText("");
              })
            }
          >
            Discard reply
          </button>
        )}
        <span className="xs muted">
          {waiting ? "Saved. It goes out with your next post from the Review tab." : "Nothing is sent until you post."}
        </span>
      </div>
      {error && <p className="error small">{error}</p>}
    </div>
  );
}

function ThreadCard({ thread, onChanged }: { thread: PostedThreadView; onChanged: () => void }) {
  const { busy, error, act } = useAction(onChanged);
  const check = thread.reply_check;
  // The reply box opens by itself once there is a conversation; otherwise on request.
  const [replying, setReplying] = useState(false);
  const conversation = thread.replies.length > 0 || check !== null || waitingReply(thread) !== null;
  const canReply = thread.status !== "fixed" && !thread.settled && Boolean(thread.html_url);
  const posted = thread.my_replies.filter((r) => r.state === "posted");
  const settle = (value: PostedThreadView["settled"]) => () => void act(() => followUpApi.settle(thread.id, value));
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
      {posted.map((r) => (
        <p key={r.id} className="xs muted">
          You replied:{" "}
          {r.html_url ? (
            <a href={r.html_url} target="_blank" rel="noopener noreferrer">
              {r.body.length > 80 ? `${r.body.slice(0, 80)}…` : r.body}
            </a>
          ) : (
            r.body
          )}
        </p>
      ))}
      <div className="row wrap">
        {thread.settled ? (
          <button type="button" className="btn btn-sm" disabled={busy} onClick={settle(null)}>
            Let it stand again
          </button>
        ) : (
          <>
            {thread.replies.some((r) => !r.from_you) && (
              <button type="button" className="btn btn-sm" disabled={busy} onClick={settle("reply_accepted")}>
                <Icon name="check" size="sm" />
                Accept the reply
              </button>
            )}
            {thread.status !== "fixed" && (
              <button type="button" className="btn btn-sm btn-quiet" disabled={busy} onClick={settle("dropped")}>
                Drop the comment
              </button>
            )}
            {canReply && !conversation && !replying && (
              <button
                type="button"
                className="btn btn-sm btn-quiet"
                onClick={() => {
                  setReplying(true);
                }}
              >
                Reply in the thread
              </button>
            )}
          </>
        )}
      </div>
      {error && <p className="error small">{error}</p>}
      {canReply && (conversation || replying) && (
        // A new suggestion or a saved reply starts the box again from it.
        <ReplyBox
          key={`${check?.checked_at ?? ""}:${waitingReply(thread)?.id ?? ""}`}
          thread={thread}
          onChanged={onChanged}
        />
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
  /** Open the Review tab, where the review and your replies are posted. */
  onOpenReview: () => void;
}

export function FollowUpPanel({ detail, onChanged, onOpenReview }: Props) {
  const view = detail.follow_up;
  const job = view.status;
  const busyJob = jobBusy(job?.status);
  const { busy, error, act } = useAction(onChanged);
  const counts = view.counts;
  const suggestion = view.readiness;
  const suggested = suggestion?.event ? REVIEW_EVENTS.find((e) => e.value === suggestion.event) : null;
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

      {suggestion && (
        <section className="card card-pad stack fu-ready" aria-labelledby="fu-ready-title" data-testid="readiness">
          <h3 id="fu-ready-title">{suggested ? `Suggested: ${suggested.label}` : "Not ready to decide"}</h3>
          <ul className="small">
            {suggestion.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
          <div className="row wrap">
            <button type="button" className="btn btn-sm" onClick={onOpenReview}>
              Open the Review tab
            </button>
            <span className="xs muted">A suggestion from rules. You choose what to post.</span>
          </div>
        </section>
      )}

      {view.new_since_review.length > 0 && (
        <section className="card card-pad stack" aria-labelledby="fu-new-title">
          <h3 id="fu-new-title">New since your review ({view.new_since_review.length})</h3>
          <ul className="stack small">
            {view.new_since_review.map((f) => (
              <li key={f.id} className="row wrap">
                <SeverityBadge severity={f.severity} />
                <span>{f.title}</span>
                <span className="mono xs muted">{locationLabel(f.path, f.start_line, f.start_line)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {view.comments.length > 0 && (
        <ul className="stack fu-threads" aria-label="Your posted comments">
          {view.comments.map((c) => (
            <ThreadCard key={c.id} thread={c} onChanged={onChanged} />
          ))}
        </ul>
      )}

      <PointsBox detail={detail} onChanged={onChanged} />
    </div>
  );
}
