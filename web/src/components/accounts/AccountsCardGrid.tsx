import { useEffect, useState, type MouseEvent } from "react";
import {
  ArrowUpDown,
  CalendarClock,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  KeyRound,
  Smartphone,
} from "lucide-react";
import { api } from "../../api/client";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import type { AccountSummary } from "../../types";
import { copyToClipboard } from "../../utils/clipboard";
import { formatOpenaiCreated, formatPlanExpiry } from "../../utils/expiry";
import { summarizePromoDisplay } from "../../utils/promo";
import { summarizeQuotaBadge } from "../../utils/quota";
import { formatTeamSeatSummary, getTeamBadgeInfo } from "../../utils/teamRole";

function formatTokenRemaining(tokenExp: number): string {
  if (!tokenExp || tokenExp <= 0) return "";
  const diffSec = Math.floor(tokenExp - Date.now() / 1000);
  if (diffSec <= 0) return "";
  const hours = Math.floor(diffSec / 3600);
  if (hours >= 48) return `${Math.floor(hours / 24)}天`;
  if (hours >= 1) return `${hours}h`;
  return `${Math.max(1, Math.floor(diffSec / 60))}m`;
}

interface Props {
  items: AccountSummary[];
  loading: boolean;
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  sortBy: string;
  sortDir: "asc" | "desc";
  selectedSet: Set<string>;
  onToggleSort: (col: string) => void;
  onToggleAllOnPage: () => void;
  onToggleOne: (email: string, shiftKey?: boolean) => void;
  onInspectAccount: (email: string) => void;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function AccountsCardGrid({
  items,
  loading,
  total,
  page,
  pageSize,
  totalPages,
  sortBy,
  sortDir,
  selectedSet,
  onToggleSort,
  onToggleAllOnPage,
  onToggleOne,
  onInspectAccount,
  onPageChange,
  onPageSizeChange,
  onToast,
}: Props) {
  const [copiedTotp, setCopiedTotp] = useState<{ email: string; code: string } | null>(null);
  const [pageJump, setPageJump] = useState(String(page));
  const hideEmail = usePrivacyMask();

  useEffect(() => {
    setPageJump(String(page));
  }, [page]);

  const commitPageJump = () => {
    const parsed = Number.parseInt(pageJump.trim(), 10);
    if (!Number.isFinite(parsed)) {
      setPageJump(String(page));
      return;
    }
    const clamped = Math.max(1, Math.min(totalPages, parsed));
    setPageJump(String(clamped));
    if (clamped !== page) {
      onPageChange(clamped);
    }
  };

  const handleTiltMove = (e: MouseEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    const rect = el.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    el.style.setProperty("--mx", `${x}px`);
    el.style.setProperty("--my", `${y}px`);
    const rx = (y / rect.height - 0.5) * -5.5;
    const ry = (x / rect.width - 0.5) * 5.5;
    el.style.transform = `perspective(850px) rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg) translateY(-3px)`;
  };

  const handleTiltLeave = (e: MouseEvent<HTMLDivElement>) => {
    e.currentTarget.style.transform = "";
  };

  const handleCopyTotp = async (email: string) => {
    try {
      const res = await api.getAccountTotp(email);
      const ok = await copyToClipboard(res.code);
      if (!ok) {
        onToast("复制 2FA 码失败，请重试", "err");
        return;
      }
      setCopiedTotp({ email, code: res.code });
      onToast(`已复制 ${maskEmail(email, hideEmail)} 实时 2FA 码：${res.code}（剩余 ${res.remaining}s）`);
      window.setTimeout(() => {
        setCopiedTotp((cur) => (cur?.email === email ? null : cur));
      }, 2200);
    } catch (e) {
      onToast(String(e), "err");
    }
  };

  const allSelectedOnPage = items.length > 0 && items.every((x) => selectedSet.has(x.email));

  const handleCardClick = (e: MouseEvent<HTMLDivElement>, email: string) => {
    const target = e.target as HTMLElement | null;
    if (target?.closest("button, a, input, label, select, textarea")) return;
    if (e.shiftKey) {
      e.preventDefault();
      window.getSelection()?.removeAllRanges();
    }
    onToggleOne(email, e.shiftKey);
  };

  const renderPaginationBar = (compactTop = false) => (
    <div
      className={`flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-white px-4 ${
        compactTop ? "py-1.5" : "py-2"
      } text-xs text-slate-600 shadow-2xs`}
    >
      <div className="flex items-center gap-3">
        <label className="inline-flex cursor-pointer items-center gap-1.5 text-slate-600 select-none">
          <input
            type="checkbox"
            checked={allSelectedOnPage}
            onChange={onToggleAllOnPage}
            className="rounded border-slate-300"
          />
          本页全选
        </label>
        <span>
          共 <b className="font-mono text-slate-900">{total}</b> 个账号 · 第 <b className="font-mono">{page}</b> /{" "}
          {totalPages} 页
        </span>
        <span className="hidden text-[11px] text-slate-400 lg:inline">
          单击卡片勾选 · Shift 连选 · 双击看详情 · Esc 清空
        </span>
      </div>

      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => onToggleSort("openai_created_ts")}
          title="按 OpenAI 官方注册时间排序（老号/新号优先）"
          className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition ${
            sortBy === "openai_created_ts"
              ? "border-indigo-300 bg-indigo-50 text-indigo-700"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          号龄排序
          {sortBy === "openai_created_ts" ? (
            <span className="font-mono text-[10px]">{sortDir === "asc" ? "↑老号" : "↓新号"}</span>
          ) : (
            <ArrowUpDown className="h-3 w-3 opacity-50" />
          )}
        </button>
        <button
          type="button"
          onClick={() => onToggleSort("plan_exp")}
          title="按订阅到期时间排序（点击切换最近/最晚优先）"
          className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition ${
            sortBy === "plan_exp"
              ? "border-indigo-300 bg-indigo-50 text-indigo-700"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          <CalendarClock className="h-3 w-3" />
          到期排序
          {sortBy === "plan_exp" ? (
            <span className="font-mono text-[10px]">{sortDir === "asc" ? "↑近" : "↓远"}</span>
          ) : (
            <ArrowUpDown className="h-3 w-3 opacity-50" />
          )}
        </button>
        <select
          value={pageSize}
          onChange={(e) => onPageSizeChange(Number(e.target.value))}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs"
        >
          {[50, 100, 200, 500].map((n) => (
            <option key={n} value={n}>
              {n} 条/页
            </option>
          ))}
        </select>
        <button
          disabled={page <= 1}
          onClick={() => onPageChange(Math.max(1, page - 1))}
          className="rounded-lg border border-slate-200 bg-white p-1 hover:bg-slate-100 disabled:opacity-40"
        >
          <ChevronLeft className="h-4 w-4" />
        </button>
        {totalPages > 1 && (
          <div className="inline-flex items-center gap-1 text-[11px] text-slate-500">
            <input
              type="text"
              inputMode="numeric"
              value={pageJump}
              onChange={(e) => setPageJump(e.target.value.replace(/\D+/g, ""))}
              onBlur={commitPageJump}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  commitPageJump();
                }
              }}
              aria-label="跳转页码"
              title="输入页码后按回车直跳"
              className="w-11 rounded-lg border border-slate-200 bg-white px-1.5 py-0.5 text-center font-mono text-xs text-slate-700 outline-none focus:border-indigo-500"
            />
            <span className="font-mono">/ {totalPages}</span>
          </div>
        )}
        <button
          disabled={page >= totalPages}
          onClick={() => onPageChange(Math.min(totalPages, page + 1))}
          className="rounded-lg border border-slate-200 bg-white p-1 hover:bg-slate-100 disabled:opacity-40"
        >
          <ChevronRight className="h-4 w-4" />
        </button>
      </div>
    </div>
  );

  return (
    <div className="space-y-3">
      {/* Top Quick Selection / Sort / Pagination Bar */}
      {items.length > 0 && renderPaginationBar(true)}

      {/* Cards Grid */}
      {items.length === 0 ? (
        loading ? (
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
            {Array.from({ length: 8 }).map((_, i) => (
              <div
                key={i}
                className="h-44 animate-pulse rounded-[22px] border border-slate-200 bg-white/70 p-4"
              />
            ))}
          </div>
        ) : (
          <div className="rounded-[24px] border border-dashed border-slate-300 bg-white/70 py-16 text-center text-xs text-slate-400">
            暂无符合条件的账号
          </div>
        )
      ) : (
        <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {items.map((row, idx) => {
            const checked = selectedSet.has(row.email);
            const rem = row.token_valid ? formatTokenRemaining(row.token_exp) : "";
            const planExpInfo = formatPlanExpiry(row.plan_exp, row.plan_expires_at, {
              willRenew: row.plan_will_renew,
              isDelinquent: row.plan_is_delinquent,
            });
            const createdInfo = formatOpenaiCreated(
              row.openai_created_ts,
              row.openai_created_at,
              row.openai_age_days,
            );
            const isTotpCopied = copiedTotp?.email === row.email;
            const kind = row.account_type.toLowerCase();
            const isTeam = kind === "team" || row.has_team_workspace;
            const isPlus = kind === "plus";
            const isPro = kind === "pro";

            const accentGrad = isTeam
              ? "from-violet-500 via-fuchsia-500 to-cyan-400"
              : isPro
                ? "from-amber-400 via-orange-500 to-rose-500"
                : isPlus
                  ? "from-emerald-400 via-teal-500 to-cyan-400"
                  : "from-indigo-400 via-sky-400 to-violet-400";

            const avatarGrad = isTeam
              ? "from-violet-500 to-fuchsia-500"
              : isPro
                ? "from-amber-500 to-orange-500"
                : isPlus
                  ? "from-emerald-500 to-cyan-500"
                  : "from-indigo-500 to-sky-500";

            const initial = (row.email[0] || "A").toUpperCase();
            const promoDisp = summarizePromoDisplay(row);

            return (
              <div
                key={row.email}
                onMouseMove={handleTiltMove}
                onMouseLeave={handleTiltLeave}
                onClick={(e) => handleCardClick(e, row.email)}
                onDoubleClick={() => onInspectAccount(row.email)}
                style={{ animationDelay: `${Math.min(idx * 22, 260)}ms` }}
                className={`spotlight-card account-glass-card animate-card-in group flex cursor-pointer flex-col border bg-white p-3.5 ${
                  checked
                    ? "border-indigo-500 ring-2 ring-indigo-500/25 dark:border-cyan-400/80 dark:ring-cyan-400/25"
                    : "border-slate-200 hover:border-indigo-400/70"
                }`}
              >
                {/* Top Luminous Plan Edge */}
                <div className={`pointer-events-none absolute inset-x-0 top-0 h-1 bg-gradient-to-r ${accentGrad}`} />

                {/* Card Header: Checkbox + Avatar + Email + Quick Hover Icons */}
                <div className="flex items-start justify-between gap-2.5 pt-0.5">
                  <div className="flex items-start gap-2.5 min-w-0 flex-1">
                    <input
                      type="checkbox"
                      checked={checked}
                      onClick={(e) => {
                        e.stopPropagation();
                        onToggleOne(row.email, e.shiftKey);
                      }}
                      onChange={() => {}}
                      title="点击勾选；按住 Shift 连续范围多选"
                      className="mt-1.5 rounded border-slate-300 cursor-pointer shrink-0"
                    />
                    <div
                      className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br ${avatarGrad} font-mono text-xs font-extrabold text-white shadow-md`}
                    >
                      {initial}
                    </div>
                    <div className="min-w-0">
                      <button
                        type="button"
                        onClick={() => onInspectAccount(row.email)}
                        title={maskEmail(row.email, hideEmail)}
                        className="block max-w-full truncate font-mono text-xs font-bold text-slate-900 hover:text-indigo-600 hover:underline text-left"
                      >
                        {maskEmail(row.email, hideEmail)}
                      </button>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[10px]">
                        <span className="rounded-md bg-slate-100 px-1.5 py-0.2 font-medium text-slate-500">
                          {row.group}
                        </span>
                        {isTeam ? (
                          (() => {
                            const tb = getTeamBadgeInfo(row.team_role, row.team_workspaces);
                            const seatInfo = formatTeamSeatSummary(row.team_seat_stats, hideEmail);
                            return (
                              <>
                                <span
                                  title={tb.tooltip}
                                  className={`rounded-full px-1.5 py-0.2 font-mono font-bold ${tb.badgeClass}`}
                                >
                                  {tb.badgeText}
                                </span>
                                {seatInfo && (
                                  <span
                                    title={seatInfo.tooltip}
                                    className={`inline-flex items-center rounded-full px-1.5 py-0.2 font-mono font-semibold ring-1 ${
                                      seatInfo.tone === "rose"
                                        ? "bg-rose-50 text-rose-700 ring-rose-200 dark:bg-rose-500/20 dark:text-rose-200 dark:ring-rose-400/40"
                                        : seatInfo.tone === "amber"
                                          ? "bg-amber-50 text-amber-800 ring-amber-200 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
                                          : "bg-slate-100 text-slate-600 ring-slate-200 dark:bg-slate-700/60 dark:text-slate-200 dark:ring-slate-500/40"
                                    }`}
                                  >
                                    {seatInfo.compactLabel}
                                  </span>
                                )}
                              </>
                            );
                          })()
                        ) : isPro ? (
                          <span className="badge-pro-holo rounded-full px-1.5 py-0.2 font-mono font-bold text-amber-800 dark:text-amber-200">
                            PRO
                          </span>
                        ) : isPlus ? (
                          <span className="badge-plus-holo rounded-full px-1.5 py-0.2 font-mono font-bold text-emerald-700 dark:text-emerald-200">
                            PLUS
                          </span>
                        ) : (
                          <span className="font-mono uppercase text-slate-400">FREE</span>
                        )}
                        {createdInfo && (
                          <span
                            title={createdInfo.tooltip}
                            className={`inline-flex items-center rounded-full px-1.5 py-0.2 font-mono font-semibold ring-1 ${
                              createdInfo.tone === "emerald"
                                ? "bg-emerald-50 text-emerald-700 ring-emerald-200 dark:bg-emerald-500/20 dark:text-emerald-200 dark:ring-emerald-400/40"
                                : createdInfo.tone === "sky"
                                  ? "bg-sky-50 text-sky-700 ring-sky-200 dark:bg-sky-500/20 dark:text-sky-200 dark:ring-sky-400/40"
                                  : "bg-amber-50 text-amber-800 ring-amber-200 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
                            }`}
                          >
                            号龄 {createdInfo.ageBadge}
                          </span>
                        )}
                        {planExpInfo && (
                          <span
                            title={planExpInfo.tooltip}
                            className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.2 font-mono font-semibold ring-1 ${
                              planExpInfo.tone === "rose"
                                ? "bg-rose-50 text-rose-700 ring-rose-200 dark:bg-rose-500/20 dark:text-rose-200 dark:ring-rose-400/40"
                                : planExpInfo.tone === "amber"
                                  ? "bg-amber-50 text-amber-800 ring-amber-200 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
                                  : "bg-emerald-50 text-emerald-700 ring-emerald-200 dark:bg-emerald-500/20 dark:text-emerald-200 dark:ring-emerald-400/40"
                            }`}
                          >
                            {planExpInfo.urgent && (
                              <span className="status-dot status-dot-rose animate-pulse" />
                            )}
                            <CalendarClock className="h-2.5 w-2.5 shrink-0" />
                            {planExpInfo.shortLabel}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-0.5 shrink-0 opacity-65 transition group-hover:opacity-100">
                    <button
                      type="button"
                      title="复制邮箱"
                      onClick={(e) => {
                        e.stopPropagation();
                        void copyToClipboard(row.email).then((ok) =>
                          onToast(ok ? `已复制 ${maskEmail(row.email, hideEmail)}` : "复制失败", ok ? "ok" : "err"),
                        );
                      }}
                      className="rounded-lg p-1 text-slate-500 hover:bg-slate-100 hover:text-indigo-600"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      disabled={!row.has_session}
                      title={row.has_session ? "Cookie 一键打开" : "暂无 Session"}
                      onClick={(e) => {
                        e.stopPropagation();
                        api
                          .launchCookieLogin(row.email)
                          .then(() => onToast(`已为 ${maskEmail(row.email, hideEmail)} 唤起 Cookie 登录窗口`))
                          .catch((err) => onToast(String(err), "err"));
                      }}
                      className="rounded-lg p-1 text-slate-500 hover:bg-indigo-50 hover:text-indigo-600 disabled:opacity-25"
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                {/* Custom Note Ribbon */}
                {row.notes && (
                  <div
                    title={`备注: ${row.notes}`}
                    className="mt-2 truncate rounded-lg border border-amber-200/70 bg-amber-50/70 px-2 py-0.5 text-[10.5px] text-amber-800"
                  >
                    备注：{row.notes}
                  </div>
                )}

                {/* 2x2 Frosted Telemetry Mini-Grid */}
                <div className="mt-2.5 grid grid-cols-2 gap-1.5 text-[11px]">
                  {/* Tile 1: Token / Session */}
                  <div className="rounded-xl border border-slate-100 bg-slate-50/70 px-2.5 py-1.5">
                    <div className="text-[9.5px] text-slate-400">Token 状态</div>
                    <div className="mt-0.5 flex items-center gap-1.5 font-medium">
                      {row.token_valid ? (
                        <>
                          <span className="status-dot status-dot-emerald" />
                          <span className="text-emerald-700">有效{rem ? ` · ${rem}` : ""}</span>
                        </>
                      ) : row.has_session ? (
                        <>
                          <span className="status-dot status-dot-amber" />
                          <span className="text-amber-700">已过期</span>
                        </>
                      ) : (
                        <span className="text-slate-400">无 Session</span>
                      )}
                    </div>
                  </div>

                  {/* Tile 2: IQ / PoW */}
                  <div
                    title={
                      row.iq_status
                        ? [
                            row.iq_label || row.iq_status,
                            `PoW: ${row.iq_difficulty || "免PoW"}`,
                            row.iq_persona ? `身份: ${row.iq_persona}` : "",
                            row.iq_models_count ? `模型数: ${row.iq_models_count}` : "",
                            row.iq_reason || "",
                            row.iq_checked_at ? `检测: ${row.iq_checked_at.replace("T", " ").slice(5, 16)}` : "",
                          ]
                            .filter(Boolean)
                            .join(" · ")
                        : "尚未检测智商"
                    }
                    className="rounded-xl border border-slate-100 bg-slate-50/70 px-2.5 py-1.5"
                  >
                    <div className="text-[9.5px] text-slate-400">智商检测</div>
                    <div className="mt-0.5 flex items-center gap-1.5 font-medium truncate">
                      {row.iq_status === "high" ? (
                        <>
                          <span className="status-dot status-dot-emerald" />
                          <span className="text-emerald-700">
                            {row.iq_mode === "codex_deep"
                              ? row.iq_audio_status === "passed"
                                ? `满血 音频+${row.iq_audio_delta ?? 0}`
                                : `真探针 ${row.iq_score ?? 100}`
                              : "高智商"}
                          </span>
                        </>
                      ) : row.iq_status === "medium" ? (
                        <>
                          <span className="status-dot status-dot-amber" />
                          <span className="text-amber-700">
                            {row.iq_mode === "codex_deep" ? `压缩 ${row.iq_score ?? 72}` : "风控"}
                          </span>
                        </>
                      ) : row.iq_status === "degraded" ? (
                        <>
                          <span className="status-dot status-dot-rose animate-pulse" />
                          <span className="text-rose-600">
                            {row.iq_mode === "codex_deep"
                              ? row.iq_audio_status === "dropped"
                                ? "真降智 音频Δ0"
                                : `真降智 ${row.iq_score ?? 25}`
                              : "降智"}
                          </span>
                        </>
                      ) : (
                        <span className="text-slate-400">未检测</span>
                      )}
                    </div>
                  </div>
                </div>

                {(() => {
                  const qb = summarizeQuotaBadge(row.quota);
                  if (!qb) return null;
                  const cls =
                    qb.tone === "emerald"
                      ? "border-emerald-200/80 bg-emerald-50/70 text-emerald-700"
                      : qb.tone === "amber"
                        ? "border-amber-200/80 bg-amber-50/70 text-amber-700"
                        : "border-rose-200/80 bg-rose-50/70 text-rose-700";
                  return (
                    <div
                      title={qb.tooltip}
                      className={`mt-2 flex items-center justify-between rounded-lg border px-2.5 py-1 text-[10.5px] font-medium ${cls}`}
                    >
                      <span className="text-slate-500">剩余额度</span>
                      <span className="font-mono">{qb.label}</span>
                    </div>
                  );
                })()}

                {/* Card Footer: 2FA Live Copy / RT / Phone / Promo / Paylink */}
                <div className="mt-2.5 flex flex-wrap items-center justify-between gap-1.5 border-t border-slate-100 pt-2 text-[10.5px]">
                  <div className="flex flex-wrap items-center gap-1">
                    {row.has_totp_secret && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleCopyTotp(row.email);
                        }}
                        title="点击一键复制当前 6 位实时 2FA 验证码"
                        className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-medium transition ${
                          isTotpCopied
                            ? "bg-emerald-600 font-mono text-white"
                            : "bg-teal-50 text-teal-700 ring-1 ring-teal-200 hover:bg-teal-100"
                        }`}
                      >
                        {isTotpCopied ? <Check className="h-2.5 w-2.5" /> : <KeyRound className="h-2.5 w-2.5" />}
                        {isTotpCopied ? copiedTotp.code : "2FA码"}
                      </button>
                    )}
                    {row.has_rt && (
                      <span className="rounded-full bg-violet-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-violet-700 ring-1 ring-violet-200">
                        RT
                      </span>
                    )}
                    {row.auth_phone_number && (
                      <button
                        type="button"
                        title={`绑定手机: ${row.auth_phone_number}（点击复制）`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void copyToClipboard(row.auth_phone_number).then((ok) =>
                            onToast(ok ? `已复制手机号 ${row.auth_phone_number}` : "复制失败", ok ? "ok" : "err"),
                          );
                        }}
                        className="inline-flex items-center gap-0.5 rounded-full bg-sky-50 px-2 py-0.5 font-medium text-sky-700 ring-1 ring-sky-200 hover:bg-sky-100"
                      >
                        <Smartphone className="h-2.5 w-2.5" /> 已接码
                      </button>
                    )}
                    {promoDisp.kind === "eligible" ? (
                      <>
                        {promoDisp.badges.slice(0, 3).map((b) => (
                          <span
                            key={b.id}
                            title={promoDisp.tooltip}
                            className={`rounded-full px-2 py-0.5 font-medium ${b.className}`}
                          >
                            {b.label}
                          </span>
                        ))}
                        {promoDisp.badges.length > 3 && (
                          <span
                            title={promoDisp.tooltip}
                            className="rounded-full bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600"
                          >
                            +{promoDisp.badges.length - 3}
                          </span>
                        )}
                      </>
                    ) : promoDisp.kind === "redeemed" || promoDisp.kind === "offline" ? (
                      <span
                        title={promoDisp.tooltip}
                        className={`rounded-full px-2 py-0.5 font-medium ${promoDisp.fallbackClassName}`}
                      >
                        {promoDisp.fallbackLabel}
                      </span>
                    ) : null}
                  </div>

                  <span className="font-mono text-[10px] text-slate-400">
                    {row.updated_at ? row.updated_at.replace("T", " ").slice(5, 16) : ""}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Card Grid Pagination Footer */}
      {renderPaginationBar(false)}
    </div>
  );
}
