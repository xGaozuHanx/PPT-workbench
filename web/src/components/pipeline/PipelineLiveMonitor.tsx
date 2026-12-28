import { useEffect, useMemo, useState } from "react";
import { Ban, CheckCircle2, Loader2, RotateCcw, Terminal, XCircle } from "lucide-react";
import { api } from "../../api/client";
import { useEventLogs } from "../../store/eventStore";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import type { LogEvent, TaskRecord } from "../../types";

interface Props {
  pipelineTasks: TaskRecord[];
  activeTaskId: string;
  onChangeActiveTaskId: (taskId: string) => void;
  onCancelTask: (taskId: string) => void;
  onRetryFailed: (taskId: string) => void;
}

export function PipelineLiveMonitor({
  pipelineTasks,
  activeTaskId,
  onChangeActiveTaskId,
  onCancelTask,
  onRetryFailed,
}: Props) {
  const logs = useEventLogs();
  const hideEmail = usePrivacyMask();
  const [taskDetail, setTaskDetail] = useState<TaskRecord | null>(null);
  const [taskHistoryLogs, setTaskHistoryLogs] = useState<LogEvent[]>([]);

  const activeTaskSummary = useMemo(
    () => pipelineTasks.find((t) => t.task_id === activeTaskId) || taskDetail,
    [pipelineTasks, activeTaskId, taskDetail],
  );
  const activeIsRunning =
    activeTaskSummary?.status === "running" || activeTaskSummary?.status === "queued";

  // 1) Fetch persisted logs ONLY when activeTaskId changes; live SSE logs come via useEventLogs()
  useEffect(() => {
    if (!activeTaskId) {
      setTaskHistoryLogs([]);
      return;
    }
    const ac = new AbortController();
    api
      .getLogs({ task_id: activeTaskId, limit: 300 }, ac.signal)
      .then((r) => {
        if (!ac.signal.aborted) setTaskHistoryLogs(r.items || []);
      })
      .catch(() => {});
    return () => ac.abort();
  }, [activeTaskId]);

  // 2) Poll task item detail strictly keyed on [activeTaskId, activeIsRunning] (never reset by task_updated)
  useEffect(() => {
    if (!activeTaskId) {
      setTaskDetail(null);
      return;
    }
    let cancelled = false;
    let ac: AbortController | null = null;
    const loadDetail = () => {
      if (cancelled || document.hidden) return;
      ac?.abort();
      ac = new AbortController();
      api
        .getTask(activeTaskId, ac.signal)
        .then((d) => {
          if (!cancelled && !ac?.signal.aborted) setTaskDetail(d);
        })
        .catch(() => {});
    };

    // Always pull immediately on selection change or running -> terminal transition (unless hidden)
    if (!document.hidden) {
      loadDetail();
    }

    const onVisibility = () => {
      if (!document.hidden) loadDetail();
    };
    document.addEventListener("visibilitychange", onVisibility);

    if (!activeIsRunning) {
      return () => {
        cancelled = true;
        ac?.abort();
        document.removeEventListener("visibilitychange", onVisibility);
      };
    }

    const timer = window.setInterval(loadDetail, 2000);
    return () => {
      cancelled = true;
      ac?.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [activeTaskId, activeIsRunning]);

  const activeLogs = useMemo(() => {
    if (!activeTaskId) return [];
    const seen = new Map<string, LogEvent>();
    for (const item of taskHistoryLogs) {
      seen.set(`${item.ts}|${item.data?.email || ""}|${item.data?.message || ""}`, item);
    }
    for (const item of logs) {
      if (item.data?.task_id === activeTaskId) {
        seen.set(`${item.ts}|${item.data?.email || ""}|${item.data?.message || ""}`, item);
      }
    }
    return Array.from(seen.values()).slice(-120);
  }, [activeTaskId, taskHistoryLogs, logs]);

  const doneCount =
    (activeTaskSummary?.succeeded || 0) +
    (activeTaskSummary?.failed || 0) +
    (activeTaskSummary?.cancelled || 0);
  const progressPct =
    activeTaskSummary && activeTaskSummary.total > 0 ? Math.round((doneCount / activeTaskSummary.total) * 100) : 0;

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Terminal className="h-4 w-4 text-violet-600" />
          <h3 className="text-xs font-bold text-slate-900">流水线实时监控</h3>
        </div>
        {pipelineTasks.length > 0 && (
          <select
            value={activeTaskId}
            onChange={(e) => onChangeActiveTaskId(e.target.value)}
            className="max-w-[200px] rounded-lg border border-slate-200 bg-white px-2 py-1 font-mono text-[11px] text-slate-700 outline-none"
          >
            {pipelineTasks.slice(0, 15).map((t) => (
              <option key={t.task_id} value={t.task_id}>
                {t.task_id} ({t.status})
              </option>
            ))}
          </select>
        )}
      </div>

      {!activeTaskSummary ? (
        <p className="py-6 text-center text-xs text-slate-400">
          暂无流水线运行记录，配置好节点后点击上方「启动流水线」即可在此查看每步进度
        </p>
      ) : (
        <div className="space-y-3">
          {/* Progress & actions */}
          <div className="rounded-xl border border-slate-100 bg-slate-50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2">
                {activeIsRunning ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-violet-600" />
                ) : activeTaskSummary.status === "cancelled" ? (
                  <Ban className="h-3.5 w-3.5 text-amber-600" />
                ) : (
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                )}
                <span className="font-mono font-semibold text-slate-800">{activeTaskSummary.task_id}</span>
                <span className="text-[11px] text-slate-500">
                  {doneCount}/{activeTaskSummary.total} ({progressPct}%)
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {activeIsRunning && (
                  <button
                    onClick={() => onCancelTask(activeTaskSummary.task_id)}
                    className="rounded-lg border border-rose-200 bg-white px-2 py-0.5 text-[11px] font-medium text-rose-600 hover:bg-rose-50"
                  >
                    停止
                  </button>
                )}
                {!activeIsRunning && (activeTaskSummary.failed > 0 || activeTaskSummary.cancelled > 0) && (
                  <button
                    onClick={() => onRetryFailed(activeTaskSummary.task_id)}
                    className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-white px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-50"
                  >
                    <RotateCcw className="h-3 w-3" />
                    重试失败
                  </button>
                )}
              </div>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
              <div className="h-full rounded-full bg-violet-600 transition-all" style={{ width: `${progressPct}%` }} />
            </div>
            <div className="mt-2 flex items-center gap-3 text-[11px]">
              <span className="text-emerald-700 font-medium">成功 {activeTaskSummary.succeeded}</span>
              <span className="text-rose-600 font-medium">失败 {activeTaskSummary.failed}</span>
              <span className="text-slate-500">取消 {activeTaskSummary.cancelled}</span>
            </div>
          </div>

          {/* Per-account item step list */}
          {taskDetail?.items && taskDetail.items.length > 0 && (
            <div className="max-h-44 overflow-y-auto rounded-xl border border-slate-100 divide-y divide-slate-100">
              {taskDetail.items.map((it) => (
                <div key={it.email} className="flex items-start justify-between gap-2 px-3 py-1.5 text-[11px]">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      {it.status === "ok" ? (
                        <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-600" />
                      ) : it.status === "failed" ? (
                        <XCircle className="h-3 w-3 shrink-0 text-rose-600" />
                      ) : it.status === "running" ? (
                        <Loader2 className="h-3 w-3 shrink-0 animate-spin text-violet-600" />
                      ) : (
                        <span className="h-2 w-2 shrink-0 rounded-full bg-slate-300" />
                      )}
                      <span className="truncate font-mono text-slate-800">{maskEmail(it.email, hideEmail)}</span>
                    </div>
                    {it.message && (
                      <p className="mt-0.5 truncate text-[10px] text-slate-500" title={it.message}>
                        {it.message}
                      </p>
                    )}
                  </div>
                  <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                    {it.stage || it.status}
                  </span>
                </div>
              ))}
            </div>
          )}

          {/* Mini live log stream */}
          {activeLogs.length > 0 && (
            <div className="max-h-40 overflow-y-auto rounded-xl bg-slate-900 p-2.5 font-mono text-[10px] leading-relaxed text-slate-200">
              {activeLogs.slice(-40).map((l, i) => (
                <div
                  key={`${l.ts}|${l.seq}|${i}`}
                  className={
                    l.data?.level === "error"
                      ? "text-rose-400"
                      : l.data?.level === "warn"
                        ? "text-amber-300"
                        : "text-slate-200"
                  }
                >
                  <span className="text-slate-500">[{l.ts}]</span>{" "}
                  {l.data?.email ? (
                    <span className="text-sky-300">[{String(l.data.email)}]</span>
                  ) : null}{" "}
                  {l.data?.message}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
