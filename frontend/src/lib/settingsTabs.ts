/** The Settings page's tabs, in order. The key is the URL hash, so a tab can be linked to and survives a reload. */
export const SETTINGS_TABS = [
  ["general", "General"],
  ["model", "Model"],
  ["credentials", "Credentials"],
  ["reviews", "Reviews"],
  ["repositories", "Repositories"],
  ["probing", "Probing"],
] as const;

export type SettingsTab = (typeof SETTINGS_TABS)[number][0];

const KEYS: readonly string[] = SETTINGS_TABS.map(([key]) => key);

/** The tab a hash such as "#credentials" names; anything else opens General. */
export function parseSettingsTab(hash: string): SettingsTab {
  const key = hash.replace(/^#/, "").trim().toLowerCase();
  return KEYS.includes(key) ? (key as SettingsTab) : "general";
}

/** The path that opens Settings on a tab. */
export function settingsPath(tab: SettingsTab): string {
  return tab === "general" ? "/settings" : `/settings#${tab}`;
}
