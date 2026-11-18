import { useEffect, useMemo, useState } from "react";

import { api } from "../api";
import { filePath } from "../lib/diff";
import { useResource } from "../lib/hooks";
import type { ChatContext, PrDetail, Side } from "../types";
import { DiffFileView, type DiffMode } from "./DiffFileView";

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
}

export function DiffView({ detail, focus, onChanged, onAsk }: Props) {
  const prId = detail.pr.id;
  const snapshotId = detail.snapshot?.id ?? 0;
  const diff = useResource(() => api.getDiff(prId), `${prId}:${snapshotId}`);
  const [mode, setMode] = useState<DiffMode>("unified");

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

  useEffect(() => {
    if (focus?.line !== null || !diff.data) return;
    document.querySelector(`[data-path="${CSS.escape(focus.path)}"]`)?.scrollIntoView({ block: "start" });
  }, [focus, diff.data]);
  const counts = useMemo(() => {
    const map = new Map<string, number>();
    for (const f of detail.findings) {
      if (f.path && f.state !== "dismissed") map.set(f.path, (map.get(f.path) ?? 0) + 1);
    }
    return map;
  }, [detail.findings]);

  if (diff.error) return <p className="error">Could not load the diff: {diff.error}</p>;
  if (!diff.data) return <p className="muted">Loading diff…</p>;

  return (
    <div className="diff-view">
      <aside className="file-tree" aria-label="Changed files">
        <div className="mode-toggle" role="group" aria-label="Diff layout">
          <button type="button" aria-pressed={mode === "unified"} onClick={() => { setMode("unified"); }}>
            Unified
          </button>
          <button type="button" aria-pressed={mode === "split"} onClick={() => { setMode("split"); }}>
            Split
          </button>
        </div>
        <ul>
          {files.map((file) => {
            const path = filePath(file);
            const count = counts.get(path) ?? 0;
            return (
              <li key={path}>
                <a
                  href={`#file-${encodeURIComponent(path)}`}
                  className={`tree-item status-${file.status}`}
                  onClick={(e) => {
                    e.preventDefault();
                    document.querySelector(`[data-path="${CSS.escape(path)}"]`)?.scrollIntoView({ block: "start" });
                  }}
                >
                  <span className="mono">{path}</span>
                  {count > 0 && <span className="badge">{count}</span>}
                  {path in generated && <span className="muted small"> (generated)</span>}
                </a>
              </li>
            );
          })}
        </ul>
      </aside>
      <div className="diff-files">
        {files.map((file) => {
          const path = filePath(file);
          const focused = focus?.path === path;
          const focusLine = focused && focus.line !== null ? { side: focus.side, line: focus.line } : null;
          return (
            <DiffFileView
              key={`${path}:${focus?.path === path ? focus.nonce : 0}`}
              prId={prId}
              file={file}
              mode={mode}
              findings={detail.findings.filter((f) => f.path === path)}
              threads={detail.threads.filter((t) => t.path === path)}
              drafts={detail.drafts.filter((d) => d.path === path)}
              generatedReason={generated[path] ?? null}
              note={notes.get(path) ?? ""}
              open={focused}
              {...(onAsk ? { onAsk } : {})}
              focusLine={focusLine}
              onChanged={onChanged}
            />
          );
        })}
      </div>
    </div>
  );
}
