import { useSyncExternalStore } from "react";
import type { LogEvent } from "../types";

/**
 * Isolated module-level store for high-frequency SSE real-time logs.
 *
 * Keeping log state outside React's top-level <App /> avoids re-rendering
 * AccountsPage / AccountsTable / SettingsPage on every SSE log frame during
 * high-concurrency batch runs. Incoming SSE log events are coalesced inside
 * an 80ms / animation-frame batch window to avoid layout thrashing.
 */

const MAX_LOGS = 650;
const FLUSH_WINDOW_MS = 80;

let _logs: LogEvent[] = [];
let _pendingLogs: LogEvent[] = [];
let _flushTimer: number | null = null;
let _flushRaf: number | null = null;
const _logListeners = new Set<() => void>();

function logDedupKey(item: LogEvent): string {
  return `${item.ts || ""}|${item.seq ?? ""}|${String(item.data?.message || "")}`;
}

function mergeLogs(base: LogEvent[], incoming: LogEvent[]): LogEvent[] {
  const byKey = new Map<string, LogEvent>();
  for (const item of base) {
    byKey.set(logDedupKey(item), item);
  }
  for (const item of incoming) {
    byKey.set(logDedupKey(item), item);
  }
  const merged = Array.from(byKey.values());
  merged.sort((a, b) => {
    const ea = Number(a.epoch || 0);
    const eb = Number(b.epoch || 0);
    if (ea !== eb) return ea - eb;
    const ta = a.ts || "";
    const tb = b.ts || "";
    if (ta !== tb) return ta.localeCompare(tb);
    return (a.seq || 0) - (b.seq || 0);
  });
  return merged.slice(-MAX_LOGS);
}

function emitLogs() {
  for (const fn of _logListeners) {
    fn();
  }
}

function cancelScheduledFlush() {
  if (_flushTimer !== null) {
    window.clearTimeout(_flushTimer);
    _flushTimer = null;
  }
  if (_flushRaf !== null) {
    window.cancelAnimationFrame(_flushRaf);
    _flushRaf = null;
  }
}

function flushPendingLogs() {
  cancelScheduledFlush();
  if (_pendingLogs.length === 0) return;
  const batch = _pendingLogs;
  _pendingLogs = [];
  _logs = mergeLogs(_logs, batch);
  emitLogs();
}

function scheduleFlush() {
  if (_flushTimer !== null || _flushRaf !== null) return;
  _flushTimer = window.setTimeout(() => {
    _flushTimer = null;
    if (typeof document !== "undefined" && !document.hidden && typeof window.requestAnimationFrame === "function") {
      _flushRaf = window.requestAnimationFrame(() => {
        _flushRaf = null;
        flushPendingLogs();
      });
    } else {
      flushPendingLogs();
    }
  }, FLUSH_WINDOW_MS);
}

/**
 * Merges a fetched history snapshot (e.g. initial load or SSE reconnect)
 * with any already-arrived live SSE logs using `ts+seq+message` deduplication.
 */
export function setEventLogs(items: LogEvent[]) {
  const buffered = _pendingLogs;
  _pendingLogs = [];
  cancelScheduledFlush();
  const existing = buffered.length > 0 ? [..._logs, ...buffered] : _logs;
  _logs = mergeLogs(items, existing);
  emitLogs();
}

export function pushEventLog(item: LogEvent) {
  _pendingLogs.push(item);
  if (_pendingLogs.length > MAX_LOGS) {
    _pendingLogs = _pendingLogs.slice(-MAX_LOGS);
  }
  scheduleFlush();
}

export function clearEventLogs() {
  cancelScheduledFlush();
  const hadData = _logs.length > 0 || _pendingLogs.length > 0;
  _pendingLogs = [];
  _logs = [];
  if (hadData) emitLogs();
}

export function clearEventLogsByTask(taskId: string) {
  if (!taskId) {
    clearEventLogs();
    return;
  }
  if (_pendingLogs.length > 0) {
    const batch = _pendingLogs;
    _pendingLogs = [];
    cancelScheduledFlush();
    _logs = mergeLogs(_logs, batch);
  }
  const next = _logs.filter((l) => l.data?.task_id !== taskId);
  if (next.length !== _logs.length) {
    _logs = next;
    emitLogs();
  }
}

function subscribeLogs(listener: () => void) {
  _logListeners.add(listener);
  return () => {
    _logListeners.delete(listener);
  };
}

function getLogsSnapshot(): LogEvent[] {
  return _logs;
}

export function useEventLogs(): LogEvent[] {
  return useSyncExternalStore(subscribeLogs, getLogsSnapshot, getLogsSnapshot);
}
