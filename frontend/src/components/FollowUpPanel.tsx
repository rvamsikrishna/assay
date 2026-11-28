import type { ReactNode } from "react";

import {
  breakdown,
  remainingLabel,
  STATUS_LABELS,
  STATUS_TONES,
  type Tone,
} from "../lib/followUp";
import { locationLabel } from "../lib/format";
import type { PostedThreadView, PrDetail } from "../types";
import { SeverityBadge } from "./Badges";
import { Markdown } from "./Markdown";

function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`fu-pill is-${tone}`}>{children}</span>;
}

function ThreadCard({ thread }: { thread: PostedThreadView }) {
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
    </li>
  );
}

interface Props {
  detail: PrDetail;
}

export function FollowUpPanel({ detail }: Props) {
  const view = detail.follow_up;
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
        </div>
        {counts ? (
          <p className="small">{breakdown(counts)}</p>
        ) : (
          <p className="small muted">
            Nothing posted yet. Once you post a review, this tab shows what happened to each comment: fixed, still open, or
            answered.
          </p>
        )}
      </section>

      {view.comments.length > 0 && (
        <ul className="stack fu-threads" aria-label="Your posted comments">
          {view.comments.map((c) => (
            <ThreadCard key={c.id} thread={c} />
          ))}
        </ul>
      )}
    </div>
  );
}
