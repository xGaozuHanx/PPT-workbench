import type { AccountSummary, PromoItemDetail } from "../types";

export interface PromoPresetDef {
  id: string;
  label: string;
  shortLabel: string;
  desc: string;
  defaultChecked: boolean;
  tone: "indigo" | "emerald" | "cyan" | "violet" | "amber";
}

export const PRESET_PROMO_COUPONS: PromoPresetDef[] = [
  {
    id: "team-1-month-free",
    label: "Team 首月免费",
    shortLabel: "Team免费",
    desc: "team-1-month-free（Free 与 Plus 号均可实查）",
    defaultChecked: true,
    tone: "indigo",
  },
  {
    id: "plus-1-month-free",
    label: "Plus 首月免费",
    shortLabel: "Plus免费",
    desc: "plus-1-month-free（Free 号首月 0 元）",
    defaultChecked: true,
    tone: "emerald",
  },
  {
    id: "plus-1-month-50-pct-off",
    label: "Plus 首月半价",
    shortLabel: "Plus半价",
    desc: "plus-1-month-50-pct-off（Plus 50% OFF）",
    defaultChecked: false,
    tone: "cyan",
  },
  {
    id: "go-1-month-50-pct-off",
    label: "Go 首月半价",
    shortLabel: "Go首月半价",
    desc: "go-1-month-50-pct-off（ChatGPT Go 1 月半价）",
    defaultChecked: false,
    tone: "violet",
  },
  {
    id: "go-2-months-50-pct-off",
    label: "Go 两月半价",
    shortLabel: "Go两月半价",
    desc: "go-2-months-50-pct-off（ChatGPT Go 2 月半价）",
    defaultChecked: false,
    tone: "violet",
  },
];

export const DEFAULT_PROMO_COUPONS = ["team-1-month-free", "plus-1-month-free"];

const PROMO_SHORT_URL_RE = /(?:https?:\/\/)?(?:www\.)?chatgpt\.com\/p\/([A-Za-z0-9_-]{4,64})/i;
const PROMO_TOKEN_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{1,80}$/;

