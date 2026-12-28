import type { AccountQuotaInfo, QuotaWindowInfo } from "../types";

export function formatResetCountdown(resetAfterSec?: number, resetAtUnix?: number): string {
  let remain = Number(resetAfterSec || 0);
  if (resetAtUnix && resetAtUnix > 0) {
    remain = Math.max(0, Math.round(resetAtUnix - Date.now() / 1000));
  }
  if (!Number.isFinite(remain) || remain <= 0) return "即将重置";
  const days = Math.floor(remain / 86400);
  const hours = Math.floor((remain % 86400) / 3600);
  const mins = Math.floor((remain % 3600) / 60);
  if (days > 0) return `${days}天${hours > 0 ? `${hours}h` : ""}后重置`;
  if (hours > 0) return `${hours}h${mins > 0 ? `${mins}m` : ""}后重置`;
  return `${Math.max(1, mins)}m后重置`;
}

export function formatResetBeijing(resetAtUnix?: number): string {
  if (!resetAtUnix || resetAtUnix <= 0) return "";
  try {
    return new Date(resetAtUnix * 1000).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return "";
  }
}

export function getQuotaWindows(quota: AccountQuotaInfo | null | undefined): QuotaWindowInfo[] {
  if (!quota) return [];
  const out: QuotaWindowInfo[] = [];
  if (quota.primary_window) out.push(quota.primary_window);
  if (quota.secondary_window) out.push(quota.secondary_window);
  return out;
}

export function summarizeQuotaBadge(quota: AccountQuotaInfo | null | undefined): {
  label: string;
  tone: "emerald" | "amber" | "rose" | "slate";
  tooltip: string;
} | null {
  if (!quota) return null;
  const windows = getQuotaWindows(quota);
  const minRemain = windows.length > 0 ? Math.min(...windows.map((w) => Number(w.remaining_percent ?? 100))) : 100;
  const blocked = Boolean(quota.limit_reached) || quota.allowed === false;

  const shortParts = windows.map((w) => `${w.label} ${w.remaining_percent}%`);
  const label = blocked
    ? shortParts.length > 0
      ? `限流 ${shortParts[0]}`
      : "已限流"
    : shortParts.length > 0
      ? shortParts.join(" / ")
      : quota.summary_text || "可用";

  const tone: "emerald" | "amber" | "rose" | "slate" =
    blocked || minRemain <= 15 ? "rose" : minRemain < 50 ? "amber" : "emerald";

  const tipLines: string[] = [];
  if (quota.plan_type) tipLines.push(`套餐: ${quota.plan_type}`);
  if (quota.workspace_name) tipLines.push(`工作区: ${quota.workspace_name}`);
  for (const w of windows) {
    const bj = formatResetBeijing(w.reset_at);
    const cd = formatResetCountdown(w.reset_after_seconds, w.reset_at);
    tipLines.push(`${w.label}窗口: 剩余 ${w.remaining_percent}% (已用 ${w.used_percent}%, ${cd}${bj ? `, ${bj}` : ""})`);
  }
  if (quota.credits?.has_credits && quota.credits.balance != null) {
    tipLines.push(`附加积分: ${quota.credits.balance}`);
  }
  if (quota.checked_at) {
    tipLines.push(`查询时间: ${quota.checked_at.replace("T", " ").slice(0, 16)} UTC`);
  }

  return {
    label,
    tone,
    tooltip: tipLines.join("\n"),
  };
}
