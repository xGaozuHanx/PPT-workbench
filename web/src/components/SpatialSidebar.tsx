import { useEffect, useState } from "react";
import {
  Activity,
  Brain,
  CalendarClock,
  Command,
  Crown,
  Eye,
  EyeOff,
  HeartPulse,
  Languages,
  Layers,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Smartphone,
  Sparkles,
  Sun,
  UserPlus,
  Users,
  Wand2,
  Workflow,
  Zap,
} from "lucide-react";
import type { FilterPresetValues } from "../hooks/useAccountsTable";
import type { ThemePreference } from "../hooks/useTheme";
import { toggleLocale, useLocale } from "../store/localeStore";
import { togglePrivacyMask, usePrivacyMask } from "../store/privacyStore";
import type { AccountStats } from "../types";

export type NavTab = "accounts" | "team_pull" | "monitor" | "pipeline" | "tasks" | "settings";

interface Props {
  activeTab: NavTab;
  activeFilters?: FilterPresetValues | null;
  onSelectTab: (tab: NavTab) => void;
  runningCount: number;
  sseConnected: boolean;
  stats?: AccountStats;
  theme: ThemePreference;
  onSetTheme: (theme: ThemePreference) => void;
  fxEnabled: boolean;
  onToggleFx: () => void;
  onOpenPalette: () => void;
  onQuickSmartFilter: (label: string, preset: FilterPresetValues) => void;
}

function isSmartPresetActive(
  activeFilters: FilterPresetValues | null | undefined,
  preset: FilterPresetValues,
): boolean {
  if (!activeFilters) return false;
  return (
    (activeFilters.group || "") === (preset.group || "") &&
    (activeFilters.accountType || "") === (preset.accountType || "") &&
    (activeFilters.stage || "") === (preset.stage || "") &&
    (activeFilters.mfa || "") === (preset.mfa || "") &&
    (activeFilters.phone || "") === (preset.phone || "") &&
    (activeFilters.iq || "") === (preset.iq || "") &&
    (activeFilters.promo || "") === (preset.promo || "") &&
    (activeFilters.rt || "") === (preset.rt || "") &&
    (activeFilters.timeRange || "") === (preset.timeRange || "") &&
    (activeFilters.search || "") === (preset.search || "")
  );
}

const SIDEBAR_COLLAPSED_KEY = "workbench_sidebar_collapsed_v1";

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "true";
  } catch {}
  return false;
}

