import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Download, HardDrive, RefreshCw, RotateCcw, ShieldCheck, Sparkles, Trash2 } from "lucide-react";
import { api } from "../api/client";
import type { DatabaseBackupStatus } from "../types";
import { ConfirmDialog, type ConfirmDialogOptions } from "./ConfirmDialog";

interface Props {
  onRestored: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function DatabaseBackupCard({ onRestored, onToast }: Props) {
  const [status, setStatus] = useState<DatabaseBackupStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [maintaining, setMaintaining] = useState(false);
  const [compress, setCompress] = useState(true);
  const [busyFile, setBusyFile] = useState("");
  const [pendingConfirm, setPendingConfirm] = useState<{
    options: ConfirmDialogOptions;
    action: () => Promise<void>;
  } | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    api
      .listBackups()
      .then(setStatus)
      .catch((e) => onToast(String(e), "err"))
      .finally(() => setLoading(false));
  }, [onToast]);

  useEffect(() => {
    load();
  }, [load]);

  const handleCreate = async () => {
    setCreating(true);
    try {
      const res = await api.createBackup({ label: "manual", compress });
      setStatus(res.status);
      onToast(
        `热备完成：${res.backup.filename}（${formatBytes(res.backup.size_bytes)}，账号 ${res.backup.account_count ?? "-"}）`
      );
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setCreating(false);
    }
  };

  const handleMaintenance = () => {
    const orphans = status?.orphan_sessions_count ?? 0;
    const logs = status?.event_logs_count ?? 0;
    setPendingConfirm({
      options: {
        title: "确认执行数据库瘦身清理",
        description: `将自动先创建一份 pre-cleanup 保护热备，然后：\n1. 清理孤儿 Session（当前 ${orphans} 条）\n2. 脱敏历史任务明细里的 Cookie/Token\n3. 裁剪事件日志（当前 ${logs} 条，保留最新 3000 条）\n4. 执行 VACUUM 释放磁盘空间`,
        confirmLabel: "开始瘦身",
      },
      action: async () => {
        setMaintaining(true);
        try {
          const res = await api.runDatabaseMaintenance({
            clean_orphans: true,
            sanitize_task_results: true,
            max_event_logs: 3000,
            vacuum: true,
            create_safety_backup: true,
          });
          setStatus(res.status);
          onToast(
            `瘦身完成：清孤儿 ${res.orphan_sessions_deleted} 条 · 脱敏 ${res.task_items_sanitized} 条 · 裁日志 ${res.event_logs_pruned} 条 · 释放 ${formatBytes(res.saved_bytes)}`,
          );
        } catch (e) {
          onToast(String(e), "err");
        } finally {
          setMaintaining(false);
        }
      },
    });
  };

  const handleVerify = async (filename: string) => {
    setBusyFile(filename);
    try {
      const res = await api.verifyBackup(filename);
      if (res.ok) {
        onToast(
          `校验通过：${filename}（账号 ${res.counts.accounts ?? 0} · Session ${res.counts.account_sessions ?? 0}）`
        );
      } else {
        onToast(`校验异常：${res.quick_check.join("; ")}`, "err");
      }
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setBusyFile("");
    }
  };

  const handleRestore = (filename: string) => {
    setPendingConfirm({
      options: {
        title: "确认从快照恢复数据库",
        description: `确定从快照「${filename}」恢复数据库吗？\n系统会在恢复前自动创建一个 pre-restore 保护快照，请确保当前没有运行中的任务。`,
        confirmLabel: "确认恢复",
        tone: "danger",
      },
      action: async () => {
        setBusyFile(filename);
        try {
          const res = await api.restoreBackup(filename);
          setStatus(res.status);
          onToast(`已恢复到 ${filename}（保护快照：${res.safety_backup || "无"}）`);
          onRestored();
        } catch (e) {
          onToast(String(e), "err");
        } finally {
          setBusyFile("");
        }
      },
    });
  };

  const handleDelete = (filename: string) => {
    setPendingConfirm({
      options: {
        title: "确认删除热备快照",
        description: `确定永久删除热备快照「${filename}」吗？`,
        confirmLabel: "确认删除",
        tone: "danger",
      },
      action: async () => {
        setBusyFile(filename);
        try {
          const res = await api.deleteBackup(filename);
          setStatus(res.status);
          onToast(`已删除快照 ${filename}`);
        } catch (e) {
          onToast(String(e), "err");
        } finally {
          setBusyFile("");
        }
      },
    });
  };

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-semibold text-slate-900">
          <HardDrive className="h-4 w-4 text-emerald-600" /> SQLite 在线热备与快照恢复
        </div>
        <div className="flex items-center gap-2">
          <label className="inline-flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={compress}
              onChange={(e) => setCompress(e.target.checked)}
              className="rounded border-slate-300"
            />
            Gzip 压缩
          </label>
          <button
            disabled={maintaining || creating}
            onClick={handleMaintenance}
            title="先热备，再清理孤儿 Session、脱敏任务明细、裁剪旧日志并 VACUUM 压缩"
            className="flex items-center gap-1 rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-xs font-medium text-sky-700 hover:bg-sky-100 disabled:opacity-50"
          >
            <Sparkles className="h-3.5 w-3.5" /> {maintaining ? "瘦身中…" : "数据库瘦身"}
          </button>
          <button
            disabled={creating || maintaining}
            onClick={handleCreate}
            className="flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
          >
            <ShieldCheck className="h-3.5 w-3.5" /> {creating ? "热备中…" : "立即在线热备"}
          </button>
          <button
            onClick={load}
            title="刷新备份列表"
            className="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {status && (
        <div className="rounded-xl bg-slate-50 px-3.5 py-2.5 space-y-1 text-[11px] text-slate-600">
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            <span>
              当前库：<b className="font-mono text-slate-800">{formatBytes(status.db_size_bytes)}</b>
              {status.wal_size_bytes > 0 ? ` (+WAL ${formatBytes(status.wal_size_bytes)})` : ""}
            </span>
            <span>
              已存快照：<b className="font-mono text-slate-800">{status.total_backups}</b> / 保留上限{" "}
              {status.max_keep}（共 {formatBytes(status.total_backup_bytes)}）
            </span>
            {typeof status.orphan_sessions_count === "number" && (
              <span>
                孤儿 Session：
                <b
                  className={`font-mono ${
                    status.orphan_sessions_count > 0 ? "text-amber-700" : "text-emerald-700"
                  }`}
                >
                  {status.orphan_sessions_count}
                </b>
              </span>
            )}
            {typeof status.event_logs_count === "number" && (
              <span>
                事件日志：<b className="font-mono text-slate-800">{status.event_logs_count.toLocaleString()}</b>
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-500">
            <span>自动热备周期：每 {status.auto_interval_hours}h 启动检测</span>
            <span>上次热备：{status.last_backup_at ? status.last_backup_at.replace("T", " ").slice(0, 19) : "暂无"}</span>
          </div>
          <div className="font-mono text-[10px] text-slate-400 break-all">目录：{status.backup_dir}</div>
        </div>
      )}

      <div className="divide-y divide-slate-100 rounded-xl border border-slate-200 overflow-hidden">
        {!status || status.backups.length === 0 ? (
          <div className="py-6 text-center text-slate-400">
            暂无热备快照；点击右上角「立即在线热备」生成首份 WAL 安全快照。
          </div>
        ) : (
          status.backups.map((b) => {
            const busy = busyFile === b.filename;
            return (
              <div key={b.filename} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                <div className="min-w-0">
                  <div className="truncate font-mono text-[11px] font-medium text-slate-800">{b.filename}</div>
                  <div className="text-[11px] text-slate-400">
                    {formatBytes(b.size_bytes)} · {b.created_at.replace("T", " ").slice(0, 19)} · 标签：{b.label}
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    disabled={busy}
                    onClick={() => handleVerify(b.filename)}
                    title="完整性校验 (PRAGMA quick_check)"
                    className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-40"
                  >
                    <CheckCircle2 className="h-3 w-3 text-emerald-600" /> 校验
                  </button>
                  <a
                    href={`/api/backups/${encodeURIComponent(b.filename)}/download`}
                    download={b.filename}
                    className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
                  >
                    <Download className="h-3 w-3 text-indigo-600" /> 下载
                  </a>
                  <button
                    disabled={busy}
                    onClick={() => handleRestore(b.filename)}
                    title="先自动创建保护快照，再在线恢复到此版本"
                    className="inline-flex items-center gap-1 rounded border border-amber-200 bg-amber-50/60 px-2 py-1 text-[11px] font-medium text-amber-700 hover:bg-amber-100/70 disabled:opacity-40"
                  >
                    <RotateCcw className="h-3 w-3" /> 恢复
                  </button>
                  <button
                    disabled={busy}
                    onClick={() => handleDelete(b.filename)}
                    title="删除快照"
                    className="rounded border border-rose-200 p-1 text-rose-500 hover:bg-rose-50 disabled:opacity-40"
                  >
                    <Trash2 className="h-3 w-3" />
                  </button>
                </div>
              </div>
            );
          })
        )}
      </div>

      <ConfirmDialog
        open={pendingConfirm !== null}
        options={pendingConfirm?.options || null}
        onConfirm={() => {
          const act = pendingConfirm?.action;
          setPendingConfirm(null);
          if (act) void act();
        }}
        onCancel={() => setPendingConfirm(null)}
      />
    </div>
  );
}
