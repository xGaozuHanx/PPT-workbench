import { useEffect, useRef, useState } from "react";
import { AlertTriangle, HelpCircle, X } from "lucide-react";

export interface ConfirmDialogOptions {
  title: string;
  description?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "primary" | "danger";
  /** When set, renders a text input (prompt replacement) */
  inputLabel?: string;
  inputPlaceholder?: string;
  defaultValue?: string;
}

interface Props {
  open: boolean;
  options: ConfirmDialogOptions | null;
  onConfirm: (value?: string) => void;
  onCancel: () => void;
}

export function ConfirmDialog({ open, options, onConfirm, onCancel }: Props) {
  const [inputValue, setInputValue] = useState("");
  const prevOpenRef = useRef(false);

  // Initialize inputValue ONLY on open false -> true transition so parent SSE re-renders
  // passing a fresh inline `options` object never wipe user input mid-typing.
  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;
    if (open && !wasOpen) {
      setInputValue(options?.defaultValue ?? "");
    }
  }, [open, options?.defaultValue]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        e.stopPropagation();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onCancel]);

  if (!open || !options) return null;

  const isPrompt = Boolean(options.inputLabel || options.inputPlaceholder !== undefined);
  const isDanger = options.tone === "danger";
  const canConfirm = !isPrompt || Boolean(inputValue.trim());

  const handleConfirm = () => {
    if (!canConfirm) return;
    onConfirm(isPrompt ? inputValue.trim() : undefined);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-xs"
      onClick={onCancel}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="animate-modal-in w-full max-w-md overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <div
            className={`flex items-center gap-2 text-sm font-semibold ${
              isDanger ? "text-rose-600" : "text-slate-900"
            }`}
          >
            {isDanger ? (
              <AlertTriangle className="h-4 w-4 shrink-0 text-rose-500" />
            ) : (
              <HelpCircle className="h-4 w-4 shrink-0 text-indigo-600" />
            )}
            <span>{options.title}</span>
          </div>
          <button
            type="button"
            onClick={onCancel}
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-3 p-5 text-xs">
          {options.description && (
            <p className="whitespace-pre-line leading-relaxed text-slate-600">{options.description}</p>
          )}
          {isPrompt && (
            <div>
              {options.inputLabel && (
                <label className="mb-1.5 block font-medium text-slate-700">{options.inputLabel}</label>
              )}
              <input
                autoFocus
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleConfirm();
                }}
                placeholder={options.inputPlaceholder || ""}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs outline-none focus:border-indigo-500"
              />
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3 text-xs">
          <button
            type="button"
            onClick={onCancel}
            className="rounded-lg border border-slate-200 bg-white px-3.5 py-1.5 font-medium text-slate-600 hover:bg-slate-100"
          >
            {options.cancelLabel || "取消"}
          </button>
          <button
            type="button"
            disabled={!canConfirm}
            onClick={handleConfirm}
            className={`rounded-lg px-4 py-1.5 font-medium text-white disabled:opacity-40 ${
              isDanger ? "bg-rose-600 hover:bg-rose-700" : "bg-indigo-600 hover:bg-indigo-700"
            }`}
          >
            {options.confirmLabel || "确认"}
          </button>
        </div>
      </div>
    </div>
  );
}