export function SpatialSidebar({
  activeTab,
  activeFilters,
  onSelectTab,
  runningCount,
  sseConnected,
  stats,
  theme,
  onSetTheme,
  fxEnabled,
  onToggleFx,
  onOpenPalette,
  onQuickSmartFilter,
}: Props) {
  const [collapsed, setCollapsed] = useState<boolean>(readCollapsed);
  const hideEmail = usePrivacyMask();
  const locale = useLocale();

  useEffect(() => {
    try {
      window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? "true" : "false");
    } catch {}
  }, [collapsed]);

  const navItems: Array<{ id: NavTab; label: string; icon: typeof Users; badge?: number }> = [
    { id: "accounts", label: "账号工作台", icon: Users },
    { id: "team_pull", label: "Team 拉号", icon: UserPlus },
    { id: "monitor", label: "业务监控", icon: HeartPulse },
    { id: "pipeline", label: "流水线编排", icon: Workflow },
    { id: "tasks", label: "任务与日志", icon: Activity, badge: runningCount },
    { id: "settings", label: "系统设置", icon: Settings },
  ];

  const smartFolders: Array<{
    id: string;
    label: string;
    count?: number;
    icon: typeof Users;
    tone: string;
    pulse?: boolean;
    preset: FilterPresetValues;
  }> = [
    { id: "all", label: "全部托管账号", count: stats?.total, icon: Users, tone: "text-indigo-500", preset: {} },
    {
      id: "plus",
      label: "Plus 账号",
      count: stats?.plus_accounts,
      icon: Crown,
      tone: "text-emerald-500",
      preset: { accountType: "plus" },
    },
    {
      id: "team",
      label: "Team 工作区",
      count: stats?.team_accounts,
      icon: Zap,
      tone: "text-violet-500",
      preset: { accountType: "team", sortBy: "plan_exp", sortDir: "asc" },
    },
    {
      id: "team_owners",
      label: "Team 母号",
      count: stats?.team_owners,
      icon: Crown,
      tone: "text-amber-500",
      preset: { accountType: "team_owner", sortBy: "plan_exp", sortDir: "asc" },
    },
    {
      id: "expiring_soon",
      label: "7天内即将到期",
      count: stats?.expiring_soon,
      icon: CalendarClock,
      tone: "text-rose-500",
      pulse: (stats?.expiring_soon ?? 0) > 0,
      preset: { stage: "expiring_soon", sortBy: "plan_exp", sortDir: "asc" },
    },
    {
      id: "phone",
      label: "已接码验证",
      count: stats?.with_phone,
      icon: Smartphone,
      tone: "text-sky-500",
      preset: { phone: "has_phone" },
    },
    {
      id: "iq_high",
      label: "高智商账号",
      count: stats?.iq_high,
      icon: Brain,
      tone: "text-teal-500",
      preset: { iq: "high" },
    },
    {
      id: "iq_deg",
      label: "疑似降智",
      count: stats?.iq_degraded,
      icon: Brain,
      tone: "text-rose-500",
      pulse: (stats?.iq_degraded ?? 0) > 0,
      preset: { iq: "degraded" },
    },
    {
      id: "promo",
      label: "优惠可用",
      count: stats?.trial_eligible,
      icon: Sparkles,
      tone: "text-amber-500",
      preset: { promo: "eligible" },
    },
  ];

  return (
    <aside
      className={`spatial-sidebar sticky top-3 z-30 hidden h-[calc(100vh-24px)] shrink-0 flex-col rounded-[24px] p-3 transition-all duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] lg:flex ${
        collapsed ? "w-[74px]" : "w-[238px]"
      }`}
    >
      {/* Top Brand Header */}
      <div className={`flex items-center ${collapsed ? "justify-center" : "justify-between"} gap-2 px-1 pb-3`}>
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="animate-float-y relative flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-indigo-500 via-violet-500 to-cyan-400 text-white shadow-lg shadow-indigo-500/35 ring-1 ring-white/40">
            <Layers className="h-4 w-4" />
            {runningCount > 0 && (
              <span className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full bg-emerald-400 ring-2 ring-white dark:ring-slate-950 animate-pulse" />
            )}
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="truncate bg-gradient-to-r from-indigo-700 via-violet-700 to-cyan-600 bg-clip-text text-sm font-extrabold leading-tight text-transparent dark:from-white dark:via-cyan-200 dark:to-violet-300">
                OpenAI Studio
              </div>
              <div className="text-[10px] font-semibold tracking-[0.14em] text-slate-400">v3.0 · SPATIAL 3D</div>
            </div>
          )}
        </div>
        {!collapsed && (
          <button
            type="button"
            onClick={() => setCollapsed(true)}
            title="折叠侧边栏"
            className="rounded-xl p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-800"
          >
            <PanelLeftClose className="h-4 w-4" />
          </button>
        )}
      </div>

      {collapsed && (
        <button
          type="button"
          onClick={() => setCollapsed(false)}
          title="展开侧边栏"
          className="mx-auto mb-2 rounded-xl p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-800"
        >
          <PanelLeftOpen className="h-4 w-4" />
        </button>
      )}

      {/* Ctrl+K Quick Command Search Trigger */}
      <button
        type="button"
        onClick={onOpenPalette}
        title="全局命令面板 (Ctrl+K)"
        className={`mb-3 flex items-center rounded-2xl border border-indigo-200/70 bg-white/80 text-xs text-slate-500 shadow-2xs transition hover:border-indigo-400 hover:text-indigo-700 dark:hover:border-cyan-400/50 dark:hover:text-cyan-200 ${
          collapsed ? "justify-center p-2.5" : "justify-between px-3 py-2"
        }`}
      >
        <span className="inline-flex items-center gap-2 min-w-0">
          <Command className="h-3.5 w-3.5 shrink-0 text-indigo-500 dark:text-cyan-400" />
          {!collapsed && <span className="truncate text-[11px]">命令 / 搜账号…</span>}
        </span>
        {!collapsed && (
          <kbd className="rounded-md border border-slate-200 bg-slate-50 px-1.5 py-0.5 font-mono text-[9px] text-slate-400">
            Ctrl K
          </kbd>
        )}
      </button>

      {/* Primary Workspace Navigation */}
      <div className="space-y-1">
        {!collapsed && (
          <div className="px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            WORKSPACE
          </div>
        )}
        {navItems.map((item) => {
          const Icon = item.icon;
          const active = activeTab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              title={collapsed ? item.label : undefined}
              onClick={() => onSelectTab(item.id)}
              className={`group relative flex w-full items-center rounded-2xl text-xs font-semibold transition-all ${
                collapsed ? "justify-center p-2.5" : "justify-between px-3 py-2.5"
              } ${
                active
                  ? "bg-gradient-to-r from-indigo-500/18 via-violet-500/15 to-cyan-500/15 text-indigo-700 shadow-sm shadow-indigo-500/15 ring-1 ring-indigo-400/45 dark:from-indigo-500/30 dark:via-violet-500/28 dark:to-cyan-500/25 dark:text-white dark:ring-cyan-400/40"
                  : "text-slate-600 hover:bg-slate-100/80 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"
              }`}
            >
              {active && (
                <span className="absolute left-0 top-1/2 h-5 w-1 -translate-y-1/2 rounded-r-full bg-gradient-to-b from-indigo-500 via-violet-500 to-cyan-400 shadow-[0_0_10px_rgba(99,102,241,0.8)]" />
              )}
              <span className="flex items-center gap-2.5 min-w-0">
                <Icon
                  className={`h-4 w-4 shrink-0 transition-transform group-hover:scale-110 ${
                    active ? "text-indigo-600 dark:text-cyan-300" : "text-slate-400 group-hover:text-indigo-500"
                  }`}
                />
                {!collapsed && <span className="truncate">{item.label}</span>}
              </span>
              {!collapsed && item.badge ? (
                <span className="rounded-full bg-gradient-to-r from-indigo-500 to-cyan-500 px-1.5 py-0.5 font-mono text-[10px] text-white shadow-xs">
                  {item.badge}
                </span>
              ) : null}
            </button>
          );
        })}
      </div>

      {/* Live Smart Folders (Arc / Linear Style) */}
      {!collapsed && (
        <div className="mt-4 flex-1 overflow-y-auto border-t border-slate-200/70 pt-3 pr-0.5">
          <div className="px-2.5 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            SMART VIEWS
          </div>
          <div className="space-y-0.5">
            {smartFolders.map((sf) => {
              const Icon = sf.icon;
              const isActive = activeTab === "accounts" && isSmartPresetActive(activeFilters, sf.preset);
              return (
                <button
                  key={sf.id}
                  type="button"
                  onClick={() => onQuickSmartFilter(sf.label, sf.preset)}
                  className={`group relative flex w-full items-center justify-between rounded-xl px-2.5 py-1.5 text-left text-[11.5px] font-medium transition ${
                    isActive
                      ? "bg-indigo-50 text-indigo-700 ring-1 ring-indigo-300/70 dark:bg-indigo-500/25 dark:text-white dark:ring-cyan-400/40"
                      : "text-slate-600 hover:bg-indigo-50/70 hover:text-indigo-700 dark:text-slate-400 dark:hover:text-white"
                  }`}
                >
                  {isActive && (
                    <span className="absolute left-0 top-1/2 h-3.5 w-0.5 -translate-y-1/2 rounded-r-full bg-indigo-500 dark:bg-cyan-400" />
                  )}
                  <span className="flex items-center gap-2 min-w-0">
                    <Icon className={`h-3.5 w-3.5 shrink-0 ${sf.tone}`} />
                    <span className="truncate">{sf.label}</span>
                  </span>
                  {typeof sf.count === "number" && (
                    <span
                      className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.2 font-mono text-[10px] font-semibold ${
                        sf.pulse
                          ? "bg-rose-50 text-rose-600 ring-1 ring-rose-300/70"
                          : isActive
                            ? "bg-white text-indigo-700 shadow-2xs dark:bg-indigo-500/40 dark:text-white"
                            : "bg-slate-100/90 text-slate-500 group-hover:bg-white group-hover:text-indigo-600"
                      }`}
                    >
                      {sf.pulse && <span className="status-dot status-dot-rose animate-pulse" />}
                      {sf.count}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Bottom Theme, 3D FX & Live Status Controls */}
      <div className={`mt-auto space-y-2 border-t border-slate-200/70 pt-3 ${collapsed ? "flex flex-col items-center" : ""}`}>
        {!collapsed ? (
          <>
            <div className="grid grid-cols-3 gap-1 rounded-2xl border border-slate-200/80 bg-slate-100/70 p-1">
              {(
                [
                  { id: "light", label: "浅色", icon: Sun, tone: "text-amber-500" },
                  { id: "dark", label: "极光", icon: Moon, tone: "text-indigo-400" },
                  { id: "cyber", label: "赛博", icon: Sparkles, tone: "text-cyan-400" },
                ] as Array<{ id: ThemePreference; label: string; icon: typeof Sun; tone: string }>
              ).map((t) => {
                const Icon = t.icon;
                const active = theme === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => onSetTheme(t.id)}
                    className={`flex items-center justify-center gap-1 rounded-xl py-1.5 text-[11px] font-semibold transition ${
                      active
                        ? "bg-white text-slate-900 shadow-xs ring-1 ring-indigo-300/70 dark:bg-indigo-500/35 dark:text-white dark:ring-cyan-400/40"
                        : "text-slate-500 hover:text-slate-900"
                    }`}
                  >
                    <Icon className={`h-3 w-3 ${active ? t.tone : ""}`} />
                    {t.label}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center justify-between gap-1.5 px-0.5 text-[11px]">
              <button
                type="button"
                onClick={onToggleFx}
                title={fxEnabled ? "关闭 3D 动效" : "开启 3D 动效"}
                className={`inline-flex items-center gap-1 rounded-xl border px-2 py-1 font-medium transition ${
                  fxEnabled
                    ? "border-cyan-400/50 bg-cyan-500/10 text-indigo-700 dark:text-cyan-300"
                    : "border-slate-200 bg-white/70 text-slate-400"
                }`}
              >
                <Wand2 className="h-3 w-3" />
                3D
              </button>
              <button
                type="button"
                onClick={() => togglePrivacyMask()}
                title={hideEmail ? "点击显示完整邮箱" : "点击隐藏具体邮箱（防截图泄露）"}
                className={`inline-flex items-center gap-1 rounded-xl border px-2 py-1 font-medium transition ${
                  hideEmail
                    ? "border-amber-300 bg-amber-50 text-amber-800"
                    : "border-slate-200 bg-white/70 text-slate-500 hover:text-indigo-700"
                }`}
              >
                {hideEmail ? <EyeOff className="h-3 w-3 text-amber-600" /> : <Eye className="h-3 w-3" />}
                {hideEmail ? "已隐邮" : "隐邮"}
              </button>
              <button
                type="button"
                data-no-i18n
                onClick={() => toggleLocale()}
                title={locale === "en" ? "Switch to Simplified Chinese (简体中文)" : "切换为英文界面 (English)"}
                className={`inline-flex items-center gap-1 rounded-xl border px-2 py-1 font-medium transition ${
                  locale === "en"
                    ? "border-indigo-300 bg-indigo-50 text-indigo-700"
                    : "border-slate-200 bg-white/70 text-slate-500 hover:text-indigo-700"
                }`}
              >
                <Languages className="h-3 w-3" />
                {locale === "en" ? "EN" : "中"}
              </button>
              <span
                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold ${
                  sseConnected
                    ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                    : "border-amber-200 bg-amber-50 text-amber-700"
                }`}
              >
                <span className={`status-dot ${sseConnected ? "status-dot-emerald animate-pulse" : "status-dot-amber"}`} />
                {sseConnected ? "LIVE" : "重连"}
              </span>
            </div>
          </>
        ) : (
          <>
            <button
              type="button"
              onClick={() => onSetTheme(theme === "light" ? "dark" : theme === "dark" ? "cyber" : "light")}
              title="切换主题 (浅色 / 极光 / 赛博)"
              className="rounded-xl border border-slate-200 bg-white/80 p-2 text-indigo-500 hover:border-indigo-400"
            >
              {theme === "light" ? <Sun className="h-4 w-4 text-amber-500" /> : theme === "dark" ? <Moon className="h-4 w-4 text-indigo-400" /> : <Sparkles className="h-4 w-4 text-cyan-400" />}
            </button>
            <button
              type="button"
              onClick={() => togglePrivacyMask()}
              title={hideEmail ? "恢复显示完整邮箱" : "隐藏具体邮箱"}
              className={`rounded-xl border p-2 ${hideEmail ? "border-amber-300 bg-amber-50 text-amber-600" : "border-slate-200 text-slate-400"}`}
            >
              {hideEmail ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
            <button
              type="button"
              data-no-i18n
              onClick={() => toggleLocale()}
              title={locale === "en" ? "Switch to Simplified Chinese" : "Switch to English"}
              className={`rounded-xl border p-2 ${locale === "en" ? "border-indigo-300 bg-indigo-50 text-indigo-600" : "border-slate-200 text-slate-400 hover:text-indigo-600"}`}
            >
              <Languages className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={onToggleFx}
              title={fxEnabled ? "关闭 3D 动效" : "开启 3D 动效"}
              className={`rounded-xl border p-2 ${fxEnabled ? "border-cyan-400/50 text-cyan-500" : "border-slate-200 text-slate-400"}`}
            >
              <Wand2 className="h-4 w-4" />
            </button>
            <span
              title={sseConnected ? "实时流在线" : "重连中"}
              className={`status-dot ${sseConnected ? "status-dot-emerald animate-pulse" : "status-dot-amber"}`}
            />
          </>
        )}
      </div>
    </aside>
  );
}
