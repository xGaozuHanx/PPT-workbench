import { useEffect, useMemo, useState } from "react";
import { RefreshCw, Save, StickyNote, Undo2 } from "lucide-react";
import { api } from "../../api/client";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import type { AccountDetail } from "../../types";
import { formatOpenaiCreated, formatPlanExpiry } from "../../utils/expiry";
import { summarizePromoDisplay } from "../../utils/promo";
import { formatResetBeijing, formatResetCountdown, getQuotaWindows } from "../../utils/quota";
import {
  formatTeamSeatSummary,
  formatWorkspaceRoleZh,
  getTeamBadgeInfo,
  maskEmailWithCountSuffix,
  resolveTeamRole,
} from "../../utils/teamRole";

interface Props {
  detail: AccountDetail;
  copiedKey: string;
  onCopy: (key: string, val: string, label?: string) => void;
  onNotesSaved?: () => void;
  onToast?: (msg: string, tone?: "ok" | "err") => void;
}

function formatExp(ts: number): string {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const diffH = Math.round((ts * 1000 - Date.now()) / 3600000);
  const suffix = diffH > 0 ? `（剩 ${diffH}h）` : "（已过期）";
  const bjStr = d.toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
  return `${bjStr} ${suffix}`;
}

export function AccountSummaryCard({ detail, copiedKey: _copiedKey, onCopy, onNotesSaved, onToast }: Props) {
  const [notesInput, setNotesInput] = useState(detail.notes || "");
  const [savingNotes, setSavingNotes] = useState(false);
  const [refreshingSeats, setRefreshingSeats] = useState(false);
  const [syncingExpiry, setSyncingExpiry] = useState(false);
  const [revokingKey, setRevokingKey] = useState<string | null>(null);
  const hideEmail = usePrivacyMask();

  useEffect(() => {
    setNotesInput(detail.notes || "");
  }, [detail.email, detail.notes]);

  useEffect(() => {
    setRevokingKey(null);
  }, [detail.email]);

  const notesDirty = notesInput.trim() !== String(detail.notes || "").trim();
  const planExpInfo = formatPlanExpiry(detail.plan_exp, detail.plan_expires_at, {
    willRenew: detail.plan_will_renew,
    isDelinquent: detail.plan_is_delinquent,
  });
  const createdInfo = formatOpenaiCreated(
    detail.openai_created_ts,
    detail.openai_created_at,
    detail.openai_age_days,
  );
  const resolvedRole = resolveTeamRole(detail.team_role, detail.team_workspaces);
  const canQuerySeats =
    resolvedRole === "primary_owner" ||
    resolvedRole === "co_owner" ||
    resolvedRole === "owner" ||
    resolvedRole === "admin";
  const seatStats = detail.team_seat_stats || null;
  const seatSummary = formatTeamSeatSummary(seatStats, hideEmail);

  const pendingInviteItems = useMemo(() => {
    if (!seatStats) return [] as Array<{ email: string; id?: string; created_time?: string }>;
    const detailByEmail = new Map<string, { id?: string; created_time?: string }>();
    if (Array.isArray(seatStats.pending_invites_detail)) {
      for (const item of seatStats.pending_invites_detail) {
        const em = String(item?.email_address || "").trim();
        if (em) {
          detailByEmail.set(em.toLowerCase(), { id: item.id, created_time: item.created_time });
        }
      }
    }
    const seen = new Set<string>();
    const list: Array<{ email: string; id?: string; created_time?: string }> = [];
    const pushEmail = (raw: string) => {
      const em = String(raw || "").trim();
      const key = em.toLowerCase();
      if (!em || seen.has(key)) return;
      seen.add(key);
      const meta = detailByEmail.get(key);
      list.push({ email: em, id: meta?.id, created_time: meta?.created_time });
    };
    if (Array.isArray(seatStats.pending_emails)) {
      for (const em of seatStats.pending_emails) pushEmail(em);
    }
    if (Array.isArray(seatStats.pending_invites_detail)) {
      for (const item of seatStats.pending_invites_detail) {
        if (item?.email_address) pushEmail(item.email_address);
      }
    }
    return list;
  }, [seatStats]);

  const hasPendingInvites = Boolean(
    seatStats && (Number(seatStats.pending_invites || 0) > 0 || pendingInviteItems.length > 0),
  );
  const revokeBusy = revokingKey !== null;

  const handleRevokeInvites = async (targetEmails: string[]) => {
    if (revokeBusy || refreshingSeats) return;
    const key = targetEmails.length === 0 ? "__all__" : targetEmails[0];
    setRevokingKey(key);
    try {
      const res = await api.revokeTeamInvites(detail.email, targetEmails);
      if (res.failed_count > 0 && res.revoked_count === 0) {
        const firstErr = res.failed[0]?.error || "未知错误";
        onToast?.(`撤回待接受邀请失败：${firstErr}`, "err");
      } else {
        const failTail = res.failed_count > 0 ? `（失败 ${res.failed_count} 条）` : "";
        onToast?.(
          `已撤回 ${res.revoked_count} 条待接受邀请${failTail}`,
          res.failed_count > 0 ? "err" : "ok",
        );
      }
      onNotesSaved?.();
    } catch (e) {
      onToast?.(String(e), "err");
    } finally {
      setRevokingKey(null);
    }
  };

  const handleRefreshSeatStats = async () => {
    setRefreshingSeats(true);
    try {
      const res = await api.refreshTeamSeatStats(detail.email);
      const st = res.team_seat_stats;
      onToast?.(
        `已刷新席位统计: ${st.seats_in_use}/${st.seats_entitled} · 累计拉 ${st.accepted_total} · 踢 ${st.kicked_or_left}${
          st.pending_invites > 0 ? ` · 待接受 ${st.pending_invites}` : ""
        }`,
      );
      onNotesSaved?.();
    } catch (e) {
      onToast?.(String(e), "err");
    } finally {
      setRefreshingSeats(false);
    }
  };

  const handleSyncSingleExpiry = async () => {
    if (syncingExpiry) return;
    setSyncingExpiry(true);
    try {
      const res = await api.syncAccountsPlanExpiry({ emails: [detail.email], autoRtRefresh: true });
      const item = res.items?.[0];
      if (item?.outcome === "synced") {
        const expDisp = formatPlanExpiry(item.plan_exp, item.plan_expires_at);
        onToast?.(`已实时校准到期时间：${expDisp ? `${expDisp.exactDate}（${expDisp.detailLabel}）` : "已更新"}`);
      } else if (item?.outcome === "downgraded") {
        onToast?.("远端核验该账号订阅已到期，已自动归位为 Free", "err");
      } else {
        onToast?.(`到期校准未通过：${item?.detail || "请先协议登录刷新 Session"}`, "err");
      }
      onNotesSaved?.();
    } catch (e) {
      onToast?.(String(e), "err");
    } finally {
      setSyncingExpiry(false);
    }
  };

  const saveNotes = async () => {
    setSavingNotes(true);
    try {
      await api.patchAccount(detail.email, { notes: notesInput.trim() });
      onToast?.("账号备注已保存");
      onNotesSaved?.();
    } catch (e) {
      onToast?.(String(e), "err");
    } finally {
      setSavingNotes(false);
    }
  };

  return (
    <>
      <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2.5 text-xs">
        <div className="flex justify-between">
          <span className="text-slate-500">账号类型</span>
          <span className="font-medium text-slate-800 uppercase text-right">
            {detail.account_type}
            {(detail.account_type.toLowerCase() === "team" || detail.has_team_workspace) &&
              (() => {
                const tb = getTeamBadgeInfo(detail.team_role, detail.team_workspaces);
                return tb.shortTag ? (
                  <span
                    title={tb.roleTitle}
                    className={`ml-1.5 inline-flex rounded-full px-2 py-0.2 normal-case font-mono text-[10px] font-bold ${tb.badgeClass}`}
                  >
                    {tb.shortTag}
                  </span>
                ) : null;
              })()}
            {detail.team_workspaces && detail.team_workspaces.length > 0 && (
              <span className="ml-1.5 normal-case font-normal text-violet-700">
                (Team 工作区:{" "}
                {detail.team_workspaces
                  .map((w) => {
                    const rTag = formatWorkspaceRoleZh(w.team_role || (w.is_primary_owner ? "primary_owner" : ""));
                    return `${w.name || w.plan_type || "Team"}${rTag ? `/${rTag}` : ""}`;
                  })
                  .join(", ")}
                )
              </span>
            )}
          </span>
        </div>
        {(canQuerySeats || seatSummary) && (
          <div className="rounded-lg border border-violet-200/80 bg-violet-50/50 p-2.5 space-y-1.5 dark:border-violet-500/30 dark:bg-violet-500/10">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium text-violet-800 dark:text-violet-200">席位与历史踢拉</span>
              <div className="flex items-center gap-1.5">
                {hasPendingInvites && (
                  <button
                    type="button"
                    disabled={revokeBusy || refreshingSeats}
                    onClick={() => void handleRevokeInvites([])}
                    title="撤回该 Team 工作区全部待接受邀请，立即释放占位席位"
                    className="inline-flex items-center gap-1 rounded-md border border-rose-300/80 bg-rose-50/90 px-2 py-0.5 text-[11px] font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-50 dark:border-rose-400/40 dark:bg-rose-500/20 dark:text-rose-200"
                  >
                    <Undo2 className="h-3 w-3" />
                    {revokingKey === "__all__" ? "撤回中…" : "一键撤回全部"}
                  </button>
                )}
                {canQuerySeats && (
                  <button
                    type="button"
                    disabled={refreshingSeats || revokeBusy}
                    onClick={() => void handleRefreshSeatStats()}
                    className="inline-flex items-center gap-1 rounded-md border border-violet-300/80 bg-white/80 px-2 py-0.5 text-[11px] font-medium text-violet-700 hover:bg-violet-50 disabled:opacity-50 dark:border-violet-400/40 dark:bg-slate-800/70 dark:text-violet-200"
                  >
                    <RefreshCw className={`h-3 w-3 ${refreshingSeats ? "animate-spin" : ""}`} />
                    {refreshingSeats ? "查询中…" : "刷新踢拉"}
                  </button>
                )}
              </div>
            </div>
            {seatStats && seatSummary ? (
              <div className="space-y-1 text-[11px]">
                <div className="flex flex-wrap items-center gap-2 font-mono">
                  <span className="rounded bg-white/90 px-1.5 py-0.5 font-semibold text-slate-800 ring-1 ring-slate-200 dark:bg-slate-800 dark:text-slate-100 dark:ring-slate-600">
                    席位 {seatSummary.seatsText}
                  </span>
                  <span className="text-slate-600 dark:text-slate-300">
                    发邀请 <b>{seatStats.total_invites_sent}</b>
                  </span>
                  <span className="text-emerald-700 dark:text-emerald-300">
                    拉进 <b>{seatStats.accepted_total}</b>
                  </span>
                  <span
                    className={
                      seatStats.kicked_or_left >= 3
                        ? "text-rose-600 dark:text-rose-300"
                        : "text-amber-700 dark:text-amber-300"
                    }
                  >
                    踢出/离开 <b>{seatStats.kicked_or_left}</b>
                  </span>
                  {seatStats.pending_invites > 0 && (
                    <span className="text-rose-600 dark:text-rose-300">
                      待接受 <b>{seatStats.pending_invites}</b>
                    </span>
                  )}
                </div>
                {Array.isArray(seatStats.kicked_emails) && seatStats.kicked_emails.length > 0 && (
                  <div className="text-[10.5px] text-slate-500 dark:text-slate-400 break-all">
                    已踢出/离开：
                    {seatStats.kicked_emails.map((e) => maskEmailWithCountSuffix(e, hideEmail)).join("、")}
                  </div>
                )}
                {pendingInviteItems.length > 0 && (
                  <div className="space-y-1 pt-0.5">
                    <div className="text-[10.5px] font-medium text-amber-700 dark:text-amber-300">
                      待接受邀请（{pendingInviteItems.length}）：
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {pendingInviteItems.map((item) => {
                        const isRevokingThis = revokingKey === item.email;
                        return (
                          <span
                            key={item.email}
                            title={item.created_time ? `邀请时间：${item.created_time}` : undefined}
                            className="inline-flex items-center gap-1 rounded-md border border-amber-200/90 bg-white/90 px-1.5 py-0.5 font-mono text-[10.5px] text-amber-800 dark:border-amber-500/35 dark:bg-slate-800/80 dark:text-amber-200"
                          >
                            <span className="break-all">{maskEmail(item.email, hideEmail)}</span>
                            <button
                              type="button"
                              disabled={revokeBusy || refreshingSeats}
                              onClick={() => void handleRevokeInvites([item.email])}
                              className="rounded px-1 py-0.2 font-sans text-[10px] font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-40 dark:text-rose-300 dark:hover:bg-rose-500/20"
                            >
                              {isRevokingThis ? "撤回中" : "撤回"}
                            </button>
                          </span>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="text-[11px] text-slate-500 dark:text-slate-400">
                尚未获取，点击右上角「刷新踢拉」或执行测活即可同步。
              </div>
            )}
          </div>
        )}
        <div className="flex justify-between gap-2">
          <span className="text-slate-500 shrink-0">OpenAI 注册时间</span>
          {createdInfo ? (
            <span className="inline-flex flex-wrap items-center justify-end gap-1.5 text-right font-mono font-medium text-slate-800">
              <span>{createdInfo.exactDate} 北京时间</span>
              <span
                className={`inline-flex rounded-full px-1.5 py-0.2 text-[10.5px] font-semibold ring-1 ${
                  createdInfo.tone === "emerald"
                    ? "bg-emerald-50 text-emerald-700 ring-emerald-200/80"
                    : createdInfo.tone === "sky"
                      ? "bg-sky-50 text-sky-700 ring-sky-200/80"
                      : "bg-amber-50 text-amber-800 ring-amber-200/80"
                }`}
              >
                号龄 {createdInfo.ageBadge}
              </span>
            </span>
          ) : (
            <span className="text-slate-400">未采集（测活或优惠检测后自动获取）</span>
          )}
        </div>
        <div className="flex items-center justify-between gap-2">
          <span className="text-slate-500 shrink-0">订阅到期时间</span>
          <div className="flex flex-wrap items-center justify-end gap-1.5 text-right">
            {planExpInfo ? (
              <span
                className={`font-medium ${
                  planExpInfo.tone === "rose"
                    ? "text-rose-600"
                    : planExpInfo.tone === "amber"
                      ? "text-amber-700"
                      : "text-emerald-700"
                }`}
              >
                {planExpInfo.exactDate} 北京时间（{planExpInfo.detailLabel}）
              </span>
            ) : (
              <span className="text-slate-400">
                {detail.account_type.toLowerCase() === "free" ? "免费账号" : "未获取（点击右侧校准或测活）"}
              </span>
            )}
            {planExpInfo?.renewTag && (
              <span
                className={`rounded px-1.5 py-0.2 text-[10px] font-medium ${
                  detail.plan_is_delinquent
                    ? "bg-rose-100 text-rose-700"
                    : detail.plan_will_renew === false
                      ? "bg-amber-100 text-amber-800"
                      : "bg-emerald-50 text-emerald-700"
                }`}
              >
                {planExpInfo.renewTag}
              </span>
            )}
            {(detail.has_access_token || detail.has_rt) && (
              <button
                type="button"
                disabled={syncingExpiry}
                onClick={() => void handleSyncSingleExpiry()}
                title="实时请求 OpenAI v4 / subscriptions 校准权威到期时间（支持过期自动 RT 换新）"
                className="inline-flex items-center gap-0.5 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[10.5px] font-medium text-slate-600 hover:border-indigo-300 hover:text-indigo-700 disabled:opacity-50"
              >
                <RefreshCw className={`h-2.5 w-2.5 ${syncingExpiry ? "animate-spin" : ""}`} />
                {syncingExpiry ? "校准中" : "校准"}
              </button>
            )}
          </div>
        </div>
        <div className="flex justify-between">
          <span className="text-slate-500">Token 过期时间</span>
          <span className={detail.token_valid ? "font-medium text-emerald-700" : "font-medium text-amber-600"}>
            {formatExp(detail.token_exp)}
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-slate-500">测活状态</span>
          <span className="font-medium text-slate-800">{detail.liveness_status || "未检测"}</span>
        </div>
        <div className="space-y-1.5">
          <div className="flex justify-between gap-2">
            <span className="text-slate-500 shrink-0">智商 / 降智检测</span>
            {detail.iq_status ? (
              <span
                title={detail.iq_reason || ""}
                className={`font-medium text-right ${
                  detail.iq_status === "high"
                    ? "text-emerald-700"
                    : detail.iq_status === "medium"
                      ? "text-amber-600"
                      : detail.iq_status === "degraded"
                        ? "text-rose-600"
                        : "text-slate-600"
                }`}
              >
                {detail.iq_label || detail.iq_status}
                {detail.iq_score != null ? (
                  <span className="ml-1 font-mono text-[11px] font-semibold">{detail.iq_score}分</span>
                ) : null}
                {detail.iq_mode !== "codex_deep" && detail.iq_difficulty ? (
                  <span className="ml-1 font-mono text-[11px]">({detail.iq_difficulty})</span>
                ) : null}
              </span>
            ) : (
              <span className="text-slate-400">未检测</span>
            )}
          </div>
          {detail.iq_mode === "codex_deep" && (
            <div className="rounded-lg border border-emerald-200/70 bg-emerald-50/40 p-2.5 space-y-1.5 text-[11px]">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-500">真实回显模型</span>
                <span className="font-mono font-semibold text-slate-800">
                  {detail.iq_model || "-"}
                  {detail.iq_models_count ? ` (共 ${detail.iq_models_count} 模型)` : ""}
                </span>
              </div>
              {detail.iq_audio_status && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-500">音频输入真伪</span>
                  <span
                    className={`font-mono font-semibold ${
                      detail.iq_audio_status === "passed"
                        ? "text-emerald-700"
                        : detail.iq_audio_status === "dropped" || detail.iq_audio_status === "unsupported"
                          ? "text-rose-600"
                          : "text-slate-600"
                    }`}
                  >
                    {detail.iq_audio_status === "passed"
                      ? `已消费 (Δ=+${detail.iq_audio_delta ?? 0} tok)`
                      : detail.iq_audio_status === "dropped"
                        ? "未消费 / 静默丢弃 (Δ=0)"
                        : detail.iq_audio_status === "unsupported"
                          ? "拒收音频 (HTTP 400)"
                          : detail.iq_audio_status}
                  </span>
                </div>
              )}
              {detail.iq_sweep_text && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-500">思考预算梯度</span>
                  <span className="font-mono font-semibold text-emerald-700">{detail.iq_sweep_text}</span>
                </div>
              )}
              {Array.isArray(detail.iq?.effort_sweep) && detail.iq.effort_sweep.length > 0 && (
                <div className="grid grid-cols-3 gap-1.5 pt-1 border-t border-emerald-100">
                  {(detail.iq.effort_sweep as Array<Record<string, unknown>>).map((step, i) => (
                    <div key={i} className="rounded bg-white/80 px-2 py-1 text-center border border-emerald-100/80">
                      <div className="text-[10px] text-slate-500 font-mono">
                        {String(step.requested_effort || "")}
                        {step.echo_effort && step.echo_effort !== step.requested_effort
                          ? `->${String(step.echo_effort)}`
                          : ""}
                      </div>
                      <div className="font-mono font-semibold text-slate-800">
                        {Number(step.reasoning_tokens || 0)} tok
                      </div>
                      <div className="text-[9.5px] text-slate-400">
                        {(Number(step.latency_ms || 0) / 1000).toFixed(1)}s
                      </div>
                    </div>
                  ))}
                </div>
              )}
              {detail.iq_reason && <div className="text-[10.5px] text-slate-600">{detail.iq_reason}</div>}
            </div>
          )}
        </div>
        <div className="space-y-1.5">
          <div className="flex justify-between gap-2">
            <span className="text-slate-500 shrink-0">剩余额度</span>
            {detail.quota ? (
              <span
                className={`font-medium text-right ${
                  detail.quota.limit_reached || detail.quota.allowed === false
                    ? "text-rose-600"
                    : "text-sky-700"
                }`}
              >
                {detail.quota.summary_text || (detail.quota.allowed ? "可用" : "已限流")}
                {detail.quota.plan_type ? (
                  <span className="ml-1 font-mono text-[10.5px] font-normal text-slate-400">
                    ({detail.quota.plan_type})
                  </span>
                ) : null}
              </span>
            ) : (
              <span className="text-slate-400">未查询</span>
            )}
          </div>
          {detail.quota && getQuotaWindows(detail.quota).length > 0 && (
            <div className="rounded-lg border border-sky-200/70 bg-sky-50/40 p-2.5 space-y-2">
              {getQuotaWindows(detail.quota).map((win, idx) => {
                const rem = Number(win.remaining_percent ?? 0);
                const barCls =
                  rem <= 15 ? "bg-rose-500" : rem < 50 ? "bg-amber-500" : "bg-emerald-500";
                const bj = formatResetBeijing(win.reset_at);
                const cd = formatResetCountdown(win.reset_after_seconds, win.reset_at);
                return (
                  <div key={`${win.label}-${idx}`} className="space-y-1">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="font-medium text-slate-700">
                        {win.label}窗口剩余 <span className="font-mono font-semibold">{rem}%</span>
                      </span>
                      <span className="text-[10.5px] text-slate-500">
                        {cd}
                        {bj ? ` (${bj})` : ""}
                      </span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200/80">
                      <div
                        className={`h-full rounded-full transition-all ${barCls}`}
                        style={{ width: `${Math.max(0, Math.min(100, rem))}%` }}
                      />
                    </div>
                  </div>
                );
              })}
              {detail.quota.credits?.has_credits && detail.quota.credits.balance != null && (
                <div className="flex justify-between text-[10.5px] text-slate-600 pt-0.5 border-t border-sky-100">
                  <span>附加积分余额</span>
                  <span className="font-mono font-semibold">{String(detail.quota.credits.balance)}</span>
                </div>
              )}
              {detail.quota.checked_at && (
                <div className="text-[10px] text-slate-400 text-right">
                  最近查询: {detail.quota.checked_at.replace("T", " ").slice(0, 16)} UTC
                </div>
              )}
            </div>
          )}
        </div>
        <div className="flex justify-between items-start gap-2">
          <span className="text-slate-500 shrink-0">优惠资格</span>
          {(() => {
            const promoDisp = summarizePromoDisplay(detail);
            if (promoDisp.kind === "eligible") {
              return (
                <div className="flex flex-wrap justify-end gap-1" title={promoDisp.tooltip}>
                  {promoDisp.badges.map((b) => (
                    <span
                      key={b.id}
                      className={`inline-flex rounded-full px-2 py-0.5 text-[10.5px] font-medium ${b.className}`}
                    >
                      {b.label}
                    </span>
                  ))}
                </div>
              );
            }
            return (
              <span title={promoDisp.tooltip} className="font-medium text-slate-700 text-right">
                {promoDisp.kind === "unchecked" ? "未检测" : promoDisp.fallbackLabel}
                {detail.promo_country ? (
                  <span className="ml-1 font-mono text-[10.5px] font-normal text-slate-400">
                    ({detail.promo_country})
                  </span>
                ) : null}
              </span>
            );
          })()}
        </div>
        <div className="flex justify-between">
          <span className="text-slate-500">MFA 验证器</span>
          <span
            className={
              detail.has_totp_secret || detail.openai_mfa_enabled ? "font-medium text-emerald-700" : "text-slate-500"
            }
          >
            {detail.has_totp_secret ? "已开通（已存密钥）" : detail.openai_mfa_enabled ? "已开通" : "未开通"}
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-slate-500">绑定手机号</span>
          {detail.auth_phone_number ? (
            <button
              type="button"
              onClick={() => onCopy("phone", detail.auth_phone_number, `已复制手机号 ${detail.auth_phone_number}`)}
              className="font-mono font-medium text-sky-700 hover:underline"
            >
              {detail.auth_phone_number}
            </button>
          ) : (
            <span className="text-slate-400">未接码</span>
          )}
        </div>
        <div className="flex justify-between">
          <span className="text-slate-500">Refresh Token (RT)</span>
          <span className={detail.has_rt ? "font-medium text-emerald-700" : "text-slate-500"}>
            {detail.has_rt ? "已保存" : "无"}
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-slate-500">提链尝试次数</span>
          <span className="font-mono text-slate-800">{detail.link_attempt_count}</span>
        </div>

        <div className="pt-2 border-t border-slate-200/80 space-y-1.5">
          <div className="flex items-center justify-between text-[11px] text-slate-500">
            <span className="inline-flex items-center gap-1 font-medium text-slate-600">
              <StickyNote className="h-3 w-3 text-amber-500" /> 持久化备注（不会被任务覆盖）
            </span>
            {notesDirty && <span className="text-amber-600">未保存</span>}
          </div>
          <div className="flex items-center gap-1.5">
            <input
              value={notesInput}
              onChange={(e) => setNotesInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && notesDirty && !savingNotes) {
                  void saveNotes();
                }
              }}
              placeholder="例如：巴西接码Plus / 已上Wokey / 号商A…"
              maxLength={500}
              className="flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-800 outline-none focus:border-indigo-500"
            />
            <button
              type="button"
              disabled={!notesDirty || savingNotes}
              onClick={() => void saveNotes()}
              className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40"
            >
              <Save className="h-3 w-3" /> {savingNotes ? "保存中" : "保存"}
            </button>
          </div>
        </div>
      </div>
    </>
  );
}
