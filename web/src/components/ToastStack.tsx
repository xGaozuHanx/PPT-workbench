import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import type { ToastItem } from "../hooks/useToastStack";

interface Props {
  toasts: ToastItem[];
  liftBottom?: boolean;
  onDismiss: (id: number) => void;
  onPause?: (id: number) => void;
  onResume?: (id: number) => void;
}

export function ToastStack({ toasts, liftBottom = false, onDismiss, onPause, onResume }: Props) {
  if (toasts.length === 0) return null;

  return (
    <div
      className={`pointer-events-none fixed right-5 z-50 flex max-w-md flex-col items-end gap-2 transition-all ${
        liftBottom ? "bottom-20" : "bottom-5"
      }`}
    >
      {toasts.map((item) => {
        const isErr = item.tone === "err";
        const isInfo = item.tone === "info";
        return (
          <div
            key={item.id}
            role="status"
            onMouseEnter={() => onPause?.(item.id)}
            onMouseLeave={() => onResume?.(item.id)}
            className={`animate-toast-in pointer-events-auto flex items-start gap-2.5 rounded-xl border px-3.5 py-2.5 text-xs font-medium shadow-lg backdrop-blur-md transition-all ${
              isErr
                ? "border-rose-500/40 bg-rose-600 text-white"
                : isInfo
                  ? "border-indigo-500/40 bg-indigo-700 text-white"
                  : "border-slate-700/60 bg-slate-900/95 text-white dark:border-slate-600 dark:bg-slate-800/95"
            }`}
          >
            {isErr ? (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-100" />
            ) : isInfo ? (
              <Info className="mt-0.5 h-4 w-4 shrink-0 text-indigo-200" />
            ) : (
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
            )}
            <span className="leading-relaxed break-words">{item.msg}</span>
            {item.action && (
              <button
                type="button"
                onClick={() => {
                  item.action?.onClick();
                  onDismiss(item.id);
                }}
                className={`ml-1 shrink-0 rounded-lg px-2 py-0.5 text-[11px] font-semibold transition ${
                  isErr
                    ? "bg-white/20 text-white hover:bg-white/30"
                    : "bg-indigo-500/90 text-white hover:bg-indigo-400"
                }`}
              >
                {item.action.label}
              </button>
            )}
            <button
              type="button"
              onClick={() => onDismiss(item.id)}
              aria-label="关闭通知"
              className="ml-0.5 shrink-0 rounded p-0.5 opacity-70 hover:bg-white/15 hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
