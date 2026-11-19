import { lazy, Suspense, useState } from "react";

import { api } from "../api";
import { Assessment } from "../components/Assessment";
import { ChatPanel } from "../components/ChatPanel";
import { RiskBadge, RunState, VerdictBadge } from "../components/Badges";
import { DiffView, type DiffFocus } from "../components/DiffView";
import { EstimatePrompt } from "../components/EstimatePrompt";
import { ExportButtons } from "../components/ExportButtons";
import { Markdown } from "../components/Markdown";
import { Overview } from "../components/Overview";
import { Related } from "../components/Related";
import { ReviewPanel } from "../components/ReviewPanel";
import { UpdateNotice } from "../components/UpdateNotice";
import { inView } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import type { ChatContext, Finding } from "../types";

// The diagram renderer is large and rarely needed: it loads when the tab is first opened.
const DiagramTab = lazy(async () => ({ default: (await import("../components/DiagramTab")).DiagramTab }));

type Tab = "overview" | "assessment" | "changes" | "chat" | "review" | "diagram";
const TAB_ORDER: Tab[] = ["overview", "assessment", "changes", "chat", "review", "diagram"];

export function PrPage({ prId, version }: { prId: number; version: number }) {
  const detail = useResource(() => api.getPr(prId), `${prId}:${version}`);
  const [tab, setTab] = useState<Tab>("overview");
  const [focus, setFocus] = useState<DiffFocus | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [chatContext, setChatContext] = useState<ChatContext | null>(null);
  const [showKeys, setShowKeys] = useState(false);
  useKeys({
    ...Object.fromEntries(
      TAB_ORDER.map((name, index) => [
        String(index + 1),
        () => {
          setTab(name);
        },
      ]),
    ),
    "?": () => {
      setShowKeys((shown) => !shown);
    },
    Escape: () => {
      setShowKeys(false);
    },
  });

  if (detail.error && !detail.data) return <main className="page"><p className="error">{detail.error}</p></main>;
  if (!detail.data) return <main className="page"><p className="muted">Loading…</p></main>;
  const data = detail.data;
  const { pr } = data;
  const latest = pr.run;
  const working = latest?.status === "queued" || latest?.status === "running";
  const openFindings = data.findings.filter(inView).length;
  const pendingDrafts = data.drafts.filter((d) => d.state !== "posted").length;

  const showInDiff = (finding: Finding): void => {
    if (finding.path && finding.end_line !== null) {
      setFocus({ path: finding.path, side: finding.side ?? "RIGHT", line: finding.end_line, nonce: Date.now() });
      setTab("changes");
    }
  };

  const checkNow = async (): Promise<void> => {
    setActionError(null);
    try {
      await api.checkPr(prId);
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const reanalyse = async (full = false): Promise<void> => {
    setActionError(null);
    try {
      await api.analyse(prId, full);
      detail.reload();
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <main className="page pr-page">
      <nav className="crumbs">
        <a
          href="/"
          onClick={(e) => {
            e.preventDefault();
            navigate("/");
          }}
        >
          ← All pull requests
        </a>
      </nav>
      <header className="pr-header">
        <h2>
          {pr.title || "(not fetched yet)"}{" "}
          <a className="mono small" href={pr.url} target="_blank" rel="noopener noreferrer">
            {pr.repo}#{pr.number}
          </a>
        </h2>
        <a
          className="small"
          href={`/repos/${data.repo_id}`}
          onClick={(e) => {
            e.preventDefault();
            navigate(`/repos/${data.repo_id}`);
          }}
        >
          Repository instructions and notes
        </a>
        <div className="pr-meta small">
          {pr.author && <span>by {pr.author}</span>}
          {pr.head_ref && (
            <span className="mono">
              {pr.head_ref} → {pr.base_ref}
            </span>
          )}
          <span>
            <span className="add">+{pr.additions}</span> <span className="del">-{pr.deletions}</span> in {pr.changed_files} files
          </span>
          {pr.ci_status && <span>CI: {pr.ci_status}</span>}
          <RunState status={latest?.status} stage={latest?.stage} job={pr.job} />
          {data.done_run && <span className="muted">cost ${data.done_run.cost_usd.toFixed(3)}</span>}
        </div>
        <div className="verdict-line">
          <RiskBadge score={pr.risk_score} />
          <VerdictBadge verdict={data.done_run?.verdict ?? null} />
          {data.done_run?.verdict_reason && <span className="verdict-reason">{data.done_run.verdict_reason}</span>}
        </div>
        {data.risk.length > 0 && (
          <ul className="risk-parts" aria-label="Risk ranking">
            {data.risk.map((part) => (
              <li key={part.reason}>
                {part.reason} (+{part.points})
              </li>
            ))}
          </ul>
        )}
        {pr.update && <UpdateNotice update={pr.update} working={working} onReanalyse={() => void reanalyse()} />}
        {pr.check_error && (
          <p className="warn small" role="status">
            Could not check for new commits: {pr.check_error}
          </p>
        )}
        {latest?.status === "failed" && <p className="error">Last run failed: {latest.error}</p>}
        {latest?.status === "waiting" && <EstimatePrompt prId={prId} run={latest} onDecided={detail.reload} />}
        {latest?.status === "cancelled" && <p className="muted small">{latest.error}</p>}
        {data.done_run?.cap_reached && (
          <p className="warn small" data-testid="cap-reached">
            This analysis reached its spending cap of ${(data.done_run.cost_cap ?? 0).toFixed(2)}: checks that had not
            started were skipped and are shown as not checked.
          </p>
        )}
        <div className="actions">
          <button type="button" onClick={() => void reanalyse()} disabled={working}>
            {working ? "Analysing…" : "Re-analyse"}
          </button>
          <button
            type="button"
            onClick={() => void reanalyse(true)}
            disabled={working}
            title="Review every file again, not only what changed since the last analysis"
          >
            Full re-analysis
          </button>
          <button
            type="button"
            onClick={() => void checkNow()}
            title={pr.checked_at ? `Last checked ${new Date(pr.checked_at).toLocaleString()}` : "Not checked yet"}
          >
            Check for new commits
          </button>
          <ExportButtons prId={prId} />
          {actionError && <span className="error">{actionError}</span>}
        </div>
        {pr.body && (
          <details className="pr-body">
            <summary>Description</summary>
            <Markdown text={pr.body} />
          </details>
        )}
      </header>

      <div className="tabs" role="tablist">
        {(
          [
            ["overview", "Overview"],
            ["assessment", `Assessment (${openFindings})`],
            ["changes", "Changes"],
            ["chat", "Chat"],
            ["review", `Review (${pendingDrafts})`],
            ["diagram", "Diagram"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            className={tab === key ? "active" : ""}
            onClick={() => {
              setTab(key);
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {showKeys && (
        <div className="key-help" role="dialog" aria-label="Keyboard shortcuts">
          <strong>Keyboard</strong>
          <ul>
            <li>
              <kbd>1</kbd>–<kbd>5</kbd> Overview, Assessment, Changes, Chat, Review
            </li>
            <li>
              <kbd>j</kbd> / <kbd>k</kbd> next / previous file (Changes)
            </li>
            <li>
              <kbd>v</kbd> mark the current file viewed (Changes)
            </li>
            <li>
              <kbd>Ctrl</kbd>+<kbd>Enter</kbd> send a chat question
            </li>
            <li>
              <kbd>?</kbd> show or hide this, <kbd>Esc</kbd> close
            </li>
          </ul>
        </div>
      )}
      {tab === "overview" && (
        <>
          <Overview
            detail={data}
            onOpenFile={(path) => {
              setFocus({ path, side: "RIGHT", line: null, nonce: Date.now() });
              setTab("changes");
            }}
          />
          <Related prId={prId} repo={pr.repo} version={version} />
        </>
      )}
      {tab === "assessment" && <Assessment detail={data} onChanged={detail.reload} onShowInDiff={showInDiff} />}
      {tab === "changes" &&
        (data.snapshot ? (
          <DiffView
            detail={data}
            focus={focus}
            onChanged={detail.reload}
            onAsk={(context) => {
              setChatContext(context);
              setTab("chat");
            }}
          />
        ) : (
          <p className="muted">The diff appears once the PR has been fetched.</p>
        ))}
      {tab === "diagram" && (
        <Suspense fallback={<p className="muted">Loading the diagram…</p>}>
          <DiagramTab
            diagram={data.diagram}
            onOpen={(location, side) => {
              setFocus({ path: location.path, side, line: location.start_line, nonce: Date.now() });
              setTab("changes");
            }}
          />
        </Suspense>
      )}
      {tab === "chat" && (
        <ChatPanel
          prId={prId}
          repoId={data.repo_id}
          repoName={pr.repo}
          version={version}
          diffPaths={new Set(data.snapshot?.paths ?? [])}
          context={chatContext}
          onClearContext={() => {
            setChatContext(null);
          }}
          onOpenCitation={(citation) => {
            setFocus({ path: citation.path, side: citation.side, line: citation.start, nonce: Date.now() });
            setTab("changes");
          }}
        />
      )}
      {tab === "review" && <ReviewPanel detail={data} onChanged={detail.reload} />}
    </main>
  );
}
