import { useSyncExternalStore } from "react";

const PRIVACY_MASK_KEY = "workbench_privacy_mask_v1";

function readInitial(): boolean {
  try {
    return window.localStorage.getItem(PRIVACY_MASK_KEY) === "true";
  } catch {
    return false;
  }
}

let _masked: boolean = typeof window !== "undefined" ? readInitial() : false;
const _listeners = new Set<() => void>();

function emit() {
  for (const fn of _listeners) fn();
}

export function setPrivacyMask(next: boolean) {
  if (_masked === next) return;
  _masked = next;
  try {
    window.localStorage.setItem(PRIVACY_MASK_KEY, next ? "true" : "false");
  } catch {}
  emit();
}

export function togglePrivacyMask(): boolean {
  const next = !_masked;
  setPrivacyMask(next);
  return next;
}

export function usePrivacyMask(): boolean {
  return useSyncExternalStore(
    (cb) => {
      _listeners.add(cb);
      return () => _listeners.delete(cb);
    },
    () => _masked,
    () => false,
  );
}

/**
 * Masks an email address like `alice.demo@example.com` -> `al••••@example.com`.
 * Preserves domain so account provider stays recognizable without leaking exact handle.
 */
export function maskEmail(email: string, masked: boolean): string {
  const clean = String(email || "");
  if (!masked || !clean) return clean;
  const at = clean.indexOf("@");
  if (at <= 0) {
    return clean.length <= 2 ? "••••" : `${clean.slice(0, 2)}••••`;
  }
  const local = clean.slice(0, at);
  const domain = clean.slice(at);
  const prefix = local.length <= 2 ? local.slice(0, 1) : local.slice(0, 2);
  return `${prefix}••••${domain}`;
}
