import { expect, test, type Locator, type Page } from "@playwright/test";

// The README's screenshots and walkthrough video, recorded against scripts/demo_server.py with
// public PRs already analysed (see "Screenshots and the walkthrough video" in the README):
//
//   npx playwright test -c playwright.demo.config.ts
//
// "prepare" waits for the slow model calls (drafts, a chat answer) without recording, so the
// video shows their results instead of a spinner. Nothing is posted: the demo server holds no
// write access, and the walkthrough stops at the preview.

const MAIN = /django\/django#18539/;
const TOKENS = "django/contrib/auth/tokens.py";
// A PR the app has not seen: each recording needs a new one (the app has no way to remove one).
const PASTE = process.env.DEMO_PASTE ?? "https://github.com/celery/celery/pull/10971";
const PASTED = PASTE.replace(/^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+).*$/, "$1#$2");
const IMAGES = "../docs/images";
const QUESTION = "Can someone who knows their own pk recover the key from their reset link?";
const SLOW = 15 * 60_000;

async function openMain(page: Page): Promise<void> {
  await page.goto("/");
  await page.getByRole("row", { name: MAIN }).locator(".pr-link").click();
  await expect(page.getByRole("tab", { name: /Assessment/ })).toBeVisible();
}

function line(page: Page, n: number): Locator {
  return page.locator(`[data-path="${TOKENS}"]`).locator(`[id="L-RIGHT-${String(n)}-${TOKENS}"]`);
}

test.describe.serial("README media", () => {
  test("prepare: drafts and a chat answer", async ({ page }) => {
    test.setTimeout(SLOW);
    await openMain(page);

    await page.getByRole("tab", { name: /^Review/ }).click();
    if ((await page.locator(".draft").count()) === 0) {
      await page.getByRole("button", { name: /Generate review/ }).click();
      await expect(page.locator(".draft").first()).toBeVisible({ timeout: SLOW });
    }

    await page.getByRole("tab", { name: /^Chat/ }).click();
    if ((await page.locator(".chat-question").count()) === 0) {
      await page.getByRole("tab", { name: /^Changes/ }).click();
      await line(page, 152).click();
      await line(page, 157).click({ modifiers: ["Shift"] });
      await page.getByRole("button", { name: "Ask about these lines" }).click();
      await page.getByLabel("Question").fill(QUESTION);
      await page.getByRole("button", { name: "Ask", exact: true }).click();
      await expect(page.locator(".chat-answer").first()).toBeVisible({ timeout: SLOW });
      await expect(page.getByText("Working on it…")).toBeHidden({ timeout: SLOW });
    }
  });

  test.describe("recorded", () => {
    test("walkthrough, with screenshots along the way", async ({ page }) => {
      test.setTimeout(SLOW);
      await page.addInitScript(drawCursor);
      const ui = new Director(page);

      // Paste a link: the PR is fetched and the analysis starts, live.
      await page.goto("/");
      await ui.pause(1500);
      await ui.click(page.getByLabel("Pull request URLs"));
      await page.getByLabel("Pull request URLs").pressSequentially(PASTE, { delay: 18 });
      await ui.pause(500);
      await ui.click(page.getByRole("button", { name: "Analyse" }));
      const pasted = page.getByRole("row", { name: PASTED });
      await expect(pasted).toBeVisible();
      await ui.pause(2000);
      await ui.shot("dashboard");
      await ui.click(pasted.locator(".pr-link"));
      await ui.pause(3000);

      // The analysed PR: verdict, risk and the overview.
      await ui.click(page.getByRole("link", { name: "Pull requests" }).first());
      await ui.pause(800);
      await ui.click(page.getByRole("row", { name: MAIN }).locator(".pr-link"));
      await ui.pause(2500);
      await ui.shot("overview");
      await ui.scroll(700);
      await ui.pause(1500);
      await ui.scroll(-700);

      // The assessment under nine headings, with what the verifier confirmed.
      await ui.click(page.getByRole("tab", { name: /^Assessment/ }));
      await ui.pause(1000);
      await ui.scrollTo(page.locator(".finding").first(), "top");
      await ui.pause(2500);
      await ui.shot("assessment");
      await ui.scroll(500);
      await ui.pause(1500);

      // The diff with the findings under the lines they point at.
      await ui.click(page.getByRole("tab", { name: /^Changes/ }));
      await ui.pause(1000);
      await ui.scrollTo(page.locator(`[data-path="${TOKENS}"] .annot`).first());
      await ui.scroll(250);
      await ui.pause(3000);
      await ui.shot("diff");

      // A question about selected lines, answered with citations into the diff.
      await ui.click(page.getByRole("tab", { name: /^Chat/ }));
      await ui.pause(1000);
      await ui.scrollTo(page.locator(".chat-answer").first());
      await ui.pause(3500);
      await ui.shot("chat");

      // The flow of the change, drawn from the diff; a part opens its findings and code.
      await ui.click(page.getByRole("tab", { name: /^Diagram/ }));
      await ui.pause(1000);
      await ui.scrollTo(page.getByTestId("diagram-canvas"), "top");
      await ui.pause(800);
      await ui.click(page.locator(".flow-card").filter({ hasText: "PasswordResetTokenGenerator" }));
      await ui.pause(2500);
      await ui.shot("diagram");

      // Drafts from the findings, chosen and previewed exactly as they would be posted.
      await ui.click(page.getByRole("tab", { name: /^Review/ }));
      await ui.pause(1500);
      const drafts = page.getByLabel("Include in review");
      for (const i of [0, 1]) {
        if (!(await drafts.nth(i).isChecked())) await ui.click(drafts.nth(i));
      }
      await ui.pause(800);
      await ui.shot("drafts");
      await ui.click(page.getByRole("button", { name: "Preview what will be sent" }));
      await ui.scrollTo(page.getByTestId("preview"));
      await ui.pause(3500);
      await ui.shot("preview");

      // Where the money went, and the reviewers you can tune.
      await ui.click(page.getByRole("link", { name: "Costs" }));
      await ui.pause(2500);
      await ui.shot("costs");
      await ui.click(page.getByRole("link", { name: "Agents" }));
      await ui.pause(2500);

      // Back to the pasted PR, a minute into its analysis: the agents at work.
      await ui.click(page.getByRole("link", { name: "Pull requests" }).first());
      await ui.pause(1000);
      await ui.click(page.getByRole("row", { name: PASTED }).locator(".pr-link"));
      await ui.pause(3500);
      await ui.shot("live-run");
      await ui.pause(1500);
    });
  });
});

