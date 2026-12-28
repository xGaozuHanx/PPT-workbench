import { useState } from "react";
import { Database } from "lucide-react";
import { api } from "../../api/client";
import { ConfirmDialog } from "../ConfirmDialog";

interface Props {
  dbPath: string;
  legacyMigratedAt: string;
  rebindCount: number;
  onMigrated: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function SqliteStorageCard({
  dbPath,
  legacyMigratedAt,
  rebindCount,
  onMigrated,
  onToast,
}: Props) {
  const [confirmSyncOpen, setConfirmSyncOpen] = useState(false);

  const confirmReSyncLegacy = async () => {
    setConfirmSyncOpen(false);
    try {
      const rep = await api.migrateLegacy();
      onToast(`同步完成：${rep.accounts_count} 账号 / ${rep.sessions_count} Session`);
      onMigrated();
    } catch (e) {
      onToast(String(e), "err");
    }
  };

  return (
    <>
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-2.5 text-xs">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5 font-semibold text-slate-800">
            <Database className="h-4 w-4 text-indigo-600" /> SQLite WAL 存储状态
          </div>
          <button
            onClick={() => setConfirmSyncOpen(true)}
            className="rounded-lg border border-slate-200 px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            从 state.json 同步增量
          </button>
        </div>
        <div className="font-mono text-[11px] text-slate-500 break-all">数据库路径：{dbPath}</div>
        <div className="text-[11px] text-slate-500">
          上次迁移：{legacyMigratedAt || "未迁移"} · 换绑记录：{rebindCount} 条
        </div>
      </div>

      <ConfirmDialog
        open={confirmSyncOpen}
        options={{
          title: "从旧版 state.json 增量同步",
          description: "从旧版 state.json 增量合并最新账号与 Session 到 SQLite（不会覆盖已有更全字段），确认继续吗？",
          confirmLabel: "开始同步",
        }}
        onConfirm={() => void confirmReSyncLegacy()}
        onCancel={() => setConfirmSyncOpen(false)}
      />
    </>
  );
}
