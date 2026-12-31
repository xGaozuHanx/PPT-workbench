import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Command,
  HeartPulse,
  KeyRound,
  Languages,
  Layers,
  Loader2,
  Moon,
  Settings,
  Sparkles,
  Square,
  Sun,
  UserPlus,
  Users,
  Workflow,
  X,
} from "lucide-react";
import { api } from "./api/client";
import { AmbientBackdrop } from "./components/AmbientBackdrop";
import { SpatialSidebar, type NavTab } from "./components/SpatialSidebar";
import { ToastStack } from "./components/ToastStack";
import type { FilterPresetValues } from "./hooks/useAccountsTable";
import { useTheme } from "./hooks/useTheme";
import { useToastStack, type PushToastOptions, type ToastTone } from "./hooks/useToastStack";
import { LocaleDomBridge } from "./i18n/LocaleDomBridge";
import { toggleLocale, useLocale } from "./store/localeStore";
import { pushEventLog, pushTaskItemEvent, setEventLogs, type TaskItemEvent } from "./store/eventStore";
import { maskEmail, usePrivacyMask } from "./store/privacyStore";
import type { AccountStats, LogEvent, PendingCodePrompt, TaskRecord } from "./types";
import { playSuccessChime } from "./utils/sound";
import { getTaskKindLabel } from "./utils/taskLabels";

const LazyAccountsPage = lazy(() => import("./pages/AccountsPage").then((m) => ({ default: m.AccountsPage })));
const LazyTeamPullPage = lazy(() => import("./pages/TeamPullPage").then((m) => ({ default: m.TeamPullPage })));
const LazyMonitorPage = lazy(() => import("./pages/MonitorPage").then((m) => ({ default: m.MonitorPage })));
const LazyPipelinePage = lazy(() => import("./pages/PipelinePage").then((m) => ({ default: m.PipelinePage })));
const LazyTasksLogsPage = lazy(() => import("./pages/TasksLogsPage").then((m) => ({ default: m.TasksLogsPage })));
const LazySettingsPage = lazy(() => import("./pages/SettingsPage").then((m) => ({ default: m.SettingsPage })));
const LazyCommandPalette = lazy(() =>
  import("./components/CommandPalette").then((m) => ({ default: m.CommandPalette })),
);
const LazyAccountDetailDrawer = lazy(() =>
  import("./components/AccountDetailDrawer").then((m) => ({ default: m.AccountDetailDrawer })),
);
const LazyImportExportModal = lazy(() =>
  import("./components/ImportExportModal").then((m) => ({ default: m.ImportExportModal })),
);

const ACTIVE_TAB_KEY = "workbench_active_tab_v1";
const FX_STORAGE_KEY = "workbench_fx_enabled_v1";

function readInitialTab(): NavTab {
  try {
    const saved = window.localStorage.getItem(ACTIVE_TAB_KEY);
    if (
      saved === "accounts" ||
      saved === "team_pull" ||
      saved === "monitor" ||
      saved === "pipeline" ||
      saved === "tasks" ||
      saved === "settings"
    ) {
      return saved;
    }
  } catch {}
  return "accounts";
}

function readInitialFx(): boolean {
  try {
    return window.localStorage.getItem(FX_STORAGE_KEY) !== "false";
  } catch {}
  return true;
}

function PageSkeleton() {
  return (
    <div className="space-y-4 animate-pulse">
      <div className="h-32 rounded-[26px] border border-slate-200 bg-white/70" />
      <div className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
        {[0, 1, 2].map((i) => (
          <div key={i} className="h-44 rounded-[22px] border border-slate-200 bg-white/70" />
        ))}
      </div>
    </div>
  );
}

