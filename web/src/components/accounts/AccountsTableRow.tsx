import { memo } from "react";
import { CalendarClock, Check, Copy, ExternalLink, KeyRound, Smartphone } from "lucide-react";
import { api } from "../../api/client";
import { maskEmail } from "../../store/privacyStore";
import type { AccountSummary } from "../../types";
import { copyToClipboard } from "../../utils/clipboard";
import { formatOpenaiCreated, formatPlanExpiry } from "../../utils/expiry";
import { summarizePromoDisplay } from "../../utils/promo";
import { summarizeQuotaBadge } from "../../utils/quota";
import { formatTeamSeatSummary, getTeamBadgeInfo } from "../../utils/teamRole";
import type { OptionalColId } from "./AccountsTableToolbar";

function formatTokenRemaining(tokenExp: number): string {
  if (!tokenExp || tokenExp <= 0) return "";
  const diffSec = Math.floor(tokenExp - Date.now() / 1000);
  if (diffSec <= 0) return "";
  const hours = Math.floor(diffSec / 3600);
  if (hours >= 48) return `${Math.floor(hours / 24)}天`;
  if (hours >= 1) return `${hours}h`;
  return `${Math.max(1, Math.floor(diffSec / 60))}m`;
}

function PromoBadge({ row }: { row: AccountSummary }) {
  const display = summarizePromoDisplay(row);
  if (display.kind === "eligible") {
    const visible = display.badges.slice(0, 3);
    const overflow = display.badges.length - visible.length;
    return (
      <div className="flex flex-wrap gap-1" title={display.tooltip}>
        {visible.map((b) => (
          <span
            key={b.id}
            className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${b.className}`}
          >
            {b.label}
          </span>
        ))}
        {overflow > 0 && (
          <span className="inline-flex items-center rounded-full bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
            +{overflow}
          </span>
        )}
      </div>
    );
  }
  if (display.kind === "unchecked") {
    return (
      <span title={display.tooltip} className="text-xs text-slate-300">
        —
      </span>
    );
  }
  return (
    <span
      title={display.tooltip}
      className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ${display.fallbackClassName}`}
    >
      {display.fallbackLabel}
    </span>
  );
}

export interface AccountsTableRowProps {
  row: AccountSummary;
  checked: boolean;
  hideEmail: boolean;
  density: "compact" | "normal";
  hiddenCols: Set<OptionalColId>;
  copiedTotpCode: string | null;
  onToggleOne: (email: string, shiftKey?: boolean) => void;
  onInspectAccount: (email: string) => void;
  onCopyTotp: (email: string) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export const AccountsTableRow = memo(function AccountsTableRow({
  row,
  checked,
  hideEmail,
  density,
  hiddenCols,
  copiedTotpCode,
  onToggleOne,
  onInspectAccount,
  onCopyTotp,
  onToast,
}: AccountsTableRowProps) {
  const show = (id: OptionalColId) => !hiddenCols.has(id);
  const cellY = density === "compact" ? "py-1.5" : "py-2";
  const rem = row.token_valid ? formatTokenRemaining(row.token_exp) : "";
  const planExpInfo = formatPlanExpiry(row.plan_exp, row.plan_expires_at, {
    willRenew: row.plan_will_renew,
    isDelinquent: row.plan_is_delinquent,
  });
  const createdInfo = formatOpenaiCreated(row.openai_created_ts, row.openai_created_at, row.openai_age_days);
  const stickyBg = checked ? "sticky-col-selected-bg" : "sticky-col-bg";
  const isTotpCopied = copiedTotpCode !== null;

  return (
    <tr
      onDoubleClick={() => onInspectAccount(row.email)}
      className={`cyber-row group transition hover:bg-indigo-50/40 ${checked ? "bg-indigo-50/30" : ""}`}
    >
      <td className={`sticky left-0 z-10 w-9 min-w-[36px] ${stickyBg} px-3 ${cellY}`}>
        <input
          type="checkbox"
          checked={checked}
          onClick={(e) => {
            e.stopPropagation();
            onToggleOne(row.email, e.shiftKey);
          }}
          onChange={() => {}}
          title="点击勾选；按住 Shift 点击可连续范围多选"
          className="rounded border-slate-300 cursor-pointer"
        />
      </td>
      <td className={`sticky left-9 z-10 min-w-[210px] border-r border-slate-100 ${stickyBg} px-3 ${cellY}`}>
        <button
          type="button"
          onClick={() => onInspectAccount(row.email)}
          className="font-mono font-medium text-slate-900 hover:text-indigo-600 hover:underline text-left"
        >
          {maskEmail(row.email, hideEmail)}
        </button>
        {row.notes && (
          <div title={`备注: ${row.notes}`} className="mt-0.5 max-w-[240px] truncate text-[10px] text-amber-700">
            备注: {row.notes}
          </div>
        )}
      </td>

      {show("group") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">{row.group}</span>
        </td>
      )}

      {show("account_type") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {row.account_type.toLowerCase() === "team" || row.has_team_workspace ? (
            (() => {
              const tb = getTeamBadgeInfo(row.team_role, row.team_workspaces);
              const seatInfo = formatTeamSeatSummary(row.team_seat_stats, hideEmail);
              return (
                <div className="inline-flex flex-col items-start gap-0.5">
                  <span
                    title={tb.tooltip}
                    className={`inline-flex rounded-full px-2 py-0.5 font-mono text-[10px] font-bold uppercase ${tb.badgeClass}`}
                  >
                    {tb.badgeText}
                  </span>
                  {seatInfo && (
                    <span
                      title={seatInfo.tooltip}
                      className={`inline-flex rounded-md px-1.5 py-0.2 font-mono text-[10px] font-medium ring-1 ${
                        seatInfo.tone === "rose"
                          ? "bg-rose-50 text-rose-700 ring-rose-200/80 dark:bg-rose-500/15 dark:text-rose-200 dark:ring-rose-400/35"
                          : seatInfo.tone === "amber"
                            ? "bg-amber-50 text-amber-800 ring-amber-200/80 dark:bg-amber-500/15 dark:text-amber-200 dark:ring-amber-400/35"
                            : "bg-slate-100 text-slate-600 ring-slate-200/80 dark:bg-slate-700/50 dark:text-slate-200 dark:ring-slate-500/40"
                      }`}
                    >
                      {seatInfo.compactLabel}
                    </span>
                  )}
                </div>
              );
            })()
          ) : row.account_type.toLowerCase() === "pro" ? (
            <span className="badge-pro-holo inline-flex rounded-full px-2 py-0.5 font-mono text-[10px] font-bold uppercase text-amber-800 dark:text-amber-200">
              PRO
            </span>
          ) : row.account_type.toLowerCase() === "plus" ? (
            <span className="badge-plus-holo inline-flex rounded-full px-2 py-0.5 font-mono text-[10px] font-bold uppercase text-emerald-700 dark:text-emerald-200">
              PLUS
            </span>
          ) : (
            <span className="font-mono uppercase text-[10px] text-slate-400">{row.account_type}</span>
          )}
        </td>
      )}

      {show("openai_created") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {createdInfo ? (
            <div title={createdInfo.tooltip} className="inline-flex items-center gap-1.5 font-mono text-[11px]">
              <span className="text-slate-600">{createdInfo.dateShort}</span>
              <span
                className={`inline-flex rounded-full px-1.5 py-0.2 text-[10px] font-semibold ring-1 ${
                  createdInfo.tone === "emerald"
                    ? "bg-emerald-50 text-emerald-700 ring-emerald-200/80"
                    : createdInfo.tone === "sky"
                      ? "bg-sky-50 text-sky-700 ring-sky-200/80"
                      : "bg-amber-50 text-amber-800 ring-amber-200/80"
                }`}
              >
                {createdInfo.ageBadge}
              </span>
            </div>
          ) : (
            <span className="text-slate-300">—</span>
          )}
        </td>
      )}

      {show("plan_exp") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {planExpInfo ? (
            <span
              title={planExpInfo.tooltip}
              className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[11px] font-medium ring-1 ${
                planExpInfo.tone === "rose"
                  ? "bg-rose-50 text-rose-700 ring-rose-200"
                  : planExpInfo.tone === "amber"
                    ? "bg-amber-50 text-amber-800 ring-amber-200"
                    : "bg-emerald-50 text-emerald-700 ring-emerald-200/80"
              }`}
            >
              {planExpInfo.urgent && <span className="status-dot status-dot-rose animate-pulse" />}
              <CalendarClock className="h-3 w-3 shrink-0" />
              <span>{planExpInfo.shortLabel}</span>
            </span>
          ) : (
            <span className="text-slate-300">—</span>
          )}
        </td>
      )}

      {show("status") && (
        <td className={`max-w-[140px] truncate px-2.5 ${cellY} text-slate-700`} title={row.status}>
          {row.status === "2FA异常" ? (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700 ring-1 ring-rose-200">
              <span className="status-dot status-dot-rose" />
              2FA异常
            </span>
          ) : (
            row.status || "—"
          )}
        </td>
      )}

      {show("token_exp") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {row.token_valid ? (
            <span
              title={row.token_exp ? `过期时间: ${new Date(row.token_exp * 1000).toLocaleString()}` : "Token 有效"}
              className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 ring-1 ring-emerald-200/70"
            >
              <span className="status-dot status-dot-emerald" />
              有效{rem ? <span className="font-mono text-[10px] opacity-80">({rem})</span> : null}
            </span>
          ) : row.has_session ? (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700">
              <span className="status-dot status-dot-amber" />
              已过期
            </span>
          ) : (
            <span className="text-slate-300">无</span>
          )}
        </td>
      )}

      {show("mfa_rt") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          <div className="flex flex-wrap items-center gap-1">
            {row.has_totp_secret ? (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onCopyTotp(row.email);
                }}
                title="点击一键复制当前 6 位实时 2FA 验证码"
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium transition ${
                  isTotpCopied
                    ? "bg-emerald-600 font-mono text-white"
                    : "bg-teal-50 text-teal-700 ring-1 ring-teal-200/80 hover:bg-teal-100"
                }`}
              >
                {isTotpCopied ? <Check className="h-3 w-3" /> : <KeyRound className="h-3 w-3" />}
                {isTotpCopied ? copiedTotpCode : "2FA码"}
              </button>
            ) : row.openai_mfa_enabled ? (
              <span className="inline-flex rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">
                已开
              </span>
            ) : null}
            {row.has_rt && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onInspectAccount(row.email);
                }}
                title="已保存 Refresh Token (RT)，点击查看详情或刷新 AT"
                className="inline-flex rounded-full bg-violet-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-violet-700 ring-1 ring-violet-200 hover:bg-violet-100"
              >
                RT
              </button>
            )}
            {!row.has_totp_secret && !row.openai_mfa_enabled && !row.has_rt && (
              <span className="text-slate-300">—</span>
            )}
          </div>
        </td>
      )}

      {show("phone") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {row.auth_phone_number ? (
            <button
              type="button"
              title={`绑定手机: ${row.auth_phone_number}（点击复制）`}
              onClick={(e) => {
                e.stopPropagation();
                void copyToClipboard(row.auth_phone_number).then((ok) =>
                  onToast(ok ? `已复制手机号 ${row.auth_phone_number}` : "复制失败", ok ? "ok" : "err"),
                );
              }}
              className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-700 ring-1 ring-sky-200/80 hover:bg-sky-100"
            >
              <Smartphone className="h-3 w-3" />
              已接码
            </button>
          ) : (
            <span className="text-slate-300">—</span>
          )}
        </td>
      )}

      {show("iq") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {row.iq_status ? (
            <span
              title={[
                row.iq_label || row.iq_status,
                row.iq_score != null ? `健康分: ${row.iq_score}` : "",
                row.iq_mode === "codex_deep"
                  ? `模型: ${row.iq_model || "-"}`
                  : `PoW: ${row.iq_difficulty || "免PoW"}`,
                row.iq_audio_status === "passed"
                  ? `音频真伪: 已消费 (+${row.iq_audio_delta ?? 0} tok)`
                  : row.iq_audio_status === "dropped"
                    ? "音频真伪: 未消费 (Δ=0, 账号级暗降)"
                    : "",
                row.iq_sweep_text ? `思考预算: ${row.iq_sweep_text}` : "",
                row.iq_mode !== "codex_deep" && row.iq_persona ? `身份: ${row.iq_persona}` : "",
                row.iq_models_count ? `模型数: ${row.iq_models_count}` : "",
                row.iq_reason || "",
                row.iq_checked_at ? `检测: ${row.iq_checked_at.replace("T", " ").slice(5, 16)}` : "",
              ]
                .filter(Boolean)
                .join("\n")}
              className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                row.iq_status === "high"
                  ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                  : row.iq_status === "medium"
                    ? "bg-amber-50 text-amber-700 ring-1 ring-amber-200"
                    : row.iq_status === "degraded"
                      ? "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                      : "bg-slate-100 text-slate-600"
              }`}
            >
              {row.iq_status === "high" ? (
                <span className="status-dot status-dot-emerald" />
              ) : row.iq_status === "medium" ? (
                <span className="status-dot status-dot-amber" />
              ) : row.iq_status === "degraded" ? (
                <span className="status-dot status-dot-rose animate-pulse" />
              ) : null}
              <span>
                {row.iq_status === "high"
                  ? row.iq_mode === "codex_deep"
                    ? row.iq_audio_status === "passed"
                      ? `满血 音频+${row.iq_audio_delta ?? 0}`
                      : `真探针 ${row.iq_score ?? 100}`
                    : "高智商"
                  : row.iq_status === "medium"
                    ? row.iq_mode === "codex_deep"
                      ? `压缩 ${row.iq_score ?? 72}`
                      : "风控"
                    : row.iq_status === "degraded"
                      ? row.iq_mode === "codex_deep"
                        ? row.iq_audio_status === "dropped"
                          ? "真降智 音频Δ0"
                          : `真降智 ${row.iq_score ?? 25}`
                        : "降智"
                      : "未知"}
              </span>
            </span>
          ) : (
            <span className="text-slate-300">—</span>
          )}
        </td>
      )}

      {show("quota") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          {(() => {
            const qb = summarizeQuotaBadge(row.quota);
            if (!qb) return <span className="text-slate-300">—</span>;
            const cls =
              qb.tone === "emerald"
                ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                : qb.tone === "amber"
                  ? "bg-amber-50 text-amber-700 ring-1 ring-amber-200"
                  : qb.tone === "rose"
                    ? "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                    : "bg-slate-100 text-slate-600";
            return (
              <span
                title={qb.tooltip}
                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[11px] font-medium ${cls}`}
              >
                {qb.label}
              </span>
            );
          })()}
        </td>
      )}

      {show("promo") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY}`}>
          <PromoBadge row={row} />
        </td>
      )}

      {show("updated_at") && (
        <td className={`whitespace-nowrap px-2.5 ${cellY} font-mono text-[11px] text-slate-400`}>
          {row.updated_at ? row.updated_at.replace("T", " ").slice(5, 16) : "—"}
        </td>
      )}

      <td className={`whitespace-nowrap px-2 ${cellY} text-right`}>
        <div className="inline-flex items-center gap-1 opacity-60 transition group-hover:opacity-100">
          <button
            type="button"
            title="复制邮箱"
            onClick={() => {
              void copyToClipboard(row.email).then((ok) =>
                onToast(ok ? `已复制 ${maskEmail(row.email, hideEmail)}` : "复制失败", ok ? "ok" : "err"),
              );
            }}
            className="rounded p-1 text-slate-500 hover:bg-slate-200/70 hover:text-indigo-700"
          >
            <Copy className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            disabled={!row.has_session}
            title={row.has_session ? "Cookie 一键打开（中文界面）" : "暂无 Session"}
            onClick={() => {
              api
                .launchCookieLogin(row.email)
                .then(() => onToast(`已为 ${maskEmail(row.email, hideEmail)} 唤起 Cookie 登录窗口`))
                .catch((e) => onToast(String(e), "err"));
            }}
            className="rounded p-1 text-slate-500 hover:bg-indigo-100 hover:text-indigo-700 disabled:opacity-25"
          >
            <ExternalLink className="h-3.5 w-3.5" />
          </button>
        </div>
      </td>
    </tr>
  );
});
