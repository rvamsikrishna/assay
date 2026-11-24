import { useState, type MouseEvent } from "react";

import { api, ApiError, featuresApi } from "../api";
import { errorMessage, REVIEW_EVENTS } from "../lib/format";
import { navigate } from "../lib/hooks";
import type { Draft, FeatureDetail, FeatureMember, FeatureReviewPreview, FeatureReviewResult, ReviewEvent } from "../types";
import { SeverityBadge } from "./Badges";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";

function go(href: string) {
  return (e: MouseEvent) => {
    e.preventDefault();
    navigate(href);
  };
}

function labelOf(member: FeatureMember): string {
  return `${member.repo}#${String(member.number)}`;
}

const DRAFT_LABEL: Record<Draft["state"], string> = {
  draft: "Not included",
  selected: "Included",
  discarded: "Discarded",
  posted: "Posted",
  outdated: "Outdated",
};

function DraftItem({ draft, onChanged }: { draft: Draft; onChanged: () => void }) {
  const [body, setBody] = useState(draft.body);
  const [error, setError] = useState<string | null>(null);
  const editable = draft.state === "draft" || draft.state === "selected";
  const patch = (change: Parameters<typeof api.patchDraft>[1]): void => {
    setError(null);
    api.patchDraft(draft.id, change).then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  const where = draft.path
    ? draft.start_line === null
      ? draft.path
      : `${draft.path}:${String(draft.start_line)}`
    : "Review summary";
  return (
    <li className="stack feature-draft">
      <div className="row wrap">
        {draft.severity && <SeverityBadge severity={draft.severity} />}
        <span className="mono xs">{where}</span>
        <span className="xs muted">{DRAFT_LABEL[draft.state]}</span>
      </div>
      {editable ? (
        <textarea
          className="input"
          aria-label={`Comment on ${where}`}
          rows={3}
          value={body}
          onChange={(e) => {
            setBody(e.target.value);
          }}
        />
      ) : (
        <Markdown text={draft.body} />
      )}
      {editable && (
        <div className="row wrap">
          {body !== draft.body && (
            <button
              type="button"
              className="btn btn-sm"
              disabled={!body.trim()}
              onClick={() => {
                patch({ body });
              }}
            >
              Save
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              patch({
                state: draft.state === "selected" ? "draft" : "selected",
              });
            }}
          >
            {draft.state === "selected" ? "Leave out" : "Include"}
          </button>
          <button
            type="button"
            className="btn btn-sm btn-quiet"
            onClick={() => {
              patch({ state: "discarded" });
            }}
          >
            Discard
          </button>
        </div>
      )}
      {error && <p className="error small">{error}</p>}
    </li>
  );
}

/** What you chose for one PR's review: whether it is in the post, its verdict and its summary. */
interface Choice {
  include: boolean;
  event: ReviewEvent;
}

const EVENT_LABEL: Record<ReviewEvent, string> = { COMMENT: "Comment", APPROVE: "Approve", REQUEST_CHANGES: "Request changes" };

/** One PR's review in the combined preview: exactly what will be sent, or why it cannot be. */
function PreviewItem({
  preview,
  member,
  kept,
  onKeep,
}: {
  preview: FeatureReviewPreview;
  member: FeatureMember | undefined;
  kept: boolean;
  onKeep: (keep: boolean) => void;
}) {
  const plan = preview.plan;
  const event = plan?.payload.event;
  // Approving what Assay says needs changes is allowed, but never silently.
  const against = event === "APPROVE" && member?.verdict === "needs_changes";
  return (
    <li className="card card-pad stack post-all-item" aria-label={`Review of ${preview.label}`}>
      <div className="row wrap">
        <b className="mono small">{preview.label}</b>
        {/* Your choice, in plain words: a verdict badge here would read as Assay's own verdict. */}
        {event && <span className={`tag post-all-event event-${event.toLowerCase()}`}>{EVENT_LABEL[event]}</span>}
        {plan && <span className="mono xs muted">on {plan.payload.commit_id.slice(0, 12)}</span>}
        {plan && (
          <span className="xs muted push-end">
            {plan.payload.comments.length} inline comment{plan.payload.comments.length === 1 ? "" : "s"}
          </span>
        )}
      </div>
      {against && (
        <p className="notice notice-warn small">
          <Icon name="triangle" />
          <span>Assay&apos;s verdict for this PR is Needs changes, and you are approving it.</span>
        </p>
      )}
      {preview.problems.length > 0 && (
        <div className="notice notice-error small" role="alert">
          <Icon name="x-circle" />
          <div className="stack">
            <b>Cannot post yet:</b>
            <ul>
              {preview.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </div>
        </div>
      )}
      {plan && plan.moved_to_body.length > 0 && (
        <p className="xs muted">
          {plan.moved_to_body.length} comment{plan.moved_to_body.length === 1 ? " is" : "s are"} outside the diff, so{" "}
          {plan.moved_to_body.length === 1 ? "it goes" : "they go"} in the summary.
        </p>
      )}
      {plan?.payload.body && (
        <div className="preview-summary small">
          <Markdown text={plan.payload.body} />
        </div>
      )}
      {plan && plan.payload.comments.length > 0 && (
        <details>
          <summary className="small">
            <Icon name="chevron-right" size="sm" className="disclosure-icon" />
            The inline comments
          </summary>
          <ul className="stack">
            {plan.payload.comments.map((c, i) => (
              <li key={i} className="preview-comment">
                <div className="row preview-comment-head">
                  <b className="mono small">{c.path}</b>
                  <span className="mono xs muted">
                    line {c.start_line !== undefined ? `${String(c.start_line)}-` : ""}
                    {c.line}
                  </span>
                </div>
                <div className="preview-comment-body">
                  <Markdown text={c.body} />
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}
      {plan && plan.duplicates.length > 0 && (
        <label className="check small notice notice-warn">
          <input
            type="checkbox"
            checked={kept}
            onChange={(e) => {
              onKeep(e.target.checked);
            }}
          />
          {plan.duplicates.length} comment{plan.duplicates.length === 1 ? " looks" : "s look"} like{" "}
          {plan.duplicates.length === 1 ? "a comment" : "comments"} already on the PR. Post anyway.
        </label>
      )}
    </li>
  );
}

/**
 * The feature's review comments, PR by PR, and one post of every PR's review: choose each
 * PR's verdict and summary, preview them all together, then post. Each PR still gets its own
 * review on GitHub, and nothing is sent until you press Post.
 */
export function FeatureReviews({ feature, onChanged }: { feature: FeatureDetail; onChanged: () => void }) {
  const [asked, setAsked] = useState(false);
  const [choices, setChoices] = useState<Record<number, Choice>>({});
  // Your edits of each PR's summary; a PR you did not touch shows its stored summary.
  const [edited, setEdited] = useState<Record<number, string>>({});
  const [preview, setPreview] = useState<{ key: string; reviews: FeatureReviewPreview[] } | null>(null);
  const [kept, setKept] = useState<Set<number>>(new Set());
  const [results, setResults] = useState<FeatureReviewResult[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const analysed = (m: FeatureMember): boolean => m.summary !== null;
  const choiceOf = (m: FeatureMember): Choice => choices[m.id] ?? { include: analysed(m), event: "COMMENT" };
  const bodyOf = (m: FeatureMember): string => edited[m.id] ?? m.review_body;
  const chosen = feature.members.filter((m) => choiceOf(m).include && analysed(m));
  const requests = chosen.map((m) => ({ pr_id: m.id, event: choiceOf(m).event, body: bodyOf(m) }));
  // A preview stands only for what it was made from; other refreshes leave it alone.
  const key = JSON.stringify([
    requests,
    chosen.map((m) => m.drafts.map((d) => [d.id, d.state, d.body, d.suggestion_code])),
  ]);
  const shown = preview?.key === key ? preview.reviews : null;
  const total = feature.members.reduce((sum, m) => sum + m.drafts.length, 0);
  const byId = new Map(feature.members.map((m) => [m.id, m]));

  const choose = (m: FeatureMember, change: Partial<Choice>): void => {
    setChoices((all) => ({ ...all, [m.id]: { ...choiceOf(m), ...change } }));
    setResults(null);
  };
  const run = async (action: () => Promise<void>): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err: unknown) {
      setError(err instanceof ApiError && err.problems.length > 0 ? err.problems.join(" ") : errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const generate = (): void => {
    setError(null);
    featuresApi.generateDrafts(feature.id).then(
      () => {
        setAsked(true);
        onChanged();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };
  const makePreview = (): Promise<void> =>
    run(async () => {
      // Summaries are saved first, as on a PR's page, so the PR's own Review tab shows them too.
      await Promise.all(
        chosen.filter((m) => edited[m.id] !== undefined && edited[m.id] !== m.review_body).map((m) => api.setReviewBody(m.id, bodyOf(m))),
      );
      const made = await featuresApi.previewReviews(feature.id, requests);
      setKept(new Set());
      setResults(null);
      setPreview({ key, reviews: made.reviews });
    });
  const post = (): Promise<void> =>
    run(async () => {
      if (shown === null) return;
      const sent = await featuresApi.postReviews(
        feature.id,
        shown.flatMap((p) => {
          const request = requests.find((r) => r.pr_id === p.pr_id);
          return p.plan && request
            ? [{ ...request, expected_plan: p.plan.fingerprint, allow_duplicates: kept.has(p.pr_id) }]
            : [];
        }),
      );
      setResults(sent.results);
      setPreview(null);
      setEdited({});
      onChanged();
    });

  if (shown) {
    const blocked = shown.some((p) => p.plan === null || p.problems.length > 0);
    const unconfirmed = shown.some((p) => (p.plan?.duplicates.length ?? 0) > 0 && !kept.has(p.pr_id));
    const order = feature.overview.order.map((step) => step.pr);
    return (
      <section className="card preview-sheet" data-testid="post-all-preview" aria-labelledby="post-all-title">
        <div className="row preview-banner">
          <Icon name="send" size="lg" />
          <div className="stack">
            <h2 id="post-all-title">These are exactly the reviews that will be sent</h2>
            <span className="small">
              {shown.length} review{shown.length === 1 ? "" : "s"}, one on each PR, posted one after another. Nothing has been
              sent yet.
            </span>
          </div>
        </div>
        <div className="stack preview-body">
          {order.length > 1 && (
            <p className="small sub">
              Merge order from the overview: <span className="mono">{order.join(" → ")}</span>
            </p>
          )}
          <ul className="stack">
            {shown.map((p) => (
              <PreviewItem
                key={p.pr_id}
                preview={p}
                member={byId.get(p.pr_id)}
                kept={kept.has(p.pr_id)}
                onKeep={(keep) => {
                  const next = new Set(kept);
                  if (keep) next.add(p.pr_id);
                  else next.delete(p.pr_id);
                  setKept(next);
                }}
              />
            ))}
          </ul>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </div>
        <div className="row wrap preview-foot">
          <div className="stack grow">
            <span className="small">
              {blocked
                ? "Fix the problems above, or leave those PRs out, and preview again."
                : "Every review is checked with GitHub again first; if any one would fail, none is posted."}
            </span>
            <span className="xs muted">Uses your posting token. You can&apos;t unsend a review from here.</span>
          </div>
          <button
            type="button"
            className="btn"
            onClick={() => {
              setPreview(null);
            }}
          >
            Back to the comments
          </button>
          <button type="button" className="btn btn-final" disabled={busy || blocked || unconfirmed} onClick={() => void post()}>
            <Icon name="send" />
            Post {shown.length} review{shown.length === 1 ? "" : "s"}
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="card card-pad stack" aria-labelledby="feature-drafts">
      <div className="row wrap feature-card-head">
        <h2 id="feature-drafts">Review comments ({total})</h2>
        <button type="button" className="btn btn-sm" disabled={feature.counts.analysed === 0} onClick={generate}>
          <Icon name="sparkles" size="sm" />
          Draft comments for every PR
        </button>
      </div>
      <p className="small sub">
        Each PR gets its own review on GitHub, made of the comments you include and its summary. Preview them all together and
        post them in one go, or one at a time from each PR&apos;s page. Nothing is sent until you press Post.
      </p>
      {asked && <p className="small sub">Drafting… the comments appear here as each PR is done.</p>}
      {results && (
        <ul className="stack" role="status" aria-label="Posted reviews">
          {results.map((r) => (
            <li key={r.pr_id} className={`notice small ${r.error ? "notice-error" : "notice-ok"}`}>
              <span className="mono">{r.label}</span>{" "}
              {r.error ? (
                <>not posted: {r.error}</>
              ) : (
                <>
                  posted.{" "}
                  {r.html_url && (
                    <a href={r.html_url} target="_blank" rel="noopener noreferrer">
                      Open on GitHub
                    </a>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {feature.members.map((member) => {
        const label = labelOf(member);
        const choice = choiceOf(member);
        return (
          <div key={member.id} className="stack feature-drafts-pr">
            <div className="row wrap">
              <input
                type="checkbox"
                aria-label={`Post a review on ${label}`}
                checked={choice.include && analysed(member)}
                disabled={!analysed(member)}
                onChange={(e) => {
                  choose(member, { include: e.target.checked });
                }}
              />
              <h3 className="mono">{label}</h3>
              <span className="xs muted">
                {member.drafts.filter((d) => d.state === "selected").length} of{" "}
                {member.drafts.filter((d) => d.state === "selected" || d.state === "draft").length} to post included
              </span>
              <a
                className="btn btn-sm btn-quiet push-end"
                href={`/prs/${String(member.id)}?tab=review`}
                onClick={go(`/prs/${String(member.id)}?tab=review`)}
              >
                <Icon name="send" size="sm" />
                Preview and post
              </a>
            </div>
            {analysed(member) ? (
              choice.include && (
                <div className="row wrap post-all-choice">
                  <select
                    className="input"
                    aria-label={`Verdict on GitHub for ${label}`}
                    value={choice.event}
                    onChange={(e) => {
                      const value = REVIEW_EVENTS.find((ev) => ev.value === e.target.value)?.value ?? "COMMENT";
                      choose(member, { event: value });
                    }}
                  >
                    {REVIEW_EVENTS.map((ev) => (
                      <option key={ev.value} value={ev.value}>
                        {ev.label}
                      </option>
                    ))}
                  </select>
                  <textarea
                    className="input grow"
                    rows={1}
                    aria-label={`Review summary for ${label}`}
                    placeholder="Review summary (optional for Approve)"
                    value={bodyOf(member)}
                    onChange={(e) => {
                      setEdited((all) => ({ ...all, [member.id]: e.target.value }));
                    }}
                    onBlur={() => {
                      // Saved quietly, as on the PR's page; Preview saves again first anyway.
                      const text = edited[member.id];
                      if (text !== undefined && text !== member.review_body) {
                        api.setReviewBody(member.id, text).catch((err: unknown) => {
                          setError(errorMessage(err));
                        });
                      }
                    }}
                  />
                </div>
              )
            ) : (
              <p className="small muted">Not analysed yet, so it cannot be posted from here.</p>
            )}
            {member.drafts.length === 0 ? (
              <p className="small muted">No comments drafted yet.</p>
            ) : (
              <ul className="stack">
                {member.drafts.map((draft) => (
                  <DraftItem key={`${String(draft.id)}:${draft.body}`} draft={draft} onChanged={onChanged} />
                ))}
              </ul>
            )}
          </div>
        );
      })}
      <div className="row wrap post-all-foot">
        <span className="small sub grow">
          {chosen.length === 0
            ? "Choose at least one PR to post a review on."
            : chosen.map((m) => `${labelOf(m)}: ${EVENT_LABEL[choiceOf(m).event]}`).join(" · ")}
        </span>
        <button type="button" className="btn btn-primary" disabled={busy || chosen.length === 0} onClick={() => void makePreview()}>
          <Icon name="eye" />
          Preview {chosen.length > 1 ? `all ${String(chosen.length)} reviews` : "the review"}
        </button>
      </div>
      {error && <p className="error small">{error}</p>}
    </section>
  );
}
