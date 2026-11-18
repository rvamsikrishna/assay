import { useState } from "react";

import { chatApi, contextApi } from "../api";
import { parseCitation, type Citation } from "../lib/citations";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import type { ChatContext } from "../types";
import { Markdown } from "./Markdown";

interface Props {
  prId: number;
  /** Where "Remember this" saves notes. */
  repoId: number;
  repoName: string;
  version: number;
  /** Paths in this PR's diff: citations to them open the diff. */
  diffPaths: ReadonlySet<string>;
  /** Lines selected in the diff to ask about; cleared once asked. */
  context: ChatContext | null;
  onClearContext: () => void;
  onOpenCitation: (citation: Citation) => void;
}

function contextLabel(context: ChatContext): string {
  const lines = context.start_line === context.end_line ? `${context.start_line}` : `${context.start_line}-${context.end_line}`;
  return `${context.path}:${lines}${context.side === "LEFT" ? " (base)" : ""}`;
}

function RememberThis({ answer, repoId, repoName }: { answer: string; repoId: number; repoName: string }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(answer);
  const [status, setStatus] = useState<string | null>(null);

  if (!open) {
    return (
      <div className="actions small">
        <button
          type="button"
          className="link-button"
          onClick={() => {
            setText(answer);
            setOpen(true);
            setStatus(null);
          }}
        >
          Remember this
        </button>
        {status && <span className="muted">{status}</span>}
      </div>
    );
  }
  return (
    <div className="remember">
      <p className="muted small">Edit this into the rule worth keeping. It is added to {repoName}'s notes and every later review reads it.</p>
      <textarea
        aria-label="Note to remember"
        value={text}
        rows={4}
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
            contextApi.addNote(repoId, text, "chat").then(
              () => {
                setOpen(false);
                setStatus(`Saved to ${repoName} notes.`);
              },
              (err: unknown) => {
                setStatus(errorMessage(err));
              },
            );
          }}
        >
          Save note
        </button>
        <button
          type="button"
          onClick={() => {
            setOpen(false);
          }}
        >
          Cancel
        </button>
        {status && <span className="error">{status}</span>}
      </div>
    </div>
  );
}

export function ChatPanel({ prId, repoId, repoName, version, diffPaths, context, onClearContext, onOpenCitation }: Props) {
  const chat = useResource(() => chatApi.get(prId), `${prId}:${version}`);
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const view = chat.data;
  const pending = Boolean(view?.pending);

  const send = async (newConversation: boolean): Promise<void> => {
    if (!question.trim()) return;
    setSending(true);
    setError(null);
    try {
      await chatApi.ask(prId, question, context, newConversation);
      setQuestion("");
      onClearContext();
      chat.reload();
    } catch (err: unknown) {
      setError(errorMessage(err));
    } finally {
      setSending(false);
    }
  };

  const renderCode = (code: string) => {
    const citation = parseCitation(code);
    if (citation === null) return null;
    const otherRepo = citation.repo !== null && citation.repo !== repoName.toLowerCase();
    if (otherRepo || !diffPaths.has(citation.path)) {
      return (
        <code className="citation outside" title={otherRepo ? `In ${citation.repo ?? ""}` : "Not in this PR's diff"}>
          {code}
        </code>
      );
    }
    return (
      <button
        type="button"
        className="citation link-button mono"
        title="Open in the diff"
        onClick={() => {
          onOpenCitation(citation);
        }}
      >
        {code}
      </button>
    );
  };

  return (
    <div className="chat-panel">
      {view?.stale && (
        <p className="muted small">
          This conversation is about an earlier commit. Your next question starts a new conversation on the latest analysed code.
        </p>
      )}
      <div className="chat-items" aria-live="polite">
        {(view?.items ?? []).length === 0 && !pending && (
          <p className="muted">
            Ask anything about this PR. Answers read the code beyond the diff and cite the lines they rely on.
          </p>
        )}
        {(view?.items ?? []).map((item, index) => {
          if (item.kind === "question") {
            return (
              <div key={index} className="chat-question">
                {item.context && <div className="chip mono">{contextLabel(item.context)}</div>}
                <div className="chat-question-text">{item.text}</div>
              </div>
            );
          }
          if (item.kind === "activity") {
            return (
              <div key={index} className="chat-activity small muted">
                ↳ {item.text}
              </div>
            );
          }
          return (
            <div key={index} className="chat-answer">
              <Markdown text={item.text} renderInlineCode={renderCode} />
              <RememberThis answer={item.text} repoId={repoId} repoName={repoName} />
            </div>
          );
        })}
        {pending && <div className="chat-activity muted">Working on it…</div>}
        {view?.error && <p className="error">{view.error}</p>}
      </div>

      <div className="chat-input">
        {context && (
          <div className="chip mono">
            About {contextLabel(context)}{" "}
            <button type="button" className="link-button" aria-label="Remove line selection" onClick={onClearContext}>
              ×
            </button>
          </div>
        )}
        <textarea
          aria-label="Question"
          placeholder="Ask about this PR (Ctrl+Enter to send)"
          value={question}
          rows={3}
          onChange={(e) => {
            setQuestion(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void send(false);
            }
          }}
        />
        <div className="actions">
          <button type="button" className="primary" disabled={sending || pending || !question.trim()} onClick={() => void send(false)}>
            Ask
          </button>
          {view?.conversation_id !== null && view?.conversation_id !== undefined && (
            <button type="button" disabled={sending || !question.trim()} onClick={() => void send(true)}>
              Ask in a new conversation
            </button>
          )}
          {view?.cost_usd !== undefined && view.cost_usd > 0 && (
            <span className="muted small">conversation cost ${view.cost_usd.toFixed(3)}</span>
          )}
          {error && <span className="error">{error}</span>}
        </div>
      </div>
    </div>
  );
}
