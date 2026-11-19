import { navigate, useChangeVersion, usePath } from "./lib/hooks";
import { Dashboard } from "./pages/Dashboard";
import { AgentPage, Agents, NewAgentPage } from "./pages/Agents";
import { Costs } from "./pages/Costs";
import { PrPage } from "./pages/PrPage";
import { Rules } from "./pages/Rules";
import { RepoSettings, Settings } from "./pages/Settings";

export function App() {
  const path = usePath();
  const version = useChangeVersion();
  const match = /^\/prs\/(\d+)\/?$/.exec(path);
  const repoMatch = /^\/repos\/(\d+)\/?$/.exec(path);
  const agentMatch = /^\/agents\/([a-z0-9-]+)\/?$/.exec(path);

  let page;
  if (match?.[1]) page = <PrPage key={match[1]} prId={Number(match[1])} version={version} />;
  else if (repoMatch?.[1]) page = <RepoSettings key={repoMatch[1]} repoId={Number(repoMatch[1])} version={version} />;
  else if (path === "/settings") page = <Settings version={version} />;
  else if (path === "/agents" || path === "/agents/") page = <Agents version={version} />;
  else if (path === "/costs") page = <Costs version={version} />;
  else if (path === "/rules") page = <Rules version={version} />;
  else if (agentMatch?.[1] === "new") page = <NewAgentPage />;
  else if (agentMatch?.[1]) page = <AgentPage key={agentMatch[1]} slug={agentMatch[1]} version={version} />;
  else page = <Dashboard version={version} />;

  return (
    <>
      <header className="app-header">
        <a
          href="/"
          className="brand"
          onClick={(e) => {
            e.preventDefault();
            navigate("/");
          }}
        >
          PR Review Workbench
        </a>
        <nav className="app-nav">
          <a
            href="/agents"
            onClick={(e) => {
              e.preventDefault();
              navigate("/agents");
            }}
          >
            Agents
          </a>
          <a
            href="/rules"
            onClick={(e) => {
              e.preventDefault();
              navigate("/rules");
            }}
          >
            Rules
          </a>
          <a
            href="/costs"
            onClick={(e) => {
              e.preventDefault();
              navigate("/costs");
            }}
          >
            Costs
          </a>
          <a
            href="/settings"
            onClick={(e) => {
              e.preventDefault();
              navigate("/settings");
            }}
          >
            Settings
          </a>
        </nav>
      </header>
      {page}
    </>
  );
}