/** Moves a visible pointer between actions, as a person would, and takes the screenshots. */
class Director {
  constructor(private readonly page: Page) {}

  async pause(ms: number): Promise<void> {
    await this.page.waitForTimeout(ms);
  }

  async click(target: Locator): Promise<void> {
    await target.scrollIntoViewIfNeeded();
    const box = await target.boundingBox();
    if (box) await this.page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 20 });
    await this.pause(250);
    await target.click();
    await this.pause(400);
  }

  async scroll(dy: number): Promise<void> {
    const steps = 12;
    for (let i = 0; i < steps; i++) {
      await this.page.mouse.wheel(0, dy / steps);
      await this.pause(40);
    }
  }

  /** Scrolls smoothly to the target: centred, or with its top just under the sticky tab bar. */
  async scrollTo(target: Locator, at: "center" | "top" = "center"): Promise<void> {
    await target.evaluate((el, top) => {
      if (top) window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 110, behavior: "smooth" });
      else el.scrollIntoView({ behavior: "smooth", block: "center" });
    }, at === "top");
    await this.pause(900);
  }

  async shot(name: string): Promise<void> {
    await this.page.evaluate(() => {
      document.getElementById("demo-cursor")?.style.setProperty("display", "none");
    });
    await this.page.screenshot({ path: `${IMAGES}/${name}.png` });
    await this.page.evaluate(() => {
      document.getElementById("demo-cursor")?.style.removeProperty("display");
    });
  }
}

/** A pointer drawn into the page, since the recording leaves the real one out. */
function drawCursor(): void {
  window.addEventListener("DOMContentLoaded", () => {
    const dot = document.createElement("div");
    dot.id = "demo-cursor";
    Object.assign(dot.style, {
      position: "fixed",
      left: "-40px",
      top: "-40px",
      width: "18px",
      height: "18px",
      marginLeft: "-9px",
      marginTop: "-9px",
      borderRadius: "50%",
      background: "rgba(37, 99, 235, 0.35)",
      border: "2px solid rgba(37, 99, 235, 0.9)",
      pointerEvents: "none",
      zIndex: "2147483647",
      transition: "transform 120ms ease",
    });
    document.body.appendChild(dot);
    document.addEventListener("mousemove", (e) => {
      dot.style.left = `${String(e.clientX)}px`;
      dot.style.top = `${String(e.clientY)}px`;
    });
    document.addEventListener("mousedown", () => {
      dot.style.transform = "scale(0.7)";
    });
    document.addEventListener("mouseup", () => {
      dot.style.transform = "";
    });
  });
}
