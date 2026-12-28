import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownToLine,
  Ban,
  CheckCircle2,
  Clock,
  Copy,
  Download,
  FileWarning,
  Filter,
  Loader2,
  Pause,
  RefreshCw,
  RotateCcw,
  Terminal,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { api, isAbortError } from "../api/client";
import { ConfirmDialog } from "../components/ConfirmDialog";
import {
  clearEventLogs,
  clearEventLogsByTask,
  mergeOrderedLogs,
  subscribeTaskItemEvents,
  useEventLogs,
} from "../store/eventStore";
import { maskEmail, usePrivacyMask } from "../store/privacyStore";
import type { LogEvent, TaskRecord } from "../types";
import { copyToClipboard } from "../utils/clipboard";
import { getTaskKindLabel } from "../utils/taskLabels";

interface Props {
  tasks: TaskRecord[];
  focusTaskRequest?: { seq: number; taskId: string } | null;
  onRefreshTasks: () => void;
  onCancelTask: (taskId: string) => void;
  onRetryFailed: (taskId: string) => void;
  onInspectAccount?: (email: string) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

type TaskFilter = "all" | "running" | "failed";
type LogLevelFilter = "all" | "warn_error" | "error";

export function TasksLogsPage({
  tasks,
  focusTaskRequest,
  onRefreshTasks,
  onCancelTask,
  onRetryFailed,
  onInspectAccount,
  onToast,
}: Props) {
  const logs = useEventLogs();
  const hideEmail = usePrivacyMask();
  const [taskFilter, setTaskFilter] = useState<TaskFilter>("all");
  const [selectedTaskId, setSelectedTaskId] = useState<string>("");
  const [taskDetail, setTaskDetail] = useState<TaskRecord | null>(null);
  const [taskHistoryLogs, setTaskHistoryLogs] = useState<LogEvent[] | null>(null);
  const [failedItemsOnly, setFailedItemsOnly] = useState(false);
  const [logLevel, setLogLevel] = useState<LogLevelFilter>("all");
  const [focusedEmail, setFocusedEmail] = useState("");
  const [logFilter, setLogFilter] = useState("");
  const [exportingDiag, setExportingDiag] = useState(false);
  const [autoFollow, setAutoFollow] = useState(true);
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);
  const logContainerRef = useRef<HTMLDivElement | null>(null);
  const taskListRef = useRef<HTMLDivElement | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);
  const detailThrottleTimerRef = useRef<number | null>(null);
  const lastDetailTaskIdRef = useRef<string>("");
  const lastDetailFetchAtRef = useRef<number>(0);

  // Auto-select & scroll into view when navigated here from global task strip or Toast action
  useEffect(() => {
    const targetId = focusTaskRequest?.taskId;
    if (!targetId) return;
    setTaskFilter("all");
    setSelectedTaskId(targetId);
    const raf = window.requestAnimationFrame(() => {
      const container = taskListRef.current;
      if (!container) return;
      const nodes = container.querySelectorAll<HTMLElement>("[data-task-id]");
      for (const node of nodes) {
        if (node.dataset.taskId === targetId) {
          node.scrollIntoView({ block: "nearest", behavior: "smooth" });
          break;
        }
      }
    });
    return () => window.cancelAnimationFrame(raf);
  }, [focusTaskRequest]);

  const selectedTask = useMemo(
    () => (selectedTaskId ? tasks.find((t) => t.task_id === selectedTaskId) || null : null),
    [tasks, selectedTaskId],
  );

  // Narrow progress fingerprint for ONLY the currently selected task
  const selectedTaskFingerprint = useMemo(() => {
    if (!selectedTask) return "";
    const okCount = selectedTask.succeeded ?? selectedTask.ok_count ?? 0;
    const failCount = selectedTask.failed ?? selectedTask.fail_count ?? 0;
    const cancelCount = selectedTask.cancelled ?? selectedTask.cancel_count ?? 0;
    const doneCount = selectedTask.done_count ?? okCount + failCount + cancelCount;
    return `${selectedTask.status}|${doneCount}|${okCount}|${failCount}|${cancelCount}`;
  }, [selectedTask]);

  const selectedTaskTerminal =
    selectedTask !== null && selectedTask.status !== "running" && selectedTask.status !== "queued";

  // 1) Fetch persisted task logs ONLY once when selectedTaskId changes (subsequent live logs merge from useEventLogs)
  useEffect(() => {
    setFocusedEmail("");
    if (!selectedTaskId) {
      setTaskHistoryLogs(null);
      return;
    }
    const ac = new AbortController();
    api
      .getLogs({ task_id: selectedTaskId, limit: 1500 }, ac.signal)
      .then((r) => setTaskHistoryLogs(r.items))
      .catch((e) => {
        if (!isAbortError(e)) setTaskHistoryLogs([]);
      });
    return () => ac.abort();
  }, [selectedTaskId]);

  // 1b) Patch selected task detail items in real time when SSE task_item stage/status events arrive
  useEffect(() => {
    if (!selectedTaskId) return;
    return subscribeTaskItemEvents((evt) => {
      if (evt.task_id !== selectedTaskId) return;
      const targetLow = evt.email.toLowerCase();
      setTaskDetail((prev) => {
        if (!prev || prev.task_id !== selectedTaskId || !Array.isArray(prev.items)) return prev;
        let changed = false;
        const nextItems = prev.items.map((it) => {
          if (it.email.toLowerCase() !== targetLow) return it;
          changed = true;
          return {
            ...it,
            ...(evt.status !== undefined ? { status: evt.status } : {}),
            ...(evt.stage !== undefined ? { stage: evt.stage } : {}),
            ...(evt.message !== undefined ? { message: evt.message } : {}),
            ...(typeof evt.elapsed_ms === "number" ? { elapsed_ms: evt.elapsed_ms } : {}),
          };
        });
        return changed ? { ...prev, items: nextItems } : prev;
      });
    });
  }, [selectedTaskId]);

  // 2) Fetch task detail immediately on selection change, and 800ms-throttled when its own progress fingerprint changes
  useEffect(() => {
    if (detailThrottleTimerRef.current !== null) {
      window.clearTimeout(detailThrottleTimerRef.current);
      detailThrottleTimerRef.current = null;
    }
    if (!selectedTaskId) {
      detailAbortRef.current?.abort();
      lastDetailTaskIdRef.current = "";
      setTaskDetail(null);
      return;
    }

    const fetchDetail = () => {
      detailAbortRef.current?.abort();
      const ac = new AbortController();
      detailAbortRef.current = ac;
      lastDetailFetchAtRef.current = Date.now();
      api
        .getTask(selectedTaskId, ac.signal)
        .then((d) => {
          if (!ac.signal.aborted) setTaskDetail(d);
        })
        .catch(() => {});
    };

    const taskChanged = lastDetailTaskIdRef.current !== selectedTaskId;
    lastDetailTaskIdRef.current = selectedTaskId;
    const elapsed = Date.now() - lastDetailFetchAtRef.current;

    if (taskChanged || selectedTaskTerminal || elapsed >= 800) {
      fetchDetail();
    } else {
      detailThrottleTimerRef.current = window.setTimeout(() => {
        detailThrottleTimerRef.current = null;
        fetchDetail();
      }, 800 - elapsed);
    }

    return () => {
      if (detailThrottleTimerRef.current !== null) {
        window.clearTimeout(detailThrottleTimerRef.current);
        detailThrottleTimerRef.current = null;
      }
    };
  }, [selectedTaskId, selectedTaskFingerprint, selectedTaskTerminal]);

  useEffect(() => {
    return () => {
      detailAbortRef.current?.abort();
      if (detailThrottleTimerRef.current !== null) {
        window.clearTimeout(detailThrottleTimerRef.current);
      }
    };
  }, []);

  const runningCount = useMemo(
    () => tasks.filter((t) => t.status === "running" || t.status === "queued").length,
    [tasks],
  );
  const failedTasksCount = useMemo(
    () => tasks.filter((t) => t.failed > 0 || t.status === "failed").length,
    [tasks],
  );

  const visibleTasks = useMemo(() => {
    if (taskFilter === "running") {
      return tasks.filter((t) => t.status === "running" || t.status === "queued");
    }
    if (taskFilter === "failed") {
      return tasks.filter((t) => t.failed > 0 || t.status === "failed");
    }
    return tasks;
  }, [tasks, taskFilter]);

  // Merge persisted SQLite logs for the selected task with any newer live SSE logs
  const activeLogSource = useMemo(() => {
    if (!selectedTaskId || !taskHistoryLogs) return logs;
    const liveForTask = logs.filter((item) => item.data?.task_id === selectedTaskId);
    return mergeOrderedLogs(taskHistoryLogs, liveForTask, 2000);
  }, [selectedTaskId, taskHistoryLogs, logs]);

  const filteredLogs = useMemo(
    () =>
      activeLogSource.filter((l) => {
        const lvl = String(l.data?.level || "info").toLowerCase();
        if (logLevel === "error" && lvl !== "error") return false;
        if (logLevel === "warn_error" && lvl !== "error" && lvl !== "warn") return false;
        if (selectedTaskId && l.data?.task_id && l.data.task_id !== selectedTaskId) return false;
        if (focusedEmail && String(l.data?.email || "").toLowerCase() !== focusedEmail.toLowerCase()) return false;
        if (logFilter.trim()) {
          const q = logFilter.trim().toLowerCase();
          const hay = `${l.data?.email || ""} ${l.data?.message || ""}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      }),
    [activeLogSource, logLevel, selectedTaskId, focusedEmail, logFilter],
  );

  // Auto-scroll to bottom when new logs arrive while autoFollow is active
  useEffect(() => {
    if (!autoFollow) return;
    const el = logContainerRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [filteredLogs.length, autoFollow]);

  const handleLogScroll = () => {
    const el = logContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distanceFromBottom > 48 && autoFollow) {
      setAutoFollow(false);
    } else if (distanceFromBottom <= 16 && !autoFollow) {
      setAutoFollow(true);
    }
  };

  const jumpToBottom = () => {
    setAutoFollow(true);
    const el = logContainerRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const copyVisibleLogs = () => {
    if (filteredLogs.length === 0) {
      onToast("当前没有可复制的日志", "err");
      return;
    }
    const text = filteredLogs
      .map((l) => {
        const em = l.data?.email ? `[${maskEmail(String(l.data.email), hideEmail)}] ` : "";
        return `[${l.ts}] ${em}${String(l.data?.message || "")}`;
      })
      .join("\n");
    void copyToClipboard(text).then((ok) =>
      onToast(ok ? `已复制当前显示的 ${filteredLogs.length} 条日志` : "复制失败", ok ? "ok" : "err"),
    );
  };

  const exportDiagnosticReport = async (overrideLevel?: string) => {
    setExportingDiag(true);
    try {
      const bundle = await api.exportDiagnosticLogs({
        task_id: selectedTaskId || undefined,
        level: overrideLevel ?? (logLevel === "error" ? "error" : undefined),
        search: logFilter.trim() || undefined,
        limit: 5000,
      });
      const blob = new Blob([bundle.content], { type: bundle.content_type || "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = bundle.filename;
      a.click();
      URL.revokeObjectURL(url);
      onToast(`已导出持久化排查日志（${bundle.count} 条记录）`);
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setExportingDiag(false);
    }
  };

  const confirmClearPersisted = async () => {
    setConfirmClearOpen(false);
    try {
      const res = await api.clearPersistedLogs(selectedTaskId);
      if (selectedTaskId) {
        clearEventLogsByTask(selectedTaskId);
        setTaskHistoryLogs([]);
      } else {
        clearEventLogs();
        setTaskHistoryLogs(null);
      }
      onToast(`已清空 ${res.deleted} 条持久化日志`);
    } catch (e) {
      onToast(String(e), "err");
    }
  };

  const statusPill = (status: string) => {
    if (status === "running" || status === "queued") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700">
          <Loader2 className="h-3 w-3 animate-spin" /> 运行中
        </span>
      );
    }
    if (status === "completed" || status === "ok") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
          <CheckCircle2 className="h-3 w-3" /> 完成
        </span>
      );
    }
    if (status === "cancelled") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700">
          <Ban className="h-3 w-3" /> 已取消
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700">
        <XCircle className="h-3 w-3" /> 失败
      </span>
    );
  };

  const visibleDetailItems = useMemo(() => {
    const items = taskDetail?.items || [];
    if (!failedItemsOnly) return items;
    return items.filter((it) => it.status !== "ok" && it.status !== "completed");
  }, [taskDetail?.items, failedItemsOnly]);

  const clearScopeLabel = selectedTaskId ? `任务 ${selectedTaskId}` : "全部";

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      {/* Left 5 cols: Task batches */}
      <div className="lg:col-span-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <h2 className="text-sm font-semibold text-slate-900">任务队列</h2>
            <div className="ml-1 inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-[11px]">
              {[
                { id: "all", label: `全部 (${tasks.length})` },
                { id: "running", label: `运行中 (${runningCount})` },
                { id: "failed", label: `有失败 (${failedTasksCount})` },
              ].map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setTaskFilter(tab.id as TaskFilter)}
                  className={`rounded-md px-2 py-0.5 font-medium transition ${
                    taskFilter === tab.id ? "bg-white text-indigo-700 shadow-2xs" : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>
          <button
            onClick={onRefreshTasks}
            className="flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
          >
            <RefreshCw className="h-3 w-3" /> 刷新
          </button>
        </div>

        <div ref={taskListRef} className="max-h-[calc(100vh-200px)] space-y-2.5 overflow-y-auto pr-1">
          {visibleTasks.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white py-12 text-center text-xs text-slate-400">
              {tasks.length === 0
                ? "暂无任务记录；在账号工作台勾选账号即可一键发起并发任务。"
                : "当前筛选条件下暂无匹配任务"}
            </div>
          ) : (
            visibleTasks.map((t) => {
              const done = t.succeeded + t.failed + t.cancelled;
              const pct = t.total > 0 ? Math.min(100, Math.round((done / t.total) * 100)) : 0;
              const active = selectedTaskId === t.task_id;
              const isRunning = t.status === "running" || t.status === "queued";
              const retryableCount = t.failed + t.cancelled;
              return (
                <div
                  key={t.task_id}
                  data-task-id={t.task_id}
                  onClick={() => setSelectedTaskId(active ? "" : t.task_id)}
                  className={`cursor-pointer rounded-xl border bg-white p-3.5 shadow-2xs transition ${
                    active ? "border-indigo-500 ring-1 ring-indigo-200" : "border-slate-200 hover:border-slate-300"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="font-semibold text-xs text-slate-900">
                      {getTaskKindLabel(t.kind, "full")}
                      <span className="ml-2 font-mono text-[11px] font-normal text-slate-400">{t.task_id}</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {statusPill(t.status)}
                      {isRunning ? (
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            onCancelTask(t.task_id);
                          }}
                          className="rounded-md bg-rose-600 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-rose-700"
                        >
                          停止
                        </button>
                      ) : retryableCount > 0 ? (
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            onRetryFailed(t.task_id);
                          }}
                          title="一键重试该批次中所有失败/已取消的账号"
                          className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
                        >
                          <RotateCcw className="h-3 w-3" /> 重试 ({retryableCount})
                        </button>
                      ) : null}
                    </div>
                  </div>

                  <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                    <div
                      className={`h-full transition-all ${
                        t.status === "cancelled"
                          ? "bg-amber-400"
                          : t.failed > 0 && t.succeeded === 0
                            ? "bg-rose-500"
                            : "bg-indigo-600"
                      }`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>

                  <div className="mt-2 flex items-center justify-between text-[11px] text-slate-500 font-mono">
                    <span>
                      进度 {done}/{t.total} · <b className="text-emerald-700">成功 {t.succeeded}</b> ·{" "}
                      <b className="text-rose-600">失败 {t.failed}</b>
                      {t.cancelled > 0 ? <span className="text-amber-600"> · 取消 {t.cancelled}</span> : null}
                    </span>
                    <span className="flex items-center gap-1 text-slate-400">
                      <Clock className="h-3 w-3" /> {t.created_at.slice(11, 19)}
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Right 7 cols: Task detail items + Live SSE logs */}
      <div className="lg:col-span-7 flex flex-col gap-4">
        {taskDetail?.items && (
          <div className="rounded-xl border border-slate-200 bg-white overflow-hidden shadow-2xs">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-4 py-2 text-xs font-semibold text-slate-700">
              <span>
                子项明细 · {getTaskKindLabel(taskDetail.kind, "full")} ({visibleDetailItems.length}/
                {taskDetail.items.length})
              </span>
              <div className="flex items-center gap-3">
                <label className="inline-flex cursor-pointer items-center gap-1 text-[11px] font-normal text-slate-600">
                  <input
                    type="checkbox"
                    checked={failedItemsOnly}
                    onChange={(e) => setFailedItemsOnly(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  仅看非成功项
                </label>
                {taskDetail.status !== "running" &&
                  taskDetail.status !== "queued" &&
                  taskDetail.failed + taskDetail.cancelled > 0 && (
                    <button
                      onClick={() => onRetryFailed(taskDetail.task_id)}
                      className="inline-flex items-center gap-1 text-indigo-600 hover:underline font-medium"
                    >
                      <RotateCcw className="h-3 w-3" /> 重试失败项 ({taskDetail.failed + taskDetail.cancelled})
                    </button>
                  )}
                <button
                  onClick={() => setSelectedTaskId("")}
                  className="text-slate-500 hover:text-indigo-600 font-normal"
                >
                  显示全部日志
                </button>
              </div>
            </div>
            <div className="max-h-56 overflow-y-auto">
              <table className="w-full text-left text-xs">
                <tbody className="divide-y divide-slate-100">
                  {visibleDetailItems.map((it) => {
                    const isFocused = focusedEmail.toLowerCase() === it.email.toLowerCase();
                    return (
                    <tr key={it.email} className={isFocused ? "bg-indigo-50/70" : "hover:bg-indigo-50/40"}>
                      <td className="px-3 py-1.5 font-mono text-slate-800">
                        <div className="flex items-center gap-1.5">
                          {onInspectAccount ? (
                            <button
                              type="button"
                              onClick={() => onInspectAccount(it.email)}
                              title="点击打开账号详情抽屉"
                              className="text-left hover:text-indigo-600 hover:underline"
                            >
                              {maskEmail(it.email, hideEmail)}
                            </button>
                          ) : (
                            maskEmail(it.email, hideEmail)
                          )}
                          <button
                            type="button"
                            onClick={() => setFocusedEmail(isFocused ? "" : it.email)}
                            title={isFocused ? "取消单账号日志过滤" : "只看该账号的实时日志"}
                            className={`rounded p-0.5 transition ${
                              isFocused
                                ? "bg-indigo-600 text-white"
                                : "text-slate-400 hover:bg-slate-200/70 hover:text-indigo-600"
                            }`}
                          >
                            <Filter className="h-3 w-3" />
                          </button>
                        </div>
                      </td>
                      <td className="px-2 py-1.5">{statusPill(it.status)}</td>
                      <td className="max-w-[260px] truncate px-2 py-1.5 text-slate-600" title={it.message || it.stage}>
                        {it.status === "running" && it.stage ? it.stage : it.message || it.stage || "—"}
                      </td>
                      <td className="px-3 py-1.5 text-right font-mono text-[11px] text-slate-400">
                        {it.elapsed_ms ? `${(it.elapsed_ms / 1000).toFixed(1)}s` : "—"}
                      </td>
                    </tr>
                    );
                  })}
                  {visibleDetailItems.length === 0 && (
                    <tr>
                      <td colSpan={4} className="py-6 text-center text-xs text-slate-400">
                        没有匹配的明细项
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        <div className="relative flex flex-1 flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-950 text-slate-200 shadow-sm">
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 px-3.5 py-2 text-xs">
            <Terminal className="h-3.5 w-3.5 text-emerald-400" />
            <span className="font-semibold text-slate-100">实时 &amp; 持久化日志</span>
            <input
              value={logFilter}
              onChange={(e) => setLogFilter(e.target.value)}
              placeholder="过滤邮箱或关键词…"
              className="ml-1 w-40 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-xs text-slate-100 outline-none focus:border-indigo-500"
            />
            {focusedEmail && (
              <span className="inline-flex items-center gap-1 rounded-full bg-indigo-500/25 px-2 py-0.5 font-mono text-[10px] text-indigo-200 ring-1 ring-indigo-400/40">
                {maskEmail(focusedEmail, hideEmail)}
                <button
                  type="button"
                  onClick={() => setFocusedEmail("")}
                  className="hover:text-white"
                  title="取消账号过滤"
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            )}
            <div className="ml-auto inline-flex rounded border border-slate-700 bg-slate-900 p-0.5 text-[10px]">
              {(
                [
                  { id: "all", label: "全部" },
                  { id: "warn_error", label: "警/错" },
                  { id: "error", label: "仅错误" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setLogLevel(opt.id)}
                  className={`rounded px-1.5 py-0.5 transition ${
                    logLevel === opt.id ? "bg-indigo-600 text-white" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              onClick={() => (autoFollow ? setAutoFollow(false) : jumpToBottom())}
              title={autoFollow ? "当前自动滚底，点击暂停跟随" : "已暂停自动滚底，点击恢复跟随最新日志"}
              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] transition ${
                autoFollow
                  ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                  : "border-amber-500/50 bg-amber-500/15 text-amber-200"
              }`}
            >
              {autoFollow ? <ArrowDownToLine className="h-3 w-3" /> : <Pause className="h-3 w-3" />}
              {autoFollow ? "跟随" : "已暂停"}
            </button>
            <button
              type="button"
              onClick={copyVisibleLogs}
              title="复制当前过滤显示的全部日志"
              className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              <Copy className="h-3 w-3" /> 复制
            </button>
            <button
              disabled={exportingDiag}
              onClick={() => exportDiagnosticReport()}
              title="从 SQLite 导出完整排查报告（含失败任务明细 + 脱敏参数 + 时间线日志，重启不丢）"
              className="inline-flex items-center gap-1 rounded border border-indigo-500/60 bg-indigo-500/20 px-2 py-0.5 text-[11px] font-medium text-indigo-200 hover:bg-indigo-500/30 disabled:opacity-40"
            >
              <Download className="h-3 w-3" /> {exportingDiag ? "导出中…" : "导出报告"}
            </button>
            <button
              disabled={exportingDiag}
              onClick={() => exportDiagnosticReport("error")}
              title="仅导出 SQLite 持久化的错误日志与失败摘要"
              className="inline-flex items-center gap-1 rounded border border-rose-500/50 bg-rose-500/15 px-2 py-0.5 text-[11px] text-rose-200 hover:bg-rose-500/25 disabled:opacity-40"
            >
              <FileWarning className="h-3 w-3" /> 仅错误
            </button>
            <button
              onClick={() => setConfirmClearOpen(true)}
              title="清空 SQLite 中的历史日志"
              className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-400 hover:bg-slate-800 hover:text-rose-300"
            >
              <Trash2 className="h-3 w-3" /> 清历史
            </button>
            <button
              onClick={() => {
                if (selectedTaskId) {
                  clearEventLogsByTask(selectedTaskId);
                  setTaskHistoryLogs([]);
                } else {
                  clearEventLogs();
                }
              }}
              className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              清屏
            </button>
          </div>
          <div
            ref={logContainerRef}
            onScroll={handleLogScroll}
            className="h-[calc(100vh-295px)] min-h-[260px] overflow-y-auto p-3 font-mono text-[11px] leading-relaxed space-y-1"
          >
            {filteredLogs.length === 0 ? (
              <div className="text-slate-500">等待实时日志事件…</div>
            ) : (
              filteredLogs.map((l, idx) => {
                const isErr = l.data?.level === "error";
                const isWarn = l.data?.level === "warn";
                return (
                  <div
                    key={`${l.ts}|${l.seq}|${idx}`}
                    className={isErr ? "text-rose-400" : isWarn ? "text-amber-300" : "text-slate-300"}
                  >
                    <span className="text-slate-500">[{l.ts}]</span>{" "}
                    {l.data?.email ? (
                      <span className="text-sky-400">[{maskEmail(String(l.data.email), hideEmail)}]</span>
                    ) : null}{" "}
                    <span>{String(l.data?.message || "")}</span>
                  </div>
                );
              })
            )}
          </div>
          {!autoFollow && filteredLogs.length > 10 && (
            <button
              type="button"
              onClick={jumpToBottom}
              className="absolute bottom-3 right-4 inline-flex items-center gap-1 rounded-full bg-indigo-600/95 px-3 py-1 text-[11px] font-medium text-white shadow-lg hover:bg-indigo-500"
            >
              <ArrowDownToLine className="h-3 w-3" /> 回到底部
            </button>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={confirmClearOpen}
        options={{
          title: "清空持久化历史日志",
          description: `确定清空 SQLite 中保存的${clearScopeLabel}历史日志吗？此操作无法撤销。`,
          confirmLabel: "确认清空",
          tone: "danger",
        }}
        onConfirm={() => void confirmClearPersisted()}
        onCancel={() => setConfirmClearOpen(false)}
      />
    </div>
  );
}
