import { useState, type MouseEvent } from "react";

import { modelSourceApi } from "./api";
import { Icon } from "./components/Icon";
import { AssayMark, ThemeSwitch } from "./components/ThemeSwitch";
import { navigate, useChangeVersion, usePath, useResource } from "./lib/hooks";
import { Dashboard } from "./pages/Dashboard";
import { AgentPage, Agents, NewAgentPage } from "./pages/Agents";
import { Costs } from "./pages/Costs";
import { FeaturePage } from "./pages/FeaturePage";
import { PrPage } from "./pages/PrPage";
import { Rules } from "./pages/Rules";
import { RepoSettings, Settings } from "./pages/Settings";

const NAV = [
  ["/", "Pull requests"],
  ["/agents", "Agents"],
  ["/rules", "Rules"],
  ["/costs", "Costs"],
  ["/settings", "Settings"],
] as const;

function section(path: string): string {
  if (path.startsWith("/prs/") || path.startsWith("/features/") || path === "/") return "/";
  if (path.startsWith("/repos/")) return "/settings";
  return NAV.find(([href]) => href !== "/" && path.startsWith(href))?.[0] ?? "/";
}

/** Where model calls go: shown in the top bar, so a surprise bill has nowhere to hide. */
function SourceNote({ version }: { version: number }) {
  const source = useResource(() => modelSourceApi.get(), String(version));
  if (!source.data) return null;
  return (
    <span className="row small muted topbar-source">
      <Icon name="lock" />
      Local · {source.data.source === "claude_code" ? "Claude Code" : "Anthropic API key"}
    </span>
  );
}

export function App() {
  const path = usePath();
  const version = useChangeVersion();
  const [menuOpen, setMenuOpen] = useState(false);
  const match = /^\/prs\/(\d+)\/?$/.exec(path);
  const repoMatch = /^\/repos\/(\d+)\/?$/.exec(path);
  const featureMatch = /^\/features\/(\d+)\/?$/.exec(path);
  const agentMatch = /^\/agents\/([a-z0-9-]+)\/?$/.exec(path);
  const current = section(path);

  let page;
  if (match?.[1]) page = <PrPage key={match[1]} prId={Number(match[1])} version={version} />;
  else if (featureMatch?.[1])
    page = <FeaturePage key={featureMatch[1]} featureId={Number(featureMatch[1])} version={version} />;
  else if (repoMatch?.[1]) page = <RepoSettings key={repoMatch[1]} repoId={Number(repoMatch[1])} version={version} />;
  else if (path === "/settings") page = <Settings version={version} />;
  else if (path === "/agents" || path === "/agents/") page = <Agents version={version} />;
  else if (path === "/costs") page = <Costs version={version} />;
  else if (path === "/rules") page = <Rules version={version} />;
  else if (agentMatch?.[1] === "new") page = <NewAgentPage />;
  else if (agentMatch?.[1]) page = <AgentPage key={agentMatch[1]} slug={agentMatch[1]} version={version} />;
  else page = <Dashboard version={version} />;

  const go = (href: string) => (e: MouseEvent) => {
    e.preventDefault();
    setMenuOpen(false);
    navigate(href);
  };

  return (
    <>
      <header className="topbar">
        <a href="/" className="brand" onClick={go("/")}>
          <AssayMark />
          <span>assay</span>
        </a>
        <button
          type="button"
          className="btn btn-quiet menu-button"
          aria-label="Menu"
          aria-expanded={menuOpen}
          aria-controls="main-nav"
          onClick={() => {
            setMenuOpen(!menuOpen);
          }}
        >
          <Icon name="menu" />
        </button>
        <nav id="main-nav" className={`nav${menuOpen ? " is-open" : ""}`} aria-label="Main">
          {NAV.map(([href, label]) => (
            <a key={href} href={href} aria-current={current === href ? "page" : undefined} onClick={go(href)}>
              {label}
            </a>
          ))}
        </nav>
        <div className="row topbar-end">
          <ThemeSwitch />
          <SourceNote version={version} />
        </div>
      </header>
      {page}
    </>
  );
}
