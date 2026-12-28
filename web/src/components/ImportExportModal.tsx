import { useEffect, useRef, useState } from "react";
import { Archive, Copy, Download, FileUp, Upload, X } from "lucide-react";
import { api } from "../api/client";
import type { ExportFormat } from "../types";
import { copyToClipboard } from "../utils/clipboard";

interface Props {
  mode: "import" | "export" | null;
  selectedEmails: string[];
  onClose: () => void;
  onImported: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function ImportExportModal({ mode, selectedEmails, onClose, onImported, onToast }: Props) {
  const [importTab, setImportTab] = useState<"accounts" | "sessions" | "split">("accounts");
  const [text, setText] = useState("");
  const [group, setGroup] = useState("");
  const [protectExistingSecrets, setProtectExistingSecrets] = useState(true);
  const [splitLimit, setSplitLimit] = useState(50);
  const [busy, setBusy] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Export state
  const [formats, setFormats] = useState<ExportFormat[]>([]);
  const [exportFmt, setExportFmt] = useState("credentials");
  const [exportScope, setExportScope] = useState<"selected" | "all">(selectedEmails.length > 0 ? "selected" : "all");
  const [prefix, setPrefix] = useState("");
  const [promoCampaign, setPromoCampaign] = useState("plus-1-month-free");
  const [preview, setPreview] = useState<{ filename: string; count: number; content: string } | null>(null);
  const [exportingCodexZip, setExportingCodexZip] = useState(false);

  useEffect(() => {
    if (mode === "export") {
      setExportScope(selectedEmails.length > 0 ? "selected" : "all");
      setPreview(null);
      api
        .exportFormats()
        .then((r) => setFormats(r.formats))
        .catch(() => {});
    }
  }, [mode, selectedEmails.length]);

  if (!mode) return null;

  const readDroppedFile = (file: File | undefined) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const content = String(reader.result || "");
      setText(content);
      onToast(`已载入文件 ${file.name}（${content.length} 字符）`);
    };
    reader.onerror = () => onToast("读取文件失败", "err");
    reader.readAsText(file, "utf-8");
  };

  const doImport = async () => {
    if (!text.trim()) {
      onToast("请先粘贴内容或拖入 .txt/.json 文件", "err");
      return;
    }
    setBusy(true);
    try {
      if (importTab === "split") {
        const res = await api.splitPreview(text, "dot", splitLimit);
        setText(res.lines.join("\n"));
        setImportTab("accounts");
        onToast(`已分裂生成 ${res.count} 条邮箱行，可点「确认导入」入库`);
      } else if (importTab === "sessions") {
        const res = await api.importSessions(text);
        onToast(`已导入 ${res.imported_sessions} 条 Session（新建账号 ${res.created_accounts} 个）`);
        setText("");
        onImported();
        onClose();
      } else {
        const res = await api.importAccounts(text, group, protectExistingSecrets);
        const protectedCount = Number(res.protected_secrets_count || 0);
        const protectedNote =
          protectedCount > 0 ? `，已保护 ${protectedCount} 条已有凭据未被覆盖` : "";
        onToast(
          `已导入 ${res.imported_accounts} 个账号（Session ${res.imported_sessions} 条，异常 ${res.errors.length} 行${protectedNote}）`,
        );
        setText("");
        onImported();
        onClose();
      }
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setBusy(false);
    }
  };

  const doExport = async (downloadFile: boolean) => {
    setBusy(true);
    try {
      const targetEmails = exportScope === "selected" ? selectedEmails : undefined;
      const res = await api.exportAccounts(
        exportFmt,
        targetEmails,
        prefix,
        exportFmt === "promo_eligible" ? promoCampaign : ""
      );
      setPreview({ filename: res.filename, count: res.count, content: res.content });
      if (downloadFile) {
        const blob = new Blob([res.content], { type: res.content_type });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = res.filename;
        a.click();
        URL.revokeObjectURL(url);
        onToast(`已下载 ${res.filename}（${res.count} 条）`);
      } else {
        onToast(`已生成预览（${res.count} 条）`);
      }
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setBusy(false);
    }
  };

  const doExportCodexZip = async () => {
    if (selectedEmails.length === 0) {
      onToast("请先在表格勾选要生成 Codex auth.json 的账号", "err");
      return;
    }
    setExportingCodexZip(true);
    try {
      const res = await api.exportCodexZip(selectedEmails, { mode: "oauth", concurrency: 4, autoRelogin: true });
      onToast(`已打包下载 ${res.filename}（成功 ${res.succeeded} / 跳过或失败 ${res.failed}）`);
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setExportingCodexZip(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/35 p-4 backdrop-blur-[1px]" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        className="w-full max-w-2xl rounded-2xl border border-slate-200 bg-white shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <h3 className="text-sm font-semibold text-slate-900">
            {mode === "import" ? "导入账号 / Session / 邮箱分裂" : "多格式导出中心"}
          </h3>
          <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
            <X className="h-4 w-4" />
          </button>
        </div>

        {mode === "import" ? (
          <div className="p-5 space-y-4">
            <div className="flex flex-wrap gap-2">
              {[
                { id: "accounts", label: "账号文本 / JSON" },
                { id: "sessions", label: "Session JSON 导入" },
                { id: "split", label: "邮箱点号分裂" },
              ].map((t) => (
                <button
                  key={t.id}
                  onClick={() => setImportTab(t.id as typeof importTab)}
                  className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                    importTab === t.id ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>

            {importTab === "accounts" && (
                  <div className="space-y-2.5 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="text-slate-500">默认分组（留空自动归类）：</span>
                        <input
                          value={group}
                          onChange={(e) => setGroup(e.target.value)}
                          placeholder="如 iCloud / Outlook / VIP"
                          className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs outline-none focus:border-indigo-500"
                        />
                      </div>
                      <button
                        type="button"
                        onClick={() => fileInputRef.current?.click()}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-slate-600 hover:bg-slate-50"
                      >
                        <FileUp className="h-3.5 w-3.5 text-indigo-600" /> 选择 .txt/.json 文件
                      </button>
                    </div>

                    <label className="flex items-start gap-2 rounded-xl border border-emerald-200/80 bg-emerald-50/50 px-3 py-2 cursor-pointer select-none dark:border-emerald-500/30 dark:bg-emerald-500/10">
                      <input
                        type="checkbox"
                        checked={protectExistingSecrets}
                        onChange={(e) => setProtectExistingSecrets(e.target.checked)}
                        className="mt-0.5 rounded border-slate-300"
                      />
                      <span className="leading-snug">
                        <span className="font-medium text-emerald-900 dark:text-emerald-200">
                          保护已有凭据（不覆盖库中已有 2FA / 密码 / RT）
                        </span>
                        <span className="mt-0.5 block text-[11px] text-slate-500 dark:text-slate-400">
                          防止重导旧文本误把已换绑的 2FA 或新密码覆盖回旧值
                        </span>
                      </span>
                    </label>
                  </div>
                )}

                {importTab === "sessions" && (
                  <div className="flex justify-end text-xs">
                    <button
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-slate-600 hover:bg-slate-50"
                    >
                      <FileUp className="h-3.5 w-3.5 text-indigo-600" /> 选择 Session JSON 文件
                    </button>
                  </div>
                )}

                {importTab === "split" && (
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-slate-500">每个邮箱最多分裂条数：</span>
                    <input
                      type="number"
                      min={1}
                      max={1000}
                      value={splitLimit}
                      onChange={(e) => setSplitLimit(Number(e.target.value) || 50)}
                      className="w-24 rounded-lg border border-slate-200 px-2.5 py-1 text-xs outline-none focus:border-indigo-500"
                    />
                  </div>
                )}

                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".txt,.json,.csv"
                  className="hidden"
                  onChange={(e) => {
                    readDroppedFile(e.target.files?.[0]);
                    e.target.value = "";
                  }}
                />

                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragActive(true);
                  }}
                  onDragLeave={() => setDragActive(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragActive(false);
                    readDroppedFile(e.dataTransfer.files?.[0]);
                  }}
                  className={`rounded-xl transition ${dragActive ? "ring-2 ring-indigo-500 bg-indigo-50/40" : ""}`}
                >
                  <textarea
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    rows={10}
                    placeholder={
                      importTab === "sessions"
                        ? "粘贴 Session JSON 数组/单条 JSON，或直接把 .json 文件拖到这里…"
                        : "每行一个账号（支持 邮箱----密码----2FA----收件链接、Outlook 四段、导出 JSON），或直接把 .txt/.json 文件拖到这里…"
                    }
                    className="w-full rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-xs outline-none focus:border-indigo-500 focus:bg-white"
                  />
                </div>

            <div className="flex justify-end gap-2">
              <button onClick={onClose} className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50">
                取消
              </button>
              <button
                disabled={busy}
                onClick={doImport}
                className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                <Upload className="h-3.5 w-3.5" />
                {importTab === "split" ? "生成分裂预览" : busy ? "导入中…" : "确认导入"}
              </button>
            </div>
          </div>
        ) : (
          <div className="p-5 space-y-4">
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div>
                <label className="mb-1 block font-medium text-slate-600">导出格式</label>
                <select
                  value={exportFmt}
                  onChange={(e) => setExportFmt(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs outline-none focus:border-indigo-500"
                >
                  {formats.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-600">导出范围</label>
                <div className="flex gap-2">
                  <button
                    disabled={selectedEmails.length === 0}
                    onClick={() => setExportScope("selected")}
                    className={`flex-1 rounded-lg border px-2.5 py-2 text-xs font-medium ${
                      exportScope === "selected"
                        ? "border-indigo-500 bg-indigo-50 text-indigo-700"
                        : "border-slate-200 text-slate-600"
                    } disabled:opacity-40`}
                  >
                    已勾选 ({selectedEmails.length})
                  </button>
                  <button
                    onClick={() => setExportScope("all")}
                    className={`flex-1 rounded-lg border px-2.5 py-2 text-xs font-medium ${
                      exportScope === "all"
                        ? "border-indigo-500 bg-indigo-50 text-indigo-700"
                        : "border-slate-200 text-slate-600"
                    }`}
                  >
                    全部账号
                  </button>
                </div>
              </div>
              <div>
                <label className="mb-1 block font-medium text-slate-600">文件名前缀（可选）</label>
                <input
                  value={prefix}
                  onChange={(e) => setPrefix(e.target.value)}
                  placeholder="如 batch1"
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-indigo-500"
                />
              </div>
              {exportFmt === "promo_eligible" && (
                <div>
                  <label className="mb-1 block font-medium text-slate-600">活动 ID 过滤（留空导全部）</label>
                  <input
                    value={promoCampaign}
                    onChange={(e) => setPromoCampaign(e.target.value)}
                    placeholder="plus-1-month-free / team-1-month-free"
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-indigo-500"
                  />
                </div>
              )}
            </div>

            {/* Batch Codex auth.json ZIP export strip */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-100 bg-indigo-50/50 px-3.5 py-2.5 text-xs">
              <div>
                <div className="font-semibold text-indigo-900">批量打包标准 Codex CLI auth.json (.zip)</div>
                <div className="text-[11px] text-slate-500">
                  自动走标准 OAuth 流程（有 RT 直接刷，无 RT 自动纯 HTTP 授权并保存），打包 `~/.codex/auth.json` 格式 `.zip`（附 `_summary.txt`）。
                </div>
              </div>
              <button
                disabled={selectedEmails.length === 0 || exportingCodexZip}
                onClick={doExportCodexZip}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 font-medium text-white hover:bg-indigo-700 disabled:opacity-40"
              >
                <Archive className="h-3.5 w-3.5" />
                {exportingCodexZip ? "打包生成中…" : `批量导出 ZIP (${selectedEmails.length})`}
              </button>
            </div>

            {preview && (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-xs text-slate-600">
                  <span>
                    {preview.filename}（共 <b>{preview.count}</b> 条）
                  </span>
                  <button
                    onClick={() => {
                      void copyToClipboard(preview.content).then((ok) =>
                        onToast(ok ? "已复制导出文本" : "复制失败，请手动选中文本框复制", ok ? "ok" : "err"),
                      );
                    }}
                    className="flex items-center gap-1 text-indigo-600 hover:underline"
                  >
                    <Copy className="h-3 w-3" /> 复制全部
                  </button>
                </div>
                <textarea
                  readOnly
                  rows={8}
                  value={preview.content}
                  className="w-full rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-[11px]"
                />
              </div>
            )}

            <div className="flex justify-end gap-2">
              <button
                disabled={busy}
                onClick={() => doExport(false)}
                className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                生成预览
              </button>
              <button
                disabled={busy}
                onClick={() => doExport(true)}
                className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                <Download className="h-3.5 w-3.5" /> 下载文件
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
