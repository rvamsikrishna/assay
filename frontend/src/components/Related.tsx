import { useState } from "react";

import { relatedApi } from "../api";
import { errorMessage } from "../lib/format";
import { navigate, useResource } from "../lib/hooks";
import type { PrBrief, RelatedView, ServiceLinkView } from "../types";
import { VerdictBadge } from "./Badges";

interface Props {
  prId: number;
  repo: string;
  version: number;
}

function PrLink({ pr }: { pr: PrBrief }) {
  return (
    <a
      href={`/prs/${pr.id}`}
      onClick={(e) => {
        e.preventDefault();
        navigate(`/prs/${pr.id}`);
      }}
    >
      <span className="mono">
        {pr.repo}#{pr.number}
      </span>{" "}
      {pr.title || "(not fetched yet)"}
    </a>
  );
}

function MapReference({
  repo,
  reference,
  onSaved,
}: {
  repo: string;
  reference: RelatedView["references"][number];
  onSaved: () => void;
}) {
  const [target, setTarget] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <li>
      <span className="mono">{reference.value}</span>{" "}
      <span className="muted small">
        ({reference.kind === "queue" ? "queue or topic" : "service address"}, {reference.path}:{reference.line})
      </span>
      {reference.mapped ? (
        <span className="badge">mapped</span>
      ) : (
        <span className="map-form">
          {" "}
          <input
            aria-label={`Repository behind ${reference.value}`}
            placeholder="owner/repo"
            value={target}
            onChange={(e) => {
              setTarget(e.target.value);
            }}
          />
          <button
            type="button"
            disabled={!target.includes("/")}
            onClick={() => {
              setError(null);
              relatedApi
                .addServiceLink({ from_repo: repo, to_repo: target.trim(), kind: reference.kind, hint: reference.value })
                .then(onSaved, (err: unknown) => {
                  setError(errorMessage(err));
                });
            }}
          >
            Map
          </button>
          {error && <span className="error small"> {error}</span>}
        </span>
      )}
    </li>
  );
}

function groupText(relation: string): string {
  if (relation === "batch") return "The same change in several repositories";
  return relation === "stacked" ? "Stacked PRs" : "One change across services";
}

export function ServiceLinkList({ links, onChanged }: { links: ServiceLinkView[]; onChanged: () => void }) {
  if (links.length === 0) return <p className="muted small">No service links yet.</p>;
  return (
    <ul className="service-links">
      {links.map((link) => (
        <li key={link.id}>
          <span className="mono">{link.from_repo}</span> → <span className="mono">{link.to_repo}</span>{" "}
          <span className="muted small">
            {link.kind}
            {link.hint && ` via ${link.hint}`}
          </span>{" "}
          <button
            type="button"
            className="link-button small"
            onClick={() => {
              relatedApi.deleteServiceLink(link.id).then(onChanged, () => undefined);
            }}
          >
            Remove
          </button>
        </li>
      ))}
    </ul>
  );
}

export function Related({ prId, repo, version }: Props) {
  const related = useResource(() => relatedApi.get(prId), `${prId}:${version}`);
  const [error, setError] = useState<string | null>(null);
  const data = related.data;
  if (!data) return null;

  const act = (action: Promise<unknown>): void => {
    setError(null);
    action.then(related.reload, (err: unknown) => {
      setError(errorMessage(err));
    });
  };
  const unmapped = data.references.filter((r) => !r.mapped);

  return (
    <section className="card side-card related" aria-label="Related changes">
      <h3>Related changes</h3>
      {data.group ? (
        <>
          <p className="small muted">
            {groupText(data.group.relation)}. Chat on this PR can read the other repositories.
          </p>
          <a
            className="small"
            href={`/features/${data.group.id}`}
            onClick={(e) => {
              e.preventDefault();
              if (data.group) navigate(`/features/${data.group.id}`);
            }}
          >
            Review the {data.group.relation === "batch" ? "batch" : "feature"} as a whole
          </a>
          <ul>
            {data.group.members.map((member) => (
              <li key={member.id}>
                {member.is_current ? (
                  <strong>
                    <span className="mono">
                      {member.repo}#{member.number}
                    </span>{" "}
                    (this PR)
                  </strong>
                ) : (
                  <PrLink pr={member} />
                )}{" "}
                <VerdictBadge verdict={member.verdict} />
              </li>
            ))}
          </ul>
          <button type="button" onClick={() => { act(relatedApi.leave(prId)); }}>
            Unlink this PR
          </button>
        </>
      ) : (
        data.suggestions.length === 0 && <p className="muted small">Not linked to other pull requests.</p>
      )}
      {data.suggestions.length > 0 && (
        <>
          <p className="small">Possibly related:</p>
          <ul className="suggestions">
            {data.suggestions.map((suggestion) => (
              <li key={suggestion.pr.id}>
                <PrLink pr={suggestion.pr} /> <span className="muted small">— {suggestion.reasons.join("; ")}</span>{" "}
                <button
                  type="button"
                  onClick={() => {
                    act(relatedApi.link([prId, suggestion.pr.id], suggestion.relation, "suggested"));
                  }}
                >
                  Link
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      {unmapped.length > 0 && (
        <>
          <p className="small">This change refers to other services. Map them so chat can read the other side:</p>
          <ul className="references">
            {unmapped.map((reference) => (
              <MapReference key={`${reference.kind}:${reference.value}`} repo={repo} reference={reference} onSaved={related.reload} />
            ))}
          </ul>
        </>
      )}
      {data.service_links.length > 0 && (
        <>
          <p className="small">Service map for {repo}:</p>
          <ServiceLinkList links={data.service_links} onChanged={related.reload} />
        </>
      )}
      {error && <p className="error">{error}</p>}
    </section>
  );
}
