import { maskEmail } from "../store/privacyStore";
import type { TeamSeatStats } from "../types";
import { formatPlanExpiry } from "./expiry";

export type NormalizedTeamRole = "primary_owner" | "co_owner" | "owner" | "admin" | "member" | "";

export interface TeamSeatSummaryDisplay {
  compactLabel: string;
  seatsText: string;
  tone: "emerald" | "amber" | "rose";
  tooltip: string;
}

export function maskEmailWithCountSuffix(entry: string, hideEmail: boolean): string {
  if (!hideEmail) return entry;
  const idx = entry.indexOf(" (×");
  if (idx > 0) {
    return `${maskEmail(entry.slice(0, idx), true)}${entry.slice(idx)}`;
  }
  return maskEmail(entry, true);
}

export function formatTeamSeatSummary(
  stats?: TeamSeatStats | null,
  hideEmail = false,
): TeamSeatSummaryDisplay | null {
  if (!stats || typeof stats !== "object") return null;
  const inUse = Number(stats.seats_in_use || 0);
  const entitled = Number(stats.seats_entitled || 0);
  const accepted = Number(stats.accepted_total || 0);
  const kicked = Number(stats.kicked_or_left || 0);
  const pending = Number(stats.pending_invites || 0);
  const sent = Number(stats.total_invites_sent || 0);
  if (entitled <= 0 && inUse <= 0 && sent <= 0 && accepted <= 0 && kicked <= 0 && pending <= 0) return null;

  const seatsText = entitled > 0 ? `${inUse}/${entitled}` : `${inUse}`;
  const parts = [seatsText, `拉${accepted} 踢${kicked}`];
  if (pending > 0) parts.push(`待${pending}`);
  const compactLabel = parts.join(" · ");

  const tone: "emerald" | "amber" | "rose" =
    kicked >= 4 || pending >= 2 ? "rose" : kicked >= 2 || pending >= 1 ? "amber" : "emerald";

  const lines = [
    `当前席位: ${seatsText} · 累计发邀请 ${sent} 次 · 成功拉进 ${accepted} 次 · 历史踢出/离开 ${kicked} 次${pending > 0 ? ` · 待接受邀请 ${pending} 条` : ""}`,
  ];
  const kickedList = Array.isArray(stats.kicked_emails) ? stats.kicked_emails : [];
  if (kickedList.length > 0) {
    lines.push(`已踢出/离开: ${kickedList.map((e) => maskEmailWithCountSuffix(e, hideEmail)).join(", ")}`);
  }
  const pendingList =
    Array.isArray(stats.pending_emails) && stats.pending_emails.length > 0
      ? stats.pending_emails
      : Array.isArray(stats.pending_invites_detail)
        ? stats.pending_invites_detail.map((d) => String(d?.email_address || "").trim()).filter(Boolean)
        : [];
  if (pendingList.length > 0) {
    lines.push(`待接受邀请: ${pendingList.map((e) => maskEmail(e, hideEmail)).join(", ")}`);
  }
  if (stats.checked_at) {
    lines.push(`统计时间: ${stats.checked_at}`);
  }
  return {
    compactLabel,
    seatsText,
    tone,
    tooltip: lines.join("\n"),
  };
}

export interface TeamWorkspaceLike {
  account_id?: string;
  plan_type?: string;
  structure?: string;
  name?: string;
  active?: boolean;
  deactivated?: boolean;
  expires_at?: string;
  role?: string;
  account_owner_id?: string;
  is_primary_owner?: boolean;
  team_role?: string;
}

export interface TeamRoleBadgeInfo {
  role: NormalizedTeamRole;
  badgeText: string;
  shortTag: string;
  roleTitle: string;
  badgeClass: string;
  tooltip: string;
}

const ROLE_WEIGHT: Record<string, number> = {
  primary_owner: 5,
  co_owner: 4,
  owner: 3,
  admin: 2,
  member: 1,
};

