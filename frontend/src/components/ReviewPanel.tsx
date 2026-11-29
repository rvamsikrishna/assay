import { useState } from "react";

import { ApiError, api } from "../api";
import { pendingReplies, replyKey } from "../lib/followUp";
import { errorMessage, EVENT_VERDICT, locationLabel, REVIEW_EVENTS, suggestedEvent } from "../lib/format";
import type { Draft, PostedCommentView, PrDetail, ReviewEvent, ReviewPlanResponse } from "../types";
import { SeverityBadge, VerdictBadge } from "./Badges";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";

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
    <li className="card draft state-outdated" data-testid={`draft-${draft.id}`}>
      <div className="stack draft-main">
        <div className="row wrap draft-head">
          <span className="mono small draft-loc">{locationLabel(draft.path, draft.start_line, draft.end_line)}</span>
          <span className="small state-warn">{draft.outdated_reason}</span>
        </div>
        <p>{draft.body}</p>
        <div className="row">
          <button type="button" className="btn btn-sm btn-quiet" onClick={discard}>
            Discard
          </button>
          {error && <span className="error small">{error}</span>}
        </div>
      </div>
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

  // The editor stays open when saving fails, so the text and the error stay in view.
  const save = (): void => {
    if (!text.trim()) return;
    void patch({ body: text }).then((saved) => {
      if (saved) setEditing(false);
    });
  };
  const cancel = (): void => {
    setText(draft.body);
    setEditing(false);
  };

  return (
    <li className={`card draft state-${draft.state}${selected ? " is-selected" : ""}`} data-testid={`draft-${draft.id}`}>
      <input
        type="checkbox"
        className="draft-check"
        aria-label="Include in review"
        checked={selected || posted}
        disabled={posted}
        onChange={(e) => void toggle(e.target.checked)}
      />
      <div className="stack draft-main">
        <div className="row wrap draft-head">
          <span className="mono small draft-loc">
            {draft.start_line === null ? draft.path ?? "review" : locationLabel(draft.path, draft.start_line, draft.end_line)}
          </span>
          {draft.start_line === null && <span className="tag">goes in the review body</span>}
          {draft.severity && <SeverityBadge severity={draft.severity} />}
          <span className="xs muted">
            {draft.origin === "manual" ? "written by you" : draft.edited ? "from a finding, edited" : "from a finding"}
          </span>
          {posted && <span className="tag tag-ok">posted</span>}
        </div>
        {draft.start_line === null && <span className="sr-only">{`${draft.path ?? "review"} (goes in the review body)`}</span>}
        {editing ? (
          <div className="stack draft-edit">
            <textarea
              className="textarea"
              aria-label="Comment text"
              value={text}
              rows={5}
              onChange={(e) => {
                setText(e.target.value);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                  e.preventDefault();
                  save();
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  cancel();
                }
              }}
            />
            <div className="row">
              <button type="button" className="btn btn-sm btn-primary" disabled={!text.trim()} onClick={save}>
                Save
              </button>
              <button type="button" className="btn btn-sm btn-quiet" onClick={cancel}>
                Cancel
              </button>
              <span className="xs muted">Ctrl+Enter saves, Esc cancels</span>
            </div>
          </div>
        ) : (
          <Markdown text={draft.body} />
        )}
        {draft.suggestion_code !== null && (
          <div className="evidence suggestion">
            <div className="evidence-head">
              <b>Suggested change</b>
              <span className="xs muted">applies to the commented lines</span>
              {!posted && (
                <button type="button" className="linkbtn xs push-end" onClick={() => void patch({ clear_suggestion: true })}>
                  Remove suggestion
                </button>
              )}
            </div>
            <pre>{draft.suggestion_code}</pre>
          </div>
        )}
        {!posted && !editing && (
          <div className="row">
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setText(draft.body);
                setEditing(true);
              }}
            >
              Edit
            </button>
            <button type="button" className="btn btn-sm btn-quiet" onClick={() => void patch({ state: "discarded" })}>
              Discard
            </button>
          </div>
        )}
        {error && <p className="error small">{error}</p>}
      </div>
    </li>
  );
}

