import { useCallback, useEffect, useRef, useState } from "react";

export type ToastTone = "ok" | "err" | "info";

export interface ToastAction {
  label: string;
  onClick: () => void;
}

export interface PushToastOptions {
  action?: ToastAction;
  durationMs?: number;
}

export interface ToastItem {
  id: number;
  msg: string;
  tone: ToastTone;
  action?: ToastAction;
}

interface TimerMeta {
  timerId: number | null;
  startedAt: number;
  remainingMs: number;
}

const MAX_TOASTS = 5;

export function useToastStack() {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextIdRef = useRef(1);
  const timersRef = useRef<Map<number, TimerMeta>>(new Map());

  const clearMeta = useCallback((id: number) => {
    const meta = timersRef.current.get(id);
    if (meta && meta.timerId !== null) {
      window.clearTimeout(meta.timerId);
    }
    timersRef.current.delete(id);
  }, []);

  const dismiss = useCallback(
    (id: number) => {
      clearMeta(id);
      setToasts((prev) => prev.filter((t) => t.id !== id));
    },
    [clearMeta],
  );

  const scheduleDismiss = useCallback((id: number, delayMs: number) => {
    const safeDelay = Math.max(400, delayMs);
    const timerId = window.setTimeout(() => {
      timersRef.current.delete(id);
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, safeDelay);
    timersRef.current.set(id, {
      timerId,
      startedAt: Date.now(),
      remainingMs: safeDelay,
    });
  }, []);

  const pause = useCallback((id: number) => {
    const meta = timersRef.current.get(id);
    if (!meta || meta.timerId === null) return;
    window.clearTimeout(meta.timerId);
    const elapsed = Date.now() - meta.startedAt;
    meta.timerId = null;
    meta.remainingMs = Math.max(800, meta.remainingMs - elapsed);
  }, []);

  const resume = useCallback(
    (id: number) => {
      const meta = timersRef.current.get(id);
      if (!meta || meta.timerId !== null) return;
      scheduleDismiss(id, meta.remainingMs);
    },
    [scheduleDismiss],
  );

  const pushToast = useCallback(
    (msg: string, tone: ToastTone = "ok", options?: PushToastOptions) => {
      const clean = String(msg || "").trim();
      if (!clean) return;
      const id = nextIdRef.current++;
      const action = options?.action;
      setToasts((prev) => {
        const nextList: ToastItem[] = [];
        for (const item of prev) {
          if (item.msg === clean && item.tone === tone && !item.action && !action) {
            clearMeta(item.id);
            continue;
          }
          nextList.push(item);
        }
        nextList.push({ id, msg: clean, tone, action });
        if (nextList.length > MAX_TOASTS) {
          const evicted = nextList.slice(0, nextList.length - MAX_TOASTS);
          for (const item of evicted) clearMeta(item.id);
          return nextList.slice(-MAX_TOASTS);
        }
        return nextList;
      });
      const defaultDuration = action ? 6500 : tone === "err" ? 5000 : 3200;
      const duration = typeof options?.durationMs === "number" ? options.durationMs : defaultDuration;
      scheduleDismiss(id, duration);
    },
    [clearMeta, scheduleDismiss],
  );

  useEffect(() => {
    return () => {
      for (const meta of timersRef.current.values()) {
        if (meta.timerId !== null) {
          window.clearTimeout(meta.timerId);
        }
      }
      timersRef.current.clear();
    };
  }, []);

  return { toasts, pushToast, dismiss, pause, resume };
}