export function resolveTeamRole(
  explicitRole?: string,
  workspaces?: TeamWorkspaceLike[] | null,
): NormalizedTeamRole {
  const norm = String(explicitRole || "").trim().toLowerCase();
  if (norm in ROLE_WEIGHT) return norm as NormalizedTeamRole;

  const list = Array.isArray(workspaces) ? workspaces : [];
  if (list.length === 0) return "";
  const active = list.filter((w) => w && w.active !== false && !w.deactivated);
  const pool = active.length > 0 ? active : list;

  let best: NormalizedTeamRole = "";
  let bestScore = 0;
  for (const w of pool) {
    if (!w) continue;
    let r = String(w.team_role || "").trim().toLowerCase();
    if (w.is_primary_owner) {
      r = "primary_owner";
    } else if (!r) {
      const raw = String(w.role || "").trim().toLowerCase();
      if (raw === "primary-owner" || raw === "primary_owner") r = "primary_owner";
      else if (raw === "account-owner" || raw === "owner") r = "owner";
      else if (raw === "account-admin" || raw === "admin") r = "admin";
      else if (raw === "standard-user" || raw === "standard_user" || raw === "member") r = "member";
    }
    const score = ROLE_WEIGHT[r] || 0;
    if (score > bestScore) {
      bestScore = score;
      best = r as NormalizedTeamRole;
    }
  }
  return best;
}

export function formatWorkspaceRoleZh(role?: string): string {
  switch (String(role || "").trim().toLowerCase()) {
    case "primary_owner":
      return "主母号";
    case "co_owner":
      return "联席母号";
    case "owner":
      return "母号";
    case "admin":
      return "管理员";
    case "member":
      return "子号";
    default:
      return "";
  }
}

export function getTeamBadgeInfo(
  explicitRole?: string,
  workspaces?: TeamWorkspaceLike[] | null,
): TeamRoleBadgeInfo {
  const role = resolveTeamRole(explicitRole, workspaces);
  const wsList = Array.isArray(workspaces) ? workspaces : [];
  const wsSummary =
    wsList.length > 0
      ? wsList
          .map((w) => {
            const name = w.name || w.plan_type || "Team";
            const rLabel = formatWorkspaceRoleZh(w.team_role || (w.is_primary_owner ? "primary_owner" : ""));
            const localExp = w.expires_at ? formatPlanExpiry(undefined, w.expires_at)?.exactDate || String(w.expires_at).slice(0, 10) : "";
            const exp = localExp ? ` · 到期 ${localExp}` : "";
            return `${name}${rLabel ? ` [${rLabel}]` : ""}${exp}`;
          })
          .join("；")
      : "Team 工作区";

  switch (role) {
    case "primary_owner":
      return {
        role,
        badgeText: "TEAM · 母号",
        shortTag: "主母号",
        roleTitle: "Team 主母号（工作区原始创建者）",
        badgeClass:
          "bg-gradient-to-r from-amber-500/20 via-violet-500/20 to-fuchsia-500/20 text-amber-800 ring-1 ring-amber-400/70 dark:from-amber-400/25 dark:via-violet-500/30 dark:to-fuchsia-500/25 dark:text-amber-200 dark:ring-amber-400/60",
        tooltip: `主母号（原始创建者） · ${wsSummary}`,
      };
    case "co_owner":
    case "owner":
      return {
        role,
        badgeText: role === "co_owner" ? "TEAM · 联席" : "TEAM · 母号",
        shortTag: role === "co_owner" ? "联席母号" : "母号",
        roleTitle: role === "co_owner" ? "Team 联席母号（Co-Owner）" : "Team 母号（Owner）",
        badgeClass:
          "bg-gradient-to-r from-violet-500/20 to-amber-500/15 text-violet-800 ring-1 ring-violet-400/70 dark:from-violet-500/30 dark:to-amber-400/20 dark:text-violet-100 dark:ring-violet-400/60",
        tooltip: `${role === "co_owner" ? "联席母号 (Co-Owner)" : "母号 (Owner)"} · ${wsSummary}`,
      };
    case "admin":
      return {
        role,
        badgeText: "TEAM · 管",
        shortTag: "管理员",
        roleTitle: "Team 管理员 (Admin)",
        badgeClass:
          "badge-team-holo text-indigo-700 ring-1 ring-indigo-300/70 dark:text-indigo-200 dark:ring-indigo-400/50",
        tooltip: `管理员 · ${wsSummary}`,
      };
    case "member":
      return {
        role,
        badgeText: "TEAM · 子号",
        shortTag: "子号",
        roleTitle: "Team 普通子号 (Member)",
        badgeClass:
          "bg-violet-50/90 text-violet-700 ring-1 ring-violet-200/80 dark:bg-violet-500/15 dark:text-violet-200 dark:ring-violet-400/35",
        tooltip: `普通子号 · ${wsSummary}`,
      };
    default:
      return {
        role: "",
        badgeText: "TEAM",
        shortTag: "",
        roleTitle: "Team 工作区（重登/测活后可识别母号/子号）",
        badgeClass: "badge-team-holo text-violet-700 dark:text-violet-200",
        tooltip: `${wsSummary}（重登或测活可识别母号/子号）`,
      };
  }
}
