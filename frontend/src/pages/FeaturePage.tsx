import { useState, type MouseEvent } from "react";

import { api, featuresApi, relatedApi } from "../api";
import { RiskBadge, RunState, SeverityBadge, VerdictBadge } from "../components/Badges";
import { FeatureSwitcher, SwitcherWhileLoading, type SwitcherFeature } from "../components/FeatureSwitcher";
import { Icon } from "../components/Icon";
import { Markdown } from "../components/Markdown";
import { errorMessage } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { splitPaste } from "../lib/paste";
import { findingHref } from "../lib/workspace";
import type { CrossFinding, Draft, FeatureDetail, FeatureKind, FeatureMember, FeatureOverview } from "../types";


function go(href: string) {
  return (e: MouseEvent) => {
    e.preventDefault();
    navigate(href);
  };
}

function relationText(relation: FeatureDetail["relation"]): string {
  if (relation === "batch") return "The same change in each repository";
  return relation === "stacked" ? "Stacked PRs" : "One change across services";
}

/** "feature" or "batch", for headings and sentences. */
function nounOf(kind: FeatureKind): string {
  return kind === "batch" ? "batch" : "feature";
}

function prHref(member: { id: number }, tab?: string): string {
  return tab ? `/prs/${String(member.id)}?tab=${tab}` : `/prs/${String(member.id)}`;
}

