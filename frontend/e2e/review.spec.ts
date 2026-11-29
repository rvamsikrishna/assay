import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const PR_URL = "https://github.com/acme/shop/pull/1";

interface RecordedRequest {
  method: string;
  path: string;
  token: string;
  body: {
    commit_id?: string;
    event?: string;
    body?: string;
    comments?: { path: string; line: number; side: string; body: string; start_line?: number }[];
  } | null;
}

async function githubRequests(page: Page): Promise<RecordedRequest[]> {
  const response = await page.request.get("/e2e/github-requests");
  return (await response.json()) as RecordedRequest[];
}

test.describe.serial("review a pull request end to end", () => {
  const externalRequests: string[] = [];
  const pageErrors: string[] = [];

  test.beforeEach(({ page }) => {
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (url.hostname !== "127.0.0.1") externalRequests.push(request.url());
    });
    page.on("pageerror", (error) => pageErrors.push(error.message));
  });

  test.afterAll(() => {
    // Nothing may leave the machine from the browser: no image beacons, no CDNs.
    expect(externalRequests).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test("adds a PR and shows the assessment", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Pull request URLs").fill(PR_URL);
    await page.getByRole("button", { name: "Analyse" }).click();

    const row = page.getByRole("row", { name: /acme\/shop#1/ });
    await expect(row.getByText("Needs changes")).toBeVisible();
    await expect(row.locator(".run-state")).toHaveText("Analysed");

    await row.locator(".pr-link").click();
    await expect(page).toHaveURL(/\/prs\/\d+$/);
    await expect(page.getByRole("heading", { name: /Sortable orders/ })).toBeVisible();
    await expect(page.getByText("A committed token and an injectable sort parameter.")).toBeVisible();

    // The overview opens first: why, how, and a reading order that leads into the diff.
    await expect(page.getByText("Lets clients sort the orders list.")).toBeVisible();
    // What CI reported and the issue the PR closes, as the reviewers saw them.
    const ci = page.getByTestId("ci-and-issues");
    await expect(ci).toContainText("CI: failure, 1 of 1 checks failed.");
    await expect(ci.getByText("test_sort_rejects_unknown_columns")).toBeVisible();
    await expect(ci.getByRole("link", { name: "acme/shop#12" })).toBeVisible();
    const order = page.locator(".reading-order li");
    await expect(order).toHaveCount(2);
    await expect(order.first()).toContainText("config.py");
    // The callers outside the diff that the reviewers were shown.
    const callers = page.getByTestId("call-sites");
    await expect(callers).toContainText("routes.py:5 return list_orders(request)");
    await expect(callers).toContainText("count_orders (api.py): no references outside the diff");
    await page.getByRole("tab", { name: /Assessment/ }).click();

    const security = page.getByTestId("heading-security");
    await expect(security.getByText("2 findings")).toBeVisible();
    // Two checks reported the injection; merging left one finding, and says both agree.
    const sql = security.locator(".finding").filter({ hasText: "Sort parameter is injected into SQL" });
    await expect(sql.getByText("2 checks agree")).toBeVisible();
    await expect(sql.locator(".finding-meta .tag")).toHaveText(["security", "correctness"]);
    // The verifier read the code and confirmed it, quoting the line.
    await expect(sql.locator(".conf-confirmed")).toHaveText("Confirmed by the verifier");
    await expect(sql.getByText("Verifier confirmed", { exact: true })).toBeVisible();
    await expect(security.getByText("GitHub token committed in config.py")).toBeVisible();
    // Headings without findings are accounted for in the coverage card.
    const coverage = page.locator("#coverage");
    await expect(coverage.getByText("Checked, nothing found")).toBeVisible();
    await expect(coverage.getByTestId("heading-tests")).toBeVisible();
    await expect(coverage.getByText("Not checked", { exact: true })).toBeVisible();
    const design = page.getByTestId("heading-design");
    await expect(design.getByText("'design' skipped: triage says design")).toBeVisible();

    // Every check is listed with who chose it and why.
    await page.getByText("Checks: 8 ran, 7 skipped").click();
    await expect(page.getByTestId("agent-verifier")).toContainText("1 confirmed, 1 plausible");
    await expect(page.getByTestId("agent-database")).toContainText("Rule: the diff adds SQL");
    await expect(page.getByTestId("agent-ui")).toContainText("skipped");

    // A skipped check can be added for this PR; it applies from the next analysis.
    const ui = page.getByTestId("agent-ui");
    await ui.getByRole("button", { name: "Add to this PR" }).click();
    await expect(page.getByTestId("overrides-pending")).toBeVisible();
    await ui.getByRole("button", { name: "Undo add" }).click();
    await expect(page.getByTestId("overrides-pending")).toBeHidden();

    // The unanchored finding is speculative and hidden until asked for.
    await expect(page.getByText("Invented problem")).toBeHidden();
    await page.getByLabel(/Show speculative findings/).check();
    await expect(page.getByText("Invented problem")).toBeVisible();
  });

  test("renders untrusted PR text safely", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByText("Description", { exact: true }).click();
    await expect(page.getByText("[image: tracking pixel]")).toBeVisible();
    expect(await page.locator(".pr-body img").count()).toBe(0);
    expect(await page.evaluate(() => (window as unknown as { __pwned?: boolean }).__pwned)).toBeUndefined();
  });

  test("opens the finding behind a severity count on the list", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).getByRole("link", { name: "1 critical finding: open it" }).click();
    await expect(page).toHaveURL(/\/prs\/\d+$/);
    await expect(page.getByRole("tab", { name: /Assessment/ })).toHaveAttribute("aria-selected", "true");
    await expect(page.locator(".finding.is-current")).toContainText("GitHub token committed in config.py");
  });

  test("dismisses and reopens a finding", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: /Assessment/ }).click();
    const correctness = page.getByTestId("heading-correctness");
    await correctness.getByRole("button", { name: "Dismiss" }).click();
    await expect(correctness.getByText("Missing sort parameter raises KeyError")).toBeHidden();
    await page.getByText(/^Dismissed \(1\)/).click();
    const dismissed = page.locator("details.set-aside").filter({ hasText: /^Dismissed \(1\)/ });
    await dismissed.getByRole("button", { name: "Missing sort parameter raises KeyError" }).click();
    await dismissed.getByRole("button", { name: "Reopen" }).click();
    await expect(correctness.getByText("Missing sort parameter raises KeyError")).toBeVisible();
  });

  test("shows the diff with highlighting, inline findings and existing comments", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: "Changes" }).click();

    const tree = page.getByRole("complementary", { name: "Changed files" });
    await expect(tree.getByText("api.py")).toBeVisible();
    await expect(tree.getByText("generated", { exact: true })).toBeVisible();

    const apiFile = page.locator('[data-path="api.py"]');
    await expect(apiFile.locator(".hljs-keyword").first()).toBeVisible();
    await expect(apiFile.getByText("Sort parameter is injected into SQL")).toBeVisible();
    await expect(apiFile.getByText("bob commented on GitHub")).toBeVisible();

    // A finding is dismissed from its line, stays in place with Undo, and comes back.
    await apiFile.getByRole("button", { name: "Dismiss: Sort parameter is injected into SQL" }).click();
    const undo = apiFile.getByRole("button", { name: "Undo dismissing: Sort parameter is injected into SQL" });
    await expect(undo).toBeVisible();
    await apiFile.locator(".annot.is-dismissed").first().screenshot({ path: "test-results/diff-dismissed.png" });
    await undo.click();
    await expect(apiFile.getByRole("button", { name: "Dismiss: Sort parameter is injected into SQL" })).toBeVisible();

    // A finding is shortlisted for the review from its line, marked, and counted above the files.
    const shortlist = apiFile.getByRole("button", { name: "Shortlist for the review: Sort parameter is injected into SQL" });
    await shortlist.click();
    await expect(shortlist).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText(/1 shortlisted/)).toBeVisible();
    await apiFile.locator(".annot.is-shortlisted").first().screenshot({ path: "test-results/diff-shortlisted.png" });
    await shortlist.click();
    await expect(shortlist).toHaveAttribute("aria-pressed", "false");

    // The lock file is collapsed: it is never reviewed.
    await expect(page.locator('[data-path="package-lock.json"] table')).toHaveCount(0);

    await page.getByRole("button", { name: "Split" }).click();
    await expect(apiFile.locator("table.split")).toBeVisible();
    await page.getByRole("button", { name: "Unified" }).click();

    // Select new lines 9-10 and write a comment. (Line 11 gets the contract finding once the PR
    // is linked to the ledger's, and a comment on a finding's lines is not a miss.)
    await apiFile.locator("#L-RIGHT-9-api\\.py").click();
    await apiFile.locator("#L-RIGHT-10-api\\.py").click({ modifiers: ["Shift"] });
    await page.getByLabel("New comment").fill("Should count_orders be cached?");
    // A heading makes it count as a miss for the agents that cover it.
    await page.getByLabel("Heading").selectOption("performance");
    await page.getByRole("button", { name: "Add to review" }).click();
    await expect(apiFile.getByText("Should count_orders be cached?")).toBeVisible();
  });

  test("marks files viewed, steps through commits and works from the keyboard", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.keyboard.press("3");
    await expect(page.getByRole("tab", { name: "Changes" })).toHaveAttribute("aria-selected", "true");
    const tree = page.getByRole("complementary", { name: "Changed files" });
    await expect(tree.getByText("0 of 3 viewed")).toBeVisible();

    const apiFile = page.locator('[data-path="api.py"]');
    await apiFile.getByLabel("Viewed").check();
    await expect(tree.getByText("1 of 3 viewed")).toBeVisible();
    await expect(apiFile.locator("table")).toHaveCount(0);

    // Viewed survives a reload, because it is stored against the file's content.
    await page.reload();
    await page.keyboard.press("3");
    await expect(tree.getByText("1 of 3 viewed")).toBeVisible();

    // The current file is config.py (first in reading order); v marks it viewed.
    await page.keyboard.press("v");
    await expect(tree.getByText("2 of 3 viewed")).toBeVisible();
    // Reading order is config.py, api.py, package-lock.json: two steps reach the lock file.
    await page.keyboard.press("j");
    await page.keyboard.press("j");
    await page.keyboard.press("v");
    await expect(tree.getByText("3 of 3 viewed")).toBeVisible();
    // v toggles: back on api.py it unmarks the file.
    await page.keyboard.press("k");
    await page.keyboard.press("v");
    await expect(tree.getByText("2 of 3 viewed")).toBeVisible();
    await page.keyboard.press("v");
    await expect(tree.getByText("3 of 3 viewed")).toBeVisible();
    await page.keyboard.press("?");
    await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeHidden();

    await page.getByLabel("Commit", { exact: true }).selectOption({ index: 1 });
    await expect(page.getByText("One commit's changes. Switch to all changes to comment.")).toBeVisible();
    await expect(page.locator('[data-path="api.py"] td.num.selectable')).toHaveCount(0);
    await page.getByLabel("Commit", { exact: true }).selectOption("");
    await expect(page.locator('[data-path="api.py"]').getByLabel("Viewed")).toBeChecked();
    // Leave the files unviewed for the later tests, which read the diff.
    for (const path of ["api.py", "config.py", "package-lock.json"]) {
      await page.locator(`[data-path="${path}"]`).getByLabel("Viewed").uncheck();
    }
    await expect(tree.getByText("0 of 3 viewed")).toBeVisible();
  });

  test("asks about selected lines and follows a citation into the diff", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: "Changes" }).click();
    const apiFile = page.locator('[data-path="api.py"]');
    await apiFile.locator("#L-RIGHT-5-api\\.py").click();
    await apiFile.locator("#L-RIGHT-6-api\\.py").click({ modifiers: ["Shift"] });
    await page.getByRole("button", { name: "Ask about these lines" }).click();

    await expect(page.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("About api.py:5-6")).toBeVisible();
    await page.getByLabel("Question").fill("Where does sort reach the database?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();

    await expect(page.locator(".tool-step").getByText("read api.py:1-11")).toBeVisible();
    const citation = page.getByRole("button", { name: "api.py:6" });
    await expect(citation).toBeVisible();
    await expect(page.locator(".chat-question").first()).toContainText("Where does sort reach the database?");

    await citation.click();
    await expect(page.getByRole("tab", { name: "Changes" })).toHaveAttribute("aria-selected", "true");
    await expect(apiFile.locator("#L-RIGHT-6-api\\.py")).toBeInViewport();
  });

  test("remembers a chat answer as a note and edits repository settings", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.keyboard.press("4");
    await page.getByRole("button", { name: "Remember this" }).first().click();
    await page.getByLabel("Note to remember").fill("The sort column must come from an allow-list.");
    await page.getByRole("button", { name: "Save note" }).click();
    await expect(page.getByText("Saved to acme/shop notes.")).toBeVisible();

    await page.getByRole("link", { name: "Repository instructions and notes" }).click();
    await expect(page.getByRole("heading", { name: "acme/shop" })).toBeVisible();
    await expect(page.getByText("The sort column must come from an allow-list.")).toBeVisible();
    await expect(page.getByText("saved from chat")).toBeVisible();
    await page.getByLabel("Review instructions").fill("Flag any raw SQL.");
    await page.getByRole("button", { name: "Save instructions" }).click();
    await expect(page.getByText("Saved. The next analysis uses it.")).toBeVisible();

    // Back to the Repositories tab the page came from.
    await page.getByRole("link", { name: "← Settings" }).click();
    await expect(page.getByRole("tab", { name: "Repositories" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("1 PR · 1 note · has instructions")).toBeVisible();
    await page.getByRole("tab", { name: "Reviews" }).click();
    await page.getByLabel("New note").fill("All money is in cents.");
    await page.getByRole("button", { name: "Add note" }).click();
    await expect(page.getByText("All money is in cents.")).toBeVisible();
  });

  test("links a PR in another service from a suggestion", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Pull request URLs").fill("https://github.com/acme/ledger/pull/9");
    await page.getByRole("button", { name: "Analyse" }).click();
    await expect(page.getByRole("row", { name: /acme\/ledger#9/ }).locator(".run-state")).toHaveText("Analysed");

    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    const related = page.getByRole("region", { name: "Related changes" });
    await expect(related.getByText(/same ticket PAY-7/)).toBeVisible();
    await related.getByRole("button", { name: "Link" }).click();
    await expect(related.getByText("One change across services", { exact: false })).toBeVisible();
    await expect(related.getByRole("link", { name: /acme\/ledger#9/ })).toBeVisible();

    // The link shows from the other side too.
    await related.getByRole("link", { name: /acme\/ledger#9/ }).click();
    await expect(page.getByRole("heading", { name: /PAY-7 Read totals in cents/ })).toBeVisible();
    await expect(page.getByRole("region", { name: "Related changes" }).getByText("acme/shop#1")).toBeVisible();
  });

  test("generates, previews and posts a review", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: /Review/ }).click();

    await page.getByRole("button", { name: /Generate review|Regenerate/ }).click();
    const sqlDraft = page.locator(".draft").filter({ hasText: "Comment: Sort parameter is injected into SQL" });
    await expect(sqlDraft).toBeVisible();
    await expect(sqlDraft.getByText("Suggested change")).toBeVisible();
    await expect(page.getByLabel("Review summary")).toHaveValue("Two problems to fix.");

    await sqlDraft.getByLabel("Include in review").check();
    await expect(sqlDraft.getByLabel("Include in review")).toBeChecked();
    const keyErrorDraft = page.locator(".draft").filter({ hasText: "Validate the sort parameter" });
    await keyErrorDraft.getByLabel("Include in review").check();
    await expect(keyErrorDraft.getByLabel("Include in review")).toBeChecked();

    await page.getByLabel("Request changes").check();
    await page.getByRole("button", { name: "Preview what will be sent" }).click();
    const preview = page.getByTestId("preview");
    await expect(preview.getByText(/resembles a comment by bob/)).toBeVisible();
    await expect(preview).toContainText("REQUEST_CHANGES");
    await expect(preview).toContainText("3 inline comments");
    // The severity badges are drawn in the preview, not loaded from shields.io.
    await expect(preview.locator(".shield").first()).toBeVisible();
    // The preview is the only place with a working post button; a possible duplicate holds it.
    const post = preview.getByRole("button", { name: "Post review" });
    await expect(post).toBeDisabled();

    await preview.getByRole("button", { name: "Keep both" }).click();
    await post.click();
    await expect(page.getByRole("status")).toContainText("Posted.");

    // Writes only: GraphQL queries (linked issues) are reads sent as POST.
    const posts = (await githubRequests(page)).filter((r) => r.method === "POST" && r.path !== "/graphql");
    expect(posts).toHaveLength(1);
    const [request] = posts;
    expect(request?.token).toBe("github_pat_WRITABLE");
    expect(request?.path).toBe("/repos/acme/shop/pulls/1/reviews");
    expect(request?.body?.event).toBe("REQUEST_CHANGES");
    expect(request?.body?.body).toBe("Two problems to fix.");
    const comments = request?.body?.comments ?? [];
    expect(comments.map((c) => [c.path, c.line, c.side])).toEqual([
      ["api.py", 5, "RIGHT"],
      ["api.py", 6, "RIGHT"],
      ["api.py", 10, "RIGHT"],
    ]);
    expect(comments.find((c) => c.line === 6)?.body).toContain("```suggestion\n");
    // Each comment from a finding opens with severity and heading badges.
    expect(comments.find((c) => c.line === 6)?.body).toMatch(/^!\[\w+: [^\]]+\]\(https:\/\/img\.shields\.io\/badge\//);
    expect(comments.find((c) => c.line === 10)).toMatchObject({ start_line: 9 });

    // Every GitHub read used the read-only token.
    const reads = (await githubRequests(page)).filter((r) => r.method === "GET");
    expect(new Set(reads.map((r) => r.token))).toEqual(new Set(["github_pat_READONLY"]));
  });

  test("edits an agent prompt as a new version and resets it", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("link", { name: "Agents" }).click();
    await expect(page.getByTestId("agent-row-security")).toContainText("always");
    // The hand-written performance comment counts as a miss for the agents covering it.
    await expect(page.getByTestId("agent-row-performance")).toContainText("1 missed");
    await page.getByRole("link", { name: "Testing" }).click();
    const editor = page.getByLabel("Prompt");
    await expect(editor).toHaveValue(/^Look for:/);
    await editor.fill("Look for missing tests only.");
    await page.getByLabel("Compare with default").check();
    await expect(page.getByTestId("prompt-diff")).toContainText("+ Look for missing tests only.");
    // Try the unsaved text on the PR already assessed; the worker runs it and the page updates.
    await page.getByRole("button", { name: "Try this text" }).click();
    await expect(page.getByTestId("trial-result")).toContainText("compared with version 1 in its last assessment");
    await expect(page.getByTestId("trial-result")).toContainText("No difference");
    await page.getByRole("button", { name: "Save as new version" }).click();
    await expect(page.getByRole("heading", { name: /Prompt\s+version 2/ })).toBeVisible();
    await page.getByRole("button", { name: "Reset to default" }).click();
    await expect(page.getByRole("heading", { name: /Prompt\s+version 3/ })).toBeVisible();
    await expect(editor).toHaveValue(/^Look for:\n- Changed or new behaviour/);
  });

  test("exports the assessment and review as Markdown", async ({ page }) => {
    await page.goto("/");
    // A posted PR has left the to-review list.
    await page.getByLabel("Show").selectOption("done");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    const downloading = page.waitForEvent("download");
    await page.getByText("Priority, tags, export and cost").click();
    await page.getByRole("button", { name: "Download .md" }).click();
    const download = await downloading;
    expect(download.suggestedFilename()).toBe("acme-shop-1-review.md");
    const path = await download.path();
    const text = readFileSync(path, "utf-8");
    expect(text).toMatch(/^# PAY-7 Sortable orders\n/);
    expect(text).toContain("**Needs changes**");
    expect(text).toContain("## Linked pull requests\n\n- [acme/ledger#9]");
    expect(text).toContain("### 1. [critical] GitHub token committed in config.py");
    expect(text).toContain("**`api.py:6`** (posted)");
    expect(text).toContain("## Posted to GitHub\n\n- [request changes]");
    await expect(page.getByRole("status").filter({ hasText: "Saved acme-shop-1-review.md." })).toBeVisible();

    // What it all cost, per PR and per kind of call.
    await page.getByRole("link", { name: "Costs" }).click();
    await expect(page.getByTestId("cost-by-pr")).toContainText("acme/shop#1");
    await expect(page.getByTestId("cost-by-purpose")).toContainText("Specialist reviews");
  });

  test("asks before an analysis estimated above the limit", async ({ page }) => {
    await page.goto("/settings");
    const askAbove = page.getByLabel("Ask first above");
    await askAbove.fill("0");
    await page.getByRole("button", { name: "Save spending limits" }).click();
    await expect(page.getByText("Saved. New analyses use it.")).toBeVisible();

    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("button", { name: "Re-analyse" }).click();
    const prompt = page.getByTestId("estimate-prompt");
    await expect(prompt).toContainText("This analysis may cost about $");
    await prompt.getByRole("button", { name: "Security and correctness only" }).click();
    await expect(prompt).toBeHidden();
    await expect(page.locator(".run-state").getByText("Analysed", { exact: true })).toBeVisible({ timeout: 20_000 });
    await page.getByRole("tab", { name: /Assessment/ }).click();
    await page.getByText(/Checks: \d+ ran, \d+ skipped/).click();
    await expect(page.getByTestId("agent-database")).toContainText("you chose to run only security and correctness");

    await page.goto("/settings");
    await page.getByLabel("Ask first above").fill("1");
    await page.getByRole("button", { name: "Save spending limits" }).click();
    await expect(page.getByText("Saved. New analyses use it.")).toBeVisible();
  });

  test("shows commits pushed since the analysis", async ({ page }) => {
    await page.request.get("/e2e/push-commit");
    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    const row = page.getByRole("row", { name: /acme\/shop#1/ });
    await row.locator(".pr-link").click();
    await page.getByRole("button", { name: "Check for new commits" }).click();

    const notice = page.getByRole("region", { name: "Changes since this analysis" });
    await expect(notice).toContainText("1 new commit since this analysis: 1 file in the PR changes differently.");
    await notice.getByText("New commits (1)").click();
    await expect(notice.locator("li").filter({ hasText: "more" })).toBeVisible();
    await notice.getByText("Files that change differently (1)").click();
    await expect(notice.getByText("api.py")).toBeVisible();

    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    await expect(row.getByText("1 new commit")).toBeVisible();
    await expect(page.getByText(/Last checked/)).toBeVisible();

    // Re-checking reviews only the changed file and keeps the rest.
    await row.locator(".pr-link").click();
    await notice.getByRole("button", { name: "Re-check what changed" }).click();
    await expect(notice).toBeHidden({ timeout: 20_000 });
    await page.getByRole("tab", { name: /Assessment/ }).click();
    await page.getByText(/Checks: \d+ ran, \d+ skipped/).click();
    await expect(page.getByTestId("incremental")).toContainText("re-checked 1 changed file(s)");
    await expect(page.getByTestId("agent-security")).toContainText("kept from the last analysis");
    // The earlier problems are still there, so nothing is fixed. (The run before ran only security
    // and correctness, so the contract check's finding counts as new.)
    await expect(page.getByTestId("tracking")).toContainText(/Since the last analysis: \d+ new, [1-9]\d* still open, 0 fixed\./);
    await expect(page.getByText("still open").first()).toBeVisible();

    // Only what changed since the last analysis, read-only.
    await page.getByRole("tab", { name: "Changes" }).click();
    const show = page.getByLabel("Commit", { exact: true });
    await show.selectOption({ label: await show.locator("option", { hasText: "Since the last analysis" }).innerText() });
    await expect(page.getByTestId("since-note")).toBeVisible();
    await expect(page.locator("[data-path]")).toHaveCount(1);
    await expect(page.locator('[data-path="api.py"]')).toBeVisible();
  });

  test("follows up on the posted review: the author's reply, your points, and your answer", async ({ page }) => {
    await page.request.get("/e2e/author-reply");
    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    const row = page.getByRole("row", { name: /acme\/shop#1/ });
    await row.locator(".pr-link").click();
    await page.getByRole("button", { name: "Check for new commits" }).click();
    await page.getByRole("tab", { name: /Follow-up/ }).click();
    await expect(page.getByTestId("fu-remaining")).toContainText(/\d+ of 3 remaining/);

    // The reply is read and checked against the code; the model's suggestion fills the box.
    await page.getByRole("button", { name: "Follow-up review" }).click();
    const thread = page.locator(".fu-thread").filter({ hasText: "validated by the router" });
    await expect(thread.getByTestId("reply-check")).toContainText("Your comment stands", { timeout: 20_000 });
    const box = thread.getByLabel("Your reply on api.py line 6");
    await expect(box).toHaveValue("The value still goes into the query unchecked.");
    await thread.getByRole("button", { name: "Save reply" }).click();
    await expect(thread.getByText(/goes out with your next post/)).toBeVisible();

    // Your own point is checked against the code and joins the review as a selected comment.
    await page.getByLabel("Points to check").fill("Does count_orders read every row?");
    await page.getByRole("button", { name: "Check these points" }).click();
    await expect(page.locator(".fu-points-run").first()).toContainText("holds", { timeout: 20_000 });

    await page.getByRole("button", { name: "Open the Review tab" }).click();
    await page.getByRole("button", { name: "Preview what will be sent" }).click();
    const preview = page.getByTestId("preview");
    await expect(preview.getByText("Reply 1 of 1")).toBeVisible();
    await expect(preview).toContainText("This counts every order on each call");
    const keep = preview.getByRole("button", { name: "Keep both" });
    if ((await keep.count()) > 0) await keep.click();
    await preview.getByRole("button", { name: "Post review" }).click();
    await expect(page.getByRole("status")).toContainText("Posted.");

    const replies = (await githubRequests(page)).filter((r) => r.method === "POST" && r.path.endsWith("/replies"));
    expect(replies).toHaveLength(1);
    expect(replies[0]?.token).toBe("github_pat_WRITABLE");
    expect(replies[0]?.body?.body).toBe("The value still goes into the query unchecked.");
  });

  test("makes a dismissal rule from a finding and manages it", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: /Assessment/ }).click();
    const card = page.locator(".finding").filter({ hasText: "Missing sort parameter raises KeyError" }).first();
    await card.getByRole("button", { name: "Don't raise this here again…" }).click();
    await card.getByLabel("Text in the finding").fill("KeyError");
    await card.getByRole("button", { name: "Save rule and dismiss" }).click();
    await expect(page.locator("details.set-aside").getByText("Missing sort parameter raises KeyError").first()).toBeAttached();

    await page.getByRole("link", { name: "Rules" }).click();
    const row = page.getByTestId(/^rule-\d+$/);
    await expect(row).toHaveCount(1);
    await expect(row).toContainText('Correctness findings mentioning "KeyError" in acme/shop');
    await row.getByRole("button", { name: "Delete" }).click();
    await expect(page.getByText("No rules yet.")).toBeVisible();
  });

  test("draws the flow, selects a part and opens its code", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: "Diagram" }).click();
    const canvas = page.getByTestId("diagram-canvas");
    await expect(canvas.getByTestId("flow-node-list_orders")).toContainText("list_orders");
    await expect(canvas.getByTestId("flow-node-orders")).toContainText("orders table");
    // The model said "added" for a line the PR did not change: shown as unchanged, with the claim.
    await expect(canvas.getByTestId("flow-node-ghost")).toContainText("said added, not shown in the diff");
    await expect(canvas.locator(".react-flow__edge")).toHaveCount(2);
    await expect(canvas.locator(".flow-inferred")).toHaveCount(1);

    // A click selects the part; the side panel opens its code.
    await canvas.getByTestId("flow-node-list_orders").click();
    const selected = page.getByTestId("diagram-selected");
    await expect(selected).toContainText("list_orders");
    await selected.getByRole("button", { name: "Open code" }).click();
    await expect(page.getByRole("tab", { name: "Changes" })).toHaveAttribute("aria-selected", "true");
    await expect(page.locator('[data-path="api.py"]')).toBeVisible();
  });

  test("probes a function in the sandbox and replays the run", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    // From a file in the diff to its functions.
    await page.getByRole("tab", { name: /Changes/ }).click();
    await page.locator('[data-path="api.py"]').getByRole("button", { name: "Probe" }).click();
    await expect(page.getByRole("tab", { name: "Probe" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("heading", { name: "list_orders" })).toBeVisible();

    // Nothing runs until the repository is allowed to.
    await expect(page.getByText("Running code is off for acme/shop.")).toBeVisible();
    await page.getByRole("button", { name: "Allow running code from acme/shop" }).click();
    await expect(page.getByText("Running code is off for acme/shop.")).toBeHidden();

    // The model proposes a stub for the database and two cases.
    await page.getByRole("button", { name: "Suggest cases and stubs" }).click();
    const missing = page.getByRole("article", { name: "no sort parameter" });
    await expect(missing).toBeVisible();
    await expect(missing.getByText("Expect: raises KeyError")).toBeVisible();
    await missing.getByRole("button", { name: "Run" }).click();
    await expect(missing.getByText("Pass")).toBeVisible();
    await expect(missing.getByText("Raised KeyError: 'sort'")).toBeVisible();

    // Record the other case's steps, run it, and see the stubbed database call.
    const sorted = page.getByRole("article", { name: "sorted by id" });
    await sorted.getByRole("button", { name: "Change" }).click();
    const form = page.getByRole("form", { name: "Change the probe" });
    await form.getByRole("checkbox", { name: "Record each step, to replay the run" }).check();
    await form.getByRole("button", { name: "Save" }).click();
    await page.getByRole("article", { name: "sorted by id" }).getByRole("button", { name: "Run" }).click();
    const ran = page.getByRole("article", { name: "sorted by id" });
    await expect(ran.getByText("db.execute('SELECT * FROM orders ORDER BY id')")).toBeVisible();
    await expect(ran.getByText(/^Returned <MagicMock/)).toBeVisible();

    // Step through it in the code, then follow it over the diagram.
    await ran.getByRole("button", { name: "Replay step by step" }).click();
    const replay = page.getByRole("region", { name: "Replay" });
    await expect(replay.getByText(/^Step 1 of \d+/)).toBeVisible();
    await replay.getByRole("button", { name: "Next", exact: true }).click();
    await replay.getByRole("button", { name: "Next", exact: true }).click();
    await expect(replay.locator(".probe-code li.is-current")).toContainText('query = f"SELECT * FROM orders ORDER BY {sort}"');
    await expect(replay.locator(".probe-locals")).toContainText("'id'");
    await replay.getByRole("button", { name: "Follow it on the diagram" }).click();
    const bar = page.getByRole("region", { name: "Probe replay" });
    await expect(bar).toContainText("Following a probe run");
    await expect(page.getByTestId("flow-node-list_orders")).toHaveClass(/flow-replay-now/);
    await expect(page.getByTestId("flow-node-count")).toHaveClass(/flow-replay-idle/);
    await bar.getByRole("button", { name: "Back to the code" }).click();
    await expect(page.getByRole("region", { name: "Replay" })).toBeVisible();
    await page.getByRole("button", { name: "Close the replay" }).click();

    // Your own words become a probe to check before it runs.
    await page.getByLabel("Describe a call").fill("sort by name");
    await page.getByRole("button", { name: "Make a probe" }).click();
    const typed = page.getByRole("article", { name: "sort by name" });
    await expect(typed.getByText("from your words")).toBeVisible();
    await expect(typed.getByRole("button", { name: "Run" })).toBeEnabled();

    // A run becomes a draft comment, left for you to select in the Review tab.
    await missing.getByRole("button", { name: "Draft a review comment" }).click();
    await expect(missing.getByText(/Drafted on api\.py:5/)).toBeVisible();

    // Settings list the sandbox and the repository allowed to run code.
    await page.goto("/settings#probing");
    const probing = page.locator("section", { has: page.getByRole("heading", { name: "Probing" }) });
    await expect(probing.getByRole("radio", { name: /This machine \(tests only\)/ })).toBeChecked();
    await expect(probing.getByRole("checkbox", { name: "acme/shop" })).toBeChecked();
  });

  test("keeps the tab bar and a file's header pinned above its lines while scrolling", async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 600 });
    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByRole("tab", { name: /Changes/ }).click();
    const file = page.locator('[data-path="api.py"]');
    await expect(file).toBeVisible();
    // Scroll into api.py: its header must stick right under the tab bar, not inside the file.
    await file.evaluate((el) => {
      window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY + 60);
    });
    await expect(async () => {
      const tabbar = await page.locator(".pr-tabbar").boundingBox();
      const head = await file.locator(".file-head").boundingBox();
      expect(tabbar?.y).toBeGreaterThanOrEqual(0);
      expect(Math.round(head?.y ?? 0)).toBe(Math.round((tabbar?.y ?? 0) + (tabbar?.height ?? 0)));
    }).toPass();
  });

  test("tags a PR on its page and filters the list by the tag", async ({ page }) => {
    await page.goto("/");
    // Reviewed by now (an earlier test posted on it), so "To review" hides it.
    await page.getByLabel("Show").selectOption("all");
    await page.getByRole("row", { name: /acme\/shop#1/ }).locator(".pr-link").click();
    await page.getByText("Priority, tags, export and cost").click();
    await page.getByLabel("Add a tag").fill("Back  Merge");
    await page.getByLabel("Add a tag").press("Enter");
    await expect(page.getByRole("button", { name: "Remove tag back merge" })).toBeVisible();

    await page.goto("/");
    await page.getByLabel("Show").selectOption("all");
    const row = page.getByRole("row", { name: /acme\/shop#1/ });
    await row.getByRole("button", { name: "back merge" }).click();
    await expect(page.getByLabel("Tag", { exact: true })).toHaveValue("back merge");
    await expect(row).toBeVisible();
  });

  test("shows the stored credentials masked and saves a new one", async ({ page }) => {
    await page.goto("/settings");
    await page.getByRole("tab", { name: "Credentials" }).click();
    // Already in the credential store (seeded by the test server): shown, not asked for again.
    const acme = page.getByRole("region", { name: "GitHub access for acme" });
    await expect(acme).toContainText("github_pat_****1234");
    await expect(acme).toContainText("github_pat_****5678");

    const key = "sk-ant-api03-e2ee2ee2ee2ee2ee9876";
    const anthropic = page.getByTestId("secret-anthropic");
    await anthropic.getByLabel("Anthropic API key").fill(key);
    await anthropic.getByRole("button", { name: "Save" }).click();
    await expect(anthropic).toContainText("sk-ant-****9876");
    // The value itself never comes back to the page.
    expect(await page.content()).not.toContain(key);
  });

  test("connects an owner through the GitHub CLI", async ({ page }) => {
    await page.goto("/settings");
    await page.getByRole("tab", { name: "Credentials" }).click();
    // The test server's fake gh has two accounts; its fake GitHub lists acme and labs for one.
    await page.getByLabel("GitHub CLI account").selectOption("Personal");
    await expect(page.getByRole("checkbox", { name: /acme/ })).toBeDisabled();
    await page.getByRole("checkbox", { name: "labs" }).check();
    await page.getByRole("button", { name: "Connect", exact: true }).click();

    const labs = page.getByRole("region", { name: "GitHub access for labs" });
    await expect(labs).toContainText("Reads through the GitHub CLI. Posts through the GitHub CLI.");
    await labs.getByRole("button", { name: "Test" }).click();
    await expect(labs).toContainText("authenticates as Personal");
    await expect(labs).toContainText("scopes: gist, read:org, repo");
    // The token never reaches the page.
    expect(await page.content()).not.toContain("gho_");
  });

  test("reviews the linked PRs as one feature, with a focus note", async ({ page }) => {
    await page.goto("/");
    await page
      .getByLabel("Pull request URLs")
      .fill(`${PR_URL}\nhttps://github.com/acme/ledger/pull/9\nCheck the order total stays in cents end to end.`);
    const summary = page.getByLabel("What will be analysed");
    await expect(summary).toContainText("2 pull requests");
    await expect(summary).toContainText("Focus: Check the order total stays in cents end to end.");
    await page.getByLabel("How to review them").selectOption("feature");
    await page.getByLabel("Feature name").fill("Order totals in cents");
    await page.getByRole("button", { name: "Analyse feature" }).click();

    await expect(page).toHaveURL(/\/features\/\d+$/);
    await expect(page.getByRole("heading", { name: "Order totals in cents" })).toBeVisible();
    await expect(page.getByLabel("Focus note")).toHaveValue("Check the order total stays in cents end to end.");
    // Once both are analysed and cross-checked, the model writes the overview.
    await expect(page.getByText("The shop renames the order total; the ledger reads it.")).toBeVisible();
    await expect(page.getByText("— The consumer must accept the new field first.")).toBeVisible();
    await expect(page.getByRole("region", { name: /Between the PRs/ })).toBeVisible();
    await expect(page.getByRole("region", { name: /Findings in the PRs/ })).toBeVisible();
    // The PRs' diagrams joined, with the overview's link from the shop to the ledger.
    const flow = page.getByRole("region", { name: "The flow across the PRs" });
    await expect(flow).toContainText("1 connection between the PRs");
    await expect(flow.getByTestId("flow-node-count")).toBeVisible();
    await page.screenshot({ path: "test-results/feature-page.png", fullPage: true });
    await flow.screenshot({ path: "test-results/feature-diagram.png" });

    // The switcher: the feature and its PRs one click or one key apart, each PR on the tab you left it.
    const switcher = page.getByRole("navigation", { name: "Pull requests in this feature" });
    await expect(switcher.getByRole("link", { name: /Order totals in cents/ })).toHaveAttribute("aria-current", "page");
    await switcher.getByRole("link", { name: /ledger#9/ }).click();
    await expect(page).toHaveURL(/\/prs\/\d+$/);
    const onPr = page.getByRole("navigation", { name: "Pull requests in this feature" });
    await expect(onPr.getByRole("link", { name: /ledger#9/ })).toHaveAttribute("aria-current", "page");
    await page.getByRole("tab", { name: /Changes/ }).click();
    await page.screenshot({ path: "test-results/feature-pr-page.png" });
    await page.keyboard.press("[");
    await expect(onPr.getByRole("link", { name: /shop#1/ })).toHaveAttribute("aria-current", "page");
    await page.keyboard.press("]");
    await expect(onPr.getByRole("link", { name: /ledger#9/ })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("tab", { name: /Changes/ })).toHaveAttribute("aria-selected", "true");
    await onPr.getByRole("link", { name: /Order totals in cents/ }).click();
    await expect(page.getByRole("heading", { name: "Order totals in cents" })).toBeVisible();

    // The list shows the two PRs under the feature, and the PR page links back to it.
    await page.getByRole("link", { name: "Pull requests" }).first().click();
    const feature = page.locator(".feature-row");
    await expect(feature.getByRole("link", { name: "Order totals in cents" })).toBeVisible();
    // The shop PR was reviewed earlier, so the "To review" filter leaves only the ledger's.
    await expect(page.locator(".is-feature-member")).toHaveCount(1);
    await expect(feature).toContainText("1 more hidden by filters");
    await page.screenshot({ path: "test-results/feature-list.png", fullPage: true });
    await page.getByRole("row", { name: /acme\/ledger#9/ }).locator(".pr-link").click();
    await expect(page.getByRole("link", { name: /Order totals in cents \(2 PRs\)/ })).toBeVisible();

    // The same PRs as a batch: checked again for the PR that differs, with a batch overview.
    await page.getByRole("link", { name: /Order totals in cents \(2 PRs\)/ }).click();
    await page.getByLabel("Review as").selectOption("batch");
    await expect(page.getByRole("heading", { name: "The batch as a whole" })).toBeVisible();
    await expect(page.getByText("Both PRs move to the same client; the ledger leaves out its lockfile.")).toBeVisible();
    await expect(page.getByRole("heading", { name: "PRs that differ from the rest" })).toBeVisible();
    await expect(page.getByText("— Reads the new field.")).toBeVisible();
    await page.screenshot({ path: "test-results/batch-page.png", fullPage: true });
    // A batch has no flow between its PRs to draw.
    await expect(page.getByRole("region", { name: "The flow across the PRs" })).toHaveCount(0);

    // Every PR's review in one post: approve both, preview them together, then post.
    const writesBefore = (await githubRequests(page)).filter((r) => r.method === "POST" && r.path !== "/graphql").length;
    const reviews = page.getByRole("region", { name: /Review comments/ });
    await reviews.getByLabel("Verdict on GitHub for acme/shop#1").selectOption("APPROVE");
    await reviews.getByLabel("Verdict on GitHub for acme/ledger#9").selectOption("APPROVE");
    await reviews.getByRole("button", { name: "Preview all 2 reviews" }).click();
    const sheet = page.getByTestId("post-all-preview");
    await expect(sheet.getByRole("listitem", { name: "Review of acme/shop#1" })).toContainText("Approve");
    await expect(sheet.getByRole("listitem", { name: "Review of acme/ledger#9" })).toContainText("Approve");
    await sheet.screenshot({ path: "test-results/post-all-preview.png" });
    // Nothing is sent by the preview.
    const afterPreview = (await githubRequests(page)).filter((r) => r.method === "POST" && r.path !== "/graphql");
    expect(afterPreview).toHaveLength(writesBefore);
    await sheet.getByRole("button", { name: "Post 2 reviews" }).click();
    const posted = page.getByRole("status", { name: "Posted reviews" });
    await expect(posted).toContainText("acme/shop#1 posted.");
    await expect(posted).toContainText("acme/ledger#9 posted.");
    const writes = (await githubRequests(page)).filter((r) => r.method === "POST" && r.path !== "/graphql").slice(writesBefore);
    expect(writes.map((r) => [r.path, r.body?.event, r.token])).toEqual([
      ["/repos/acme/shop/pulls/1/reviews", "APPROVE", "github_pat_WRITABLE"],
      ["/repos/acme/ledger/pulls/9/reviews", "APPROVE", "github_pat_WRITABLE"],
    ]);
  });

  test("refuses API calls without the session token or from another origin", async ({ page }) => {
    await page.goto("/");
    const results = await page.evaluate(async () => {
      const noToken = await fetch("/api/prs");
      const token = document.querySelector<HTMLMetaElement>('meta[name="assay-token"]')?.content ?? "";
      const withToken = await fetch("/api/prs", { headers: { "x-assay-token": token } });
      return { noToken: noToken.status, withToken: withToken.status };
    });
    expect(results).toEqual({ noToken: 401, withToken: 200 });

    // Even with the right token, a state change from another origin is refused.
    const token = await page.evaluate(
      () => document.querySelector<HTMLMetaElement>('meta[name="assay-token"]')?.content ?? "",
    );
    const crossOrigin = await page.request.post("/api/prs", {
      headers: { "x-assay-token": token, origin: "https://evil.example.com" },
      data: { urls: [PR_URL] },
    });
    expect(crossOrigin.status()).toBe(403);
    const sameOrigin = await page.request.post("/api/prs", {
      headers: { "x-assay-token": token, origin: "http://127.0.0.1:8790" },
      data: { urls: ["not a url"] },
    });
    expect(sameOrigin.status()).toBe(200);
    const response = await page.request.get("/");
    expect(response.headers()["content-security-policy"]).toContain("img-src 'self' data:");
  });
});
