// System / Light / Dark. "system" removes data-theme from <html>, so the stylesheet's
// prefers-color-scheme block decides and the app follows the OS live; "light" and "dark" set
// <html data-theme="…">, which wins over it. The choice is kept in this browser's
// localStorage; public/theme-init.js applies it before the first paint.

import { useCallback, useEffect, useState } from "react";

export type Theme = "system" | "light" | "dark";
export const THEME_KEY = "assay.theme";
const CHANGED = "assay-theme";

export function readTheme(): Theme {
  try {
    const t = localStorage.getItem(THEME_KEY);
    return t === "light" || t === "dark" ? t : "system";
  } catch {
    return "system";
  }
}

function applyTheme(theme: Theme): void {
  const root = document.documentElement;
  if (theme === "system") delete root.dataset["theme"];
  else root.dataset["theme"] = theme;
  try {
    if (theme === "system") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Storage unavailable: the choice lasts for this page only.
  }
  // Browsers pick the favicon by the OS theme, not the page's: follow a forced theme.
  const icon = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (icon) icon.href = theme === "light" ? "/assay-mark.svg" : theme === "dark" ? "/assay-mark-dark.svg" : "/favicon.svg";
}

/** The current theme, kept in step across switches in this tab and other open tabs. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setThemeState] = useState<Theme>(readTheme);

  useEffect(() => {
    const sync = (): void => {
      setThemeState(readTheme());
    };
    const onStorage = (e: StorageEvent): void => {
      if (e.key === THEME_KEY) sync();
    };
    window.addEventListener(CHANGED, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(CHANGED, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const setTheme = useCallback((next: Theme) => {
    applyTheme(next);
    setThemeState(next);
    window.dispatchEvent(new Event(CHANGED));
  }, []);
  return [theme, setTheme];
}
