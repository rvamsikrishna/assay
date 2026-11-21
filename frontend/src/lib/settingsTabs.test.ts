import { describe, expect, it } from "vitest";

import { parseSettingsTab, settingsPath } from "./settingsTabs";

describe("parseSettingsTab", () => {
  it("reads a known tab from the hash", () => {
    expect(parseSettingsTab("#credentials")).toBe("credentials");
    expect(parseSettingsTab("#Probing")).toBe("probing");
    expect(parseSettingsTab("repositories")).toBe("repositories");
  });

  it("opens General for no hash or an unknown one", () => {
    expect(parseSettingsTab("")).toBe("general");
    expect(parseSettingsTab("#")).toBe("general");
    expect(parseSettingsTab("#spending")).toBe("general");
  });
});

describe("settingsPath", () => {
  it("leaves the hash off for General", () => {
    expect(settingsPath("general")).toBe("/settings");
    expect(settingsPath("reviews")).toBe("/settings#reviews");
  });
});
