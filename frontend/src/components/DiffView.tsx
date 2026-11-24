import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api";
import { filePath } from "../lib/diff";
import { errorMessage, inView, SEVERITY_ORDER } from "../lib/format";
import { useResource } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import { probeableFile } from "../lib/probe";
import type { ChatContext, PrDetail, Severity, Side } from "../types";
import { SeverityBadge } from "./Badges";
import { DiffFileView, type DiffMode } from "./DiffFileView";
import { Icon } from "./Icon";

export interface DiffFocus {
  path: string;
  side: Side;
  /** null opens and scrolls to the file without picking a line. */
  line: number | null;
  nonce: number;
}

interface Props {
  detail: PrDetail;
  focus: DiffFocus | null;
  onChanged: () => void;
  onAsk?: (context: ChatContext) => void;
  /** Open the Probe tab at a file's functions. */
  onProbe?: (path: string) => void;
}

function scrollToFile(path: string): void {
  document.querySelector(`[data-path="${CSS.escape(path)}"]`)?.scrollIntoView({ block: "start" });
}

export function DiffView({ detail, focus, onChanged, onAsk, onProbe }: Props) {
  const prId = detail.pr.id;
  const snapshotId = detail.snapshot?.id ?? 0;
  // "" for all changes, a commit SHA, or "since:<sha>" for changes since an earlier head.
  const [shown, setShown] = useState("");
  const commit = shown && !shown.startsWith("since:") ? shown : null;
  const since = shown.startsWith("since:") ? shown.slice("since:".length) : null;
  const diff = useResource(() => api.getDiff(prId, commit, since), `${prId}:${snapshotId}:${shown || "all"}`);
  const head = detail.snapshot?.head_sha;
  const previous = detail.snapshot?.previous_head_sha ?? null;
  const reviewed = detail.pr.last_reviewed_sha;
  const sinceOptions = [
    previous && previous !== head ? { label: "Since the last analysis", sha: previous } : null,
    reviewed && reviewed !== head && reviewed !== previous ? { label: "Since your last review", sha: reviewed } : null,
  ].filter((o): o is { label: string; sha: string } => o !== null);
  const commits = useResource(() => api.getCommits(prId), `${prId}:${snapshotId}`);
  const [mode, setMode] = useState<DiffMode>("unified");
  // Viewed marks the user changed here, shown at once while the server catches up.
  const [viewedOverrides, setViewedOverrides] = useState<Map<string, boolean>>(new Map());
  const [current, setCurrent] = useState(0);
  const [error, setError] = useState<string | null>(null);
  // Findings dismissed from their line while on this tab: kept in place with Undo.
  const [dismissedHere, setDismissedHere] = useState<ReadonlySet<number>>(new Set());
  const onDismissedHere = useCallback((id: number, dismissed: boolean) => {
    setDismissedHere((all) => {
      const next = new Set(all);
      if (dismissed) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  const readOnly = shown !== "";

  const generated = detail.snapshot?.signals.generated ?? {};
  const walkthrough = detail.explanation?.walkthrough;
  const notes = useMemo(() => new Map((walkthrough ?? []).map((w) => [w.path, w.summary])), [walkthrough]);
  // Files in the explanation's reading order when there is one; diff order otherwise.
  const files = useMemo(() => {
    const list = diff.data?.files ?? [];
    const rank = new Map((walkthrough ?? []).map((w, index) => [w.path, index]));
    const at = (path: string): number => rank.get(path) ?? Number.MAX_SAFE_INTEGER;
    return [...list].sort((a, b) => at(filePath(a)) - at(filePath(b)));
  }, [diff.data, walkthrough]);
  const serverViewed = useMemo(() => new Set(diff.data?.viewed_paths ?? []), [diff.data]);
  const isViewed = (path: string): boolean => viewedOverrides.get(path) ?? serverViewed.has(path);
  const viewedCount = readOnly ? 0 : files.filter((f) => isViewed(filePath(f))).length;
  const shortlistCount = detail.findings.filter((f) => f.shortlisted && inView(f)).length;

  useEffect(() => {
    if (focus?.line !== null || !diff.data) return;
    scrollToFile(focus.path);
  }, [focus, diff.data]);

  // Per file: how many findings, and the most severe of them.
  const counts = useMemo(() => {
    const map = new Map<string, { count: number; worst: Severity }>();
    for (const f of detail.findings) {
      if (!f.path || !inView(f)) continue;
      const seen = map.get(f.path);
      const worst = seen && SEVERITY_ORDER.indexOf(seen.worst) < SEVERITY_ORDER.indexOf(f.severity) ? seen.worst : f.severity;
      map.set(f.path, { count: (seen?.count ?? 0) + 1, worst });
    }
    return map;
  }, [detail.findings]);

  const setViewed = (path: string, viewed: boolean): void => {
    setViewedOverrides(new Map(viewedOverrides).set(path, viewed));
    api.setViewed(prId, path, viewed).catch((err: unknown) => {
      setError(errorMessage(err));
      const reverted = new Map(viewedOverrides);
      reverted.delete(path);
      setViewedOverrides(reverted);
    });
  };

  const move = (step: number): void => {
    if (files.length === 0) return;
    const next = Math.min(files.length - 1, Math.max(0, current + step));
    setCurrent(next);
    const target = files[next];
    if (target) scrollToFile(filePath(target));
  };

  useKeys({
    j: () => {
      move(1);
    },
    k: () => {
      move(-1);
    },
    v: () => {
      const target = files[current];
      if (target && !readOnly) setViewed(filePath(target), !isViewed(filePath(target)));
    },
  });

  if (diff.error) return <p className="error">Could not load the diff: {diff.error}</p>;
  if (!diff.data) return <p className="muted">Loading diff…</p>;

  return (
    <div className="with-rail diff-view">
      <aside className="rail file-rail" aria-label="Changed files">
        <span className="btn-group" role="group" aria-label="Diff layout">
          <button type="button" className="btn" aria-pressed={mode === "unified"} onClick={() => { setMode("unified"); }}>
            Unified
          </button>
          <button type="button" className="btn" aria-pressed={mode === "split"} onClick={() => { setMode("split"); }}>
            Split
          </button>
        </span>
        {!readOnly && (
          <div className="stack viewed-progress">
            <div className="row xs sub">
              <span>
                {viewedCount} of {files.length} viewed
                {shortlistCount > 0 && ` · ${String(shortlistCount)} shortlisted`}
              </span>
              <span>{files.length > 0 ? Math.round((viewedCount / files.length) * 100) : 0}%</span>
            </div>
            <div className="progress">
              <span style={{ width: `${files.length > 0 ? (viewedCount / files.length) * 100 : 0}%` }} />
            </div>
          </div>
        )}
        <nav className="tree" aria-label="Files">
          {files.map((file, index) => {
            const path = filePath(file);
            const found = counts.get(path);
            const viewed = isViewed(path) && !readOnly;
            return (
              <a
                key={path}
                href={`#file-${encodeURIComponent(path)}`}
                aria-current={index === current ? "true" : undefined}
                className={`status-${file.status}`}
                onClick={(e) => {
                  e.preventDefault();
                  setCurrent(index);
                  scrollToFile(path);
                }}
              >
                {viewed ? <Icon name="check" size="sm" className="state-ok" /> : <Icon name="file" size="sm" className="muted" />}
                <span className={`mono grow tree-path${viewed ? " is-viewed" : ""}`}>
                  {viewed && <span className="sr-only">viewed: </span>}
                  {path}
                </span>
                {found && !readOnly && <SeverityBadge severity={found.worst} count={found.count} />}
                {path in generated && <span className="xs muted">generated</span>}
              </a>
            );
          })}
        </nav>
        <div className="stack xs muted rail-keys">
          <span>
            <kbd>j</kbd> <kbd>k</kbd> next / previous file
          </span>
          <span>
            <kbd>v</kbd> mark viewed
          </span>
          <span>
            <kbd>Shift</kbd> + click a line number to select a range
          </span>
        </div>
      </aside>
      <div className="stack rail-main diff-files">
        <div className="row wrap diff-toolbar">
          <label className="row small">
            Show
            <select
              className="select"
              aria-label="Commit"
              value={shown}
              onChange={(e) => {
                setShown(e.target.value);
                setCurrent(0);
              }}
            >
              <option value="">All changes</option>
              {sinceOptions.map((o) => (
                <option key={o.label} value={`since:${o.sha}`}>
                  {o.label} ({o.sha.slice(0, 7)})
                </option>
              ))}
              {(commits.data ?? []).map((c, index) => (
                <option key={c.sha} value={c.sha}>
                  {index + 1}. {c.sha.slice(0, 7)} {c.subject}
                </option>
              ))}
            </select>
          </label>
          {commit !== null && <span className="xs muted">One commit's changes. Switch to all changes to comment.</span>}
          {since !== null && (
            <span className="xs muted" data-testid="since-note">
              Only what changed in the PR since {since.slice(0, 7)}. Switch to all changes to comment.
            </span>
          )}
          {error && <span className="error small">{error}</span>}
          {commit === null && since === null && <span className="xs muted toolbar-end">Findings show under the line they point at</span>}
        </div>
        {files.map((file, index) => {
          const path = filePath(file);
          const focused = !readOnly && focus?.path === path;
          const focusLine = focused && focus.line !== null ? { side: focus.side, line: focus.line } : null;
          return (
            <div key={`${shown || "all"}:${path}:${focused ? focus.nonce : 0}`}>
              <DiffFileView
                current={index === current}
                prId={prId}
                file={file}
                mode={mode}
                findings={detail.findings.filter((f) => f.path === path)}
                dismissedHere={dismissedHere}
                onDismissedHere={onDismissedHere}
                threads={detail.threads.filter((t) => t.path === path)}
                drafts={detail.drafts.filter((d) => d.path === path)}
                generatedReason={generated[path] ?? null}
                note={readOnly ? "" : (notes.get(path) ?? "")}
                open={focused}
                {...(onAsk && !readOnly ? { onAsk } : {})}
                {...(onProbe && probeableFile(path) && file.status !== "deleted"
                  ? {
                      onProbe: () => {
                        onProbe(path);
                      },
                    }
                  : {})}
                {...(readOnly
                  ? { readOnly: true }
                  : {
                      viewed: isViewed(path),
                      onToggleViewed: (viewed: boolean) => {
                        setViewed(path, viewed);
                      },
                    })}
                focusLine={focusLine}
                onChanged={onChanged}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}