export function normalizePromoCouponInput(raw: string): string {
  const text = String(raw || "").trim();
  if (!text) return "";
  const shortMatch = text.match(PROMO_SHORT_URL_RE);
  if (shortMatch && shortMatch[1]) {
    return shortMatch[1].trim();
  }
  if (text.includes("://") || /^chatgpt\.com\//i.test(text) || /^chat\.openai\.com\//i.test(text)) {
    try {
      const url = new URL(text.includes("://") ? text : `https://${text}`);
      for (const k of ["promo_campaign", "promo_campaign_id", "coupon", "code", "promo"]) {
        const val = (url.searchParams.get(k) || "").trim();
        if (val) return val;
      }
      const parts = url.pathname.split("/").filter(Boolean);
      if (parts.length >= 2 && ["p", "promo", "redeem"].includes(parts[0].toLowerCase())) {
        return parts[1].trim();
      }
    } catch {
      // ignore malformed URL
    }
  }
  const cleaned = text.replace(/^["'`,;[\]()]+|["'`,;[\]()]+$/g, "");
  return PROMO_TOKEN_RE.test(cleaned) ? cleaned : "";
}

export function parsePromoCouponsInput(raw: string | string[] | undefined | null): string[] {
  const tokens: string[] = [];
  if (Array.isArray(raw)) {
    for (const item of raw) {
      const s = String(item || "").trim();
      if (!s) continue;
      if (/[\s,，;；\r\n]/.test(s)) {
        tokens.push(...s.split(/[\s,，;；\r\n]+/));
      } else {
        tokens.push(s);
      }
    }
  } else if (typeof raw === "string") {
    tokens.push(...raw.trim().split(/[\s,，;；\r\n]+/));
  }
  const out: string[] = [];
  const seen = new Set<string>();
  for (const tok of tokens) {
    const cid = normalizePromoCouponInput(tok);
    if (!cid) continue;
    const low = cid.toLowerCase();
    if (seen.has(low)) continue;
    seen.add(low);
    out.push(cid);
  }
  return out;
}

export interface PromoBadgeVisual {
  id: string;
  label: string;
  className: string;
}

const TONE_CLASS: Record<string, string> = {
  indigo:
    "bg-indigo-50 text-indigo-700 ring-1 ring-indigo-200 dark:bg-indigo-500/20 dark:text-indigo-200 dark:ring-indigo-400/35",
  emerald:
    "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200 dark:bg-emerald-500/20 dark:text-emerald-200 dark:ring-emerald-400/35",
  cyan:
    "bg-cyan-50 text-cyan-700 ring-1 ring-cyan-200 dark:bg-cyan-500/20 dark:text-cyan-200 dark:ring-cyan-400/35",
  violet:
    "bg-violet-50 text-violet-700 ring-1 ring-violet-200 dark:bg-violet-500/20 dark:text-violet-200 dark:ring-violet-400/35",
  amber:
    "bg-amber-50 text-amber-800 ring-1 ring-amber-200 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/35",
  rose:
    "bg-rose-50 text-rose-700 ring-1 ring-rose-200 dark:bg-rose-500/20 dark:text-rose-200 dark:ring-rose-400/35",
  slate:
    "bg-slate-100 text-slate-600 ring-1 ring-slate-200/80 dark:bg-slate-700/50 dark:text-slate-300 dark:ring-slate-500/40",
};

export function formatPromoCouponBadge(couponId: string): PromoBadgeVisual {
  const id = String(couponId || "").trim();
  const low = id.toLowerCase();
  const preset = PRESET_PROMO_COUPONS.find((p) => p.id.toLowerCase() === low);
  if (preset) {
    return { id, label: preset.shortLabel, className: TONE_CLASS[preset.tone] };
  }
  if (low.startsWith("team-") || low.startsWith("business-")) {
    return {
      id,
      label: low.includes("free") ? "Team免费" : `Team:${id.slice(0, 14)}`,
      className: TONE_CLASS.indigo,
    };
  }
  if (low.startsWith("plus-")) {
    const pct = low.match(/(\d+)-pct-off/);
    return {
      id,
      label: pct ? `Plus-${pct[1]}%` : low.includes("free") ? "Plus免费" : `Plus:${id.slice(0, 14)}`,
      className: low.includes("free") ? TONE_CLASS.emerald : TONE_CLASS.cyan,
    };
  }
  if (low.startsWith("go-")) {
    const pct = low.match(/(\d+)-pct-off/);
    const mo = low.match(/(\d+)-months?/);
    return {
      id,
      label: pct && mo ? `Go${mo[1]}月-${pct[1]}%` : pct ? `Go-${pct[1]}%` : `Go:${id.slice(0, 14)}`,
      className: TONE_CLASS.violet,
    };
  }
  return {
    id,
    label: id.length > 14 ? `码:${id.slice(0, 8)}…` : `码:${id}`,
    className: TONE_CLASS.amber,
  };
}

export function formatPromoItemStatus(item: PromoItemDetail): {
  label: string;
  className: string;
} {
  const st = String(item.status || "").toLowerCase();
  if (st === "eligible" || item.eligible === true) {
    return { label: "可用", className: TONE_CLASS.emerald };
  }
  if (item.redeemed || item.redeemed_by_user || item.redeemed_by_workspace) {
    return { label: "已兑换", className: TONE_CLASS.amber };
  }
  if (st === "offline") {
    return { label: "已下线", className: TONE_CLASS.slate };
  }
  if (st === "skipped") {
    return { label: "已跳过", className: TONE_CLASS.slate };
  }
  if (st === "not_eligible" || item.eligible === false) {
    return { label: "无资格", className: TONE_CLASS.slate };
  }
  if (st === "http_error" || item.error) {
    return { label: item.error || "异常", className: TONE_CLASS.rose };
  }
  return { label: st || "未知", className: TONE_CLASS.slate };
}

export interface PromoSummaryDisplay {
  kind: "eligible" | "redeemed" | "offline" | "not_eligible" | "skipped" | "unchecked";
  badges: PromoBadgeVisual[];
  fallbackLabel: string;
  fallbackClassName: string;
  tooltip: string;
}

export function summarizePromoDisplay(row: AccountSummary): PromoSummaryDisplay {
  const couponList: string[] = [];
  const seen = new Set<string>();
  const addCoupon = (c: string) => {
    const clean = String(c || "").trim();
    if (!clean) return;
    const low = clean.toLowerCase();
    if (seen.has(low)) return;
    seen.add(low);
    couponList.push(clean);
  };
  for (const c of row.eligible_coupons || []) addCoupon(c);
  for (const c of row.v4_campaigns || []) addCoupon(c);
  if (row.promo_team_status === "eligible") addCoupon("team-1-month-free");
  if (row.promo_plus_status === "eligible") addCoupon("plus-1-month-free");

  const tipParts: string[] = [];
  if (couponList.length > 0) {
    tipParts.push(`可用活动: ${couponList.join(", ")}`);
  }
  if (row.promo_redeemed_coupons && row.promo_redeemed_coupons.length > 0) {
    tipParts.push(`已兑换过: ${row.promo_redeemed_coupons.join(", ")}`);
  }
  if (row.promo_offline_coupons && row.promo_offline_coupons.length > 0) {
    tipParts.push(`活动已下线: ${row.promo_offline_coupons.join(", ")}`);
  }
  if (row.promo_team_status || row.promo_plus_status) {
    tipParts.push(`Team=${row.promo_team_status || "-"} / Plus=${row.promo_plus_status || "-"}`);
  }
  if (row.promo_country) {
    tipParts.push(`账号地区: ${row.promo_country}`);
  }
  if (row.promo_checked_at) {
    tipParts.push(`检测时间: ${row.promo_checked_at.replace("T", " ").slice(0, 16)}`);
  }
  const tooltip = tipParts.join(" · ") || "尚未检测优惠资格";

  if (couponList.length > 0 || row.promo_eligible === true || row.trial_eligible === true) {
    const badges =
      couponList.length > 0
        ? couponList.map((cid) => formatPromoCouponBadge(cid))
        : [{ id: "eligible", label: "优惠可用", className: TONE_CLASS.emerald }];
    return {
      kind: "eligible",
      badges,
      fallbackLabel: "优惠可用",
      fallbackClassName: TONE_CLASS.emerald,
      tooltip,
    };
  }

  const state = String(row.promo_summary_state || "").toLowerCase();
  if (state === "redeemed" || (row.promo_redeemed_coupons && row.promo_redeemed_coupons.length > 0)) {
    return {
      kind: "redeemed",
      badges: [],
      fallbackLabel: "已兑换过",
      fallbackClassName: TONE_CLASS.amber,
      tooltip,
    };
  }
  if (
    state === "offline" ||
    row.promo_status === "offline" ||
    ((row.promo_offline_coupons?.length || 0) > 0 &&
      ["offline", "", "skipped"].includes(row.promo_team_status || "") &&
      ["offline", "", "skipped"].includes(row.promo_plus_status || ""))
  ) {
    return {
      kind: "offline",
      badges: [],
      fallbackLabel: "活动下线",
      fallbackClassName: TONE_CLASS.slate,
      tooltip,
    };
  }
  if (row.promo_eligible === false || state === "not_eligible" || row.promo_status === "not_eligible") {
    return {
      kind: "not_eligible",
      badges: [],
      fallbackLabel: "无资格",
      fallbackClassName: "bg-slate-100 text-slate-500 dark:bg-slate-700/50 dark:text-slate-400",
      tooltip,
    };
  }
  if (state === "skipped" || row.promo_status === "skipped") {
    return {
      kind: "skipped",
      badges: [],
      fallbackLabel: "已跳过",
      fallbackClassName: "bg-slate-100 text-slate-400 dark:bg-slate-800/60 dark:text-slate-400",
      tooltip,
    };
  }
  return {
    kind: "unchecked",
    badges: [],
    fallbackLabel: "—",
    fallbackClassName: "",
    tooltip,
  };
}
