import { useEffect, useRef, useState } from "react";
import { Bookmark, BookmarkPlus, CalendarClock, Download, Eye, EyeOff, LayoutGrid, RefreshCw, Search, SlidersHorizontal, Table2, Upload, X } from "lucide-react";
import { api } from "../../api/client";
import type { AccountFilterState, FilterPresetValues } from "../../hooks/useAccountsTable";
import { maskEmail, togglePrivacyMask, usePrivacyMask } from "../../store/privacyStore";

interface SavedFilterView {
  id: string;
  name: string;
  builtin?: boolean;
  values: FilterPresetValues;
}

const BUILTIN_VIEWS: SavedFilterView[] = [
  {
    id: "v_expiring_soon",
    name: "即将到期(7天内)",
    builtin: true,
    values: { stage: "expiring_soon", sortBy: "plan_exp", sortDir: "asc" },
  },
  { id: "v_plus_phone", name: "Plus · 已接码", builtin: true, values: { accountType: "plus", phone: "has_phone" } },
  { id: "v_plus_nophone", name: "Plus · 未接码", builtin: true, values: { accountType: "plus", phone: "no_phone" } },
  { id: "v_iq_degraded", name: "疑似降智", builtin: true, values: { iq: "degraded" } },
  { id: "v_promo_unchecked", name: "未检优惠", builtin: true, values: { accountType: "free", promo: "unchecked" } },
  { id: "v_nomfa_session", name: "有Session无2FA", builtin: true, values: { stage: "has_session", mfa: "no_mfa" } },
];

const CUSTOM_VIEWS_KEY = "workbench_saved_filter_views_v1";

function loadCustomViews(): SavedFilterView[] {
  try {
    const raw = window.localStorage.getItem(CUSTOM_VIEWS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as SavedFilterView[]) : [];
  } catch {
    return [];
  }
}

function isViewMatching(filters: AccountFilterState, values: FilterPresetValues): boolean {
  return (
    (filters.group || "") === (values.group || "") &&
    (filters.accountType || "") === (values.accountType || "") &&
    (filters.stage || "") === (values.stage || "") &&
    (filters.mfa || "") === (values.mfa || "") &&
    (filters.phone || "") === (values.phone || "") &&
    (filters.iq || "") === (values.iq || "") &&
    (filters.promo || "") === (values.promo || "") &&
    (filters.rt || "") === (values.rt || "") &&
    (filters.timeRange || "") === (values.timeRange || "") &&
    (filters.search || "") === (values.search || "")
  );
}

interface Props {
  filters: AccountFilterState;
  groups: { name: string; count: number }[];
  loading: boolean;
  hasActiveFilters: boolean;
  onSearchInputChange: (v: string) => void;
  onGroupChange: (v: string) => void;
  onAccountTypeChange: (v: string) => void;
  onStageChange: (v: string) => void;
  onMfaChange: (v: string) => void;
  onPhoneChange: (v: string) => void;
  onIqChange: (v: string) => void;
  onPromoChange: (v: string) => void;
  onRtChange: (v: string) => void;
  onTimeRangeChange: (v: string) => void;
  onApplyPreset: (next: FilterPresetValues) => void;
  onResetAll: () => void;
  onOpenImport: () => void;
  onOpenExport: () => void;
  onRefresh: () => void;
  viewMode: "cards" | "table";
  onChangeViewMode: (mode: "cards" | "table") => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

const LABELS: Record<string, Record<string, string>> = {
  accountType: {
    team: "Team",
    team_primary_owner: "Team 主母号",
    team_owner: "Team 母号(含联席)",
    team_member: "Team 子号",
    plus: "Plus",
    pro: "Pro",
    paid: "全部付费号",
    free: "Free",
  },
  stage: {
    has_session: "有 Session",
    no_session: "无 Session",
    token_valid: "Token 有效",
    token_expired: "Token 已过期",
    expiring_soon: "订阅 7 天内到期",
    expiring_3d: "订阅 3 天内到期",
    plan_expired: "订阅已过期",
    alive: "测活正常",
    has_link: "已出长链",
  },
  mfa: { has_mfa: "已有 2FA", no_mfa: "未开 2FA" },
  phone: { has_phone: "已接码", no_phone: "未接码" },
  iq: { high: "高智商", medium: "轻/中度风控", degraded: "疑似降智", unchecked: "未测智商" },
  promo: {
    eligible: "任意有优惠",
    "team-1-month-free": "Team 免费可用",
    "plus-1-month-free": "Plus 免费可用",
    plus_discount: "Plus 折扣可用",
    go: "Go 优惠可用",
    redeemed: "曾兑换过",
    offline: "活动已下线",
    not_eligible: "无优惠资格",
    unchecked: "未检测优惠",
  },
  rt: { has_rt: "有 RT", no_rt: "无 RT" },
  timeRange: { "24h": "近 24 小时", "7d": "近 7 天", "30d": "近 30 天" },
};

export function AccountFilterBar({
  filters,
  groups,
  loading,
  hasActiveFilters,
  onSearchInputChange,
  onGroupChange,
  onAccountTypeChange,
  onStageChange,
  onMfaChange,
  onPhoneChange,
  onIqChange,
  onPromoChange,
  onRtChange,
  onTimeRangeChange,
  onApplyPreset,
  onResetAll,
  onOpenImport,
  onOpenExport,
  onRefresh,
  viewMode,
  onChangeViewMode,
  onToast,
}: Props) {
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showViewsBar, setShowViewsBar] = useState(false);
  const [customViews, setCustomViews] = useState<SavedFilterView[]>(loadCustomViews);
  const [savingView, setSavingView] = useState(false);
  const [syncingAllExpiry, setSyncingAllExpiry] = useState(false);
  const [viewNameInput, setViewNameInput] = useState("");
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const hideEmail = usePrivacyMask();

