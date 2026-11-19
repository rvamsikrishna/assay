import { useState } from "react";

import { rulesApi } from "../api";
import { errorMessage, HEADINGS } from "../lib/format";
import type { Finding } from "../types";

interface Props {
  finding: Finding;
  onDone: () => void;
  onCancel: () => void;
}

/** "Don't raise this here again": a dismissal rule made from a finding, which it dismisses. */
export function RuleForm({ finding, onDone, onCancel }: Props) {
  const [allRepos, setAllRepos] = useState(false);
  const [sameCategory, setSameCategory] = useState(true);
  const [pathGlob, setPathGlob] = useState("");
  const [pattern, setPattern] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const category = HEADINGS.find(([slug]) => slug === finding.category)?.[1] ?? finding.category;
  const narrowed = sameCategory || pathGlob.trim() !== "" || pattern.trim() !== "";

  const save = (): void => {
    setBusy(true);
    setError(null);
    rulesApi
      .create(finding.id, {
        all_repos: allRepos,
        same_category: sameCategory,
        path_glob: pathGlob.trim() || null,
        pattern: pattern.trim() || null,
        reason,
      })
      .then(onDone, (err: unknown) => {
        setError(errorMessage(err));
      })
      .finally(() => {
        setBusy(false);
      });
  };

  return (
    <fieldset className="rule-form">
      <legend>Don't raise this here again</legend>
      <p className="muted small">
        Dismisses this finding, and hides matching findings from the next analysis on. Hidden findings stay counted
        and viewable, and a confirmed high or critical finding is never hidden.
      </p>
      <label>
        <input
          type="radio"
          name={`rule-scope-${finding.id}`}
          checked={!allRepos}
          onChange={() => {
            setAllRepos(false);
          }}
        />{" "}
        In this repository
      </label>
      <label>
        <input
          type="radio"
          name={`rule-scope-${finding.id}`}
          checked={allRepos}
          onChange={() => {
            setAllRepos(true);
          }}
        />{" "}
        In every repository
      </label>
      <label>
        <input
          type="checkbox"
          checked={sameCategory}
          onChange={(e) => {
            setSameCategory(e.target.checked);
          }}
        />{" "}
        Only {category} findings
      </label>
      <label>
        Only in files matching{" "}
        <input
          aria-label="Files matching"
          placeholder={finding.path ? `${finding.path.split("/").slice(0, -1).join("/") || "*"}/*` : "app/legacy/*"}
          value={pathGlob}
          onChange={(e) => {
            setPathGlob(e.target.value);
          }}
        />
      </label>
      <label>
        Only when it mentions{" "}
        <input
          aria-label="Text in the finding"
          placeholder="magic number"
          value={pattern}
          onChange={(e) => {
            setPattern(e.target.value);
          }}
        />
      </label>
      <label>
        Why (for you, later){" "}
        <input
          aria-label="Why"
          value={reason}
          onChange={(e) => {
            setReason(e.target.value);
          }}
        />
      </label>
      {!narrowed && <p className="warn small">Narrow it by category, files or text, so it cannot hide everything.</p>}
      <div className="actions">
        <button type="button" className="primary" onClick={save} disabled={busy || !narrowed}>
          Save rule and dismiss
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
        {error && <span className="error">{error}</span>}
      </div>
    </fieldset>
  );
}
