export interface PlanExpiryDisplay {
  expUnix: number;
  shortLabel: string;
  detailLabel: string;
  exactDate: string;
  renewTag: string;
  tooltip: string;
  tone: "emerald" | "amber" | "rose";
  urgent: boolean;
  expired: boolean;
  daysLeft: number;
}

export interface PlanExpiryOptions {
  willRenew?: boolean | null;
  isDelinquent?: boolean;
}

export function resolvePlanExpUnix(planExp?: number, planExpiresAt?: string): number {
  if (typeof planExp === "number" && planExp > 0) return Math.floor(planExp);
  const iso = String(planExpiresAt || "").trim();
  if (!iso) return 0;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms) || ms <= 0) return 0;
  return Math.floor(ms / 1000);
}

export function formatPlanExpiry(
  planExp?: number,
  planExpiresAt?: string,
  opts?: PlanExpiryOptions,
): PlanExpiryDisplay | null {
  const expUnix = resolvePlanExpUnix(planExp, planExpiresAt);
  if (expUnix <= 0) return null;

  const exactDate = new Date(expUnix * 1000).toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });

  const renewTag = opts?.isDelinquent
    ? "欠费宽限中"
    : opts?.willRenew === false
      ? "已取消续费"
      : opts?.willRenew === true
        ? "自动续费"
        : "";
  const renewSuffix = renewTag ? ` · ${renewTag}` : "";

  const diffSec = Math.floor(expUnix - Date.now() / 1000);
  if (diffSec <= 0) {
    const absSec = Math.abs(diffSec);
    const expiredDays = Math.floor(absSec / 86400);
    const expiredHours = Math.max(1, Math.floor(absSec / 3600));
    const shortLabel = expiredDays >= 1 ? `过期 ${expiredDays}天` : "已过期";
    const detailLabel = expiredDays >= 1 ? `已过期 ${expiredDays} 天` : `已过期 ${expiredHours} 小时`;
    return {
      expUnix,
      shortLabel,
      detailLabel,
      exactDate,
      renewTag,
      tooltip: `订阅账单截止(北京时间): ${exactDate}（${detailLabel}${renewSuffix}）`,
      tone: "rose",
      urgent: true,
      expired: true,
      daysLeft: -Math.max(1, expiredDays),
    };
  }

  const days = Math.floor(diffSec / 86400);
  const remHours = Math.floor((diffSec % 86400) / 3600);
  if (days < 1) {
    const hours = Math.max(1, Math.floor(diffSec / 3600));
    const mins = Math.max(1, Math.floor(diffSec / 60));
    const shortLabel = diffSec >= 3600 ? `剩 ${hours}h` : `剩 ${mins}m`;
    const detailLabel = diffSec >= 3600 ? `剩余 ${hours} 小时` : `剩余 ${mins} 分钟`;
    return {
      expUnix,
      shortLabel,
      detailLabel,
      exactDate,
      renewTag,
      tooltip: `订阅账单截止(北京时间): ${exactDate}（${detailLabel}${renewSuffix}）`,
      tone: "rose",
      urgent: true,
      expired: false,
      daysLeft: 0,
    };
  }

  const shortLabel = days < 3 && remHours > 0 ? `剩 ${days}天${remHours}h` : `剩 ${days}天`;
  const detailLabel = remHours > 0 && days < 14 ? `剩余 ${days} 天 ${remHours} 小时` : `剩余 ${days} 天`;
  const tone: "emerald" | "amber" | "rose" =
    opts?.isDelinquent || days < 3 ? "rose" : days <= 7 ? "amber" : "emerald";
  return {
    expUnix,
    shortLabel,
    detailLabel,
    exactDate,
    renewTag,
    tooltip: `订阅账单截止: ${exactDate}（${detailLabel}${renewSuffix}）`,
    tone,
    urgent: Boolean(opts?.isDelinquent) || days < 3,
    expired: false,
    daysLeft: days,
  };
}

export interface OpenaiCreatedDisplay {
  createdUnix: number;
  dateShort: string;
  exactDate: string;
  days: number;
  ageBadge: string;
  tone: "emerald" | "sky" | "amber";
  tooltip: string;
}

export function formatOpenaiCreated(
  createdTs?: number,
  createdAt?: string,
  ageDays?: number | null,
): OpenaiCreatedDisplay | null {
  let unix = typeof createdTs === "number" && createdTs > 0 ? Math.floor(createdTs) : 0;
  if (unix <= 0 && createdAt) {
    const ms = Date.parse(String(createdAt).trim());
    if (Number.isFinite(ms) && ms > 0) unix = Math.floor(ms / 1000);
  }
  if (unix <= 0) return null;

  const d = new Date(unix * 1000);
  const parts = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(d);
  const pick = (t: string) => parts.find((p) => p.type === t)?.value || "00";
  const dateShort = `${pick("year")}-${pick("month")}-${pick("day")}`;
  const exactDate = `${dateShort} ${pick("hour")}:${pick("minute")}`;

  const days =
    typeof ageDays === "number" && Number.isFinite(ageDays) && ageDays >= 0
      ? Math.floor(ageDays)
      : Math.max(0, Math.floor((Date.now() / 1000 - unix) / 86400));
  const tone: "emerald" | "sky" | "amber" = days >= 90 ? "emerald" : days >= 30 ? "sky" : "amber";
  const ageBadge = `${days}天`;
  return {
    createdUnix: unix,
    dateShort,
    exactDate,
    days,
    ageBadge,
    tone,
    tooltip: `OpenAI 官方注册时间(北京时间): ${exactDate}（号龄 ${days} 天）`,
  };
}