  useEffect(() => {
    try {
      window.localStorage.setItem(CUSTOM_VIEWS_KEY, JSON.stringify(customViews));
    } catch {}
  }, [customViews]);

  // Press "/" anywhere outside an input/textarea (and when no modal/drawer is open) to focus search immediately
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      const activeEl = document.activeElement as HTMLElement | null;
      const tag = (activeEl?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || activeEl?.isContentEditable) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      e.preventDefault();
      searchInputRef.current?.focus();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const advancedCount = [filters.mfa, filters.phone, filters.rt, filters.timeRange].filter(Boolean).length;
  const allViews = [...BUILTIN_VIEWS, ...customViews];

  const handleSaveCurrentView = () => {
    const clean = viewNameInput.trim();
    if (!clean) return;
    const values: FilterPresetValues = {
      group: filters.group || undefined,
      accountType: filters.accountType || undefined,
      stage: filters.stage || undefined,
      mfa: filters.mfa || undefined,
      phone: filters.phone || undefined,
      iq: filters.iq || undefined,
      promo: filters.promo || undefined,
      rt: filters.rt || undefined,
      timeRange: filters.timeRange || undefined,
      search: filters.search || undefined,
    };
    const next: SavedFilterView = { id: `cv_${Date.now().toString(36)}`, name: clean, values };
    setCustomViews((prev) => [...prev, next]);
    setViewNameInput("");
    setSavingView(false);
    setShowViewsBar(true);
    onToast(`已保存快捷筛选视图「${clean}」`);
  };

  const activeChips: Array<{ key: string; label: string; clear: () => void }> = [];
  if (filters.search) {
    activeChips.push({
      key: "search",
      label: `搜索: ${maskEmail(filters.search, hideEmail)}`,
      clear: () => onSearchInputChange(""),
    });
  }
  if (filters.group) activeChips.push({ key: "group", label: `分组: ${filters.group}`, clear: () => onGroupChange("") });
  if (filters.accountType) {
    activeChips.push({
      key: "type",
      label: `类型: ${LABELS.accountType[filters.accountType] || filters.accountType}`,
      clear: () => onAccountTypeChange(""),
    });
  }
  if (filters.stage) {
    activeChips.push({
      key: "stage",
      label: `状态: ${LABELS.stage[filters.stage] || filters.stage}`,
      clear: () => onStageChange(""),
    });
  }
  if (filters.iq) {
    activeChips.push({
      key: "iq",
      label: `智商: ${LABELS.iq[filters.iq] || filters.iq}`,
      clear: () => onIqChange(""),
    });
  }
  if (filters.promo) {
    activeChips.push({
      key: "promo",
      label: `优惠: ${LABELS.promo[filters.promo] || filters.promo}`,
      clear: () => onPromoChange(""),
    });
  }
  if (filters.mfa) {
    activeChips.push({
      key: "mfa",
      label: `2FA: ${LABELS.mfa[filters.mfa] || filters.mfa}`,
      clear: () => onMfaChange(""),
    });
  }
  if (filters.phone) {
    activeChips.push({
      key: "phone",
      label: `接码: ${LABELS.phone[filters.phone] || filters.phone}`,
      clear: () => onPhoneChange(""),
    });
  }
  if (filters.rt) {
    activeChips.push({
      key: "rt",
      label: `RT: ${LABELS.rt[filters.rt] || filters.rt}`,
      clear: () => onRtChange(""),
    });
  }
  if (filters.timeRange) {
    activeChips.push({
      key: "time",
      label: `时间: ${LABELS.timeRange[filters.timeRange] || filters.timeRange}`,
      clear: () => onTimeRangeChange(""),
    });
  }

