import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  ExternalLink,
  Gauge,
  HeartPulse,
  Play,
  RefreshCw,
  Save,
  Search,
  ShieldCheck,
  Timer,
  XCircle,
} from "lucide-react";
import { api, isAbortError } from "../api/client";
import { maskEmail, usePrivacyMask } from "../store/privacyStore";
import type {
  BusinessMonitorConfig,
  BusinessMonitorDashboard,
  BusinessMonitorItem,
  TaskRecord,
} from "../types";

interface Props {
  refreshSignal: number;
  onInspectAccount: (email: string) => void;
  onOpenTask: (taskId: string, kind?: string) => void;
  onRunTask: (
    kind: string,
    emails: string[],
    config?: Record<string, unknown>,
  ) => Promise<TaskRecord | null | void> | void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

type FilterMode = "all" | "available" | "low_quota" | "limited" | "expired_or_dead" | "expiring_soon";

const ACCOUNT_TYPE_OPTIONS = [
  { id: "plus", label: "Plus" },
  { id: "team", label: "Team" },
  { id: "pro", label: "Pro" },
  { id: "free", label: "Free" },
] as const;

function formatCountdown(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s <= 0) return "已到点";
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (d > 0) return `${d}天 ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${sec}s`;
  return `${sec}s`;
}

function formatShortIso(iso: string): string {
  if (!iso) return "—";
  return iso.replace("T", " ").slice(5, 16);
}

function toggleListItem(list: string[], value: string): string[] {
  const exists = list.includes(value);
  return exists ? list.filter((x) => x !== value) : [...list, value];
}

