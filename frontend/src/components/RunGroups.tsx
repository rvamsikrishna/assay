import { groupsSummary } from "../lib/runProgress";
import type { RunGroups } from "../types";
import { Icon } from "./Icon";

/** A large PR's groups: how many, how they were chosen, and the files in each. */
export function RunGroupList({ groups }: { groups: RunGroups }) {
  const chosen = groups.method === "model" ? "grouped by a small model" : "grouped by related files and folders";
  return (
    <details className="run-groups" data-testid="run-groups">
      <summary className="small">
        <Icon name="chevron-right" size="sm" className="disclosure-icon" />
        {groupsSummary(groups)}
        <span className="xs muted"> · too large for one review, so {chosen}</span>
      </summary>
      <ol className="run-groups-list" aria-label="Review groups">
        {groups.groups.map((group, index) => (
          <li key={index}>
            <span className="small">{group.label}</span>{" "}
            <span className="xs muted">
              {group.part
                ? `part ${String(group.part.part)} of ${String(group.part.parts)}`
                : `${String(group.files.length)} file${group.files.length === 1 ? "" : "s"}`}
            </span>
            <div className="xs mono sub run-groups-files">{group.files.join(", ")}</div>
          </li>
        ))}
      </ol>
    </details>
  );
}
