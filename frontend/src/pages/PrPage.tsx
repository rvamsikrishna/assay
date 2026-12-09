import { lazy, Suspense, useEffect, useRef, useState, type RefObject } from "react";

import { api } from "../api";
import { Assessment } from "../components/Assessment";
import { ChatPanel } from "../components/ChatPanel";
import { RiskBadge, RunState, VerdictBadge } from "../components/Badges";
import { DiffView, type DiffFocus } from "../components/DiffView";
import { EstimatePrompt } from "../components/EstimatePrompt";
import { ExportButtons } from "../components/ExportButtons";
import { FeatureSwitcher, SwitcherWhileLoading } from "../components/FeatureSwitcher";
import { FocusNote } from "../components/FocusNote";
import { FollowUpPanel } from "../components/FollowUpPanel";
import { Icon } from "../components/Icon";
import { InlineText } from "../components/InlineText";
import { Markdown } from "../components/Markdown";
import { Overview } from "../components/Overview";
import { PriorityFields } from "../components/Priority";
import { ProbeTab, type ProbeFocus } from "../components/ProbeTab";
import { TagEditor } from "../components/Tags";
import { TokenBreakdown } from "../components/TokenBreakdown";
import { Related } from "../components/Related";
import { ReviewPanel } from "../components/ReviewPanel";
import { PausedNotice } from "../components/PausedNotice";
import { RunProgress } from "../components/RunProgress";
import { UpdateNotice } from "../components/UpdateNotice";
import { pageTitle, shownByDefault, verdictTone } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import { localToday } from "../lib/prList";
import { initialTab, parsePageParams, PR_TABS, rememberTab, type PageParams, type PrTab } from "../lib/workspace";
import type { ChatContext, Finding, ProbeRunView } from "../types";

// The diagram renderer is large and rarely needed: it loads when the tab is first opened.
const DiagramTab = lazy(async () => ({ default: (await import("../components/DiagramTab")).DiagramTab }));

type Tab = PrTab;

const CI_LABEL: Record<string, string> = {
  failure: "CI failing",
  pending: "CI running",
  success: "CI passing",
  unknown: "CI unknown",
};

/** True once the element has scrolled out of view, for the compact sticky bar. */
function useScrolledPast(): [RefObject<HTMLDivElement | null>, boolean] {
  const ref = useRef<HTMLDivElement>(null);
  const [past, setPast] = useState(false);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry) setPast(!entry.isIntersecting && entry.boundingClientRect.top < 0);
      },
      { rootMargin: "-48px 0px 0px 0px" },
    );
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, []);
  return [ref, past];
}

/**
 * What the link that opened the page asked for (a tab, a finding, a place in the diff),
 * dropped from the address so it applies once.
 */
function takePageParams(): PageParams {
  const params = parsePageParams(window.location.search);
  if (window.location.search) window.history.replaceState(window.history.state, "", window.location.pathname);
  return params;
}