export function MonitorPage({ refreshSignal, onInspectAccount, onOpenTask, onRunTask, onToast }: Props) {
  const hideEmail = usePrivacyMask();
  const [dashboard, setDashboard] = useState<BusinessMonitorDashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [groupFilter, setGroupFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [filterMode, setFilterMode] = useState<FilterMode>("all");
  const [search, setSearch] = useState("");
  const [draftConfig, setDraftConfig] = useState<BusinessMonitorConfig | null>(null);
  const [configDirty, setConfigDirty] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [runningKind, setRunningKind] = useState<"" | "quota" | "liveness">("");
  const [nowEpoch, setNowEpoch] = useState(() => Math.floor(Date.now() / 1000));

  const abortRef = useRef<AbortController | null>(null);
  const configDirtyRef = useRef(false);
  configDirtyRef.current = configDirty;

  // 1-second local ticker for smooth rate-limit reset countdowns (zero network cost)
  useEffect(() => {
    const t = window.setInterval(() => {
      if (!document.hidden) setNowEpoch(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => window.clearInterval(t);
  }, []);

  const loadDashboard = useCallback(
    (opts?: { silent?: boolean }) => {
      abortRef.current?.abort();
      const ac = new AbortController();
      abortRef.current = ac;
      if (!opts?.silent) setLoading((prev) => (dashboard ? prev : true));
      api
        .getMonitorDashboard(
          {
            group: groupFilter || undefined,
            account_type: typeFilter || undefined,
            filter_mode: filterMode,
            search: search.trim() || undefined,
            limit: 300,
          },
          ac.signal,
        )
        .then((data) => {
          if (ac.signal.aborted) return;
          setDashboard(data);
          if (!configDirtyRef.current) {
            setDraftConfig(data.config);
          }
        })
        .catch((e) => {
          if (!isAbortError(e) && !opts?.silent) {
            onToast(`加载业务监控失败: ${String(e)}`, "err");
          }
        })
        .finally(() => {
          if (!ac.signal.aborted) setLoading(false);
        });
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [groupFilter, typeFilter, filterMode, search],
  );

  useEffect(() => {
    loadDashboard();
    return () => abortRef.current?.abort();
  }, [loadDashboard, refreshSignal]);

  const updateQuotaDraft = (patch: Partial<BusinessMonitorConfig["quota"]>) => {
    setDraftConfig((prev) => (prev ? { ...prev, quota: { ...prev.quota, ...patch } } : prev));
    setConfigDirty(true);
  };

  const updateLivenessDraft = (patch: Partial<BusinessMonitorConfig["liveness"]>) => {
    setDraftConfig((prev) => (prev ? { ...prev, liveness: { ...prev.liveness, ...patch } } : prev));
    setConfigDirty(true);
  };

  const handleSaveConfig = async () => {
    if (!draftConfig || savingConfig) return;
    setSavingConfig(true);
    try {
      const res = await api.updateMonitorConfig(draftConfig);
      setDraftConfig(res.config);
      setConfigDirty(false);
      onToast("已保存业务监控巡检配置");
      loadDashboard({ silent: true });
    } catch (e) {
      onToast(`保存配置失败: ${String(e)}`, "err");
    } finally {
      setSavingConfig(false);
    }
  };

  const handleTriggerScan = async (kind: "quota" | "liveness", smartResetOnly = false) => {
    setRunningKind(kind);
    try {
      const res = await api.triggerMonitorScan(kind, { smart_reset_only_due: smartResetOnly });
      onToast(res.message || (res.triggered ? "已提交巡检任务" : "当前无需巡检"));
      if (res.triggered && res.task_id) {
        loadDashboard({ silent: true });
      }
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setRunningKind("");
    }
  };

  const handleRunFiltered = (taskKind: "quota_check" | "liveness") => {
    const emails = (dashboard?.items || []).map((it) => it.email);
    if (emails.length === 0) {
      onToast("当前筛选列表中没有可执行的账号", "err");
      return;
    }
    void onRunTask(taskKind, emails, {
      auto_relogin: false,
      auto_delete_deactivated: false,
      use_rt_refresh: true,
    });
  };

  const liveSum = dashboard?.liveness_summary;
  const quotaSum = dashboard?.quota_summary;
  const groups = dashboard?.groups || [];
  const items = dashboard?.items || [];
  const monitorStatus = dashboard?.status;

  const nearestResetSec = useMemo(() => {
    const ra = quotaSum?.next_reset_at || 0;
    if (ra <= 0) return 0;
    return Math.max(0, ra - nowEpoch);
  }, [quotaSum?.next_reset_at, nowEpoch]);

  const livenessBadge = (st: string) => {
    if (st === "available") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">
          <CheckCircle2 className="h-3 w-3" /> 可用
        </span>
      );
    }
    if (st === "deactivated") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[10px] font-medium text-rose-700">
          <XCircle className="h-3 w-3" /> 已停用
        </span>
      );
    }
    if (st === "session_expired" || st === "expired_or_invalid") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-700">
          <Clock className="h-3 w-3" /> 会话过期
        </span>
      );
    }
    if (!st) {
      return <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-500">未测活</span>;
    }
    return <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-600">{st}</span>;
  };

  const renderQuotaBar = (it: BusinessMonitorItem) => {
    if (it.quota_bucket === "unchecked") {
      return <span className="text-[11px] text-slate-400">未查询额度</span>;
    }
    const pct = it.min_remaining_pct ?? (it.limit_reached ? 0 : 100);
    const barColor =
      it.quota_bucket === "limited"
        ? "bg-rose-500"
        : it.quota_bucket === "low"
          ? "bg-amber-500"
          : it.quota_bucket === "medium"
            ? "bg-sky-500"
            : "bg-emerald-500";
    const resetRem = it.reset_at > 0 ? Math.max(0, it.reset_at - nowEpoch) : 0;

    return (
      <div className="space-y-1 min-w-[170px]">
        <div className="flex items-center justify-between gap-2 text-[10px]">
          <span className="font-mono text-slate-700 truncate" title={it.quota_summary}>
            {it.quota_summary || `${pct}%`}
          </span>
          {it.limit_reached && it.reset_at > 0 && (
            <span
              className={`shrink-0 rounded px-1 py-0.5 font-mono text-[9px] font-semibold ${
                resetRem <= 0 ? "bg-emerald-100 text-emerald-700" : "bg-rose-100 text-rose-700"
              }`}
            >
              {resetRem <= 0 ? "待复检" : `${formatCountdown(resetRem)}后恢复`}
            </span>
          )}
        </div>
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
          <div className={`h-full rounded-full transition-all ${barColor}`} style={{ width: `${Math.max(2, pct)}%` }} />
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Header bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white px-5 py-3.5 shadow-2xs">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-500 to-teal-600 text-white shadow-xs">
            <HeartPulse className="h-4.5 w-4.5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-bold text-slate-900">业务监控看板（额度 &amp; 账号测活）</h1>
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700 ring-1 ring-emerald-200">
                <ShieldCheck className="h-3 w-3" /> 只读模式 · 不自动改组/不删号
              </span>
            </div>
            <p className="text-[11px] text-slate-500">
              低频安全巡检 + 限流 `reset_at` 智能回血复检 · 随时掌握账号存活率、剩余额度分布与到期倒计时
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => loadDashboard()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} /> 刷新看板
          </button>
        </div>
      </div>

      {/* 4 KPI Summary Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-medium">账号存活率</span>
            <Activity className="h-4 w-4 text-emerald-600" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-2xl font-bold text-slate-900">
              {liveSum ? `${liveSum.alive_rate_pct}%` : "—"}
            </span>
            <span className="text-[11px] text-slate-500">
              可用 <b className="text-emerald-700">{liveSum?.available ?? 0}</b> / 已测 {liveSum?.checked ?? 0}
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
            <div
              className="h-full rounded-full bg-emerald-500 transition-all"
              style={{ width: `${liveSum?.alive_rate_pct ?? 0}%` }}
            />
          </div>
          <div className="flex flex-wrap gap-x-3 text-[11px] text-slate-500">
            <span>总计 {liveSum?.total ?? 0}</span>
            <span className="text-amber-600">过期 {liveSum?.session_expired ?? 0}</span>
            <span className="text-rose-600">停用 {liveSum?.deactivated ?? 0}</span>
            <span>未测 {liveSum?.unchecked ?? 0}</span>
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-medium">额度余量分布</span>
            <Gauge className="h-4 w-4 text-indigo-600" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-2xl font-bold text-emerald-700">{quotaSum?.healthy ?? 0}</span>
            <span className="text-[11px] text-slate-500">满血可用 (&ge;50%)</span>
          </div>
          <div className="grid grid-cols-3 gap-1.5 text-center font-mono text-[11px]">
            <button
              type="button"
              onClick={() => setFilterMode("available")}
              className="rounded-lg bg-sky-50 py-1 text-sky-700 hover:bg-sky-100"
            >
              中等 {quotaSum?.medium ?? 0}
            </button>
            <button
              type="button"
              onClick={() => setFilterMode("low_quota")}
              className="rounded-lg bg-amber-50 py-1 text-amber-700 hover:bg-amber-100"
            >
              &lt;{quotaSum?.low_threshold_pct ?? 20}% {quotaSum?.low ?? 0}
            </button>
            <button
              type="button"
              onClick={() => setFilterMode("limited")}
              className="rounded-lg bg-rose-50 py-1 text-rose-700 hover:bg-rose-100"
            >
              限流 {quotaSum?.limited ?? 0}
            </button>
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-medium">限流恢复倒计时</span>
            <Timer className="h-4 w-4 text-rose-500" />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-2xl font-bold text-slate-900">
              {quotaSum?.limited
                ? quotaSum.reset_due_count > 0
                  ? `${quotaSum.reset_due_count} 个待复检`
                  : nearestResetSec > 0
                    ? formatCountdown(nearestResetSec)
                    : `${quotaSum.limited} 个限流`
                : "无限流"}
            </span>
          </div>
          <div className="flex items-center justify-between text-[11px] text-slate-500">
            <span>
              限流中 <b className="font-mono text-rose-600">{quotaSum?.limited ?? 0}</b> · 已到点{" "}
              <b className="font-mono text-emerald-700">{quotaSum?.reset_due_count ?? 0}</b>
            </span>
            {(quotaSum?.reset_due_count ?? 0) > 0 && (
              <button
                type="button"
                disabled={runningKind !== ""}
                onClick={() => void handleTriggerScan("quota", true)}
                className="rounded-md bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700 hover:bg-emerald-100"
              >
                复检回血
              </button>
            )}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-medium">套餐临期 &amp; 凭据健康</span>
            <CalendarClock className="h-4 w-4 text-amber-500" />
          </div>
          <div className="flex items-baseline gap-2">
            <span
              className={`font-mono text-2xl font-bold ${(liveSum?.expiring_7d ?? 0) > 0 ? "text-amber-600" : "text-slate-900"}`}
            >
              {liveSum?.expiring_7d ?? 0}
            </span>
            <span className="text-[11px] text-slate-500">7 天内即将到期</span>
          </div>
          <div className="flex items-center justify-between text-[11px] text-slate-500">
            <span>
              含 RT 账号：<b className="font-mono text-slate-800">{liveSum?.with_rt ?? 0}</b>
            </span>
            {(liveSum?.expiring_7d ?? 0) > 0 && (
              <button
                type="button"
                onClick={() => setFilterMode("expiring_soon")}
                className="text-amber-700 hover:underline font-medium"
              >
                查看临期号
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Scheduled Read-Only Scan Config Cards */}
      {draftConfig && (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {/* Quota Monitor Schedule Card */}
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Gauge className="h-4 w-4 text-indigo-600" />
                <span className="font-semibold text-slate-900">定时额度监控</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                    monitorStatus?.quota.enabled
                      ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                      : "bg-slate-100 text-slate-500"
                  }`}
                >
                  {monitorStatus?.quota.enabled ? "运行中" : "未开启"}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={runningKind !== ""}
                  onClick={() => void handleTriggerScan("quota", false)}
                  className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
                >
                  <Play className="h-3 w-3" /> {runningKind === "quota" ? "提交中…" : "立即巡检"}
                </button>
                <button
                  type="button"
                  disabled={savingConfig || !configDirty}
                  onClick={() => void handleSaveConfig()}
                  className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-40"
                >
                  <Save className="h-3 w-3" /> {savingConfig ? "保存中…" : "保存"}
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-4">
              <label className="inline-flex items-center gap-1.5 cursor-pointer text-slate-700">
                <input
                  type="checkbox"
                  checked={draftConfig.quota.enabled}
                  onChange={(e) => updateQuotaDraft({ enabled: e.target.checked })}
                  className="rounded border-slate-300"
                />
                启用后台低频额度巡检
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer text-slate-700">
                <input
                  type="checkbox"
                  checked={draftConfig.quota.smart_reset_recheck}
                  onChange={(e) => updateQuotaDraft({ smart_reset_recheck: e.target.checked })}
                  className="rounded border-slate-300"
                />
                限流号跳过冷却期，到 `reset_at` 自动复检
              </label>
            </div>

            <div className="grid grid-cols-3 gap-2.5">
              <div>
                <label className="mb-1 block text-[11px] text-slate-500">巡检间隔 (分钟)</label>
                <input
                  type="number"
                  min={10}
                  max={1440}
                  value={draftConfig.quota.interval_minutes}
                  onChange={(e) =>
                    updateQuotaDraft({ interval_minutes: Math.max(10, Math.min(1440, Number(e.target.value) || 60)) })
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1 font-mono outline-none focus:border-indigo-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-500">低余量预警 (%)</label>
                <input
                  type="number"
                  min={5}
                  max={50}
                  value={draftConfig.quota.low_threshold_pct}
                  onChange={(e) =>
                    updateQuotaDraft({ low_threshold_pct: Math.max(5, Math.min(50, Number(e.target.value) || 20)) })
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1 font-mono outline-none focus:border-indigo-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-500">并发数 (1~6)</label>
                <input
                  type="number"
                  min={1}
                  max={6}
                  value={draftConfig.quota.concurrency}
                  onChange={(e) =>
                    updateQuotaDraft({ concurrency: Math.max(1, Math.min(6, Number(e.target.value) || 3)) })
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1 font-mono outline-none focus:border-indigo-500"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] text-slate-500">账号类型：</span>
                {ACCOUNT_TYPE_OPTIONS.map((opt) => {
                  const active = draftConfig.quota.account_types.includes(opt.id);
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() =>
                        updateQuotaDraft({ account_types: toggleListItem(draftConfig.quota.account_types, opt.id) })
                      }
                      className={`rounded-md px-2 py-0.5 text-[11px] font-medium transition ${
                        active ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
                <span className="text-[10px] text-slate-400">（不选=全部类型）</span>
              </div>

              {groups.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-slate-500">目标分组：</span>
                  {groups.slice(0, 12).map((g) => {
                    const active = draftConfig.quota.groups.includes(g.group);
                    return (
                      <button
                        key={g.group}
                        type="button"
                        onClick={() => updateQuotaDraft({ groups: toggleListItem(draftConfig.quota.groups, g.group) })}
                        className={`rounded-md px-2 py-0.5 text-[10px] font-medium transition ${
                          active
                            ? "bg-indigo-100 text-indigo-800 ring-1 ring-indigo-300"
                            : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                        }`}
                      >
                        {g.group} ({g.total})
                      </button>
                    );
                  })}
                  {draftConfig.quota.groups.length === 0 && (
                    <span className="text-[10px] text-slate-400">全部未停用分组</span>
                  )}
                </div>
              )}
            </div>

            {monitorStatus?.quota && (
              <div className="rounded-xl bg-slate-50 px-3 py-2 text-[11px] text-slate-600 space-y-0.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    下次巡检：<b className="font-mono">{formatShortIso(monitorStatus.quota.next_run_at)}</b>
                  </span>
                  {monitorStatus.quota.last_task_id && (
                    <button
                      type="button"
                      onClick={() => onOpenTask(monitorStatus.quota.last_task_id, "quota_check")}
                      className="inline-flex items-center gap-1 font-mono text-indigo-600 hover:underline"
                    >
                      {monitorStatus.quota.last_task_id} <ExternalLink className="h-3 w-3" />
                    </button>
                  )}
                </div>
                {monitorStatus.quota.last_summary && (
                  <div className="text-slate-500 truncate" title={monitorStatus.quota.last_summary}>
                    最近（{formatShortIso(monitorStatus.quota.last_run_at)}）：{monitorStatus.quota.last_summary}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Liveness Monitor Schedule Card */}
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Activity className="h-4 w-4 text-emerald-600" />
                <span className="font-semibold text-slate-900">定时只读测活巡检</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                    monitorStatus?.liveness.enabled
                      ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                      : "bg-slate-100 text-slate-500"
                  }`}
                >
                  {monitorStatus?.liveness.enabled ? "运行中" : "未开启"}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={runningKind !== ""}
                  onClick={() => void handleTriggerScan("liveness", false)}
                  className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-100 disabled:opacity-50"
                >
                  <Play className="h-3 w-3" /> {runningKind === "liveness" ? "提交中…" : "立即测活"}
                </button>
                <button
                  type="button"
                  disabled={savingConfig || !configDirty}
                  onClick={() => void handleSaveConfig()}
                  className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-40"
                >
                  <Save className="h-3 w-3" /> {savingConfig ? "保存中…" : "保存"}
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-4">
              <label className="inline-flex items-center gap-1.5 cursor-pointer text-slate-700">
                <input
                  type="checkbox"
                  checked={draftConfig.liveness.enabled}
                  onChange={(e) => updateLivenessDraft({ enabled: e.target.checked })}
                  className="rounded border-slate-300"
                />
                启用后台只读测活（不触发账密重登 / 不自动删号）
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer text-slate-700">
                <input
                  type="checkbox"
                  checked={draftConfig.liveness.only_with_session}
                  onChange={(e) => updateLivenessDraft({ only_with_session: e.target.checked })}
                  className="rounded border-slate-300"
                />
                仅扫描有 Session / RT 账号
              </label>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label className="mb-1 block text-[11px] text-slate-500">巡检周期 (小时)</label>
                <input
                  type="number"
                  min={1}
                  max={168}
                  value={draftConfig.liveness.interval_hours}
                  onChange={(e) =>
                    updateLivenessDraft({ interval_hours: Math.max(1, Math.min(168, Number(e.target.value) || 12)) })
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1 font-mono outline-none focus:border-emerald-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-slate-500">并发数 (1~8)</label>
                <input
                  type="number"
                  min={1}
                  max={8}
                  value={draftConfig.liveness.concurrency}
                  onChange={(e) =>
                    updateLivenessDraft({ concurrency: Math.max(1, Math.min(8, Number(e.target.value) || 4)) })
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1 font-mono outline-none focus:border-emerald-500"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] text-slate-500">账号类型：</span>
                {ACCOUNT_TYPE_OPTIONS.map((opt) => {
                  const active = draftConfig.liveness.account_types.includes(opt.id);
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() =>
                        updateLivenessDraft({
                          account_types: toggleListItem(draftConfig.liveness.account_types, opt.id),
                        })
                      }
                      className={`rounded-md px-2 py-0.5 text-[11px] font-medium transition ${
                        active ? "bg-emerald-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
                <span className="text-[10px] text-slate-400">（不选=全部类型）</span>
              </div>

              {groups.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-slate-500">目标分组：</span>
                  {groups.slice(0, 12).map((g) => {
                    const active = draftConfig.liveness.groups.includes(g.group);
                    return (
                      <button
                        key={g.group}
                        type="button"
                        onClick={() =>
                          updateLivenessDraft({ groups: toggleListItem(draftConfig.liveness.groups, g.group) })
                        }
                        className={`rounded-md px-2 py-0.5 text-[10px] font-medium transition ${
                          active
                            ? "bg-emerald-100 text-emerald-800 ring-1 ring-emerald-300"
                            : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                        }`}
                      >
                        {g.group} ({g.total})
                      </button>
                    );
                  })}
                  {draftConfig.liveness.groups.length === 0 && (
                    <span className="text-[10px] text-slate-400">全部已托管分组</span>
                  )}
                </div>
              )}
            </div>

            {monitorStatus?.liveness && (
              <div className="rounded-xl bg-slate-50 px-3 py-2 text-[11px] text-slate-600 space-y-0.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    下次巡检：<b className="font-mono">{formatShortIso(monitorStatus.liveness.next_run_at)}</b>
                  </span>
                  {monitorStatus.liveness.last_task_id && (
                    <button
                      type="button"
                      onClick={() => onOpenTask(monitorStatus.liveness.last_task_id, "liveness")}
                      className="inline-flex items-center gap-1 font-mono text-emerald-700 hover:underline"
                    >
                      {monitorStatus.liveness.last_task_id} <ExternalLink className="h-3 w-3" />
                    </button>
                  )}
                </div>
                {monitorStatus.liveness.last_summary && (
                  <div className="text-slate-500 truncate" title={monitorStatus.liveness.last_summary}>
                    最近（{formatShortIso(monitorStatus.liveness.last_run_at)}）：{monitorStatus.liveness.last_summary}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Detail Table */}
      <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xs">
        <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 bg-slate-50/70 px-4 py-2.5 text-xs">
          <div className="inline-flex flex-wrap rounded-lg border border-slate-200 bg-white p-0.5 text-[11px]">
            {(
              [
                { id: "all", label: "全部" },
                { id: "available", label: "可用有余量" },
                { id: "low_quota", label: "低余量预警" },
                { id: "limited", label: "已限流" },
                { id: "expired_or_dead", label: "过期/停用" },
                { id: "expiring_soon", label: "7天临期" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setFilterMode(tab.id)}
                className={`rounded-md px-2 py-0.5 font-medium transition ${
                  filterMode === tab.id ? "bg-indigo-600 text-white" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <select
            value={groupFilter}
            onChange={(e) => setGroupFilter(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-700 outline-none"
          >
            <option value="">全部分组</option>
            {groups.map((g) => (
              <option key={g.group} value={g.group}>
                {g.group} ({g.total})
              </option>
            ))}
          </select>

          <select
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-700 outline-none"
          >
            <option value="">全部类型</option>
            {ACCOUNT_TYPE_OPTIONS.map((t) => (
              <option key={t.id} value={t.id}>
                {t.label}
              </option>
            ))}
          </select>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-400" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜邮箱/状态…"
              className="w-36 rounded-lg border border-slate-200 bg-white py-1 pl-6 pr-2 text-[11px] outline-none focus:border-indigo-500"
            />
          </div>

          <div className="ml-auto flex items-center gap-1.5">
            <span className="font-mono text-[11px] text-slate-500">
              {items.length} / {dashboard?.total_filtered ?? items.length}
            </span>
            <button
              type="button"
              onClick={() => handleRunFiltered("quota_check")}
              className="rounded-lg border border-indigo-200 bg-indigo-50 px-2 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
            >
              对当前列表查额度
            </button>
            <button
              type="button"
              onClick={() => handleRunFiltered("liveness")}
              className="rounded-lg border border-emerald-200 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-100"
            >
              对当前列表测活
            </button>
          </div>
        </div>

        <div className="max-h-[460px] overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 bg-slate-50 text-[11px] text-slate-500 border-b border-slate-200">
              <tr>
                <th className="px-4 py-2 font-medium">账号</th>
                <th className="px-2 py-2 font-medium">分组 / 类型</th>
                <th className="px-2 py-2 font-medium">存活状态</th>
                <th className="px-3 py-2 font-medium">剩余额度 &amp; 限流恢复</th>
                <th className="px-2 py-2 font-medium">套餐到期</th>
                <th className="px-3 py-2 font-medium text-right">最近额度检查</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((it) => (
                <tr key={it.email} className="hover:bg-indigo-50/35">
                  <td className="px-4 py-2 font-mono text-slate-800">
                    <button
                      type="button"
                      onClick={() => onInspectAccount(it.email)}
                      className="text-left hover:text-indigo-600 hover:underline"
                      title="查看账号详情"
                    >
                      {maskEmail(it.email, hideEmail)}
                    </button>
                    {it.has_rt && (
                      <span className="ml-1.5 rounded bg-violet-50 px-1 py-0.5 text-[9px] font-semibold text-violet-700">
                        RT
                      </span>
                    )}
                  </td>
                  <td className="px-2 py-2">
                    <div className="flex items-center gap-1.5">
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">{it.group}</span>
                      <span className="uppercase font-mono text-[10px] font-semibold text-indigo-700">
                        {it.account_type}
                      </span>
                    </div>
                  </td>
                  <td className="px-2 py-2">{livenessBadge(it.liveness_status)}</td>
                  <td className="px-3 py-2">{renderQuotaBar(it)}</td>
                  <td className="px-2 py-2 font-mono text-[11px]">
                    {it.plan_expires_at ? (
                      <span
                        className={
                          it.expiring_soon
                            ? "inline-flex items-center gap-1 font-semibold text-amber-700"
                            : "text-slate-600"
                        }
                      >
                        {it.expiring_soon && <AlertTriangle className="h-3 w-3" />}
                        {it.plan_expires_at.slice(0, 10)}
                      </span>
                    ) : (
                      <span className="text-slate-400">—</span>
                    )}
                  </td>
                  <td className="px-3 py-2 text-right font-mono text-[10px] text-slate-400">
                    {formatShortIso(it.quota_checked_at)}
                  </td>
                </tr>
              ))}
              {items.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-10 text-center text-xs text-slate-400">
                    {loading ? "加载业务监控数据中…" : "当前筛选条件下暂无账号记录"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
