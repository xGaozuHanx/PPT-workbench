import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  CornerDownLeft,
  Download,
  Eye,
  EyeOff,
  HeartPulse,
  Languages,
  Loader2,
  Moon,
  Search,
  Settings,
  Sparkles,
  Sun,
  Upload,
  User,
  Users,
  Workflow,
  X,
} from "lucide-react";
import { api } from "../api/client";
import type { NavTab } from "./SpatialSidebar";
import type { ThemePreference } from "../hooks/useTheme";
import { toggleLocale, useLocale } from "../store/localeStore";
import { maskEmail, togglePrivacyMask, usePrivacyMask } from "../store/privacyStore";
import type { AccountSummary } from "../types";

export interface CommandPaletteProps {
  open: boolean;
  theme: ThemePreference;
  onClose: () => void;
  onNavigateTab: (tab: NavTab) => void;
  onInspectAccount: (email: string) => void;
  onSetTheme: (theme: ThemePreference) => void;
  onOpenImport: () => void;
  onOpenExport: () => void;
}

interface PaletteItem {
  id: string;
  section: string;
  title: string;
  subtitle?: string;
  badge?: string;
  badgeTone?: string;
  icon: typeof Search;
  keywords: string;
  run: () => void;
}

export function CommandPalette({
  open,
  theme,
  onClose,
  onNavigateTab,
  onInspectAccount,
  onSetTheme,
  onOpenImport,
  onOpenExport,
}: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const [matchedAccounts, setMatchedAccounts] = useState<AccountSummary[]>([]);
  const [searching, setSearching] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const hideEmail = usePrivacyMask();
  const locale = useLocale();

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    setMatchedAccounts([]);
    const t = window.setTimeout(() => inputRef.current?.focus(), 20);
    return () => window.clearTimeout(t);
  }, [open]);

  // Debounced live SQLite account lookup when user types >= 2 chars
  useEffect(() => {
    if (!open) return;
    const q = query.trim();
    if (q.length < 2) {
      setMatchedAccounts([]);
      setSearching(false);
      return;
    }
    let cancelled = false;
    setSearching(true);
    const timer = window.setTimeout(() => {
      api
        .queryAccounts({ search: q, page: 1, page_size: 6 })
        .then((res) => {
          if (!cancelled) setMatchedAccounts(res.items || []);
        })
        .catch(() => {
          if (!cancelled) setMatchedAccounts([]);
        })
        .finally(() => {
          if (!cancelled) setSearching(false);
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, query]);

  const staticCommands: PaletteItem[] = useMemo(
    () => [
      {
        id: "nav_accounts",
        section: "页面导航",
        title: "账号工作台",
        subtitle: "查看全部账号、筛选、批量任务",
        icon: Users,
        keywords: "accounts 账号 工作台 列表",
        run: () => onNavigateTab("accounts"),
      },
      {
        id: "nav_monitor",
        section: "页面导航",
        title: "业务监控",
        subtitle: "额度水位、测活监控看板与定时巡检配置",
        icon: HeartPulse,
        keywords: "monitor 监控 额度 测活 巡检 quota liveness",
        run: () => onNavigateTab("monitor"),
      },
      {
        id: "nav_pipeline",
        section: "页面导航",
        title: "流水线编排",
        subtitle: "节点式注册 / 2FA / 测活 / 智商检测编排",
        icon: Workflow,
        keywords: "pipeline 流水线 节点 编排",
        run: () => onNavigateTab("pipeline"),
      },
      {
        id: "nav_tasks",
        section: "页面导航",
        title: "任务与日志",
        subtitle: "查看并发任务队列、实时 SSE 日志与排查导出",
        icon: Activity,
        keywords: "tasks logs 任务 日志 队列 失败 重试",
        run: () => onNavigateTab("tasks"),
      },
      {
        id: "nav_settings",
        section: "页面导航",
        title: "系统设置",
        subtitle: "代理池、HeroSMS 接码、RT 保活、热备与 2FA 工具",
        icon: Settings,
        keywords: "settings 设置 代理 herosms 2fa 备份",
        run: () => onNavigateTab("settings"),
      },
      {
        id: "act_toggle_locale",
        section: "快捷动作",
        title: locale === "en" ? "切换界面语言：简体中文" : "切换界面语言：English",
        subtitle: locale === "en" ? "Switch interface back to Simplified Chinese" : "Switch interface to English",
        badge: locale === "en" ? "EN" : "中文",
        badgeTone: "bg-indigo-50 text-indigo-700",
        icon: Languages,
        keywords: "lang language locale english chinese en zh 双语 语言 英文 中文",
        run: () => {
          toggleLocale();
        },
      },
      {
        id: "act_privacy_mask",
        section: "快捷动作",
        title: hideEmail ? "关闭隐藏邮箱（显示完整邮箱）" : "开启隐藏邮箱（隐私打码模式）",
        subtitle: "隐藏卡片、表格、详情标题及日志中的具体邮箱地址",
        badge: hideEmail ? "已开启" : undefined,
        badgeTone: "bg-amber-50 text-amber-700",
        icon: hideEmail ? Eye : EyeOff,
        keywords: "privacy mask hide email 隐私 隐藏 邮箱 打码 截图",
        run: () => {
          togglePrivacyMask();
        },
      },
      {
        id: "act_import",
        section: "快捷动作",
        title: "导入账号 / Session",
        subtitle: "打开导入模态框",
        icon: Upload,
        keywords: "import 导入 邮箱 session icloud",
        run: onOpenImport,
      },
      {
        id: "act_export",
        section: "快捷动作",
        title: "导出账号 / Token / Codex 包",
        subtitle: "打开导出模态框",
        icon: Download,
        keywords: "export 导出 at rt session codex",
        run: onOpenExport,
      },
      {
        id: "theme_light",
        section: "主题外观",
        title: "切换主题：极简白 (Stripe Frost)",
        badge: theme === "light" ? "当前" : undefined,
        badgeTone: "bg-indigo-50 text-indigo-700",
        icon: Sun,
        keywords: "theme light 浅色 白色 主题",
        run: () => onSetTheme("light"),
      },
      {
        id: "theme_dark",
        section: "主题外观",
        title: "切换主题：暗夜极光 (Linear Obsidian)",
        badge: theme === "dark" ? "当前" : undefined,
        badgeTone: "bg-indigo-50 text-indigo-700",
        icon: Moon,
        keywords: "theme dark 暗夜 深色 极光 主题",
        run: () => onSetTheme("dark"),
      },
      {
        id: "theme_cyber",
        section: "主题外观",
        title: "切换主题：赛博霓虹 (Cyber Aurora)",
        badge: theme === "cyber" ? "当前" : undefined,
        badgeTone: "bg-violet-50 text-violet-700",
        icon: Sparkles,
        keywords: "theme cyber 赛博 霓虹 紫青 炫酷 主题",
        run: () => onSetTheme("cyber"),
      },
    ],
    [theme, hideEmail, locale, onNavigateTab, onOpenImport, onOpenExport, onSetTheme],
  );

  const items: PaletteItem[] = useMemo(() => {
    const q = query.trim().toLowerCase();
    const acctItems: PaletteItem[] = matchedAccounts.map((a) => ({
      id: `acct_${a.email}`,
      section: "直达账号详情",
      title: maskEmail(a.email, hideEmail),
      subtitle: [a.group, a.account_type.toUpperCase(), a.status, a.notes ? `备注:${a.notes}` : ""]
        .filter(Boolean)
        .join(" · "),
      badge:
        a.iq_status === "high"
          ? "高智商"
          : a.iq_status === "medium"
            ? "风控"
            : a.iq_status === "degraded"
              ? "降智"
              : a.auth_phone_number
                ? "已接码"
                : undefined,
      badgeTone:
        a.iq_status === "high"
          ? "bg-emerald-50 text-emerald-700"
          : a.iq_status === "medium"
            ? "bg-amber-50 text-amber-700"
            : a.iq_status === "degraded"
              ? "bg-rose-50 text-rose-700"
              : "bg-sky-50 text-sky-700",
      icon: User,
      keywords: a.email,
      run: () => onInspectAccount(a.email),
    }));

    const filteredCmds = q
      ? staticCommands.filter(
          (c) =>
            c.title.toLowerCase().includes(q) ||
            (c.subtitle || "").toLowerCase().includes(q) ||
            c.keywords.toLowerCase().includes(q),
        )
      : staticCommands;

    return [...acctItems, ...filteredCmds];
  }, [query, matchedAccounts, staticCommands, hideEmail, onInspectAccount]);

  useEffect(() => {
    setActiveIndex(0);
  }, [items.length, query]);

  useEffect(() => {
    if (!open) return;
    const container = listRef.current;
    if (!container) return;
    const el = container.querySelector<HTMLElement>(`[data-palette-idx="${activeIndex}"]`);
    el?.scrollIntoView({ block: "nearest" });
  }, [open, activeIndex]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex((i) => (items.length > 0 ? (i + 1) % items.length : 0));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex((i) => (items.length > 0 ? (i - 1 + items.length) % items.length : 0));
      } else if (e.key === "Enter" && items[activeIndex]) {
        e.preventDefault();
        const item = items[activeIndex];
        onClose();
        item.run();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, items, activeIndex, onClose]);

  if (!open) return null;

  // Group items by section preserving order
  const sections: Array<{ name: string; rows: Array<{ item: PaletteItem; flatIndex: number }> }> = [];
  items.forEach((item, flatIndex) => {
    const last = sections[sections.length - 1];
    if (last && last.name === item.section) {
      last.rows.push({ item, flatIndex });
    } else {
      sections.push({ name: item.section, rows: [{ item, flatIndex }] });
    }
  });

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-slate-950/65 px-4 pt-[12vh] backdrop-blur-md"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="animate-modal-in border-beam-shell w-full max-w-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="overflow-hidden rounded-[14.5px] bg-white/95">
        {/* Top Search Input */}
        <div className="flex items-center gap-2.5 border-b border-slate-200 px-4 py-3">
          {searching ? (
            <Loader2 className="h-4 w-4 shrink-0 animate-spin text-indigo-500" />
          ) : (
            <Search className="h-4 w-4 shrink-0 text-indigo-500" />
          )}
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="输入邮箱/备注直达账号，或搜页面、主题、动作…"
            className="flex-1 border-0 bg-transparent text-sm text-slate-900 outline-none placeholder:text-slate-400"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery("")}
              className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
          <kbd className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
            ESC
          </kbd>
        </div>

        {/* Results */}
        <div ref={listRef} className="max-h-[55vh] overflow-y-auto p-2">
          {items.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-400">
              {searching ? "正在检索本地账号…" : "没有匹配的命令或账号"}
            </div>
          ) : (
            sections.map((sec) => (
              <div key={sec.name} className="mb-2 last:mb-0">
                <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  {sec.name}
                </div>
                <div className="space-y-0.5">
                  {sec.rows.map(({ item, flatIndex }) => {
                    const Icon = item.icon;
                    const active = flatIndex === activeIndex;
                    return (
                      <button
                        key={item.id}
                        data-palette-idx={flatIndex}
                        type="button"
                        onMouseEnter={() => setActiveIndex(flatIndex)}
                        onClick={() => {
                          onClose();
                          item.run();
                        }}
                        className={`flex w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left text-xs transition ${
                          active
                            ? "bg-indigo-50 text-indigo-800 ring-1 ring-indigo-300/60"
                            : "text-slate-700 hover:bg-slate-100"
                        }`}
                      >
                        <div className="flex items-center gap-2.5 min-w-0">
                          <div
                            className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${
                              active ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-500"
                            }`}
                          >
                            <Icon className="h-3.5 w-3.5" />
                          </div>
                          <div className="min-w-0">
                            <div
                              className={`truncate font-medium ${
                                item.section === "直达账号详情" ? "font-mono text-slate-900" : ""
                              }`}
                            >
                              {item.title}
                            </div>
                            {item.subtitle && (
                              <div className="truncate text-[11px] text-slate-400">{item.subtitle}</div>
                            )}
                          </div>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          {item.badge && (
                            <span
                              className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${
                                item.badgeTone || "bg-slate-100 text-slate-600"
                              }`}
                            >
                              {item.badge}
                            </span>
                          )}
                          {active && <CornerDownLeft className="h-3.5 w-3.5 text-indigo-500" />}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            ))
          )}
        </div>

        {/* Footer Hints */}
        <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50/70 px-4 py-2 text-[10px] text-slate-400">
          <div className="flex items-center gap-3">
            <span>↑↓ 选择</span>
            <span>↵ 执行</span>
            <span>ESC 关闭</span>
          </div>
          <span className="font-mono">Ctrl + K 快速唤起</span>
        </div>
        </div>
      </div>
    </div>
  );
}