interface Props {
  detail: PrDetail;
  onChanged: () => void;
}

export function ReviewPanel({ detail, onChanged }: Props) {
  const prId = detail.pr.id;
  const suggestion = suggestedEvent(detail);
  // Starts on what the follow-up or the verdict suggests, except Approve, which is always your
  // own choice. Nothing is posted until you press Post.
  const [event, setEvent] = useState<ReviewEvent>(
    suggestion && suggestion.event !== "APPROVE" ? suggestion.event : "COMMENT",
  );
  // The user's edit of the summary; null shows the stored (possibly generated) summary.
  const [editedBody, setEditedBody] = useState<string | null>(null);
  const [unsaved, setUnsaved] = useState(false);
  const [preview, setPreview] = useState<{ key: string; plan: ReviewPlanResponse } | null>(null);
  const [pending, setPending] = useState<Record<number, PendingSelection | null>>({});
  // Duplicates the reviewer chose to post anyway ("Keep both").
  const [keptDuplicates, setKeptDuplicates] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [posted, setPosted] = useState<string | null>(null);

  const body = editedBody ?? detail.pr.review_body;
  // A preview is valid only for what it was made from; unrelated refreshes do not invalidate it.
  const previewKey = JSON.stringify([
    event,
    body,
    detail.drafts.map((d) => [d.id, d.state, d.body, d.suggestion_code]),
    replyKey(detail.follow_up),
  ]);
  const plan = preview?.key === previewKey ? preview.plan : null;

  const generating = detail.pr.job === "generate_review";
  // Picked while reading, and not written up yet: what "Write the shortlist" would draft.
  const drafted = new Set(detail.drafts.map((d) => d.source_finding_id));
  const shortlisted = detail.findings.filter((f) => f.shortlisted && (f.state === "open" || f.state === "converted"));
  const waiting = shortlisted.filter((f) => !drafted.has(f.id)).length;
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
      const result = await api.postReview(prId, event, body, plan.fingerprint, plan.duplicates.length > 0);
      if (result.reply_errors.length > 0) setError(`Not every reply went out: ${result.reply_errors.join("; ")}`);
      setPosted(result.html_url);
      setPreview(null);
      setEditedBody(null);
      setUnsaved(false);
      onChanged();
    });

  const blocked = plan !== null && plan.problems.length > 0;
  const inlineCount = drafts.filter((d) => d.state === "selected" && d.start_line !== null).length;
  const replyCount = pendingReplies(detail.follow_up);
  const suggested = suggestion ? REVIEW_EVENTS.find((e) => e.value === suggestion.event) : undefined;

  const removeMine = (draftId: number): Promise<void> =>
    run(async () => {
      await api.patchDraft(draftId, { state: "discarded" });
      onChanged();
    });

  const selectAll = (value: boolean): Promise<void> =>
    run(async () => {
      const target = value ? "selected" : "draft";
      await Promise.all(drafts.filter((d) => d.state !== target).map((d) => api.patchDraft(d.id, { state: target })));
      onChanged();
    });

  if (plan) {
    const keptAll = plan.duplicates.every((d) => keptDuplicates.has(d.draft_id));
    return (
      <div className="preview-page">
        <button type="button" className="linkbtn row small" onClick={() => { setPreview(null); }}>
          <Icon name="arrow-left" size="sm" />
          Back to drafts
        </button>
        <section className="card preview-sheet" data-testid="preview" aria-labelledby="preview-title">
          <div className="row preview-banner">
            <Icon name="send" size="lg" />
            <div className="stack">
              <h2 id="preview-title">This is exactly what will be sent</h2>
              <span className="small">
                {plan.creates_review
                  ? plan.replies.length > 0
                    ? `One review in a single request, then your ${plan.replies.length === 1 ? "reply" : `${plan.replies.length} replies`} in earlier threads. Nothing has been sent yet.`
                    : "One review, posted in a single request. Nothing has been sent yet."
                  : "Only your replies in earlier threads: no review is created. Nothing has been sent yet."}
              </span>
            </div>
          </div>
          <dl className="preview-facts">
            <div>
              <dt className="label">Pull request</dt>
              <dd className="mono small">
                {detail.pr.repo}#{detail.pr.number}
              </dd>
            </div>
            <div>
              <dt className="label">Commit</dt>
              <dd className="mono small">{plan.payload.commit_id.slice(0, 12)}</dd>
            </div>
            <div>
              <dt className="label">Verdict</dt>
              <dd>
                {EVENT_VERDICT[plan.payload.event] === null ? (
                  <span className="tag">Comment</span>
                ) : (
                  <VerdictBadge verdict={EVENT_VERDICT[plan.payload.event]} />
                )}
                <span className="sr-only">{plan.payload.event}</span>
              </dd>
            </div>
            <div>
              <dt className="label">Inline comments</dt>
              <dd className="small preview-count">
                {plan.payload.comments.length} inline comment{plan.payload.comments.length === 1 ? "" : "s"}
              </dd>
            </div>
            {plan.replies.length > 0 && (
              <div>
                <dt className="label">Replies</dt>
                <dd className="small">
                  {plan.replies.length} repl{plan.replies.length === 1 ? "y" : "ies"} in earlier threads
                </dd>
              </div>
            )}
          </dl>
          <div className="stack preview-body">
            {plan.problems.length > 0 && (
              <div className="notice notice-error problems" role="alert">
                <Icon name="x-circle" />
                <div className="stack">
                  <b>Cannot post yet:</b>
                  <ul>
                    {plan.problems.map((p) => (
                      <li key={p}>{p}</li>
                    ))}
                  </ul>
                </div>
              </div>
            )}
            {plan.moved_to_body.length > 0 && (
              <p className="notice notice-info">
                {plan.moved_to_body.length} comment{plan.moved_to_body.length === 1 ? " was" : "s were"} moved into the
                summary because {plan.moved_to_body.length === 1 ? "it is" : "they are"} outside the diff.
              </p>
            )}
            {plan.payload.body && (
              <div className="stack">
                <div className="label">Summary as sent</div>
                <div className="preview-summary">
                  <Markdown text={plan.payload.body} />
                </div>
              </div>
            )}
            {plan.payload.comments.map((c, i) => (
              <div key={i} className="stack">
                <div className="label">
                  Comment {i + 1} of {plan.payload.comments.length}
                </div>
                <div className="preview-comment">
                  <div className="row preview-comment-head">
                    <b className="mono small">{c.path}</b>
                    <span className="mono xs muted">
                      line {c.start_line !== undefined ? `${c.start_line}-` : ""}
                      {c.line} · {c.side === "RIGHT" ? "RIGHT (new code)" : "LEFT (old code)"}
                    </span>
                  </div>
                  <div className="preview-comment-body">
                    <Markdown text={c.body} />
                  </div>
                </div>
              </div>
            ))}
            {plan.replies.map((r, i) => (
              <div key={r.reply_id} className="stack" data-testid={`preview-reply-${r.reply_id}`}>
                <div className="label">
                  Reply {i + 1} of {plan.replies.length}
                </div>
                <div className="preview-comment">
                  <div className="row preview-comment-head">
                    <b className="mono small">{r.path}</b>
                    <span className="mono xs muted">in the thread on line {r.line}</span>
                  </div>
                  <div className="preview-comment-body">
                    <Markdown text={r.body} />
                  </div>
                </div>
              </div>
            ))}
            {plan.duplicates.map((d) => (
              <div key={d.draft_id} className="notice notice-warn duplicates">
                <Icon name="triangle" />
                <div className="stack">
                  <b>Possible duplicate</b>
                  <span>
                    Draft {d.draft_id} resembles a comment by {d.thread_author} ({Math.round(d.similarity * 100)}%).{" "}
                    {d.thread_url && (
                      <a href={d.thread_url} target="_blank" rel="noopener noreferrer">
                        view
                      </a>
                    )}
                  </span>
                  <span className="row">
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-pressed={keptDuplicates.has(d.draft_id)}
                      onClick={() => {
                        setKeptDuplicates(new Set([...keptDuplicates, d.draft_id]));
                      }}
                    >
                      Keep both
                    </button>
                    <button type="button" className="btn btn-sm btn-quiet" disabled={busy} onClick={() => void removeMine(d.draft_id)}>
                      Remove mine
                    </button>
                  </span>
                </div>
              </div>
            ))}
            <details>
              <summary className="small">
                <Icon name="chevron-right" size="sm" className="disclosure-icon" />
                <b>Exact request body</b>
              </summary>
              <pre className="code-block">{JSON.stringify(plan.payload, null, 2)}</pre>
            </details>
            {error && <p className="error" role="alert">{error}</p>}
          </div>
          <div className="row wrap preview-foot">
            <div className="stack grow">
              <span className="small preview-dest">Post to {detail.pr.url.replace(/^https?:\/\//, "")}</span>
              <span className="xs muted">
                Uses your posting token, the only one with write access. You can't unsend a review from here.
              </span>
            </div>
            <button type="button" className="btn" onClick={() => { setPreview(null); }}>
              Edit drafts
            </button>
            <button
              type="button"
              className="btn btn-final"
              onClick={() => void post()}
              disabled={busy || blocked || !keptAll}
            >
              <Icon name="send" />
              {plan.creates_review ? "Post review" : "Post replies"}
            </button>
          </div>
        </section>
        <p className="xs muted preview-after">
          After posting, each comment shows on this tab whether its thread was resolved and whether its lines changed.
        </p>
      </div>
    );
  }

  return (
    <div className="two-col review-panel">
      <div className="stack col-main">
        <div className="row wrap drafts-head">
          {drafts.length > 0 && (
            <label className="check">
              <input
                type="checkbox"
                aria-label="Select all drafts"
                checked={drafts.length > 0 && selectedCount === drafts.length}
                disabled={busy}
                onChange={(e) => void selectAll(e.target.checked)}
              />
              Select all
            </label>
          )}
          <span className="small sub">
            {drafts.length} draft{drafts.length === 1 ? "" : "s"}, <b>{selectedCount} selected</b>
          </span>
          <button
            type="button"
            className="btn btn-sm push-end"
            disabled={busy || generating || detail.done_run === null}
            onClick={() => void run(async () => { await api.generateReview(prId); onChanged(); })}
          >
            <Icon name="sparkles" />
            {generating ? "Writing comments…" : drafts.length > 0 ? "Regenerate unedited drafts" : "Generate review"}
          </button>
          {shortlisted.length > 0 && (
            <button
              type="button"
              className="btn btn-sm"
              title="Write comments only for the findings you shortlisted; they come in included."
              disabled={busy || generating || detail.done_run === null || waiting === 0}
              onClick={() => void run(async () => { await api.generateReview(prId, true); onChanged(); })}
            >
              <Icon name="sparkles" />
              {waiting === 0 ? `Shortlist written (${String(shortlisted.length)})` : `Write the shortlist only (${String(waiting)})`}
            </button>
          )}
        </div>
        {drafts.length === 0 && !generating && (
          <p className="card card-pad muted">
            No drafts yet. Generate a review from the findings, or select lines in the Changes tab to write your own.
          </p>
        )}
        <ul className="stack drafts">
          {drafts.map((d) => (
            <DraftEditor key={d.id} {...editorProps(d)} />
          ))}
        </ul>

        {outdated.length > 0 && (
          <details className="card set-aside" data-testid="outdated-drafts">
            <summary>
              <Icon name="chevron-right" size="sm" className="disclosure-icon" />
              Outdated drafts ({outdated.length})
            </summary>
            <div className="stack set-aside-body">
              <p className="xs muted">The code these were written for changed. They are not posted.</p>
              <ul className="stack drafts">
                {outdated.map((d) => (
                  <OutdatedDraft key={d.id} draft={d} onChanged={onChanged} />
                ))}
              </ul>
            </div>
          </details>
        )}
        {detail.posted_reviews.length > 0 && (
          <section className="card side-card posted-reviews">
            <h3>Posted reviews</h3>
            <ul className="stack">
              {detail.posted_reviews.map((r) => (
                <li key={r.id} data-testid={`posted-review-${r.id}`}>
                  <a href={r.html_url} target="_blank" rel="noopener noreferrer">
                    {r.event.replace("_", " ").toLowerCase()}
                  </a>{" "}
                  on <span className="mono">{r.head_sha.slice(0, 7)}</span>, {r.comment_count} comment(s)
                  {r.outdated_count > 0 && <span className="state-warn"> ({r.outdated_count} outdated by later commits)</span>}
                  {(r.comments ?? []).length > 0 && <PostedOutcomes comments={r.comments ?? []} />}
                </li>
              ))}
            </ul>
          </section>
        )}
        {postedDrafts.length > 0 && (
          <details className="card set-aside">
            <summary>
              <Icon name="chevron-right" size="sm" className="disclosure-icon" />
              Posted comments ({postedDrafts.length})
            </summary>
            <ul className="stack drafts set-aside-body">
              {postedDrafts.map((d) => (
                <DraftEditor key={d.id} {...editorProps(d)} />
              ))}
            </ul>
          </details>
        )}
      </div>

      <aside className="card submit col-side" aria-labelledby="submit-title">
        <div className="stack">
          <h2 id="submit-title">Submit to GitHub</h2>
          <p className="xs muted">Nothing leaves this computer until you preview it and click Post.</p>
        </div>
        <div className="field">
          <label htmlFor="review-summary">Review summary</label>
          <textarea
            id="review-summary"
            className="textarea"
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
        </div>
        <fieldset className="stack events">
          <legend className="field-label">Verdict on GitHub</legend>
          {suggested && suggestion && (
            <p className="xs row wrap" data-testid="suggested-event">
              <span>
                {suggestion.why} suggests <b>{suggested.label}</b>.
              </span>
              {event !== suggested.value && (
                <button
                  type="button"
                  className="linkbtn xs"
                  onClick={() => {
                    setEvent(suggested.value);
                  }}
                >
                  Use it
                </button>
              )}
            </p>
          )}
          {REVIEW_EVENTS.map((e) => (
            <label key={e.value} className="radio-card">
              <input
                type="radio"
                name="event"
                aria-label={e.label}
                value={e.value}
                checked={event === e.value}
                onChange={() => {
                  setEvent(e.value);
                }}
              />
              <span className="stack">
                <b className="small">{e.label}</b>
                <span className="xs sub">{e.hint}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <div className="row small submit-what">
          <Icon name="message" />
          {inlineCount} inline comment{inlineCount === 1 ? "" : "s"} · summary
          {replyCount > 0 && ` · ${replyCount} repl${replyCount === 1 ? "y" : "ies"}`}
          {detail.snapshot && (
            <>
              {" "}
              · on commit <span className="mono">{detail.snapshot.head_sha.slice(0, 7)}</span>
            </>
          )}
        </div>
        <div className="stack">
          <button type="button" className="btn btn-primary btn-lg" onClick={() => void makePreview()} disabled={busy || settling}>
            <Icon name="eye" />
            Preview what will be sent
          </button>
          <button type="button" className="btn btn-lg" disabled>
            Post review to GitHub
          </button>
          <p className="xs muted submit-note">Posting unlocks after the preview.</p>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {posted !== null && (
          <p className="notice notice-ok" role="status">
            Posted.{" "}
            {posted && (
              <a href={posted} target="_blank" rel="noopener noreferrer">
                Open on GitHub
              </a>
            )}
          </p>
        )}
      </aside>
    </div>
  );
}
