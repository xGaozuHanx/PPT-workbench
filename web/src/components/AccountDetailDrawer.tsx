import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, RefreshCw, X } from "lucide-react";
import { api, isAbortError } from "../api/client";
import { maskEmail, usePrivacyMask } from "../store/privacyStore";
import type { AccountDetail } from "../types";
import { copyToClipboard } from "../utils/clipboard";
import { AccountCredentialsCard } from "./account-detail/AccountCredentialsCard";
import { AccountPromoCard } from "./account-detail/AccountPromoCard";
import { AccountQuickActions } from "./account-detail/AccountQuickActions";
import { AccountSummaryCard } from "./account-detail/AccountSummaryCard";

interface Props {
  email: string | null;
  emailList?: string[];
  refreshSignal?: number;
  onNavigateEmail?: (email: string) => void;
  onClose: () => void;
  onRunTask: (kind: string, emails: string[], config?: Record<string, unknown>) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function AccountDetailDrawer({
  email,
  emailList = [],
  refreshSignal = 0,
  onNavigateEmail,
  onClose,
  onRunTask,
  onToast,
}: Props) {
  const [detail, setDetail] = useState<AccountDetail | null>(null);
  const [reveal, setReveal] = useState(false);
  const [loading, setLoading] = useState(false);
  const [copiedKey, setCopiedKey] = useState("");
  const [liveTotp, setLiveTotp] = useState<{ code: string; remaining: number } | null>(null);
  const hideEmail = usePrivacyMask();

  const activeEmailRef = useRef<string | null>(email);
  activeEmailRef.current = email;
  const revealRef = useRef(reveal);
  revealRef.current = reveal;
  const lastRefreshSignalRef = useRef(refreshSignal);
  const reqSeqRef = useRef(0);
  const detailAbortRef = useRef<AbortController | null>(null);
  const skipNextEffectFetchRef = useRef<string | null>(null);
  const onToastRef = useRef(onToast);
  onToastRef.current = onToast;

  const currentIdx = email ? emailList.indexOf(email) : -1;
  const prevEmail = currentIdx > 0 ? emailList[currentIdx - 1] : null;
  const nextEmail = currentIdx >= 0 && currentIdx < emailList.length - 1 ? emailList[currentIdx + 1] : null;

  const prevEmailForRevealRef = useRef<string | null>(email);

  // Alt + Left/Right (or Up/Down) keyboard navigation between accounts
  useEffect(() => {
    if (!email || !onNavigateEmail) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.altKey) return;
      if ((e.key === "ArrowLeft" || e.key === "ArrowUp") && prevEmail) {
        e.preventDefault();
        onNavigateEmail(prevEmail);
      } else if ((e.key === "ArrowRight" || e.key === "ArrowDown") && nextEmail) {
        e.preventDefault();
        onNavigateEmail(nextEmail);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [email, prevEmail, nextEmail, onNavigateEmail]);

  const loadDetail = useCallback((targetEmail: string, wantReveal: boolean): Promise<AccountDetail | null> => {
    detailAbortRef.current?.abort();
    const ac = new AbortController();
    detailAbortRef.current = ac;
    const seq = ++reqSeqRef.current;

    setLoading(true);
    return api
      .getAccountDetail(targetEmail, wantReveal, ac.signal)
      .then((d) => {
        if (seq !== reqSeqRef.current || d.email !== activeEmailRef.current) {
          return null;
        }
        setDetail(d);
        return d;
      })
      .catch((e) => {
        if (seq === reqSeqRef.current && !isAbortError(e)) {
          onToastRef.current(String(e), "err");
        }
        return null;
      })
      .finally(() => {
        if (seq === reqSeqRef.current) {
          setLoading(false);
        }
      });
  }, []);

  useEffect(() => {
    if (!email) {
      prevEmailForRevealRef.current = null;
      detailAbortRef.current?.abort();
      reqSeqRef.current += 1;
      skipNextEffectFetchRef.current = null;
      setDetail(null);
      setReveal(false);
      setLiveTotp(null);
      setLoading(false);
      return;
    }
    const emailChanged = prevEmailForRevealRef.current !== email;
    prevEmailForRevealRef.current = email;
    if (emailChanged && reveal) {
      // Reset plaintext reveal before fetching the newly selected account
      setReveal(false);
      return;
    }
    const fetchKey = `${email}:${reveal ? 1 : 0}`;
    if (skipNextEffectFetchRef.current === fetchKey) {
      skipNextEffectFetchRef.current = null;
      return;
    }
    void loadDetail(email, reveal);
  }, [email, reveal, loadDetail]);

  useEffect(() => {
    return () => {
      detailAbortRef.current?.abort();
    };
  }, []);

  // Auto-refresh open drawer silently when SSE reports account/task updates
  useEffect(() => {
    if (refreshSignal === lastRefreshSignalRef.current) return;
    lastRefreshSignalRef.current = refreshSignal;
    if (!email) return;
    const timer = window.setTimeout(() => {
      if (activeEmailRef.current === email) {
        void loadDetail(email, revealRef.current);
      }
    }, 450);
    return () => window.clearTimeout(timer);
  }, [refreshSignal, email, loadDetail]);

  // Live 2FA code: local 1s countdown, only requests backend on open/switch, expiry (remaining <= 1), or tab restore
  useEffect(() => {
    if (!detail?.email || !detail.has_totp_secret || detail.email !== email) {
      setLiveTotp(null);
      return;
    }
    let cancelled = false;
    let inFlight = false;
    let ac: AbortController | null = null;
    let currentRemaining: number | null = null;
    const targetEmail = detail.email;

    const fetchCode = () => {
      if (cancelled || document.hidden || inFlight) return;
      inFlight = true;
      ac?.abort();
      ac = new AbortController();
      api
        .getAccountTotp(targetEmail, ac.signal)
        .then((r) => {
          if (!cancelled && targetEmail === activeEmailRef.current && r.code) {
            const rem = Math.max(1, Number(r.remaining) || 30);
            currentRemaining = rem;
            setLiveTotp({ code: r.code, remaining: rem });
          }
        })
        .catch(() => {})
        .finally(() => {
          inFlight = false;
        });
    };

    fetchCode();

    const tick = window.setInterval(() => {
      if (cancelled || document.hidden) return;
      if (currentRemaining === null) {
        fetchCode();
        return;
      }
      if (currentRemaining <= 1) {
        currentRemaining = 0;
        setLiveTotp((prev) => (prev ? { ...prev, remaining: 0 } : prev));
        fetchCode();
        return;
      }
      currentRemaining -= 1;
      const nextRem = currentRemaining;
      setLiveTotp((prev) => (prev ? { ...prev, remaining: nextRem } : prev));
    }, 1000);

    const onVisibility = () => {
      if (!document.hidden) {
        fetchCode();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      cancelled = true;
      ac?.abort();
      window.clearInterval(tick);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [detail?.email, detail?.has_totp_secret, email]);

  if (!email) return null;

  const copyText = (key: string, val: string, label = "已复制到剪贴板") => {
    if (!val) return;
    void copyToClipboard(val).then((ok) => {
      if (ok) {
        setCopiedKey(key);
        onToast(label);
        window.setTimeout(() => setCopiedKey((cur) => (cur === key ? "" : cur)), 1500);
      } else {
        onToast("复制失败，请手动展开明文复制", "err");
      }
    });
  };

  const ensureRevealed = async (): Promise<AccountDetail | null> => {
    if (!detail || detail.email !== activeEmailRef.current) return null;
    if (reveal) return detail;
    const targetEmail = detail.email;
    const fetched = await loadDetail(targetEmail, true);
    if (fetched && fetched.email === activeEmailRef.current) {
      skipNextEffectFetchRef.current = `${targetEmail}:1`;
      setReveal(true);
      return fetched;
    }
    return null;
  };

  const showSkeleton = loading && (!detail || detail.email !== email);

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-slate-950/45 backdrop-blur-[2px]" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        className="animate-drawer-in flex h-full w-full max-w-xl flex-col bg-white shadow-2xl border-l border-slate-200"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2 border-b border-slate-200 px-5 py-3.5">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-base font-semibold text-slate-900 font-mono">
                {maskEmail(email, hideEmail && !reveal)}
              </h2>
              {detail && detail.email === email && (
                <span className="shrink-0 rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700">
                  {detail.group}
                </span>
              )}
            </div>
            <p className="mt-0.5 truncate text-xs text-slate-500">
              {detail && detail.email === email
                ? `${detail.status || "就绪"} · ${detail.last_activity || "无活动记录"}`
                : "加载中…"}
            </p>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            {currentIdx >= 0 && onNavigateEmail && emailList.length > 1 && (
              <div
                title="使用 Alt+← / Alt+→ 快速切换上一个/下一个账号"
                className="mr-1 inline-flex items-center gap-0.5 rounded-lg border border-slate-200 bg-slate-50 p-0.5"
              >
                <button
                  type="button"
                  disabled={!prevEmail}
                  onClick={() => prevEmail && onNavigateEmail(prevEmail)}
                  title="上一个账号 (Alt+←)"
                  className="rounded p-1 text-slate-600 hover:bg-white hover:text-indigo-600 disabled:opacity-30"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                </button>
                <span className="px-1 font-mono text-[10px] text-slate-500">
                  {currentIdx + 1}/{emailList.length}
                </span>
                <button
                  type="button"
                  disabled={!nextEmail}
                  onClick={() => nextEmail && onNavigateEmail(nextEmail)}
                  title="下一个账号 (Alt+→)"
                  className="rounded p-1 text-slate-600 hover:bg-white hover:text-indigo-600 disabled:opacity-30"
                >
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
            <button
              onClick={() => loadDetail(email, reveal)}
              title="刷新详情"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              onClick={onClose}
              title="关闭 (Esc)"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {showSkeleton ? (
            <div className="space-y-4 animate-pulse">
              <div className="grid grid-cols-3 gap-2">
                {[0, 1, 2, 3, 4, 5].map((i) => (
                  <div key={i} className="h-9 rounded-xl bg-slate-100" />
                ))}
              </div>
              <div className="h-44 rounded-2xl border border-slate-200 bg-slate-50" />
              <div className="h-52 rounded-2xl border border-slate-200 bg-slate-50" />
            </div>
          ) : detail ? (
            <>
              <AccountQuickActions
                detail={detail}
                onRunTask={onRunTask}
                onToast={onToast}
              />
              <AccountSummaryCard
                detail={detail}
                copiedKey={copiedKey}
                onCopy={copyText}
                onNotesSaved={() => void loadDetail(detail.email, reveal)}
                onToast={onToast}
              />
              <AccountPromoCard
                detail={detail}
                onPromoUpdated={() => void loadDetail(detail.email, reveal)}
                onToast={onToast}
              />
              <AccountCredentialsCard
                detail={detail}
                reveal={reveal}
                copiedKey={copiedKey}
                liveTotp={liveTotp}
                onToggleReveal={() => setReveal((v) => !v)}
                onEnsureRevealed={ensureRevealed}
                onReloadRevealed={() => loadDetail(detail.email, true)}
                onCopy={copyText}
                onToast={onToast}
              />
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
