import { defineConfig } from "@playwright/test";

// Records the README's screenshots and walkthrough video against a running demo server
// (scripts/demo_server.py), which reviews real public PRs; see demo/walkthrough.spec.ts.
// Not part of the e2e tests or the gate.
const baseURL = process.env.DEMO_URL ?? "http://127.0.0.1:8792";

export default defineConfig({
  testDir: "./demo",
  outputDir: "./demo-results",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL,
    channel: "msedge",
    viewport: { width: 1440, height: 900 },
    colorScheme: "light",
    // The walkthrough's video; "prepare" is recorded too, and its video can be thrown away.
    video: { mode: "on", size: { width: 1440, height: 900 } },
  },
});
