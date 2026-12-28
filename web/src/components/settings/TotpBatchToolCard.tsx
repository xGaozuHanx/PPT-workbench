import { useEffect, useRef, useState } from "react";
import { Copy, KeyRound } from "lucide-react";
import { api, isAbortError } from "../../api/client";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import { copyToClipboard } from "../../utils/clipboard";

interface Props {
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

interface TotpRow {
  account: string;
  code: string;
  remaining: number;
  ok: boolean;
  error?: string;
}

export function TotpBatchToolCard({ onToast }: Props) {
  const hideEmail = usePrivacyMask();
  const [totpText, setTotpText] = useState("");
  const [totpRows, setTotpRows] = useState<TotpRow[]>([]);
  const reqSeqRef = useRef(0);

  // Local 1s countdown; only requests backend on input change, expiry (remaining <= 1), or tab restore
  useEffect(() => {
    if (!totpText.trim()) {
      setTotpRows([]);
      return;
    }

    let cancelled = false;
    let inFlight = false;
    let ac: AbortController | null = null;
    let debounceTimer: number | null = null;
    let currentRows: TotpRow[] = [];

    const fetchBatch = () => {
      if (cancelled || document.hidden || inFlight) return;
      inFlight = true;
      ac?.abort();
      ac = new AbortController();
      const seq = ++reqSeqRef.current;

      api
        .totpBatch(totpText, ac.signal)
        .then((r) => {
          if (!cancelled && seq === reqSeqRef.current) {
            currentRows = r.items || [];
            setTotpRows(currentRows);
          }
        })
        .catch((e) => {
          if (!cancelled && !isAbortError(e)) {
            // Keep prior rows on transient errors
          }
        })
        .finally(() => {
          inFlight = false;
        });
    };

    debounceTimer = window.setTimeout(() => {
      debounceTimer = null;
      fetchBatch();
    }, 180);

    const tick = window.setInterval(() => {
      if (cancelled || document.hidden || currentRows.length === 0) return;
      let hasOk = false;
      let needsRefresh = false;
      const next = currentRows.map((row) => {
        if (!row.ok) return row;
        hasOk = true;
        if (row.remaining <= 1) {
          needsRefresh = true;
          return { ...row, remaining: 0 };
        }
        return { ...row, remaining: row.remaining - 1 };
      });
      if (hasOk) {
        currentRows = next;
        setTotpRows(next);
      }
      if (needsRefresh) {
        fetchBatch();
      }
    }, 1000);

    const onVisibility = () => {
      if (!document.hidden) {
        fetchBatch();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      cancelled = true;
      if (debounceTimer !== null) window.clearTimeout(debounceTimer);
      ac?.abort();
      window.clearInterval(tick);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [totpText]);

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-3">
      <div className="flex items-center gap-2">
        <KeyRound className="h-4 w-4 text-emerald-600" />
        <h2 className="text-sm font-semibold text-slate-900">实时 2FA 批量取码器</h2>
      </div>
      <p className="text-xs text-slate-500">
        每行粘贴 <code className="rounded bg-slate-100 px-1">邮箱----密码----2FA密钥</code> 或纯 Base32 密钥，本地每秒倒计时并在周期刷新时自动取码。
      </p>
      <textarea
        rows={6}
        value={totpText}
        onChange={(e) => setTotpText(e.target.value)}
        placeholder="user@icloud.com----password----JBSWY3DPEHPK3PXP"
        className="w-full rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-xs outline-none focus:border-emerald-500 focus:bg-white"
      />

      {totpRows.length > 0 && (
        <div className="divide-y divide-slate-100 rounded-xl border border-slate-200 overflow-hidden">
          {totpRows.map((row, idx) => (
            <div key={idx} className="flex items-center justify-between px-3.5 py-2 text-xs">
              <span className="truncate font-mono text-slate-700">{maskEmail(row.account, hideEmail)}</span>
              {row.ok ? (
                <div className="flex items-center gap-2.5 shrink-0">
                  <span className="font-mono text-base font-bold tracking-widest text-emerald-700">{row.code}</span>
                  <span className="w-7 text-right font-mono text-[11px] text-slate-400">{row.remaining}s</span>
                  <button
                    type="button"
                    onClick={() => {
                      void copyToClipboard(row.code).then((ok) =>
                        onToast(
                          ok ? `已复制 ${maskEmail(row.account, hideEmail)} 的 2FA 码` : "复制失败",
                          ok ? "ok" : "err",
                        ),
                      );
                    }}
                    className="rounded border border-slate-200 p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </button>
                </div>
              ) : (
                <span className="text-rose-600">{row.error}</span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
