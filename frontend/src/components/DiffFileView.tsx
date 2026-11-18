import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react";

import { api } from "../api";
import { expandGap, filePath, gaps, gapSize, hunkRows, inOneHunk, rowSide, toSplit, type Gap, type LineRow } from "../lib/diff";
import { HEADINGS, isSetAside } from "../lib/format";
import { highlightLines, languageForPath, type Token } from "../lib/highlight";
import type { ChatContext, DiffFileData, DiffHunk, Draft, Finding, Side, Thread } from "../types";
import { FindingCard } from "./FindingCard";
import { Markdown } from "./Markdown";

export type DiffMode = "unified" | "split";

interface Selection {
  side: Side;
  start: number;
  end: number;
}

interface Props {
  prId: number;
  file: DiffFileData;
  mode: DiffMode;
  findings: Finding[];
  threads: Thread[];
  drafts: Draft[];
  generatedReason: string | null;
  /** One-line summary from the explanation, shown in the file header. */
  note: string;
  /** Start expanded even if the file would be collapsed by default. */
  open: boolean;
  focusLine: { side: Side; line: number } | null;
  onChanged: () => void;
  /** Send the selected lines to the chat. */
  onAsk?: (context: ChatContext) => void;
  /** Viewed state, and how to change it; absent where marking makes no sense. */
  viewed?: boolean;
  onToggleViewed?: (viewed: boolean) => void;
  /** A single commit's diff: its line numbers are not the PR's, so nothing is commentable. */
  readOnly?: boolean;
}

type Contents = Partial<Record<Side, string[] | null>>;

function anchorId(path: string, side: Side, line: number): string {
  return `L-${side}-${line}-${path}`;
}

function attachKey(side: Side, line: number): string {
  return `${side}:${line}`;
}

/** Where an inline item sits: removed lines on the left, everything else on the right. */
function rowKeys(row: LineRow): string[] {
  const keys: string[] = [];
  if (row.kind !== "del" && row.newNo !== null) keys.push(attachKey("RIGHT", row.newNo));
  if (row.kind !== "add" && row.oldNo !== null) keys.push(attachKey("LEFT", row.oldNo));
  return keys;
}

function Code({ tokens, text }: { tokens: Token[] | undefined; text: string }) {
  if (tokens === undefined) return <>{text}</>;
  return (
    <>
      {tokens.map((token, index) =>
        token.className ? (
          <span key={index} className={token.className}>
            {token.text}
          </span>
        ) : (
          <Fragment key={index}>{token.text}</Fragment>
        ),
      )}
    </>
  );
}