  return (
    <div className="rounded-[20px] border border-slate-200 bg-white px-3.5 py-2.5 shadow-2xs space-y-2">
      {/* Primary Single Row */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[200px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
          <input
            ref={searchInputRef}
            value={filters.searchInput}
            onChange={(e) => onSearchInputChange(e.target.value)}
            placeholder="搜索邮箱 / 备注 / 手机号 / 状态…"
            className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-12 text-xs outline-none focus:border-indigo-500 focus:bg-white"
          />
          {filters.searchInput ? (
            <button
              type="button"
              onClick={() => onSearchInputChange("")}
              title="清空搜索"
              className="absolute right-2 top-1.5 rounded p-0.5 text-slate-400 hover:bg-slate-200 hover:text-slate-700"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          ) : (
            <kbd className="pointer-events-none absolute right-2 top-1.5 rounded border border-slate-200 bg-white px-1.5 py-0.2 font-mono text-[10px] text-slate-400">
              /
            </kbd>
          )}
        </div>

        <select
          value={filters.group}
          onChange={(e) => onGroupChange(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-indigo-500"
        >
          <option value="">全部分组</option>
          {groups.map((g) => (
            <option key={g.name} value={g.name}>
              {g.name} ({g.count})
            </option>
          ))}
        </select>

        <select
          value={filters.accountType}
          onChange={(e) => onAccountTypeChange(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-indigo-500"
        >
          <option value="">全部类型</option>
          <option value="team">Team 全部</option>
          <option value="team_primary_owner">Team 主母号</option>
          <option value="team_owner">Team 母号(含联席)</option>
          <option value="team_member">Team 子号</option>
          <option value="plus">Plus 账号</option>
          <option value="pro">Pro 账号</option>
          <option value="paid">全部付费号</option>
          <option value="free">Free 账号</option>
        </select>

        <select
          value={filters.stage}
          onChange={(e) => onStageChange(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-indigo-500"
        >
          <option value="">全部状态</option>
          <option value="has_session">有 Session</option>
          <option value="no_session">无 Session</option>
          <option value="token_valid">Token 有效</option>
          <option value="token_expired">Token 已过期</option>
          <option value="expiring_soon">订阅 7 天内到期</option>
          <option value="expiring_3d">订阅 3 天内到期</option>
          <option value="plan_expired">订阅已过期</option>
          <option value="alive">测活正常</option>
          <option value="has_link">已出长链</option>
        </select>

        <select
          value={filters.iq}
          onChange={(e) => onIqChange(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-indigo-500"
        >
          <option value="">全部智商</option>
          <option value="high">高智商</option>
          <option value="medium">轻/中度风控</option>
          <option value="degraded">疑似降智</option>
          <option value="unchecked">未测智商</option>
        </select>

        <select
          value={filters.promo}
          onChange={(e) => onPromoChange(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-indigo-500"
        >
          <option value="">全部优惠</option>
          <option value="eligible">任意有优惠</option>
          <option value="team-1-month-free">Team 免费可用</option>
          <option value="plus-1-month-free">Plus 免费可用</option>
          <option value="plus_discount">Plus 折扣可用</option>
          <option value="go">Go 优惠可用</option>
          <option value="redeemed">曾兑换过</option>
          <option value="offline">活动已下线</option>
          <option value="not_eligible">无优惠资格</option>
          <option value="unchecked">未检测优惠</option>
        </select>

        <button
          type="button"
          onClick={() => setShowAdvanced((v) => !v)}
          className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1.5 text-xs font-medium transition ${
            showAdvanced || advancedCount > 0
              ? "border-indigo-300 bg-indigo-50 text-indigo-700"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          <SlidersHorizontal className="h-3.5 w-3.5" />
          更多
          {advancedCount > 0 && (
            <span className="rounded-full bg-indigo-600 px-1.5 py-0.2 font-mono text-[10px] text-white">
              {advancedCount}
            </span>
          )}
        </button>

        <button
          type="button"
          onClick={() => setShowViewsBar((v) => !v)}
          title="展开/收起常用筛选视图书签"
          className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1.5 text-xs font-medium transition ${
            showViewsBar
              ? "border-violet-300 bg-violet-50 text-violet-700"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          <Bookmark className="h-3.5 w-3.5" />
          视图
        </button>

        <div className="ml-auto flex items-center gap-1.5">
          {/* Quick Email Privacy Mask Toggle */}
          <button
            type="button"
            onClick={() => {
              const next = togglePrivacyMask();
              onToast(next ? "已开启隐藏邮箱（隐私打码模式）" : "已恢复显示完整邮箱");
            }}
            title={hideEmail ? "当前已隐藏具体邮箱，点击恢复明文显示" : "隐藏具体邮箱（截图/录屏防泄露）"}
            className={`inline-flex items-center gap-1 rounded-xl border px-2 py-1.5 text-[11px] font-medium transition ${
              hideEmail
                ? "border-amber-300 bg-amber-50 text-amber-800 shadow-2xs"
                : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50 hover:text-indigo-700"
            }`}
          >
            {hideEmail ? <EyeOff className="h-3.5 w-3.5 text-amber-600" /> : <Eye className="h-3.5 w-3.5" />}
            <span className="hidden xl:inline">{hideEmail ? "已隐藏" : "隐邮箱"}</span>
          </button>

          {/* Dual View Mode Switcher: 3D Glass Cards / Table */}
          <div className="inline-flex items-center rounded-xl border border-slate-200 bg-slate-100/80 p-0.5">
            <button
              type="button"
              title="3D 玻璃卡片流视图"
              onClick={() => onChangeViewMode("cards")}
              className={`inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition ${
                viewMode === "cards"
                  ? "bg-white text-indigo-700 shadow-xs ring-1 ring-indigo-300/70 dark:bg-indigo-500/35 dark:text-white dark:ring-cyan-400/40"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              <LayoutGrid className="h-3.5 w-3.5" />
              <span className="hidden xl:inline">卡片</span>
            </button>
            <button
              type="button"
              title="高密度数据表视图"
              onClick={() => onChangeViewMode("table")}
              className={`inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition ${
                viewMode === "table"
                  ? "bg-white text-indigo-700 shadow-xs ring-1 ring-indigo-300/70 dark:bg-indigo-500/35 dark:text-white dark:ring-cyan-400/40"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              <Table2 className="h-3.5 w-3.5" />
              <span className="hidden xl:inline">表格</span>
            </button>
          </div>

          <button
            onClick={onOpenImport}
            className="btn-glow-indigo flex items-center gap-1 rounded-xl px-2.5 py-1.5 text-xs font-medium text-white"
          >
            <Upload className="h-3.5 w-3.5" /> 导入
          </button>
          <button
            onClick={onOpenExport}
            className="flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Download className="h-3.5 w-3.5" /> 导出
          </button>
          <button
            type="button"
            disabled={syncingAllExpiry}
            onClick={async () => {
              setSyncingAllExpiry(true);
              try {
                const res = await api.syncAccountsPlanExpiry({ autoRtRefresh: true, concurrency: 6 });
                onToast(
                  `到期时间校准完成：已校准 ${res.synced} 个${res.downgraded > 0 ? ` · 到期降为Free ${res.downgraded} 个` : ""}${
                    res.rt_refreshed > 0 ? ` · RT自动换新 ${res.rt_refreshed} 个` : ""
                  }${res.auth_failed > 0 ? ` · 需重登 ${res.auth_failed} 个` : ""}`,
                  res.synced > 0 || res.downgraded > 0 ? "ok" : "err",
                );
                onRefresh();
              } catch (e) {
                onToast(String(e), "err");
              } finally {
                setSyncingAllExpiry(false);
              }
            }}
            title="一键实时校准全部 Team / Plus / Pro 付费账号的权威账单到期时间（自动去除 +6h 宽限偏差并支持 RT 自动换新）"
            className="inline-flex items-center gap-1 rounded-lg border border-violet-200 bg-violet-50/70 px-2 py-1.5 text-[11px] font-medium text-violet-800 hover:bg-violet-100 disabled:opacity-50"
          >
            <CalendarClock className={`h-3.5 w-3.5 ${syncingAllExpiry ? "animate-spin" : ""}`} />
            <span className="hidden xl:inline">{syncingAllExpiry ? "校准中…" : "校准到期"}</span>
          </button>
          <button
            onClick={onRefresh}
            title="刷新列表"
            className="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-50 hover:text-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {/* Collapsible Saved Filter Views Bookmark Strip */}
      {showViewsBar && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2 text-[11px]">
          <span className="inline-flex items-center gap-1 font-medium text-slate-400">
            <Bookmark className="h-3 w-3 text-violet-500" /> 快捷视图：
          </span>
          {allViews.map((view) => {
            const active = isViewMatching(filters, view.values);
            return (
              <span
                key={view.id}
                className={`inline-flex items-center rounded-full border transition ${
                  active
                    ? "border-violet-500 bg-violet-600 text-white"
                    : "border-slate-200 bg-slate-50 text-slate-700 hover:border-violet-300"
                }`}
              >
                <button
                  type="button"
                  onClick={() => onApplyPreset(view.values)}
                  className="px-2.5 py-0.5 font-medium"
                >
                  {view.name}
                </button>
                {!view.builtin && (
                  <button
                    type="button"
                    title="删除此自定义视图"
                    onClick={() => {
                      setCustomViews((prev) => prev.filter((x) => x.id !== view.id));
                      onToast(`已删除视图「${view.name}」`);
                    }}
                    className={`pr-1.5 ${active ? "text-violet-100 hover:text-white" : "text-slate-400 hover:text-rose-600"}`}
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </span>
            );
          })}
          {hasActiveFilters &&
            (savingView ? (
              <span className="inline-flex items-center gap-1">
                <input
                  autoFocus
                  value={viewNameInput}
                  onChange={(e) => setViewNameInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") handleSaveCurrentView();
                    if (e.key === "Escape") {
                      setSavingView(false);
                      setViewNameInput("");
                    }
                  }}
                  placeholder="输入视图名称…"
                  className="w-32 rounded-md border border-violet-300 bg-white px-2 py-0.5 text-[11px] outline-none focus:border-violet-500"
                />
                <button
                  type="button"
                  onClick={handleSaveCurrentView}
                  className="rounded-md bg-violet-600 px-2 py-0.5 font-medium text-white hover:bg-violet-700"
                >
                  保存
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSavingView(false);
                    setViewNameInput("");
                  }}
                  className="text-slate-400 hover:text-slate-600"
                >
                  取消
                </button>
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setSavingView(true)}
                className="ml-auto inline-flex items-center gap-1 rounded-full border border-dashed border-violet-300 px-2.5 py-0.5 font-medium text-violet-700 hover:bg-violet-50"
              >
                <BookmarkPlus className="h-3 w-3" /> 存当前筛选为视图
              </button>
            ))}
        </div>
      )}

      {/* Collapsible Secondary Filters */}
      {showAdvanced && (
        <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-2 text-xs">
          <span className="text-[11px] font-medium text-slate-400">高级条件：</span>
          <select
            value={filters.mfa}
            onChange={(e) => onMfaChange(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700 outline-none focus:border-indigo-500"
          >
            <option value="">全部 2FA</option>
            <option value="has_mfa">已有 2FA</option>
            <option value="no_mfa">未开 2FA</option>
          </select>

          <select
            value={filters.phone}
            onChange={(e) => onPhoneChange(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700 outline-none focus:border-indigo-500"
          >
            <option value="">全部接码</option>
            <option value="has_phone">已接码</option>
            <option value="no_phone">未接码</option>
          </select>

          <select
            value={filters.rt}
            onChange={(e) => onRtChange(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700 outline-none focus:border-indigo-500"
          >
            <option value="">全部 RT</option>
            <option value="has_rt">有 RT</option>
            <option value="no_rt">无 RT</option>
          </select>

          <select
            value={filters.timeRange}
            onChange={(e) => onTimeRangeChange(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-700 outline-none focus:border-indigo-500"
          >
            <option value="">全部时间</option>
            <option value="24h">近 24 小时</option>
            <option value="7d">近 7 天</option>
            <option value="30d">近 30 天</option>
          </select>
        </div>
      )}

      {/* Active Filter Chips */}
      {hasActiveFilters && activeChips.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-1.5 text-[11px]">
          <span className="text-slate-400">当前筛选：</span>
          {activeChips.map((chip) => (
            <span
              key={chip.key}
              className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700 ring-1 ring-indigo-200/80"
            >
              {chip.label}
              <button
                type="button"
                onClick={chip.clear}
                aria-label={`移除 ${chip.label}`}
                className="rounded-full p-0.2 hover:bg-indigo-200/60"
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          ))}
          {!showViewsBar && (
            <button
              type="button"
              onClick={() => {
                setShowViewsBar(true);
                setSavingView(true);
              }}
              className="ml-1 inline-flex items-center gap-0.5 font-medium text-violet-600 hover:underline"
            >
              <BookmarkPlus className="h-3 w-3" /> 存为视图
            </button>
          )}
          <button
            type="button"
            onClick={onResetAll}
            className="ml-1 font-medium text-slate-500 hover:text-indigo-600 hover:underline"
          >
            清空全部
          </button>
        </div>
      )}
    </div>
  );
}
