import { useSyncExternalStore } from "react";
import { translateZhToEn } from "../i18n/zhToEnDict";

export type Locale = "zh" | "en";

const LOCALE_STORAGE_KEY = "workbench_locale_v1";

function readInitialLocale(): Locale {
  try {
    const saved = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch {}
  return "zh";
}

let _locale: Locale = readInitialLocale();
const _listeners = new Set<() => void>();

function syncDocumentMeta(locale: Locale): void {
  if (typeof document === "undefined") return;
  try {
    document.documentElement.lang = locale === "en" ? "en" : "zh-CN";
    document.title = locale === "en" ? "PPT Workbench" : "PPT Workbench · 工作台";
  } catch {}
}

syncDocumentMeta(_locale);

function notify(): void {
  for (const fn of _listeners) fn();
}

export function getLocale(): Locale {
  return _locale;
}

export function setLocale(next: Locale): void {
  const normalized: Locale = next === "en" ? "en" : "zh";
  if (normalized === _locale) return;
  _locale = normalized;
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, normalized);
  } catch {}
  syncDocumentMeta(normalized);
  notify();
}

export function toggleLocale(): Locale {
  const next: Locale = _locale === "en" ? "zh" : "en";
  setLocale(next);
  return next;
}

export function useLocale(): Locale {
  return useSyncExternalStore(
    (cb) => {
      _listeners.add(cb);
      return () => {
        _listeners.delete(cb);
      };
    },
    () => _locale,
    () => "zh",
  );
}

/** Inline bilingual helper for explicit React expressions. */
export function tx(zh: string, en: string, locale: Locale = _locale): string {
  return locale === "en" ? en : zh;
}

/** Translate arbitrary UI text according to active locale. */
export function translateUiText(text: string, locale: Locale = _locale): string {
  if (locale !== "en") return text;
  return translateZhToEn(text);
}