export function DiffFileView({
  prId,
  file,
  mode,
  findings,
  threads,
  drafts,
  generatedReason,
  note,
  open,
  focusLine,
  onChanged,
  onAsk,
  viewed = false,
  onToggleViewed,
  readOnly = false,
}: Props) {
  const path = filePath(file);
  const tooBig = file.additions + file.deletions > 1500;
  // DiffView remounts this component when asked to focus a line, so the initial state decides.
  const [collapsed, setCollapsed] = useState(
    !open && focusLine === null && (file.binary || generatedReason !== null || tooBig || viewed),
  );
  // Mechanical hunks (whitespace-only, moved code) start folded; these are the unfolded ones.
  const [shownMechanical, setShownMechanical] = useState<Set<number>>(new Set());
  const [contents, setContents] = useState<Contents>({});
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [selection, setSelection] = useState<Selection | null>(null);
  const [draftText, setDraftText] = useState("");
  const [draftHeading, setDraftHeading] = useState("");
  const [saveError, setSaveError] = useState<string | null>(null);
  const language = languageForPath(path);

  useEffect(() => {
    if (collapsed || file.binary) return;
    let cancelled = false;
    const load = async (side: Side, filePathOnSide: string | null): Promise<void> => {
      if (filePathOnSide === null) {
        setContents((c) => ({ ...c, [side]: null }));
        return;
      }
      try {
        const content = await api.getFile(prId, filePathOnSide, side);
        if (!cancelled) setContents((c) => ({ ...c, [side]: content.binary ? null : content.lines }));
      } catch {
        if (!cancelled) setContents((c) => ({ ...c, [side]: null }));
      }
    };
    void load("RIGHT", file.status === "deleted" ? null : file.new_path);
    void load("LEFT", file.status === "added" ? null : file.old_path);
    return () => {
      cancelled = true;
    };
  }, [collapsed, file, prId]);

  useEffect(() => {
    if (focusLine === null || collapsed) return;
    // A line outside the diff has no row: fall back to the file itself.
    const element =
      document.getElementById(anchorId(path, focusLine.side, focusLine.line)) ??
      document.querySelector(`[data-path="${CSS.escape(path)}"]`);
    element?.scrollIntoView({ block: "center" });
  }, [focusLine, collapsed, path, contents]);

  const tokens = useMemo(() => {
    const right = contents.RIGHT ? highlightLines(contents.RIGHT, language) : null;
    const left = contents.LEFT ? highlightLines(contents.LEFT, language) : null;
    return { RIGHT: right, LEFT: left };
  }, [contents, language]);

  const tokensFor = (row: LineRow): Token[] | undefined => {
    const side: Side = row.kind === "del" ? "LEFT" : "RIGHT";
    const number = side === "LEFT" ? row.oldNo : row.newNo;
    const table = tokens[side];
    if (table && number !== null) return table[number - 1];
    return undefined;
  };

  const items = useMemo(() => {
    const map = new Map<string, ReactNode[]>();
    const add = (side: Side | null, line: number | null, node: ReactNode): void => {
      if (line === null) return;
      const key = attachKey(side ?? "RIGHT", line);
      map.set(key, [...(map.get(key) ?? []), node]);
    };
    for (const f of findings) {
      if (f.in_diff && !isSetAside(f)) {
        add(f.side, f.end_line, <FindingCard key={`f${f.id}`} finding={f} onChanged={onChanged} compact />);
      }
    }
    for (const t of threads) {
      add(
        t.side,
        t.line,
        <div key={`t${t.id}`} className="thread">
          <div className="thread-head">
            <strong>{t.author}</strong> commented on GitHub{" "}
            {t.html_url && (
              <a href={t.html_url} target="_blank" rel="noopener noreferrer">
                view
              </a>
            )}
          </div>
          <Markdown text={t.body} />
        </div>,
      );
    }
    for (const d of drafts) {
      if (d.state === "discarded" || d.start_line === null) continue;
      add(
        d.side,
        d.end_line,
        <div key={`d${d.id}`} className={`draft-inline state-${d.state}`}>
          <div className="thread-head">
            <strong>Your {d.state === "posted" ? "posted comment" : "draft"}</strong>
            {d.state === "selected" && " (selected for posting)"}
          </div>
          <Markdown text={d.body} />
        </div>,
      );
    }
    return map;
  }, [findings, threads, drafts, onChanged]);

  const gapList = useMemo(() => gaps(file, contents.RIGHT ? contents.RIGHT.length : null), [file, contents.RIGHT]);

  const selectRow = (row: LineRow, extend: boolean): void => {
    if (row.expanded || readOnly) return;
    const side = rowSide(row);
    const number = side === "LEFT" ? row.oldNo : row.newNo;
    if (number === null) return;
    setSaveError(null);
    if (extend && selection?.side === side) {
      setSelection({ side, start: Math.min(selection.start, number), end: Math.max(selection.end, number) });
    } else {
      setSelection({ side, start: number, end: number });
    }
  };

  const isSelected = (row: LineRow): boolean => {
    if (selection === null || row.expanded) return false;
    const number = selection.side === "LEFT" ? row.oldNo : row.newNo;
    if (number === null) return false;
    if (selection.side === "LEFT" && row.kind === "add") return false;
    if (selection.side === "RIGHT" && row.kind === "del") return false;
    return number >= selection.start && number <= selection.end;
  };

  const saveDraft = async (): Promise<void> => {
    if (selection === null || !draftText.trim()) return;
    if (!inOneHunk(file, selection.side, selection.start, selection.end)) {
      setSaveError("A comment must cover lines inside one hunk.");
      return;
    }
    try {
      await api.addDraft(prId, {
        path,
        side: selection.side,
        start_line: selection.start,
        end_line: selection.end,
        body: draftText,
        ...(draftHeading ? { category: draftHeading } : {}),
      });
      setSelection(null);
      setDraftText("");
      setDraftHeading("");
      onChanged();
    } catch (err: unknown) {
      setSaveError(err instanceof Error ? err.message : String(err));
    }
  };

  const composer = (
    <div className="composer">
      <div className="muted small">
        Comment on {selection?.side === "LEFT" ? "old" : "new"} line
        {selection && selection.start !== selection.end ? `s ${selection.start}-${selection.end}` : ` ${selection?.start ?? ""}`}
      </div>
      <textarea
        aria-label="New comment"
        value={draftText}
        rows={3}
        onChange={(e) => {
          setDraftText(e.target.value);
        }}
      />
      <label className="small">
        Heading{" "}
        <select
          aria-label="Heading"
          value={draftHeading}
          onChange={(e) => {
            setDraftHeading(e.target.value);
          }}
        >
          <option value="">none</option>
          {HEADINGS.map(([slug, label]) => (
            <option key={slug} value={slug}>
              {label}
            </option>
          ))}
        </select>{" "}
        <span className="muted">(a comment no finding covers counts as a miss for its heading)</span>
      </label>
      <div className="actions">
        <button type="button" className="primary" onClick={() => void saveDraft()} disabled={!draftText.trim()}>
          Add to review
        </button>
        {onAsk && selection && (
          <button
            type="button"
            onClick={() => {
              onAsk({ path, side: selection.side, start_line: selection.start, end_line: selection.end });
              setSelection(null);
            }}
          >
            Ask about these lines
          </button>
        )}
        <button
          type="button"
          onClick={() => {
            setSelection(null);
            setSaveError(null);
          }}
        >
          Cancel
        </button>
        {saveError && <span className="error">{saveError}</span>}
      </div>
    </div>
  );

  const isSelectionEnd = (row: LineRow): boolean => {
    if (selection === null || !isSelected(row)) return false;
    const number = selection.side === "LEFT" ? row.oldNo : row.newNo;
    return number === selection.end;
  };

  const renderGap = (gap: Gap, columns: number): ReactNode => {
    const size = gapSize(gap);
    if (expanded.has(gap.index) && contents.RIGHT) return null;
    if (size === 0) return null;
    const canExpand = Boolean(contents.RIGHT);
    return (
      <tr key={`gap-${gap.index}`} className="gap-row">
        <td colSpan={columns}>
          <button
            type="button"
            className="link-button"
            disabled={!canExpand}
            onClick={() => {
              setExpanded(new Set([...expanded, gap.index]));
            }}
          >
            {size === null ? "Show the rest of the file" : `Show ${size} hidden line${size === 1 ? "" : "s"}`}
          </button>
        </td>
      </tr>
    );
  };

  const numberCell = (row: LineRow | null, side: Side): ReactNode => {
    if (row === null) return <td className="num empty" />;
    const number = side === "LEFT" ? row.oldNo : row.newNo;
    const id = number !== null && !row.expanded ? anchorId(path, side, number) : undefined;
    return (
      <td
        id={id}
        className={`num${row.expanded || readOnly ? "" : " selectable"}`}
        onClick={(e) => {
          selectRow(row, e.shiftKey);
        }}
        title={
          readOnly
            ? "Single-commit view: switch to all changes to comment"
            : row.expanded
              ? "Outside the diff: GitHub does not accept comments here"
              : "Click to comment, shift-click to extend"
        }
      >
        {number ?? ""}
      </td>
    );
  };

  const rowClass = (row: LineRow | null): string => {
    if (row === null) return "empty";
    return [`line-${row.kind}`, row.expanded ? "expanded" : "", isSelected(row) ? "selected" : ""].filter(Boolean).join(" ");
  };

  const expandedRows = (gap: Gap | undefined): LineRow[] =>
    gap && contents.RIGHT && expanded.has(gap.index) ? expandGap(gap, contents.RIGHT) : [];

  const sections = file.hunks.map((hunk, index) => ({
    gap: gapList.find((g) => g.index === index),
    rows: hunkRows(hunk),
    hunk,
  }));
  const trailing = gapList.find((g) => g.index === file.hunks.length);

  const hiddenHunk = (hunk: DiffHunk, index: number): boolean =>
    Boolean(hunk.mechanical) && !shownMechanical.has(index);

  const hunkHeader = (hunk: DiffHunk, index: number): ReactNode => (
    <tr key={`h${index}`} className="hunk-row">
      <td colSpan={4}>
        @@ -{hunk.old_start},{hunk.old_lines} +{hunk.new_start},{hunk.new_lines} @@ {hunk.section}
        {hunk.mechanical && (
          <span className="mechanical">
            {" "}
            · {hunk.mechanical === "whitespace" ? "whitespace-only change" : "moved code, unchanged"}{" "}
            <button
              type="button"
              className="link-button"
              onClick={() => {
                const next = new Set(shownMechanical);
                if (next.has(index)) next.delete(index);
                else next.add(index);
                setShownMechanical(next);
              }}
            >
              {shownMechanical.has(index) ? "hide" : "show"}
            </button>
          </span>
        )}
      </td>
    </tr>
  );

  const inlineRow = (row: LineRow, columns: number, key: string): ReactNode[] => {
    if (readOnly) return [];
    const nodes: ReactNode[] = [];
    for (const k of rowKeys(row)) nodes.push(...(items.get(k) ?? []));
    const out: ReactNode[] = [];
    if (nodes.length > 0) {
      out.push(
        <tr key={`${key}-items`} className="inline-row">
          <td colSpan={columns}>{nodes}</td>
        </tr>,
      );
    }
    if (isSelectionEnd(row)) {
      out.push(
        <tr key={`${key}-composer`} className="inline-row">
          <td colSpan={columns}>{composer}</td>
        </tr>,
      );
    }
    return out;
  };

  const unified = (): ReactNode => {
    const body: ReactNode[] = [];
    const renderRows = (rows: LineRow[], prefix: string): void => {
      rows.forEach((row, i) => {
        const key = `${prefix}-${i}`;
        body.push(
          <tr key={key} className={rowClass(row)}>
            {numberCell(row, "LEFT")}
            {numberCell(row, "RIGHT")}
            <td className="marker">{row.kind === "add" ? "+" : row.kind === "del" ? "-" : " "}</td>
            <td className="code">
              <Code tokens={tokensFor(row)} text={row.text} />
              {row.noNewline && <span className="no-newline" title="No newline at end of file"> ⏎̸</span>}
            </td>
          </tr>,
        );
        body.push(...inlineRow(row, 4, key));
      });
    };
    sections.forEach(({ gap, rows, hunk }, index) => {
      if (gap) {
        body.push(renderGap(gap, 4));
        renderRows(expandedRows(gap), `g${index}`);
      }
      body.push(hunkHeader(hunk, index));
      if (!hiddenHunk(hunk, index)) renderRows(rows, `h${index}`);
    });
    if (trailing) {
      body.push(renderGap(trailing, 4));
      renderRows(expandedRows(trailing), "tail");
    }
    return (
      <table className="diff unified">
        <tbody>{body}</tbody>
      </table>
    );
  };

  const split = (): ReactNode => {
    const body: ReactNode[] = [];
    const renderRows = (rows: LineRow[], prefix: string): void => {
      toSplit(rows).forEach((pair, i) => {
        const key = `${prefix}-${i}`;
        body.push(
          <tr key={key}>
            {numberCell(pair.left, "LEFT")}
            <td className={`code ${rowClass(pair.left)}`}>
              {pair.left && <Code tokens={tokensFor(pair.left)} text={pair.left.text} />}
            </td>
            {numberCell(pair.right, "RIGHT")}
            <td className={`code ${rowClass(pair.right)}`}>
              {pair.right && <Code tokens={tokensFor(pair.right)} text={pair.right.text} />}
            </td>
          </tr>,
        );
        if (pair.left && pair.left !== pair.right) body.push(...inlineRow(pair.left, 4, `${key}L`));
        if (pair.right) body.push(...inlineRow(pair.right, 4, `${key}R`));
      });
    };
    sections.forEach(({ gap, rows, hunk }, index) => {
      if (gap) {
        body.push(renderGap(gap, 4));
        renderRows(expandedRows(gap), `g${index}`);
      }
      body.push(hunkHeader(hunk, index));
      if (!hiddenHunk(hunk, index)) renderRows(rows, `h${index}`);
    });
    if (trailing) {
      body.push(renderGap(trailing, 4));
      renderRows(expandedRows(trailing), "tail");
    }
    return (
      <table className="diff split">
        <colgroup>
          <col className="num-col" />
          <col />
          <col className="num-col" />
          <col />
        </colgroup>
        <tbody>{body}</tbody>
      </table>
    );
  };

  const title = file.status === "renamed" && file.old_path ? `${file.old_path} → ${path}` : path;
  const unanchoredHere = readOnly ? [] : findings.filter((f) => !f.in_diff && !isSetAside(f));

  return (
    <section className="diff-file" data-path={path}>
      <header className="diff-file-head">
        <button
          type="button"
          className="link-button"
          aria-expanded={!collapsed}
          onClick={() => {
            setCollapsed(!collapsed);
          }}
        >
          {collapsed ? "▸" : "▾"} <span className="mono">{title}</span>
        </button>
        <span className="muted small">
          {file.status} <span className="add">+{file.additions}</span> <span className="del">-{file.deletions}</span>
          {generatedReason && ` · not reviewed: ${generatedReason}`}
          {file.binary && " · binary"}
          {file.old_mode !== file.new_mode && file.old_mode && file.new_mode && ` · mode ${file.old_mode} → ${file.new_mode}`}
        </span>
        {onToggleViewed && (
          <label className="viewed-toggle small">
            <input
              type="checkbox"
              checked={viewed}
              onChange={(e) => {
                onToggleViewed(e.target.checked);
                setCollapsed(e.target.checked);
              }}
            />{" "}
            Viewed
          </label>
        )}
      </header>
      {note && <p className="file-note-line small">{note}</p>}
      {!collapsed && !file.binary && (
        <div className="diff-body">
          {file.hunks.length === 0 ? <p className="muted small">No content changes.</p> : mode === "split" ? split() : unified()}
          {unanchoredHere.length > 0 && (
            <div className="outside-diff">
              <p className="muted small">Findings in this file outside the diff:</p>
              {unanchoredHere.map((f) => (
                <FindingCard key={f.id} finding={f} onChanged={onChanged} compact />
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
