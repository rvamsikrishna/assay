import { navigate, useChangeVersion, usePath } from "./lib/hooks";
import { Dashboard } from "./pages/Dashboard";
import { PrPage } from "./pages/PrPage";

export function App() {
  const path = usePath();
  const version = useChangeVersion();
  const match = /^\/prs\/(\d+)\/?$/.exec(path);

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
      </header>
      {match?.[1] ? <PrPage key={match[1]} prId={Number(match[1])} version={version} /> : <Dashboard version={version} />}
    </>
  );
}
