import { navigate, useChangeVersion, usePath } from "./lib/hooks";
import { Dashboard } from "./pages/Dashboard";
import { PrPage } from "./pages/PrPage";
import { RepoSettings, Settings } from "./pages/Settings";

export function App() {
  const path = usePath();
  const version = useChangeVersion();
  const match = /^\/prs\/(\d+)\/?$/.exec(path);
  const repoMatch = /^\/repos\/(\d+)\/?$/.exec(path);

  let page;
  if (match?.[1]) page = <PrPage key={match[1]} prId={Number(match[1])} version={version} />;
  else if (repoMatch?.[1]) page = <RepoSettings key={repoMatch[1]} repoId={Number(repoMatch[1])} version={version} />;
  else if (path === "/settings") page = <Settings version={version} />;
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
