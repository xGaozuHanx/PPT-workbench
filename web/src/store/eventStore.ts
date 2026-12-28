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

export interface TaskItemEvent {
  task_id: string;
  email: string;
  status?: string;
  stage?: string;
  message?: string;
  elapsed_ms?: number;
}

const MAX_LOGS = 650;
const FLUSH_WINDOW_MS = 80;

let _logs: LogEvent[] = [];
let _pendingLogs: LogEvent[] = [];
let _flushTimer: number | null = null;
let _flushRaf: number | null = null;
const _logListeners = new Set<() => void>();
const _taskItemListeners = new Set<(evt: TaskItemEvent) => void>();

function logDedupKey(item: LogEvent): string {
  if (typeof item.seq === "number" && item.seq > 0) {
    return `seq:${item.seq}`;
  }
  return `hist:${Number(item.epoch || 0).toFixed(3)}|${item.ts || ""}|${String(item.data?.email || "")}|${String(item.data?.message || "")}`;
}

export function mergeOrderedLogs(base: LogEvent[], incoming: LogEvent[], maxItems = MAX_LOGS): LogEvent[] {
  const byKey = new Map<string, LogEvent>();
  const byFallback = new Map<string, string>();
  const add = (item: LogEvent) => {
    const key = logDedupKey(item);
    const fallback = `${item.ts || ""}|${String(item.data?.email || "")}|${String(item.data?.message || "")}`;
    if (key.startsWith("seq:")) {
      const existingHist = byFallback.get(fallback);
      if (existingHist && existingHist.startsWith("hist:")) {
        byKey.delete(existingHist);
      }
      byKey.set(key, item);
      byFallback.set(fallback, key);
      return;
    }
    if (byFallback.has(fallback)) return;
    byKey.set(key, item);
    byFallback.set(fallback, key);
  };
  for (const item of base) add(item);
  for (const item of incoming) add(item);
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
  return merged.slice(-maxItems);
}

function mergeLogs(base: LogEvent[], incoming: LogEvent[]): LogEvent[] {
  return mergeOrderedLogs(base, incoming, MAX_LOGS);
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

export function pushTaskItemEvent(evt: TaskItemEvent) {
  if (!evt?.task_id || !evt?.email) return;
  for (const fn of _taskItemListeners) {
    try {
      fn(evt);
    } catch {}
  }
}

export function subscribeTaskItemEvents(listener: (evt: TaskItemEvent) => void): () => void {
  _taskItemListeners.add(listener);
  return () => {
    _taskItemListeners.delete(listener);
  };
}
