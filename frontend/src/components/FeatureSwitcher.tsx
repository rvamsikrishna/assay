import { useEffect, type MouseEvent } from "react";

import { navigate } from "../lib/hooks";
import { useKeys } from "../lib/keys";
import { stepIndex, switcherHref } from "../lib/workspace";
import type { FeatureKind, FeatureTab } from "../types";
import { RiskBadge, VerdictBadge } from "./Badges";

export interface SwitcherFeature {
  id: number;
  label: string;
  kind: FeatureKind;
  members: FeatureTab[];
}

interface Props {
  feature: SwitcherFeature;
  /** The page showing: the feature's own, or one of its PRs. */
  current: "feature" | number;
}

// The switcher last drawn, shown again while the next page loads, so moving between a
// feature's PRs does not make it blink.
let lastShown: SwitcherFeature | null = null;

function shortRepo(repo: string): string {
  return repo.split("/").pop() ?? repo;
}

/** The feature and its PRs, one click (or [ and ]) apart, above the feature and PR pages. */
export function FeatureSwitcher({ feature, current }: Props) {
  useEffect(() => {
    lastShown = feature;
  }, [feature]);
  const hrefs = [`/features/${String(feature.id)}`, ...feature.members.map((m) => switcherHref(m.id))];
  const index = current === "feature" ? 0 : 1 + feature.members.findIndex((m) => m.id === current);
  const go = (href: string) => (e: MouseEvent) => {
    e.preventDefault();
    navigate(href);
  };
  const step = (by: number): void => {
    const to = stepIndex(hrefs.length, index, by);
    const target = hrefs[to];
    if (target && to !== index) navigate(target);
  };
  useKeys({
    "[": () => {
      step(-1);
    },
    "]": () => {
      step(1);
    },
  });
  const noun = feature.kind === "batch" ? "Batch" : "Feature";
  return (
    <nav className="feature-switcher" aria-label={`Pull requests in this ${noun.toLowerCase()}`}>
      <div className="feature-switcher-inner">
        <a
          href={hrefs[0]}
          className="switch-item switch-feature"
          aria-current={current === "feature" ? "page" : undefined}
          onClick={go(hrefs[0] ?? "/")}
        >
          <span className="tag tag-feature">{noun}</span>
          <span className="switch-label">{feature.label}</span>
        </a>
        {feature.members.map((member, i) => {
          const href = hrefs[i + 1] ?? `/prs/${String(member.id)}`;
          const running = member.status === "queued" || member.status === "running";
          return (
            <a
              key={member.id}
              href={href}
              className="switch-item"
              aria-current={current === member.id ? "page" : undefined}
              title={member.title}
              onClick={go(href)}
            >
              <RiskBadge score={member.risk_score} />
              <span className="stack switch-text">
                <span className="mono xs">
                  {shortRepo(member.repo)}#{member.number}
                </span>
                <span className="small switch-label">{member.title || "(not fetched yet)"}</span>
              </span>
              {running ? <span className="xs state-info">Analysing…</span> : <VerdictBadge verdict={member.verdict} compact />}
            </a>
          );
        })}
        <span className="xs muted switch-keys" aria-hidden="true">
          <kbd>[</kbd> <kbd>]</kbd>
        </span>
      </div>
    </nav>
  );
}

/** While a page of the feature loads: the switcher as last drawn, if that page is in it. */
export function SwitcherWhileLoading({ featureId, prId }: { featureId?: number; prId?: number }) {
  const shown = lastShown;
  if (shown === null) return null;
  if (featureId !== undefined && shown.id === featureId) return <FeatureSwitcher feature={shown} current="feature" />;
  if (prId !== undefined && shown.members.some((m) => m.id === prId)) return <FeatureSwitcher feature={shown} current={prId} />;
  return null;
}
