const path = require("node:path");

// Screenshots of every screen with fake data, for design work (docs/design/screenshots).
// Start the fake world first (never on 8765, where your own prwb serve runs):
//   uv run python -m tests.e2e_server --port 8791 --data <empty directory>
// then, with Node 22 and the frontend built:
//   node scripts/screenshots.cjs docs/design/screenshots
const { chromium } = require(path.join(__dirname, "..", "frontend", "node_modules", "@playwright", "test"));

const BASE = "http://127.0.0.1:8791";
const OUT = process.argv[2];
let n = 0;

async function shot(page, name, full = true) {
  n += 1;
  await page.waitForTimeout(600);
  const file = path.join(OUT, `${String(n).padStart(2, "0")}-${name}.png`);
  await page.screenshot({ path: file, fullPage: full });
  console.log("saved", file);
}

async function openPr(page) {
  await page.goto(BASE + "/");
  await page.getByRole("row", { name: /acme\/shop#1/ }).getByRole("link").click();
  await page.getByRole("heading", { name: /Sortable orders/ }).waitFor();
}

(async () => {
  const browser = await chromium.launch({ channel: "msedge" });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(30000);

  await page.goto(BASE + "/");
  await shot(page, "dashboard-empty");
  await page.getByLabel("Pull request URLs").fill("https://github.com/acme/shop/pull/1");
  await page.getByRole("button", { name: "Analyse" }).click();
  await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".state.done").waitFor();
  await page.getByLabel("Pull request URLs").fill("https://github.com/acme/ledger/pull/9");
  await page.getByRole("button", { name: "Analyse" }).click();
  await page.getByRole("row", { name: /acme\/ledger#9/ }).locator(".state.done").waitFor({ timeout: 60000 });
  await shot(page, "dashboard");

  await openPr(page);
  await shot(page, "pr-overview");
  await page.getByRole("tab", { name: /Assessment/ }).click();
  await shot(page, "pr-assessment");
  await page.getByText(/Checks: \d+ ran/).click();
  await shot(page, "pr-assessment-checks-expanded");

  await page.getByRole("tab", { name: "Changes" }).click();
  await shot(page, "pr-changes-diff");
  const apiFile = page.locator('[data-path="api.py"]');
  await apiFile.locator("#L-RIGHT-5-api\\.py").click();
  await apiFile.locator("#L-RIGHT-6-api\\.py").click({ modifiers: ["Shift"] });
  await shot(page, "pr-changes-lines-selected", false);
  await page.getByRole("button", { name: "Ask about these lines" }).click();
  await page.getByLabel("Question").fill("Where does sort reach the database?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await page.getByRole("button", { name: "api.py:6" }).waitFor();
  await shot(page, "pr-chat");

  await page.getByRole("tab", { name: "Diagram" }).click();
  await page.waitForTimeout(1500);
  await shot(page, "pr-diagram");

  await page.getByRole("tab", { name: /Review/ }).click();
  await page.getByRole("button", { name: /Generate review|Regenerate/ }).click();
  const sqlDraft = page.locator(".draft").filter({ hasText: "Comment: Sort parameter is injected into SQL" });
  await sqlDraft.waitFor();
  await shot(page, "pr-review-drafts");
  await sqlDraft.getByLabel("Include in review").check();
  await page.getByLabel("Request changes").check();
  await page.getByRole("button", { name: "Preview what will be sent" }).click();
  await page.getByTestId("preview").waitFor();
  await shot(page, "pr-review-preview");

  for (const [route, name] of [
    ["/agents", "agents"],
    ["/costs", "costs"],
    ["/rules", "rules"],
    ["/settings", "settings"],
  ]) {
    await page.goto(BASE + route);
    await page.waitForLoadState("networkidle");
    await shot(page, name);
  }
  await page.goto(BASE + "/agents");
  await page.getByTestId("agent-row-security").getByRole("link").first().click().catch(() => {});
  await page.waitForLoadState("networkidle");
  await shot(page, "agent-detail");

  // Narrow window, to show how it behaves on a small screen.
  await page.setViewportSize({ width: 420, height: 900 });
  await openPr(page);
  await shot(page, "pr-overview-narrow");

  await browser.close();
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
