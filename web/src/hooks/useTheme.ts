import { useCallback, useEffect, useState } from "react";

export type ThemePreference = "light" | "dark" | "cyber";
export type ResolvedTheme = "light" | "dark";

const THEME_STORAGE_KEY = "workbench_theme_v1";

function readStoredTheme(): ThemePreference {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "cyber") return raw;
  } catch {}
  return "dark";
}

export function useTheme() {
  const [preference, setPreferenceState] = useState<ThemePreference>(readStoredTheme);

  const applyTheme = useCallback((pref: ThemePreference) => {
    const root = document.documentElement;
    const isDark = pref === "dark" || pref === "cyber";
    root.classList.toggle("dark", isDark);
    root.classList.toggle("theme-cyber", pref === "cyber");
  }, []);

  useEffect(() => {
    applyTheme(preference);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, preference);
    } catch {}
  }, [preference, applyTheme]);

  const cycleTheme = useCallback(() => {
    setPreferenceState((cur) => (cur === "light" ? "dark" : cur === "dark" ? "cyber" : "light"));
  }, []);

  const toggleDarkLight = useCallback(() => {
    setPreferenceState((cur) => (cur === "light" ? "dark" : "light"));
  }, []);

  return {
    preference,
    resolved: (preference === "light" ? "light" : "dark") as ResolvedTheme,
    isDark: preference !== "light",
    isCyber: preference === "cyber",
    setPreference: setPreferenceState,
    cycleTheme,
    toggleDarkLight,
  };
}
