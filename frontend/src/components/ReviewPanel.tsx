import { useState } from "react";

import { ApiError, api } from "../api";
import { errorMessage, locationLabel } from "../lib/format";
import type { Draft, PostedCommentView, PrDetail, ReviewEvent, ReviewPlanResponse } from "../types";
import { SeverityBadge } from "./Badges";
import { Markdown } from "./Markdown";

const EVENTS: { value: ReviewEvent; label: string }[] = [
  { value: "COMMENT", label: "Comment" },
  { value: "APPROVE", label: "Approve" },
  { value: "REQUEST_CHANGES", label: "Request changes" },
];

/** A selection shown at once, before the server has it; dropped when the draft's state moves on. */
interface PendingSelection {
  from: Draft["state"];
  selected: boolean;
}

/** What happened to the comments of one posted review: resolved, code changed, replies. */
function PostedOutcomes({ comments }: { comments: PostedCommentView[] }) {
  const resolved = comments.filter((c) => c.resolved).length;
  const changed = comments.filter((c) => c.lines_changed).length;
  const replies = comments.reduce((sum, c) => sum + c.replies, 0);
  return (
    <details className="posted-outcomes">
      <summary className="small">
        {resolved} resolved, {changed} with the code changed since, {replies} repl{replies === 1 ? "y" : "ies"}
      </summary>
      <ul className="small">
        {comments.map((c) => (
          <li key={c.id} data-testid={`posted-comment-${c.id}`}>
            <a href={c.html_url} target="_blank" rel="noopener noreferrer" className="mono">
              {locationLabel(c.path, c.start_line ?? c.line, c.line)}
            </a>{" "}
            {c.resolved && <span className="badge change-fixed">resolved</span>}
            {c.lines_changed && <span className="badge">code changed</span>}
            {c.replies > 0 && (
              <span className="badge">
                {c.replies} repl{c.replies === 1 ? "y" : "ies"}
              </span>
            )}
            <span className="muted"> {c.body.length > 120 ? `${c.body.slice(0, 120)}…` : c.body}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** A draft whose code changed: shown with the reason, and can only be discarded. */
function OutdatedDraft({ draft, onChanged }: { draft: Draft; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const discard = (): void => {
    api.patchDraft(draft.id, { state: "discarded" }).then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  return (
    <li className="draft state-outdated" data-testid={`draft-${draft.id}`}>
      <div className="draft-head">
        <span className="mono">{locationLabel(draft.path, draft.start_line, draft.end_line)}</span>
        <span className="warn small">{draft.outdated_reason}</span>
      </div>
      <p>{draft.body}</p>
      <button type="button" onClick={discard}>
        Discard
      </button>
      {error && <span className="error">{error}</span>}
    </li>
  );
}

interface DraftEditorProps {
  draft: Draft;
  onChanged: () => void;
  pending: PendingSelection | null;
  setPending: (pending: PendingSelection | null) => void;
}

function DraftEditor({ draft, onChanged, pending, setPending }: DraftEditorProps) {
  const [text, setText] = useState(draft.body);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const posted = draft.state === "posted";
  const selected = pending?.from === draft.state ? pending.selected : draft.state === "selected";

  const patch = async (change: Parameters<typeof api.patchDraft>[1]): Promise<boolean> => {
    setError(null);
    try {
      await api.patchDraft(draft.id, change);
      onChanged();
      return true;
    } catch (err: unknown) {
      setError(errorMessage(err));
      return false;
    }
  };

  const toggle = async (value: boolean): Promise<void> => {
    setPending({ from: draft.state, selected: value });
    if (!(await patch({ state: value ? "selected" : "draft" }))) setPending(null);
  };

  return (
    <li className={`draft state-${draft.state}`} data-testid={`draft-${draft.id}`}>
      <div className="draft-head">
        <label>
          <input
            type="checkbox"
            aria-label="Include in review"
            checked={selected || posted}
            disabled={posted}
            onChange={(e) => void toggle(e.target.checked)}
          />{" "}
          <span className="mono">
            {draft.start_line === null ? `${draft.path ?? "review"} (goes in the review body)` : locationLabel(draft.path, draft.start_line, draft.end_line)}
          </span>
        </label>
        <span>
          {draft.severity && <SeverityBadge severity={draft.severity} />}
          {draft.origin === "manual" && <span className="badge">yours</span>}
          {draft.edited && draft.origin !== "manual" && <span className="badge">edited</span>}
          {posted && <span className="badge">posted</span>}
        </span>
      </div>
      {editing ? (
        <div className="draft-edit">
          <textarea
            aria-label="Comment text"
            value={text}
            rows={5}
            onChange={(e) => {
              setText(e.target.value);
            }}
          />
          <div className="actions">
            <button
              type="button"
              className="primary"
              disabled={!text.trim()}
              onClick={() => {
                void patch({ body: text }).then(() => {
                  setEditing(false);
                });
              }}
            >
              Save
            </button>
            <button
              type="button"
              onClick={() => {
                setText(draft.body);
                setEditing(false);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <Markdown text={draft.body} />
      )}
      {draft.suggestion_code !== null && (
        <div className="suggestion">
          <div className="muted small">Suggested change (applies to the commented lines)</div>
          <pre className="code">{draft.suggestion_code}</pre>
          {!posted && (
            <button type="button" className="link-button small" onClick={() => void patch({ clear_suggestion: true })}>
              Remove suggestion
            </button>
          )}
        </div>
      )}
      {!posted && !editing && (
        <div className="actions">
          <button
            type="button"
            onClick={() => {
              setText(draft.body);
              setEditing(true);
            }}
          >
            Edit
          </button>
          <button type="button" onClick={() => void patch({ state: "discarded" })}>
            Discard
          </button>
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </li>
  );
}

interface Props {
  detail: PrDetail;
  onChanged: () => void;
}

export function ReviewPanel({ detail, onChanged }: Props) {
  const prId = detail.pr.id;
  const [event, setEvent] = useState<ReviewEvent>("COMMENT");
  // The user's edit of the summary; null shows the stored (possibly generated) summary.
  const [editedBody, setEditedBody] = useState<string | null>(null);
  const [unsaved, setUnsaved] = useState(false);
  const [preview, setPreview] = useState<{ key: string; plan: ReviewPlanResponse } | null>(null);
  const [pending, setPending] = useState<Record<number, PendingSelection | null>>({});
  const [allowDuplicates, setAllowDuplicates] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [posted, setPosted] = useState<string | null>(null);

  const body = editedBody ?? detail.pr.review_body;
  // A preview is valid only for what it was made from; unrelated refreshes do not invalidate it.
  const previewKey = JSON.stringify([
    event,
    body,
    detail.drafts.map((d) => [d.id, d.state, d.body, d.suggestion_code]),
  ]);
  const plan = preview?.key === previewKey ? preview.plan : null;

  const generating = detail.pr.job === "generate_review";
  const drafts = detail.drafts.filter((d) => d.state !== "posted" && d.state !== "outdated");
  const outdated = detail.drafts.filter((d) => d.state === "outdated");
  const postedDrafts = detail.drafts.filter((d) => d.state === "posted");
  const selectedCount = drafts.filter((d) => d.state === "selected").length;
  // A preview made before the drafts reload would be keyed to the old selection and vanish
  // when the reload lands, so it waits until every ticked box has come back from the server.
  const settling = detail.drafts.some((d) => pending[d.id]?.from === d.state);
  const editorProps = (d: Draft): DraftEditorProps => ({
    draft: d,
    onChanged,
    pending: pending[d.id] ?? null,
    setPending: (value) => {
      setPending((all) => ({ ...all, [d.id]: value }));
    },
  });

  const run = async (action: () => Promise<void>): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err: unknown) {
      if (err instanceof ApiError && err.problems.length > 0) setError(err.problems.join(" "));
      else setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const saveBody = async (): Promise<void> => {
    if (!unsaved) return;
    await api.setReviewBody(prId, body);
    setUnsaved(false);
  };

  const makePreview = (): Promise<void> =>
    run(async () => {
      await saveBody();
      const key = previewKey;
      setPreview({ key, plan: await api.previewReview(prId, event, body) });
    });

  const post = (): Promise<void> =>
    run(async () => {
      if (plan === null) return;
      // The server refuses unless what it would send still matches this preview.
      const result = await api.postReview(prId, event, body, plan.fingerprint, allowDuplicates);
      setPosted(result.html_url);
      setPreview(null);
      setEditedBody(null);
      setUnsaved(false);
      onChanged();
    });

  const blocked = plan !== null && (plan.problems.length > 0 || (plan.duplicates.length > 0 && !allowDuplicates));

  return (
    <div className="review-panel">
      <section>
        <div className="toolbar">
          <button
            type="button"
            disabled={busy || generating || detail.done_run === null}
            onClick={() => void run(async () => { await api.generateReview(prId); onChanged(); })}
          >
            {generating ? "Writing comments…" : drafts.length > 0 ? "Regenerate unedited drafts" : "Generate review"}
          </button>
          <span className="muted small">
            {drafts.length} draft{drafts.length === 1 ? "" : "s"}, {selectedCount} selected
          </span>
        </div>
        {drafts.length === 0 && !generating && (
          <p className="muted">
            No drafts yet. Generate a review from the findings, or select lines in the Changes tab to write your own.
          </p>
        )}
        <ul className="drafts">
          {drafts.map((d) => (
            <DraftEditor key={d.id} {...editorProps(d)} />
          ))}
        </ul>
      </section>

      <section className="submit">
        <h3>Submit</h3>
        <label className="block">
          Review summary
          <textarea
            aria-label="Review summary"
            value={body}
            rows={4}
            onChange={(e) => {
              setEditedBody(e.target.value);
              setUnsaved(true);
            }}
            onBlur={() => {
              // Saved quietly, without the busy state, so a click on Preview right after typing
              // is not swallowed by a briefly disabled button. Preview saves again first anyway.
              saveBody().catch((err: unknown) => {
                setError(errorMessage(err));
              });
            }}
          />
        </label>
        <fieldset className="events">
          <legend>Verdict on GitHub</legend>
          {EVENTS.map((e) => (
            <label key={e.value}>
              <input
                type="radio"
                name="event"
                value={e.value}
                checked={event === e.value}
                onChange={() => {
                  setEvent(e.value);
                }}
              />{" "}
              {e.label}
            </label>
          ))}
        </fieldset>
        <div className="actions">
          <button type="button" onClick={() => void makePreview()} disabled={busy || settling}>
            Preview what will be sent
          </button>
          <button type="button" className="primary" onClick={() => void post()} disabled={busy || plan === null || blocked}>
            Post review to GitHub
          </button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {posted !== null && (
          <p className="success" role="status">
            Posted.{" "}
            {posted && (
              <a href={posted} target="_blank" rel="noopener noreferrer">
                Open on GitHub
              </a>
            )}
          </p>
        )}
        {plan && (
          <div className="preview" data-testid="preview">
            {plan.problems.length > 0 && (
              <div className="problems" role="alert">
                <strong>Cannot post yet:</strong>
                <ul>
                  {plan.problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </div>
            )}
            {plan.duplicates.length > 0 && (
              <div className="duplicates">
                <strong>Possible repeats of comments already on the PR:</strong>
                <ul>
                  {plan.duplicates.map((d) => (
                    <li key={d.draft_id}>
                      draft {d.draft_id} resembles a comment by {d.thread_author} ({Math.round(d.similarity * 100)}%){" "}
                      {d.thread_url && (
                        <a href={d.thread_url} target="_blank" rel="noopener noreferrer">
                          view
                        </a>
                      )}
                    </li>
                  ))}
                </ul>
                <label>
                  <input
                    type="checkbox"
                    checked={allowDuplicates}
                    onChange={(e) => {
                      setAllowDuplicates(e.target.checked);
                    }}
                  />{" "}
                  Post them anyway
                </label>
              </div>
            )}
            <p>
              <strong>{plan.payload.event}</strong> on commit <span className="mono">{plan.payload.commit_id.slice(0, 12)}</span> with{" "}
              {plan.payload.comments.length} inline comment{plan.payload.comments.length === 1 ? "" : "s"}
              {plan.moved_to_body.length > 0 && `; ${plan.moved_to_body.length} moved into the summary because they are outside the diff`}.
            </p>
            {plan.payload.body && (
              <div className="preview-body">
                <div className="muted small">Summary as sent</div>
                <Markdown text={plan.payload.body} />
              </div>
            )}
            <ol className="preview-comments">
              {plan.payload.comments.map((c, i) => (
                <li key={i}>
                  <div className="mono small">
                    {c.path}:{c.start_line !== undefined ? `${c.start_line}-` : ""}
                    {c.line} ({c.side})
                  </div>
                  <Markdown text={c.body} />
                </li>
              ))}
            </ol>
            <details>
              <summary>Exact request body</summary>
              <pre className="code">{JSON.stringify(plan.payload, null, 2)}</pre>
            </details>
          </div>
        )}
      </section>

      {outdated.length > 0 && (
        <details data-testid="outdated-drafts">
          <summary>Outdated drafts ({outdated.length})</summary>
          <p className="muted small">The code these were written for changed. They are not posted.</p>
          <ul className="drafts">
            {outdated.map((d) => (
              <OutdatedDraft key={d.id} draft={d} onChanged={onChanged} />
            ))}
          </ul>
        </details>
      )}
      {detail.posted_reviews.length > 0 && (
        <section className="posted-reviews">
          <h3>Posted reviews</h3>
          <ul>
            {detail.posted_reviews.map((r) => (
              <li key={r.id} data-testid={`posted-review-${r.id}`}>
                <a href={r.html_url} target="_blank" rel="noopener noreferrer">
                  {r.event.replace("_", " ").toLowerCase()}
                </a>{" "}
                on <span className="mono">{r.head_sha.slice(0, 7)}</span>, {r.comment_count} comment(s)
                {r.outdated_count > 0 && <span className="warn"> ({r.outdated_count} outdated by later commits)</span>}
                {(r.comments ?? []).length > 0 && <PostedOutcomes comments={r.comments ?? []} />}
              </li>
            ))}
          </ul>
        </section>
      )}
      {postedDrafts.length > 0 && (
        <details>
          <summary>Posted comments ({postedDrafts.length})</summary>
          <ul className="drafts">
            {postedDrafts.map((d) => (
              <DraftEditor key={d.id} {...editorProps(d)} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