/** The feature's name and focus note, edited together. */
function Details({ feature, onSaved }: { feature: FeatureDetail; onSaved: () => void }) {
  const [name, setName] = useState(feature.name);
  const [note, setNote] = useState(feature.note);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const changed = name !== feature.name || note !== feature.note;
  const setKind = (kind: FeatureKind): void => {
    setError(null);
    featuresApi.save(feature.id, { kind }).then(onSaved, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  const save = (): void => {
    setError(null);
    featuresApi.save(feature.id, { name, note }).then(
      () => {
        setSaved(true);
        onSaved();
      },
      (err: unknown) => {
        setError(errorMessage(err));
      },
    );
  };
  return (
    <section className="card card-pad stack feature-details" aria-labelledby="feature-focus">
      <h2 id="feature-focus">Focus for the reviewers</h2>
      <p className="small sub">
        Every reviewer of every PR in this {nounOf(feature.kind)} reads this, along with a summary of the other PRs. It
        applies from the next analysis.
      </p>
      <div className="stack small">
        <label htmlFor="feature-kind">Review as</label>
        <select
          id="feature-kind"
          className="input"
          value={feature.kind}
          onChange={(e) => {
            setKind(e.target.value === "batch" ? "batch" : "feature");
          }}
        >
          <option value="feature">One feature</option>
          <option value="batch">One batch</option>
        </select>
        <span className="xs muted">
          {feature.kind === "batch"
            ? "The PRs are compared with each other for versions, missed steps and extra changes."
            : "The PRs are checked against each other where they call or depend on each other."}{" "}
          Changing this checks the PRs again.
        </span>
      </div>
      <label className="stack small">
        Name
        <input
          className="input"
          value={name}
          maxLength={200}
          placeholder={feature.label}
          onChange={(e) => {
            setName(e.target.value);
            setSaved(false);
          }}
        />
      </label>
      <label className="stack small">
        Focus note
        <textarea
          className="input"
          rows={3}
          value={note}
          maxLength={5000}
          placeholder="What should the reviewers look at closely? For example: refunds must stay idempotent across the API and the dashboard."
          onChange={(e) => {
            setNote(e.target.value);
            setSaved(false);
          }}
        />
      </label>
      <div className="row wrap">
        <button type="button" className="btn" disabled={!changed} onClick={save}>
          Save
        </button>
        {saved && !changed && <span className="small sub">Saved. Analyse again to use it.</span>}
        {error && <span className="error small">{error}</span>}
      </div>
    </section>
  );
}

function OverviewCard({ feature, onAsked }: { feature: FeatureDetail; onAsked: () => void }) {
  const overview: FeatureOverview = feature.overview;
  const [error, setError] = useState<string | null>(null);
  const hasText =
    overview.summary ||
    overview.order.length > 0 ||
    overview.flow.length > 0 ||
    overview.changes.length > 0 ||
    overview.outliers.length > 0;
  const batch = overview.kind === "batch";
  const rewrite = (): void => {
    setError(null);
    featuresApi.writeOverview(feature.id).then(onAsked, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  return (
    <section className="card card-pad stack feature-overview" aria-labelledby="feature-overview">
      <div className="row wrap feature-card-head">
        <h2 id="feature-overview">The {nounOf(feature.kind)} as a whole</h2>
        {overview.writing ? (
          <span className="small sub">Writing…</span>
        ) : (
          <button type="button" className="btn btn-sm" disabled={feature.counts.analysed === 0} onClick={rewrite}>
            <Icon name="refresh" size="sm" />
            Write again
          </button>
        )}
      </div>
      {overview.stale && !overview.writing && (
        <p className="notice notice-info small">
          Written before the latest analyses. It is written again once every PR is analysed and cross-checked.
        </p>
      )}
      {overview.error && (
        <p className="notice notice-error small">The overview could not be written: {overview.error}</p>
      )}
      {!hasText && !overview.error && (
        <p className="small muted">Written by the model once every PR is analysed and checked against the others.</p>
      )}
      {overview.summary && <Markdown text={overview.summary} />}
      {overview.outliers.length > 0 && (
        <>
          <h3>PRs that differ from the rest</h3>
          <ul className="feature-risks">
            {overview.outliers.map((outlier) => (
              <li key={outlier.text}>
                {outlier.text}
                {outlier.prs.length > 0 && <span className="xs muted mono"> ({outlier.prs.join(", ")})</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      {overview.changes.length > 0 && (
        <>
          <h3>What each PR changes</h3>
          <ul className="feature-order">
            {overview.changes.map((change) => (
              <li key={change.pr}>
                <span className="mono">{change.pr}</span> <span className="sub">— {change.what}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {overview.order.length > 0 && (
        <>
          <h3>Merge and deploy order</h3>
          <ol className="feature-order">
            {overview.order.map((step) => (
              <li key={step.pr}>
                <span className="mono">{step.pr}</span> <span className="sub">— {step.reason}</span>
              </li>
            ))}
          </ol>
        </>
      )}
      {overview.flow.length > 0 && (
        <>
          <h3>Flow across services</h3>
          <ol className="feature-flow">
            {overview.flow.map((step, index) => (
              <li key={`${step.from_repo}-${step.to_repo}-${String(index)}`}>
                <span className="mono">{step.from_repo}</span>
                <Icon name="chevron-right" size="sm" />
                <span className="mono">{step.to_repo}</span>
                <span className="sub">: {step.what}</span>
              </li>
            ))}
          </ol>
        </>
      )}
      {overview.risks.length > 0 && (
        <>
          <h3>{batch ? "Risks across the batch" : "Risks between the PRs"}</h3>
          <ul className="feature-risks">
            {overview.risks.map((risk) => (
              <li key={risk.text}>
                {risk.text}
                {risk.prs.length > 0 && <span className="xs muted mono"> ({risk.prs.join(", ")})</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      {error && <p className="error small">{error}</p>}
    </section>
  );
}

function MemberRow({ member, onChanged }: { member: FeatureMember; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const remove = (): void => {
    setError(null);
    relatedApi.leave(member.id).then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  return (
    <li className="feature-member card">
      <div className="row wrap feature-member-head">
        <RiskBadge score={member.risk_score} />
        <div className="stack grow">
          <a href={prHref(member)} className="pr-link" onClick={go(prHref(member))}>
            {member.title || "(not fetched yet)"}
          </a>
          <span className="row wrap xs muted">
            <a className="row mono pr-external" href={member.url} target="_blank" rel="noopener noreferrer">
              {member.repo}#{member.number}
              <Icon name="external" size="sm" />
            </a>
            {member.author && <span>· {member.author}</span>}
            {member.needs_cross_check && (
              <span
                className="tag tag-info"
                title="Another PR of the feature changed since this one was checked against it"
              >
                cross-check due
              </span>
            )}
          </span>
        </div>
        <RunState
          status={member.run?.status}
          stage={member.run?.stage}
          stages={member.run?.stages}
          progress={member.run?.progress}
          job={member.job}
          queuePosition={member.queue_position}
        />
        <VerdictBadge verdict={member.verdict} />
        <button type="button" className="btn btn-sm btn-quiet" onClick={remove}>
          Take out
        </button>
      </div>
      {member.summary && (
        <div className="small feature-member-summary">
          <Markdown text={member.summary} />
        </div>
      )}
      {member.verdict_reason && <p className="small sub">{member.verdict_reason}</p>}
      {error && <p className="error small">{error}</p>}
    </li>
  );
}

function AddMembers({ featureId, onAdded }: { featureId: number; onAdded: () => void }) {
  const [text, setText] = useState("");
  const [errors, setErrors] = useState<string[]>([]);
  const add = (): void => {
    const { links } = splitPaste(text);
    if (links.length === 0) {
      setErrors(["No pull request link found."]);
      return;
    }
    setErrors([]);
    featuresApi.addMembers(featureId, links).then(
      (result) => {
        setErrors(result.errors.map((e) => `${e.url}: ${e.error}`));
        if (result.errors.length === 0) setText("");
        onAdded();
      },
      (err: unknown) => {
        setErrors([errorMessage(err)]);
      },
    );
  };
  return (
    <form
      className="row wrap feature-add"
      onSubmit={(e) => {
        e.preventDefault();
        add();
      }}
    >
      <input
        className="input grow"
        aria-label="Add pull requests to the feature"
        placeholder="Add a PR: link or owner/repo#123"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
        }}
      />
      <button type="submit" className="btn" disabled={!text.trim()}>
        Add
      </button>
      {errors.map((e) => (
        <span key={e} className="error small">
          {e}
        </span>
      ))}
    </form>
  );
}

function CrossFindings({ findings, kind }: { findings: CrossFinding[]; kind: FeatureKind }) {
  return (
    <section className="card card-pad stack" aria-labelledby="cross-findings">
      <h2 id="cross-findings">Between the PRs ({findings.length})</h2>
      {findings.length === 0 ? (
        <p className="small muted">
          {kind === "batch" ? "No PR differs from the others." : "No mismatches found between the PRs."}
        </p>
      ) : (
        <ul className="stack cross-findings">
          {findings.map((finding) => (
            <li key={finding.id} className="cross-finding">
              <div className="row wrap">
                <SeverityBadge severity={finding.severity} />
                <a
                  href={findingHref(finding.pr_id, finding.id)}
                  className="pr-link"
                  onClick={go(findingHref(finding.pr_id, finding.id))}
                >
                  {finding.title}
                </a>
              </div>
              <span className="xs muted mono">
                {finding.pr_label}
                {finding.path ? ` ${finding.path}:${String(finding.start_line ?? "")}` : ""}
                {finding.related
                  ? ` ↔ ${finding.related.repo}#${String(finding.related.number)} ${finding.related.path}:${String(finding.related.start_line)}`
                  : ""}
              </span>
              {finding.why_it_matters && (
                <div className="small sub">
                  <Markdown text={finding.why_it_matters} />
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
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

function Drafts({ feature, onChanged }: { feature: FeatureDetail; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [asked, setAsked] = useState(false);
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
  const total = feature.members.reduce((sum, m) => sum + m.drafts.length, 0);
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
        Edit and pick comments here. Each PR gets its own review on GitHub: preview and post it from the PR&apos;s page.
        Nothing is posted from here.
      </p>
      {asked && <p className="small sub">Drafting… the comments appear here as each PR is done.</p>}
      {error && <p className="error small">{error}</p>}
      {feature.members.map((member) => (
        <div key={member.id} className="stack feature-drafts-pr">
          <div className="row wrap">
            <h3 className="mono">
              {member.repo}#{member.number}
            </h3>
            <span className="xs muted">
              {member.drafts.filter((d) => d.state === "selected").length} of{" "}
              {member.drafts.filter((d) => d.state === "selected" || d.state === "draft").length} to post included
            </span>
            <a className="btn btn-sm" href={prHref(member, "review")} onClick={go(prHref(member, "review"))}>
              <Icon name="send" size="sm" />
              Preview and post
            </a>
          </div>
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
      ))}
    </section>
  );
}

function FindingsCard({ findings }: { findings: CrossFinding[] }) {
  // The serious ones are listed; low and nit ones wait behind a click, as on a PR's page.
  const main = findings.filter((f) => f.severity !== "low" && f.severity !== "nit");
  const minor = findings.filter((f) => f.severity === "low" || f.severity === "nit");
  const item = (finding: CrossFinding) => (
    <li key={finding.id} className="cross-finding">
      <div className="row wrap">
        <SeverityBadge severity={finding.severity} />
        <a href={findingHref(finding.pr_id, finding.id)} className="pr-link" onClick={go(findingHref(finding.pr_id, finding.id))}>
          {finding.title}
        </a>
      </div>
      <span className="xs muted mono">
        {finding.pr_label}
        {finding.path ? ` ${finding.path}${finding.start_line === null ? "" : `:${String(finding.start_line)}`}` : ""}
      </span>
    </li>
  );
  return (
    <section className="card card-pad stack" aria-labelledby="feature-findings">
      <h2 id="feature-findings">Findings in the PRs ({findings.length})</h2>
      {findings.length === 0 ? (
        <p className="small muted">No open findings in any PR.</p>
      ) : (
        <>
          {main.length > 0 && <ul className="stack cross-findings">{main.map(item)}</ul>}
          {minor.length > 0 && (
            <details>
              <summary className="small">
                <Icon name="chevron-right" size="sm" className="disclosure-icon" />
                {minor.length} low or nit finding{minor.length === 1 ? "" : "s"}
              </summary>
              <ul className="stack cross-findings">{minor.map(item)}</ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}

function switcherFeature(data: FeatureDetail): SwitcherFeature {
  return {
    id: data.id,
    label: data.label,
    kind: data.kind,
    members: data.members.map((m) => ({
      id: m.id,
      repo: m.repo,
      number: m.number,
      title: m.title,
      risk_score: m.risk_score,
      verdict: m.verdict,
      status: m.run?.status ?? null,
    })),
  };
}

export function FeaturePage({ featureId, version }: { featureId: number; version: number }) {
  const feature = useResource(() => featuresApi.get(featureId), `${String(featureId)}:${String(version)}`);
  const [error, setError] = useState<string | null>(null);
  const data = feature.data;
  if (feature.error) {
    return (
      <main className="page">
        <p className="notice notice-error">{feature.error}</p>
      </main>
    );
  }
  if (!data) {
    return (
      <>
        <SwitcherWhileLoading featureId={featureId} />
        <main className="page" aria-busy="true" />
      </>
    );
  }

  const analyse = (full: boolean): void => {
    setError(null);
    featuresApi.analyse(data.id, full).then(feature.reload, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  const { counts } = data;
  return (
    <>
      <FeatureSwitcher feature={switcherFeature(data)} current="feature" />
      <main className="page stack feature-page">
        <nav className="row small crumbs" aria-label="Breadcrumb">
          <a href="/" onClick={go("/")}>
            Pull requests
          </a>
          <span className="muted">/</span>
          <span>{data.kind === "batch" ? "Batch" : "Feature"}</span>
        </nav>
        <div className="row wrap page-head">
          <div className="stack page-title">
            <h1>{data.label}</h1>
            <p className="sub small">
              {relationText(data.relation)} · {counts.members} PRs · {counts.analysed} analysed
              {counts.running > 0 ? ` · ${String(counts.running)} running` : ""}
              {counts.needs_changes > 0 ? ` · ${String(counts.needs_changes)} need changes` : ""}
            </p>
          </div>
          <div className="row wrap">
            <RiskBadge score={data.risk_score} large />
            <VerdictBadge verdict={data.verdict} />
            <button
              type="button"
              className="btn"
              onClick={() => {
                analyse(false);
              }}
            >
              <Icon name="refresh" />
              Analyse again
            </button>
          </div>
        </div>
        {error && <p className="notice notice-error">{error}</p>}
        <div className="feature-layout">
          <div className="stack feature-main">
            <OverviewCard feature={data} onAsked={feature.reload} />
            <section className="stack" aria-labelledby="feature-prs">
              <h2 id="feature-prs">Pull requests</h2>
              <ul className="stack feature-members">
                {data.members.map((member) => (
                  <MemberRow key={member.id} member={member} onChanged={feature.reload} />
                ))}
              </ul>
              <AddMembers featureId={data.id} onAdded={feature.reload} />
            </section>
            <FindingsCard findings={data.findings} />
            <CrossFindings findings={data.cross_findings} kind={data.kind} />
            <Drafts feature={data} onChanged={feature.reload} />
          </div>
          <aside className="stack feature-side">
            <Details key={data.id} feature={data} onSaved={feature.reload} />
          </aside>
        </div>
      </main>
    </>
  );
}