export function PrPage({ prId, version }: { prId: number; version: number }) {
  const detail = useResource(() => api.getPr(prId), `${prId}:${version}`);
  // A severity badge on the list links here with ?severity=, the feature page with ?finding=,
  // ?path= or ?tab=; the switcher with the tab you left the PR on.
  const [params] = useState(takePageParams);
  const [tab, setTab] = useState<Tab>(() => initialTab(params));
  const [focus, setFocus] = useState<DiffFocus | null>(() => (params.focus ? { ...params.focus, nonce: Date.now() } : null));
  const [actionError, setActionError] = useState<string | null>(null);
  const [chatContext, setChatContext] = useState<ChatContext | null>(null);
  const [probeFocus, setProbeFocus] = useState<ProbeFocus | null>(null);
  // A recorded probe run being replayed: in the Probe tab, and on the diagram.
  const [probeReplay, setProbeReplay] = useState<{
    runId: number;
    step: number;
  } | null>(null);
  const [diagramReplay, setDiagramReplay] = useState<{
    run: ProbeRunView;
    step: number;
  } | null>(null);
  const [showKeys, setShowKeys] = useState(false);
  const [titleEnd, scrolledPast] = useScrolledPast();
  useEffect(() => {
    rememberTab(prId, tab);
  }, [prId, tab]);
  // The tab's title says when a run is going, so you can work elsewhere and see it finish.
  const loaded = detail.data;
  const titleText = loaded ? `${loaded.pr.repo}#${String(loaded.pr.number)} ${loaded.pr.title}` : null;
  const runStatus = loaded?.pr.run?.status;
  useEffect(() => {
    if (titleText === null) return;
    const before = document.title;
    document.title = pageTitle(titleText, runStatus);
    return () => {
      document.title = before;
    };
  }, [titleText, runStatus]);
  useKeys({
    ...Object.fromEntries(
      PR_TABS.map((name, index) => [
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

  if (detail.error && !detail.data) {
    return (
      <main className="page">
        <p className="notice notice-error">{detail.error}</p>
      </main>
    );
  }
  if (!detail.data) {
    return (
      <>
        <SwitcherWhileLoading prId={prId} />
        <main className="page" aria-busy="true">
          <span className="skeleton skeleton-title" />
          <p className="muted">Loading…</p>
        </main>
      </>
    );
  }
  const data = detail.data;
  const { pr } = data;
  const latest = pr.run;
  const working = latest?.status === "queued" || latest?.status === "running" || latest?.status === "paused";
  const openFindings = data.findings.filter(shownByDefault).length;
  const pendingDrafts = data.drafts.filter((d) => d.state !== "posted").length;
  const fileCount = data.snapshot?.paths.length ?? pr.changed_files;
  const verdict = data.done_run?.verdict ?? null;
  const hasNotices =
    pr.update !== null ||
    Boolean(pr.check_error) ||
    latest?.status === "failed" ||
    latest?.status === "waiting" ||
    latest?.status === "paused" ||
    latest?.status === "cancelled" ||
    Boolean(data.done_run?.cap_reached);

  const openInDiff = (location: Omit<DiffFocus, "nonce">): void => {
    setFocus({ ...location, nonce: Date.now() });
    setTab("changes");
  };
  const showInDiff = (finding: Finding): void => {
    if (finding.path && finding.end_line !== null) {
      openInDiff({ path: finding.path, side: finding.side ?? "RIGHT", line: finding.end_line });
    }
  };
  const probe = (path: string): void => {
    setProbeFocus({ path, nonce: Date.now() });
    setTab("probe");
  };
  const ask = (context: ChatContext): void => {
    setChatContext(context);
    setTab("chat");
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

  const tabs: [Tab, string, number | null][] = [
    ["overview", "Overview", null],
    ["assessment", "Assessment", openFindings],
    ["changes", "Changes", fileCount],
    ["chat", "Chat", null],
    ["review", "Review", pendingDrafts],
    ["follow-up", "Follow-up", data.follow_up.counts?.remaining ?? null],
    ["diagram", "Diagram", null],
    ["probe", "Probe", null],
  ];

  return (
    <>
      {pr.feature && data.feature_members.length > 0 && (
        <FeatureSwitcher
          feature={{ id: pr.feature.id, label: pr.feature.label, kind: pr.feature.kind, members: data.feature_members }}
          current={prId}
        />
      )}
      <section className="pr-head">
        <div className="pr-head-inner">
          <nav className="row wrap small crumbs" aria-label="Breadcrumb">
            <a
              href="/"
              onClick={(e) => {
                e.preventDefault();
                navigate("/");
              }}
            >
              Pull requests
            </a>
            <span className="muted">/</span>
            <a className="row mono crumb-pr" href={pr.url} target="_blank" rel="noopener noreferrer">
              {pr.repo}#{pr.number}
              <Icon name="external" size="sm" />
            </a>
            {pr.feature && (
              <>
                <span className="muted">·</span>
                <a
                  className="row crumb-feature"
                  href={`/features/${pr.feature.id}`}
                  onClick={(e) => {
                    e.preventDefault();
                    if (pr.feature) navigate(`/features/${pr.feature.id}`);
                  }}
                >
                  <span className="tag tag-feature">{pr.feature.kind === "batch" ? "Batch" : "Feature"}</span>
                  {pr.feature.label} ({pr.feature.member_count} PRs)
                </a>
              </>
            )}
            <a
              className="crumb-end"
              href={`/repos/${data.repo_id}`}
              onClick={(e) => {
                e.preventDefault();
                navigate(`/repos/${data.repo_id}`);
              }}
            >
              Repository instructions and notes
            </a>
          </nav>
          <div className="pr-title-row">
            <div className="stack pr-title-main">
              <h1 className="pr-title">{pr.title || "(not fetched yet)"}</h1>
              <div className="row wrap small sub pr-meta">
                {pr.author && <span>{pr.author}</span>}
                {pr.head_ref && (
                  <span className="mono xs branch">
                    {pr.head_ref} → {pr.base_ref}
                  </span>
                )}
                <span>
                  <span className="mono state-ok">+{pr.additions}</span>{" "}
                  <span className="mono state-error">−{pr.deletions}</span> in {pr.changed_files} file
                  {pr.changed_files === 1 ? "" : "s"}
                </span>
                {pr.ci_status && pr.ci_status !== "none" && (
                  <span
                    className={`row ci-status ${pr.ci_status === "failure" ? "state-error" : pr.ci_status === "success" ? "state-ok" : "state-warn"}`}
                  >
                    <Icon name={pr.ci_status === "failure" ? "x-circle" : pr.ci_status === "success" ? "check" : "info"} size="sm" />
                    {CI_LABEL[pr.ci_status] ?? `CI ${pr.ci_status}`}
                  </span>
                )}
                <RunState status={latest?.status} stage={latest?.stage} stages={latest?.stages} progress={latest?.progress} job={pr.job} />
              </div>
              {pr.body && (
                <details className="pr-body">
                  <summary className="row small">
                    <Icon name="chevron-right" size="sm" className="disclosure-icon" />
                    Description
                  </summary>
                  <div className="card card-pad">
                    <Markdown text={pr.body} />
                  </div>
                </details>
              )}
              <FocusNote key={pr.id} pr={pr} onChanged={detail.reload} />
              {/* Set once in a while, so they wait behind one click and the findings start higher. */}
              <details className="pr-more">
                <summary className="row small">
                  <Icon name="chevron-right" size="sm" className="disclosure-icon" />
                  Priority, tags, export and cost
                </summary>
                <div className="stack pr-more-body">
                  <PriorityFields pr={pr} today={localToday()} onChanged={detail.reload} />
                  <TagEditor pr={pr} onChanged={detail.reload} />
                  <div className="row wrap">
                    <ExportButtons prId={prId} />
                    {data.done_run && (
                      <span className="mono xs muted">This run: ${data.done_run.cost_usd.toFixed(3)}</span>
                    )}
                    {data.done_run && data.token_usage && <TokenBreakdown usage={data.token_usage} />}
                  </div>
                </div>
              </details>
              <div className="row wrap pr-actions">
                <span className="btn-group">
                  <button type="button" className="btn" onClick={() => void reanalyse()} disabled={working}>
                    <Icon name="refresh" />
                    {latest?.status === "paused" ? "Paused" : working ? "Analysing…" : "Re-analyse"}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => void reanalyse(true)}
                    disabled={working}
                    title="Review every file again, not only what changed since the last analysis"
                  >
                    Full re-analysis
                  </button>
                </span>
                <button
                  type="button"
                  className="btn"
                  onClick={() => void checkNow()}
                  title={pr.checked_at ? `Last checked ${new Date(pr.checked_at).toLocaleString()}` : "Not checked yet"}
                >
                  <Icon name="commit" />
                  Check for new commits
                </button>
                {actionError && <span className="error small">{actionError}</span>}
              </div>
            </div>
            <div className={`card verdict-panel tone-${verdictTone(verdict)}`}>
              <RiskBadge score={pr.risk_score} large />
              <div className="row wrap">
                <VerdictBadge verdict={verdict} />
                {data.done_run?.verdict_reason && (
                  <span className="small verdict-reason">
                    <InlineText text={data.done_run.verdict_reason} />
                  </span>
                )}
              </div>
              {data.risk.length > 0 && (
                <ul className="row wrap xs sub risk-parts" aria-label="Risk ranking">
                  {data.risk.map((part) => (
                    <li key={part.reason}>
                      {part.reason} <b className="mono">+{part.points}</b>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
          <div ref={titleEnd} />
        </div>
      </section>
      {/* Outside the header, so it stays pinned while the page scrolls. */}
      <div className={`pr-tabbar${scrolledPast ? " is-stuck" : ""}`}>
        <div className="pr-tabbar-inner">
          <div className="row pr-tabbar-title" aria-hidden={!scrolledPast}>
            <b>{pr.title || `${pr.repo}#${pr.number}`}</b>
            <RiskBadge score={pr.risk_score} />
            <VerdictBadge verdict={verdict} />
          </div>
          <div className="tabs" role="tablist">
            {tabs.map(([key, label, count]) => (
              <button
                key={key}
                type="button"
                role="tab"
                className="tab"
                aria-selected={tab === key}
                onClick={() => {
                  setTab(key);
                }}
              >
                {label}
                {count !== null && count > 0 && <span className="count">{count}</span>}
              </button>
            ))}
          </div>
        </div>
      </div>

      <main className="pr-main">
        {hasNotices && (
          <div className="stack pr-notices">
            {pr.update && <UpdateNotice update={pr.update} working={working} onReanalyse={() => void reanalyse()} />}
            {pr.check_error && (
              <p className="notice notice-warn" role="status">
                <Icon name="triangle" />
                <span>
                  <b>Could not check for new commits:</b> {pr.check_error}
                </span>
              </p>
            )}
            {latest?.status === "failed" && (
              <div className="notice notice-error">
                <Icon name="x-circle" />
                <div className="stack">
                  <b>Last run failed: {latest.error}</b>
                  <div className="row">
                    <button type="button" className="btn btn-sm" onClick={() => void reanalyse()}>
                      Retry
                    </button>
                  </div>
                </div>
              </div>
            )}
            {latest?.status === "waiting" && <EstimatePrompt prId={prId} run={latest} onDecided={detail.reload} />}
            {latest?.status === "paused" && (
              <PausedNotice prId={prId} runId={latest.id} until={latest.paused?.until ?? ""} onCancelled={detail.reload} />
            )}
            {latest?.status === "cancelled" && <p className="notice notice-info">{latest.error}</p>}
            {data.done_run?.cap_reached && (
              <p className="notice notice-warn" data-testid="cap-reached">
                <Icon name="triangle" />
                <span>
                  This analysis reached its spending cap of ${(data.done_run.cost_cap ?? 0).toFixed(2)}: checks that had
                  not started were skipped and are shown as not checked.
                </span>
              </p>
            )}
          </div>
        )}

        {showKeys && (
          <div className="card key-help" role="dialog" aria-label="Keyboard shortcuts">
            <b>Keyboard</b>
            <ul>
              <li>
                <kbd>1</kbd>–<kbd>8</kbd> Overview, Assessment, Changes, Chat, Review, Follow-up, Diagram, Probe
              </li>
              <li>
                <kbd>n</kbd> / <kbd>p</kbd> next / previous finding, <kbd>o</kbd> open it in the diff (Assessment)
              </li>
              <li>
                <kbd>j</kbd> / <kbd>k</kbd> next / previous file, <kbd>v</kbd> mark viewed (Changes)
              </li>
              <li>
                <kbd>Ctrl</kbd>+<kbd>Enter</kbd> send a chat question
              </li>
              {data.feature_members.length > 0 && (
                <li>
                  <kbd>[</kbd> / <kbd>]</kbd> previous / next page of the {pr.feature?.kind === "batch" ? "batch" : "feature"}
                </li>
              )}
              <li>
                <kbd>?</kbd> show or hide this, <kbd>Esc</kbd> close
              </li>
            </ul>
          </div>
        )}
        {tab === "overview" && (
          <Overview
            detail={data}
            onOpenFile={(path) => {
              openInDiff({ path, side: "RIGHT", line: null });
            }}
            related={<Related prId={prId} repo={pr.repo} version={version} />}
          />
        )}
        {latest && working && <RunProgress run={latest} agents={data.live_agents ?? []} />}
        {latest && (latest.status === "done" || latest.status === "failed") && tab === "assessment" && (
          <RunProgress run={latest} agents={data.live_agents ?? []} />
        )}
        {tab === "assessment" && (
          <Assessment
            detail={data}
            onChanged={detail.reload}
            onShowInDiff={showInDiff}
            jumpTo={params.severity}
            jumpToFinding={params.finding}
          />
        )}
        {tab === "changes" &&
          (data.snapshot ? (
            <DiffView detail={data} focus={focus} onChanged={detail.reload} onAsk={ask} onProbe={probe} />
          ) : (
            <p className="muted">The diff appears once the PR has been fetched.</p>
          ))}
        {tab === "diagram" && (
          <Suspense fallback={<p className="muted">Loading the diagram…</p>}>
            <DiagramTab
              diagram={data.diagram}
              onOpen={(location, side) => {
                openInDiff({ path: location.path, side, line: location.start_line });
              }}
              onAsk={(location) => {
                ask({ path: location.path, side: "RIGHT", start_line: location.start_line, end_line: location.end_line });
              }}
              {...(diagramReplay
                ? {
                    replay: {
                      run: diagramReplay.run,
                      step: diagramReplay.step,
                      onStep: (step: number) => {
                        setDiagramReplay({ ...diagramReplay, step });
                      },
                      onBack: () => {
                        setProbeReplay({ runId: diagramReplay.run.id, step: diagramReplay.step });
                        setDiagramReplay(null);
                        setTab("probe");
                      },
                      onClose: () => {
                        setDiagramReplay(null);
                      },
                    },
                  }
                : {})}
            />
          </Suspense>
        )}
        {tab === "probe" && (
          <ProbeTab
            prId={prId}
            repoName={pr.repo}
            version={version}
            focus={probeFocus}
            replay={probeReplay}
            onReplay={setProbeReplay}
            onDiagram={(run, step) => {
              setDiagramReplay({ run, step });
              setTab("diagram");
            }}
          />
        )}
        {tab === "chat" && (
          <ChatPanel
            prId={prId}
            repoId={data.repo_id}
            repoName={pr.repo}
            version={version}
            diffPaths={new Set(data.snapshot?.paths ?? [])}
            findingCount={openFindings}
            context={chatContext}
            onClearContext={() => {
              setChatContext(null);
            }}
            onOpenCitation={(citation) => {
              openInDiff({ path: citation.path, side: citation.side, line: citation.start });
            }}
          />
        )}
        {tab === "review" && <ReviewPanel detail={data} onChanged={detail.reload} />}
        {tab === "follow-up" && (
          <FollowUpPanel
            detail={data}
            onChanged={detail.reload}
            onOpenReview={() => {
              setTab("review");
            }}
          />
        )}
      </main>
    </>
  );
}
