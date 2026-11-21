import { useState, type CSSProperties, type KeyboardEvent } from "react";

import { api } from "../api";
import { errorMessage } from "../lib/format";
import { useResource } from "../lib/hooks";
import { MAX_TAG_LENGTH, MAX_TAGS, normaliseTag, tagHue } from "../lib/tags";
import type { PrSummary } from "../types";

function hueStyle(tag: string): CSSProperties {
  return { "--tag-hue": String(tagHue(tag)) } as CSSProperties;
}

/** A tag as a coloured pill; with `onClick`, a button (the dashboard filters by it). */
export function TagPill({ tag, onClick, title }: { tag: string; onClick?: () => void; title?: string }) {
  if (!onClick) {
    return (
      <span className="tag-pill" style={hueStyle(tag)}>
        {tag}
      </span>
    );
  }
  return (
    <button type="button" className="tag-pill is-button" style={hueStyle(tag)} onClick={onClick} title={title}>
      {tag}
    </button>
  );
}

/** Setting a PR's tags on the PR page: type, pick a suggestion, Enter; × removes. */
export function TagEditor({ pr, onChanged }: { pr: PrSummary; onChanged: () => void }) {
  const suggestions = useResource(() => api.listTags(), String(pr.tags.length));
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const listId = `tag-suggestions-${pr.id}`;

  const save = (tags: string[]): void => {
    setError(null);
    api.setTags(pr.id, tags).then(onChanged, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  const add = (): void => {
    const tag = normaliseTag(text);
    setText("");
    if (!tag || pr.tags.includes(tag)) return;
    if (tag.length > MAX_TAG_LENGTH) {
      setError(`A tag is at most ${MAX_TAG_LENGTH} characters.`);
      return;
    }
    if (pr.tags.length >= MAX_TAGS) {
      setError(`A pull request takes at most ${MAX_TAGS} tags.`);
      return;
    }
    save([...pr.tags, tag]);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>): void => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      add();
    } else if (e.key === "Backspace" && text === "" && pr.tags.length > 0) {
      save(pr.tags.slice(0, -1));
    }
  };

  const offered = (suggestions.data ?? []).filter((s) => !pr.tags.includes(s.tag));
  return (
    <div className="stack tag-editor">
      <div className="row wrap tag-entry">
        <span className="meta-label small sub">Tags</span>
        <input
          className="input input-sm tag-input"
          aria-label="Add a tag"
          placeholder={pr.tags.length === 0 ? "add a tag: frontend, back merge…" : "add a tag"}
          list={listId}
          value={text}
          maxLength={MAX_TAG_LENGTH + 10}
          onChange={(e) => {
            setText(e.target.value);
          }}
          onKeyDown={onKeyDown}
          onBlur={add}
        />
        <datalist id={listId}>
          {offered.map((s) => (
            <option key={s.tag} value={s.tag}>
              {`${s.tag} (${s.count} PR${s.count === 1 ? "" : "s"})`}
            </option>
          ))}
        </datalist>
        {error && <span className="error small">{error}</span>}
      </div>
      {/* The chips sit on their own line under the field, so the field stays put as tags come and go. */}
      {pr.tags.length > 0 && (
        <div className="row wrap tag-list">
          {pr.tags.map((tag) => (
            <span key={tag} className="tag-pill" style={hueStyle(tag)}>
              {tag}
              <button
                type="button"
                className="tag-remove"
                aria-label={`Remove tag ${tag}`}
                onClick={() => {
                  save(pr.tags.filter((t) => t !== tag));
                }}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