export function App() {
  const [tab, setTab] = useState<NavTab>(readInitialTab);
  const [teamPullMounted, setTeamPullMounted] = useState<boolean>(() => readInitialTab() === "team_pull");
  const { preference: themePref, setPreference: setThemePref } = useTheme();
  const locale = useLocale();
  const [fxEnabled, setFxEnabled] = useState<boolean>(readInitialFx);
  const { toasts, pushToast, dismiss, pause: pauseToast, resume: resumeToast } = useToastStack();
  const [paletteOpen, setPaletteOpen] = useState(false);

  const [selectedEmails, setSelectedEmails] = useState<string[]>([]);
  const [visibleEmails, setVisibleEmails] = useState<string[]>([]);
  const [sidebarStats, setSidebarStats] = useState<AccountStats | undefined>(undefined);
  const [activeAccountFilters, setActiveAccountFilters] = useState<FilterPresetValues | null>(null);
  const [batchDockVisible, setBatchDockVisible] = useState(false);
  const [externalFilterReq, setExternalFilterReq] = useState<{ seq: number; preset: FilterPresetValues } | null>(null);
  const filterSeqRef = useRef(1);
  const [focusTaskReq, setFocusTaskReq] = useState<{ seq: number; taskId: string } | null>(null);
  const focusTaskSeqRef = useRef(1);

  const [settingsDirtyCount, setSettingsDirtyCount] = useState(0);
  const settingsDirtyRef = useRef(0);
  settingsDirtyRef.current = settingsDirtyCount;
  const settingsSaveHandlerRef = useRef<(() => Promise<boolean>) | null>(null);
  const [pendingLeaveAction, setPendingLeaveAction] = useState<(() => void) | null>(null);
  const [savingBeforeLeave, setSavingBeforeLeave] = useState(false);

  const [inspectEmail, setInspectEmail] = useState<string | null>(null);
  const [modalMode, setModalMode] = useState<"import" | "export" | null>(null);
  const [refreshSignal, setRefreshSignal] = useState(0);

  const [tasks, setTasks] = useState<TaskRecord[]>([]);
  const tasksRef = useRef<TaskRecord[]>(tasks);
  tasksRef.current = tasks;
  const [sseConnected, setSseConnected] = useState(false);
  const [pendingCodes, setPendingCodes] = useState<PendingCodePrompt[]>([]);
  const [codeInputs, setCodeInputs] = useState<Record<string, string>>({});
  const hideEmail = usePrivacyMask();
  const hideEmailRef = useRef(hideEmail);
  hideEmailRef.current = hideEmail;
  const tabRef = useRef<NavTab>(tab);
  tabRef.current = tab;
  const soundEnabledRef = useRef(true);
  const refreshTimerRef = useRef<number | null>(null);
  const sidebarStatsTimerRef = useRef<number | null>(null);
  const hasConnectedOnceRef = useRef(false);

  useEffect(() => {
    if (tab === "team_pull") {
      setTeamPullMounted(true);
    }
    try {
      window.localStorage.setItem(ACTIVE_TAB_KEY, tab);
    } catch {}
  }, [tab]);

  useEffect(() => {
    try {
      window.localStorage.setItem(FX_STORAGE_KEY, fxEnabled ? "true" : "false");
    } catch {}
  }, [fxEnabled]);

  const showToast = useCallback(
    (msg: string, tone: ToastTone = "ok", options?: PushToastOptions) => {
      pushToast(msg, tone, options);
    },
    [pushToast],
  );

  const guardSettingsLeave = useCallback((action: () => void) => {
    if (tabRef.current === "settings" && settingsDirtyRef.current > 0) {
      setPendingLeaveAction(() => action);
      return;
    }
    action();
  }, []);

  const navigateTab = useCallback(
    (nextTab: NavTab) => {
      if (nextTab === tabRef.current) return;
      guardSettingsLeave(() => setTab(nextTab));
    },
    [guardSettingsLeave],
  );

  const openTaskDetail = useCallback(
    (taskId: string, kind?: string) => {
      const cleanId = String(taskId || "").trim();
      if (!cleanId) return;
      guardSettingsLeave(() => {
        if (kind === "pipeline") {
          setTab("pipeline");
        } else {
          setTab("tasks");
        }
        setFocusTaskReq({ seq: focusTaskSeqRef.current++, taskId: cleanId });
      });
    },
    [guardSettingsLeave],
  );

  const handleRegisterSettingsSave = useCallback((handler: (() => Promise<boolean>) | null) => {
    settingsSaveHandlerRef.current = handler;
  }, []);

  const handleDiscardAndLeave = () => {
    const fn = pendingLeaveAction;
    setPendingLeaveAction(null);
    setSettingsDirtyCount(0);
    fn?.();
  };

  const handleSaveAndLeave = async () => {
    if (savingBeforeLeave) return;
    const fn = pendingLeaveAction;
    const saveFn = settingsSaveHandlerRef.current;
    if (!saveFn) {
      setPendingLeaveAction(null);
      fn?.();
      return;
    }
    setSavingBeforeLeave(true);
    try {
      const ok = await saveFn();
      if (ok) {
        setPendingLeaveAction(null);
        fn?.();
      }
    } finally {
      setSavingBeforeLeave(false);
    }
  };

  // Global Ctrl+K / Cmd+K palette trigger + Esc handler
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
        return;
      }
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (pendingLeaveAction !== null) {
        setPendingLeaveAction(null);
      } else if (paletteOpen) {
        setPaletteOpen(false);
      } else if (modalMode !== null) {
        setModalMode(null);
      } else if (inspectEmail !== null) {
        setInspectEmail(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [pendingLeaveAction, paletteOpen, modalMode, inspectEmail]);

  const loadTasks = useCallback(() => {
    api
      .listTasks(50)
      .then((r) => setTasks(r.items))
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadTasks();
    api
      .getLogs({ limit: 300 })
      .then((r) => setEventLogs(r.items))
      .catch(() => {});
    api
      .listPendingCodes()
      .then((r) => setPendingCodes(r.items || []))
      .catch(() => {});
    api
      .getSettings()
      .then((r) => {
        soundEnabledRef.current = r.values?.success_sound_enabled !== false;
      })
      .catch(() => {});
    // Hydrate sidebar stats even if initial tab is not "accounts"
    api
      .health()
      .then((h) => {
        if (h?.stats) setSidebarStats(h.stats);
      })
      .catch(() => {});
  }, [loadTasks]);

  // Real-time SSE subscription (log frames go directly to isolated external store)
  useEffect(() => {
    const es = new EventSource("/api/events/stream");

    const fetchSidebarStatsNow = () => {
      if (sidebarStatsTimerRef.current !== null) {
        window.clearTimeout(sidebarStatsTimerRef.current);
        sidebarStatsTimerRef.current = null;
      }
      api
        .health()
        .then((h) => {
          if (h?.stats) setSidebarStats(h.stats);
        })
        .catch(() => {});
    };

    const scheduleSidebarStats = () => {
      if (tabRef.current === "accounts") return;
      if (sidebarStatsTimerRef.current !== null) return;
      sidebarStatsTimerRef.current = window.setTimeout(() => {
        sidebarStatsTimerRef.current = null;
        fetchSidebarStatsNow();
      }, 1000);
    };

    const bumpAccounts = () => {
      if (refreshTimerRef.current !== null) return;
      refreshTimerRef.current = window.setTimeout(() => {
        refreshTimerRef.current = null;
        setRefreshSignal((n) => n + 1);
      }, 350);
      scheduleSidebarStats();
    };
    const bumpAccountsImmediate = () => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
      setRefreshSignal((n) => n + 1);
      if (tabRef.current !== "accounts") {
        fetchSidebarStatsNow();
      }
    };

    es.addEventListener("hello", () => {
      const isReconnect = hasConnectedOnceRef.current;
      hasConnectedOnceRef.current = true;
      setSseConnected(true);
      if (isReconnect) {
        loadTasks();
        api
          .listPendingCodes()
          .then((r) => setPendingCodes(r.items || []))
          .catch(() => {});
        fetchSidebarStatsNow();
        api
          .getLogs({ limit: 300 })
          .then((r) => setEventLogs(r.items))
          .catch(() => {});
        bumpAccountsImmediate();
      }
    });
    es.onerror = () => setSseConnected(false);

    es.addEventListener("log", (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as LogEvent;
        pushEventLog(parsed);
      } catch {}
    });

    es.addEventListener("account_updated", bumpAccounts);
    es.addEventListener("accounts_changed", bumpAccountsImmediate);

    es.addEventListener("code_required", (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { data?: PendingCodePrompt };
        const item = parsed?.data;
        if (item?.task_id) {
          setPendingCodes((prev) => [...prev.filter((p) => p.task_id !== item.task_id), item]);
          const masked = hideEmailRef.current;
          let msg = item.prompt || `请提交 ${item.target_email} 的 6 位换绑验证码`;
          if (masked) {
            if (item.email) msg = msg.split(item.email).join(maskEmail(item.email, true));
            if (item.target_email) msg = msg.split(item.target_email).join(maskEmail(item.target_email, true));
          }
          showToast(msg);
        }
      } catch {}
    });

    es.addEventListener("code_submitted", (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { data?: { task_id?: string } };
        const tid = parsed?.data?.task_id;
        if (tid) {
          setPendingCodes((prev) => prev.filter((p) => p.task_id !== tid));
        }
      } catch {}
    });

    const onTaskChange = (ev: Event): TaskRecord | null => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { data?: Partial<TaskRecord> };
        const raw = parsed?.data;
        if (raw?.task_id) {
          const patch: Partial<TaskRecord> = { ...raw };
          if (patch.succeeded === undefined && typeof raw.ok_count === "number") patch.succeeded = raw.ok_count;
          if (patch.failed === undefined && typeof raw.fail_count === "number") patch.failed = raw.fail_count;
          if (patch.cancelled === undefined && typeof raw.cancel_count === "number") patch.cancelled = raw.cancel_count;
          const prev = tasksRef.current;
          const exists = prev.some((t) => t.task_id === raw.task_id);
          let mergedRec: TaskRecord;
          let nextTasks: TaskRecord[];
          if (!exists) {
            mergedRec = {
              task_id: raw.task_id!,
              kind: raw.kind || "",
              status: raw.status || "running",
              total: raw.total ?? 0,
              succeeded: patch.succeeded ?? 0,
              failed: patch.failed ?? 0,
              cancelled: patch.cancelled ?? 0,
              done_count: raw.done_count,
              ok_count: raw.ok_count,
              fail_count: raw.fail_count,
              cancel_count: raw.cancel_count,
              changed_item: raw.changed_item,
              config: raw.config || {},
              summary: raw.summary || "",
              created_at: raw.created_at || "",
              updated_at: raw.updated_at || "",
              finished_at: raw.finished_at || "",
              items: raw.items,
            };
            nextTasks = [mergedRec, ...prev].slice(0, 60);
          } else {
            mergedRec = patch as TaskRecord;
            nextTasks = prev.map((t) => {
              if (t.task_id !== raw.task_id) return t;
              mergedRec = { ...t, ...patch };
              return mergedRec;
            });
          }
          tasksRef.current = nextTasks;
          setTasks(nextTasks);
          return mergedRec;
        }
        loadTasks();
      } catch {
        loadTasks();
      }
      return null;
    };
    es.addEventListener("task_created", () => loadTasks());
    es.addEventListener("task_item", (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { data?: TaskItemEvent };
        if (parsed?.data?.task_id && parsed.data.email) {
          pushTaskItemEvent(parsed.data);
        }
      } catch {}
    });
    es.addEventListener("task_cancelling", (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { data?: { task_id?: string } };
        if (parsed?.data?.task_id) {
          loadTasks();
        }
      } catch {}
    });
    es.addEventListener("task_updated", (ev) => {
      const rec = onTaskChange(ev);
      if (rec?.task_id && rec.changed_item?.email) {
        pushTaskItemEvent({
          task_id: rec.task_id,
          email: rec.changed_item.email,
          status: rec.changed_item.status,
          stage: rec.changed_item.stage,
          message: rec.changed_item.message,
          elapsed_ms: rec.changed_item.elapsed_ms,
        });
      }
    });
    es.addEventListener("task_finished", (ev) => {
      const rec = onTaskChange(ev);
      if (rec?.task_id) {
        setPendingCodes((prev) => prev.filter((p) => p.task_id !== rec.task_id));
      }
      if (rec && (rec.succeeded || 0) > 0 && soundEnabledRef.current) {
        playSuccessChime();
      }
      bumpAccountsImmediate();
    });

    return () => {
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
      if (sidebarStatsTimerRef.current !== null) {
        window.clearTimeout(sidebarStatsTimerRef.current);
        sidebarStatsTimerRef.current = null;
      }
      es.close();
    };
  }, [loadTasks, showToast]);

  const runTask = useCallback(
    async (kind: string, emails: string[], config: Record<string, unknown> = {}): Promise<TaskRecord | null> => {
      if (emails.length === 0) {
        showToast("请先勾选至少一个账号", "err");
        return null;
      }
      try {
        const rec = await api.submitTask(kind, emails, config);
        showToast(`已提交任务 ${rec.task_id}（${emails.length} 个账号）`, "ok", {
          action: {
            label: "查看进度",
            onClick: () => openTaskDetail(rec.task_id, rec.kind || kind),
          },
        });
        loadTasks();
        return rec;
      } catch (e) {
        showToast(String(e), "err");
        return null;
      }
    },
    [loadTasks, openTaskDetail, showToast],
  );

  const cancelTask = useCallback(
    async (taskId: string) => {
      try {
        await api.cancelTask(taskId);
        showToast(`已请求停止任务 ${taskId}`);
      } catch (e) {
        showToast(String(e), "err");
      }
    },
    [showToast],
  );

  const retryFailedTask = useCallback(
    async (taskId: string) => {
      try {
        const rec = await api.retryFailedTask(taskId);
        showToast(`已发起重试任务 ${rec.task_id}（共 ${rec.total} 个失败/取消项）`, "ok", {
          action: {
            label: "查看进度",
            onClick: () => openTaskDetail(rec.task_id, rec.kind),
          },
        });
        loadTasks();
      } catch (e) {
        showToast(String(e), "err");
      }
    },
    [loadTasks, openTaskDetail, showToast],
  );

  const submitRebindCode = async (taskId: string) => {
    const code = (codeInputs[taskId] || "").replace(/\D+/g, "");
    if (code.length < 4) {
      showToast("请输入收到的 6 位数字验证码", "err");
      return;
    }
    try {
      await api.submitTaskCode(taskId, code);
      setCodeInputs((prev) => {
        const next = { ...prev };
        delete next[taskId];
        return next;
      });
      setPendingCodes((prev) => prev.filter((p) => p.task_id !== taskId));
      showToast("验证码已提交，正在校验换绑…");
    } catch (e) {
      showToast(String(e), "err");
    }
  };

  const handleOpenImport = useCallback(() => setModalMode("import"), []);
  const handleOpenExport = useCallback(() => setModalMode("export"), []);
  const handleGoPipeline = useCallback(() => navigateTab("pipeline"), [navigateTab]);
  const handleGoAccounts = useCallback(() => navigateTab("accounts"), [navigateTab]);
  const handleBumpRefresh = useCallback(() => setRefreshSignal((n) => n + 1), []);
  const handleSettingsSaved = useCallback((vals: Record<string, unknown>) => {
    soundEnabledRef.current = vals.success_sound_enabled !== false;
  }, []);
  const handleQuickSmartFilter = useCallback(
    (_label: string, preset: FilterPresetValues) => {
      guardSettingsLeave(() => {
        setTab("accounts");
        setExternalFilterReq({ seq: filterSeqRef.current++, preset });
      });
    },
    [guardSettingsLeave],
  );

  const activeRunningTasks = tasks.filter((t) => t.status === "running" || t.status === "queued");
  const runningCount = activeRunningTasks.length;

  return (
    <div className="app-canvas text-slate-900 transition-colors duration-200">
      <LocaleDomBridge />
      <AmbientBackdrop theme={themePref} fxEnabled={fxEnabled} />

      {/* Mobile / Narrow-Screen Compact Top Bar (< lg) */}
      <div className="sticky top-0 z-30 px-3 pt-2.5 lg:hidden">
        <header className="glass-header rounded-2xl border border-slate-200 px-3 py-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="flex h-7 w-7 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 via-violet-500 to-cyan-400 text-white shadow">
                <Layers className="h-3.5 w-3.5" />
              </div>
              <span className="text-xs font-extrabold text-slate-900">OpenAI Studio</span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                data-no-i18n
                onClick={() => toggleLocale()}
                title={locale === "en" ? "Switch to Simplified Chinese" : "Switch to English"}
                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-semibold ${
                  locale === "en"
                    ? "border-indigo-300 bg-indigo-50 text-indigo-700"
                    : "border-slate-200 bg-white/80 text-slate-600"
                }`}
              >
                <Languages className="h-3.5 w-3.5" />
                {locale === "en" ? "EN" : "中"}
              </button>
              <button
                type="button"
                onClick={() => setPaletteOpen(true)}
                className="rounded-lg border border-slate-200 bg-white/80 p-1.5 text-indigo-500"
              >
                <Command className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setThemePref(themePref === "light" ? "dark" : themePref === "dark" ? "cyber" : "light")}
                className="rounded-lg border border-slate-200 bg-white/80 p-1.5 text-slate-600"
              >
                {themePref === "light" ? (
                  <Sun className="h-3.5 w-3.5 text-amber-500" />
                ) : themePref === "dark" ? (
                  <Moon className="h-3.5 w-3.5 text-indigo-400" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
                )}
              </button>
            </div>
          </div>
          <nav className="mt-2 flex flex-wrap gap-1">
            {[
              { id: "accounts", label: "账号", icon: Users },
              { id: "team_pull", label: "拉号", icon: UserPlus },
              { id: "monitor", label: "监控", icon: HeartPulse },
              { id: "pipeline", label: "流水线", icon: Workflow },
              { id: "tasks", label: "日志", icon: Activity, badge: runningCount },
              { id: "settings", label: "设置", icon: Settings },
            ].map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => navigateTab(item.id as NavTab)}
                  className={`flex items-center gap-1 rounded-xl px-2.5 py-1 text-[11px] font-medium ${
                    active ? "bg-indigo-600 text-white" : "bg-slate-100/80 text-slate-600"
                  }`}
                >
                  <Icon className="h-3 w-3" />
                  {item.label}
                  {item.badge ? <span className="font-mono text-[10px]">({item.badge})</span> : null}
                </button>
              );
            })}
          </nav>
        </header>
      </div>

      {/* Spatial Desktop Frame: Floating Left Glass Sidebar + Fluid Main Stage */}
      <div className="relative z-10 mx-auto flex max-w-[1780px] items-start gap-3.5 px-3 py-3">
        <SpatialSidebar
          activeTab={tab}
          activeFilters={activeAccountFilters}
          onSelectTab={navigateTab}
          runningCount={runningCount}
          sseConnected={sseConnected}
          stats={sidebarStats}
          theme={themePref}
          onSetTheme={setThemePref}
          fxEnabled={fxEnabled}
          onToggleFx={() => setFxEnabled((v) => !v)}
          onOpenPalette={() => setPaletteOpen(true)}
          onQuickSmartFilter={handleQuickSmartFilter}
        />

        <main className="min-w-0 flex-1 space-y-3">
          {/* Global Running Tasks BorderBeam Strip */}
          {activeRunningTasks.length > 0 && (
            <div className="border-beam-shell">
              <div className="flex flex-wrap items-center gap-2.5 rounded-[14px] bg-white/95 px-3.5 py-1.5 text-xs">
                {activeRunningTasks.slice(0, 3).map((t) => {
                  const done = (t.succeeded || 0) + (t.failed || 0) + (t.cancelled || 0);
                  const pct = t.total > 0 ? Math.round((done / t.total) * 100) : 0;
                  return (
                    <div
                      key={t.task_id}
                      className="flex items-center gap-2 rounded-xl border border-indigo-200/80 bg-white px-2.5 py-1 shadow-2xs"
                    >
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-600 shrink-0" />
                      <span className="font-semibold text-slate-800">{getTaskKindLabel(t.kind, "short")}</span>
                      <div className="h-1.5 w-20 overflow-hidden rounded-full bg-slate-200">
                        <div
                          className="progress-shimmer h-full rounded-full transition-all"
                          style={{ width: `${Math.max(6, pct)}%` }}
                        />
                      </div>
                      <span className="font-mono text-[11px] text-slate-600">
                        {done}/{t.total}
                      </span>
                      <span className="text-[11px] text-emerald-700">✓{t.succeeded}</span>
                      {t.failed > 0 && <span className="text-[11px] text-rose-600">✗{t.failed}</span>}
                      <button
                        onClick={() => openTaskDetail(t.task_id, t.kind)}
                        className="rounded-md bg-indigo-50 px-1.5 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
                      >
                        查看
                      </button>
                      <button
                        onClick={() => cancelTask(t.task_id)}
                        title="停止任务"
                        className="inline-flex items-center gap-0.5 rounded-md border border-rose-200 bg-rose-50 px-1.5 py-0.5 text-[11px] font-medium text-rose-600 hover:bg-rose-100"
                      >
                        <Square className="h-2.5 w-2.5 fill-current" /> 停止
                      </button>
                    </div>
                  );
                })}
                {activeRunningTasks.length > 3 && (
                  <button
                    onClick={() => navigateTab("tasks")}
                    className="text-[11px] font-medium text-indigo-700 hover:underline"
                  >
                    + 还有 {activeRunningTasks.length - 3} 个运行中任务…
                  </button>
                )}
              </div>
            </div>
          )}

          {/* Global Interactive Verification Code Banner */}
          {pendingCodes.length > 0 && (
            <div className="rounded-2xl border border-teal-200 bg-teal-50/95 px-4 py-2.5 backdrop-blur-md">
              <div className="space-y-2">
                {pendingCodes.map((item) => (
                  <div key={item.task_id} className="flex flex-wrap items-center justify-between gap-3 text-xs">
                    <div className="flex items-center gap-2 text-teal-900">
                      <KeyRound className="h-4 w-4 text-teal-600 shrink-0" />
                      <span className="font-semibold">等待换绑验证码</span>
                      <span>
                        账号{" "}
                        <code className="rounded bg-white px-1.5 py-0.5 font-mono">
                          {maskEmail(item.email, hideEmail)}
                        </code>{" "}
                        → 新邮箱{" "}
                        <code className="rounded bg-white px-1.5 py-0.5 font-mono">
                          {maskEmail(item.target_email, hideEmail)}
                        </code>
                      </span>
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        value={codeInputs[item.task_id] || ""}
                        onChange={(e) =>
                          setCodeInputs((prev) => ({
                            ...prev,
                            [item.task_id]: e.target.value.replace(/\D+/g, "").slice(0, 8),
                          }))
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Enter") submitRebindCode(item.task_id);
                        }}
                        placeholder="输入 6 位验证码"
                        className="w-36 rounded-lg border border-teal-300 bg-white px-3 py-1 font-mono text-xs tracking-widest outline-none focus:border-teal-600"
                      />
                      <button
                        onClick={() => submitRebindCode(item.task_id)}
                        className="rounded-lg bg-teal-600 px-3 py-1 font-medium text-white hover:bg-teal-700"
                      >
                        提交验证码
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Keep-Alive Team Pull Page (preserves card state & running full-pull logs across tabs) */}
          {teamPullMounted && (
            <div className={tab === "team_pull" ? "animate-page-enter" : "hidden"}>
              <Suspense fallback={<PageSkeleton />}>
                <LazyTeamPullPage
                  tasks={tasks}
                  isPageVisible={tab === "team_pull"}
                  onRefreshTasks={loadTasks}
                  onInspectAccount={setInspectEmail}
                  onDataChanged={handleBumpRefresh}
                  onToast={showToast}
                />
              </Suspense>
            </div>
          )}

          {/* Animated Fluid Page Stage */}
          {tab !== "team_pull" && (
          <div key={tab} className="animate-page-enter">
            <Suspense fallback={<PageSkeleton />}>
              {tab === "accounts" && (
                <LazyAccountsPage
                  refreshSignal={refreshSignal}
                  selectedEmails={selectedEmails}
                  externalFilterRequest={externalFilterReq}
                  onChangeSelected={setSelectedEmails}
                  onVisibleEmailsChange={setVisibleEmails}
                  onStatsChange={setSidebarStats}
                  onActiveFiltersChange={setActiveAccountFilters}
                  onDockVisibleChange={setBatchDockVisible}
                  onInspectAccount={setInspectEmail}
                  onOpenImport={handleOpenImport}
                  onOpenExport={handleOpenExport}
                  onRunTask={runTask}
                  onGoPipeline={handleGoPipeline}
                  onToast={showToast}
                />
              )}
              {tab === "monitor" && (
                <LazyMonitorPage
                  refreshSignal={refreshSignal}
                  onInspectAccount={setInspectEmail}
                  onOpenTask={openTaskDetail}
                  onRunTask={runTask}
                  onToast={showToast}
                />
              )}
              {tab === "pipeline" && (
                <LazyPipelinePage
                  selectedEmails={selectedEmails}
                  onChangeSelected={setSelectedEmails}
                  tasks={tasks}
                  focusTaskRequest={focusTaskReq}
                  onRunTask={runTask}
                  onCancelTask={cancelTask}
                  onRetryFailed={retryFailedTask}
                  onGoAccounts={handleGoAccounts}
                  onToast={showToast}
                />
              )}
              {tab === "tasks" && (
                <LazyTasksLogsPage
                  tasks={tasks}
                  focusTaskRequest={focusTaskReq}
                  onRefreshTasks={loadTasks}
                  onCancelTask={cancelTask}
                  onRetryFailed={retryFailedTask}
                  onInspectAccount={setInspectEmail}
                  onToast={showToast}
                />
              )}
              {tab === "settings" && (
                <LazySettingsPage
                  onMigrated={handleBumpRefresh}
                  onSettingsSaved={handleSettingsSaved}
                  onDirtyChange={setSettingsDirtyCount}
                  onRegisterSaveHandler={handleRegisterSettingsSave}
                  onToast={showToast}
                />
              )}
            </Suspense>
          </div>
          )}
        </main>
      </div>

      {inspectEmail !== null && (
        <Suspense fallback={null}>
          <LazyAccountDetailDrawer
            email={inspectEmail}
            emailList={visibleEmails}
            refreshSignal={refreshSignal}
            onNavigateEmail={setInspectEmail}
            onClose={() => setInspectEmail(null)}
            onRunTask={runTask}
            onToast={showToast}
          />
        </Suspense>
      )}

      {modalMode !== null && (
        <Suspense fallback={null}>
          <LazyImportExportModal
            mode={modalMode}
            selectedEmails={selectedEmails}
            onClose={() => setModalMode(null)}
            onImported={handleBumpRefresh}
            onToast={showToast}
          />
        </Suspense>
      )}

      {paletteOpen && (
        <Suspense fallback={null}>
          <LazyCommandPalette
            open={paletteOpen}
            theme={themePref}
            onClose={() => setPaletteOpen(false)}
            onNavigateTab={navigateTab}
            onInspectAccount={(email) => setInspectEmail(email)}
            onSetTheme={setThemePref}
            onOpenImport={handleOpenImport}
            onOpenExport={handleOpenExport}
          />
        </Suspense>
      )}

      {/* Unsaved Settings Leave Guard Modal */}
      {pendingLeaveAction !== null && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-xs"
          onClick={() => !savingBeforeLeave && setPendingLeaveAction(null)}
        >
          <div
            role="dialog"
            aria-modal="true"
            className="animate-modal-in w-full max-w-md overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-amber-700">
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-500" />
                <span>系统设置尚有未保存更改</span>
              </div>
              <button
                type="button"
                disabled={savingBeforeLeave}
                onClick={() => setPendingLeaveAction(null)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 disabled:opacity-40"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="p-5 text-xs leading-relaxed text-slate-600">
              当前有 <b className="font-mono text-slate-900">{settingsDirtyCount}</b>{" "}
              项配置修改尚未保存到 SQLite。直接离开当前页面将会丢失这些更改。
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3 text-xs">
              <button
                type="button"
                disabled={savingBeforeLeave}
                onClick={() => setPendingLeaveAction(null)}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-40"
              >
                留在此页
              </button>
              <button
                type="button"
                disabled={savingBeforeLeave}
                onClick={handleDiscardAndLeave}
                className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-40"
              >
                丢弃并切换
              </button>
              <button
                type="button"
                disabled={savingBeforeLeave}
                onClick={() => void handleSaveAndLeave()}
                className="rounded-lg bg-indigo-600 px-3.5 py-1.5 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {savingBeforeLeave ? "保存中…" : "保存并切换"}
              </button>
            </div>
          </div>
        </div>
      )}

      <ToastStack
        toasts={toasts}
        liftBottom={tab === "accounts" && batchDockVisible}
        onDismiss={dismiss}
        onPause={pauseToast}
        onResume={resumeToast}
      />
    </div>
  );
}
export default App;
