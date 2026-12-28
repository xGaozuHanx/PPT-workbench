import { useCallback, useEffect, useRef, useState } from "react";

export type ToastTone = "ok" | "err" | "info";

export interface ToastItem {
  id: number;
  msg: string;
  tone: ToastTone;
}

const MAX_TOASTS = 5;

export function useToastStack() {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextIdRef = useRef(1);
  const timersRef = useRef<Map<number, number>>(new Map());

  const dismiss = useCallback((id: number) => {
    const timer = timersRef.current.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const pushToast = useCallback(
    (msg: string, tone: ToastTone = "ok") => {
      const clean = String(msg || "").trim();
      if (!clean) return;
      const id = nextIdRef.current++;
      setToasts((prev) => {
        // Deduplicate immediate identical toast
        const deduped = prev.filter((t) => !(t.msg === clean && t.tone === tone));
        const next = [...deduped, { id, msg: clean, tone }];
        return next.slice(-MAX_TOASTS);
      });
      const duration = tone === "err" ? 5000 : 3200;
      const timer = window.setTimeout(() => {
        timersRef.current.delete(id);
        setToasts((prev) => prev.filter((t) => t.id !== id));
      }, duration);
      timersRef.current.set(id, timer);
    },
    [],
  );

  useEffect(() => {
    return () => {
      for (const timer of timersRef.current.values()) {
        window.clearTimeout(timer);
      }
      timersRef.current.clear();
    };
  }, []);

  return { toasts, pushToast, dismiss };
}
