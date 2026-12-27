import { useEffect, useState } from "react";
import type { ThemePreference } from "./types";

const STORAGE_KEY = "ccwerner.theme";

function readStoredTheme(): ThemePreference {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "light" || stored === "dark" || stored === "system") return stored;
  } catch {
    // localStorage can be unavailable in hardened WebViews; fall back to system.
  }
  return "system";
}

export function useTheme() {
  const [theme, setTheme] = useState<ThemePreference>(readStoredTheme);
  const [systemDark, setSystemDark] = useState(
    () => window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false,
  );

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem(STORAGE_KEY, theme);
    } catch {
      // Non-fatal: the preference still applies for this session.
    }
  }, [theme]);

  useEffect(() => {
    const query = window.matchMedia?.("(prefers-color-scheme: dark)");
    if (!query) return;
    const handle = (event: MediaQueryListEvent) => setSystemDark(event.matches);
    query.addEventListener("change", handle);
    return () => query.removeEventListener("change", handle);
  }, []);

  const resolvedTheme = theme === "system" ? (systemDark ? "dark" : "light") : theme;
  return { theme, setTheme, resolvedTheme };
}
