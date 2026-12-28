import { useState } from "react";
import { Loader2, Play, Users, Workflow, X } from "lucide-react";
import { api } from "../../api/client";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import type { GroupStat } from "../../types";

interface Props {
  selectedEmails: string[];
  enabledStepCount: number;
  groups: GroupStat[];
  concurrency: number;
  useProxyPool: boolean;
  submitting: boolean;
  onChangeSelected: (emails: string[]) => void;
  onChangeConcurrency: (value: number) => void;
  onChangeUseProxyPool: (value: boolean) => void;
  onLaunch: () => void;
  onGoAccounts: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

const QUICK_FILTER_BUTTONS: Array<{ label: string; params: Record<string, string> }> = [
  { label: "全部无 2FA", params: { mfa: "no_mfa" } },
  { label: "无 Session", params: { stage: "no_session" } },
  { label: "未测智商", params: { iq: "unchecked" } },
  { label: "全部 Free", params: { account_type: "free" } },
  { label: "全部 Plus", params: { account_type: "plus" } },
  { label: "全部 Team", params: { account_type: "team" } },
];

export function PipelineTargetPreview({
  selectedEmails,
  enabledStepCount,
  groups,
  concurrency,
  useProxyPool,
  submitting,
  onChangeSelected,
  onChangeConcurrency,
  onChangeUseProxyPool,
  onLaunch,
  onGoAccounts,
  onToast,
}: Props) {
  const hideEmail = usePrivacyMask();
  const [showEmailPreview, setShowEmailPreview] = useState(false);
  const [loadingEmails, setLoadingEmails] = useState(false);

  const loadEmailsByFilter = async (label: string, params: Record<string, string>) => {
    setLoadingEmails(true);
    try {
      const res = await api.listMatchingEmails(params);
      onChangeSelected(res.emails || []);
      onToast(`已载入「${label}」共 ${res.emails?.length || 0} 个账号`);
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setLoadingEmails(false);
    }
  };

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-violet-100 text-violet-700">
              <Workflow className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900">节点式任务流水线</h2>
              <p className="text-[11px] text-slate-500">
                自由开关节点、拖拽调序；单号严格串行（任一步失败即停止该号），多号并发执行
              </p>
            </div>
          </div>

          <div className="mx-1 hidden h-6 w-px bg-slate-200 sm:block" />

          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 font-semibold text-indigo-900">
              <Users className="h-3.5 w-3.5 text-indigo-600" />
              目标账号 <span className="font-mono">{selectedEmails.length}</span> 个
            </span>

            {selectedEmails.length > 0 && (
              <>
                <button
                  type="button"
                  onClick={() => setShowEmailPreview((v) => !v)}
                  className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
                >
                  {showEmailPreview ? "收起名单" : "查看名单"}
                </button>
                <button
                  type="button"
                  onClick={() => onChangeSelected([])}
                  className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-rose-600 hover:bg-rose-50"
                >
                  清空
                </button>
              </>
            )}

            <button
              type="button"
              onClick={onGoAccounts}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-indigo-700 hover:bg-indigo-50"
            >
              去账号页勾选
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 text-xs">
          <label className="flex items-center gap-1 text-slate-600">
            并发
            <input
              type="number"
              min={1}
              max={8}
              value={concurrency}
              onChange={(e) => onChangeConcurrency(Math.max(1, Math.min(8, Number(e.target.value) || 4)))}
              className="w-12 rounded-lg border border-slate-200 bg-white px-1.5 py-1 text-center font-mono text-xs"
            />
          </label>
          <label className="flex items-center gap-1 text-slate-600 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={useProxyPool}
              onChange={(e) => onChangeUseProxyPool(e.target.checked)}
              className="rounded border-slate-300"
            />
            代理池轮换
          </label>
          <button
            type="button"
            disabled={submitting || selectedEmails.length === 0 || enabledStepCount === 0}
            onClick={onLaunch}
            className="inline-flex items-center gap-1.5 rounded-xl bg-violet-600 px-4 py-2 text-xs font-semibold text-white shadow-xs hover:bg-violet-700 disabled:opacity-40"
          >
            {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
            启动流水线（{selectedEmails.length} 号 · {enabledStepCount} 步）
          </button>
        </div>
      </div>

      {/* Quick account loaders */}
      <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2.5 text-[11px]">
        <span className="text-slate-400 mr-1">快捷载入账号：</span>
        {QUICK_FILTER_BUTTONS.map((btn) => (
          <button
            key={btn.label}
            type="button"
            disabled={loadingEmails}
            onClick={() => void loadEmailsByFilter(btn.label, btn.params)}
            className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-slate-700 hover:bg-slate-100 disabled:opacity-50"
          >
            {btn.label}
          </button>
        ))}
        {groups.length > 0 && (
          <select
            disabled={loadingEmails}
            value=""
            onChange={(e) => {
              const g = e.target.value;
              if (g) void loadEmailsByFilter(`分组「${g}」`, { group: g });
            }}
            className="rounded-md border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700 outline-none"
          >
            <option value="">按分组载入…</option>
            {groups.map((g) => (
              <option key={g.name} value={g.name}>
                {g.name || "(未分组)"} ({g.count})
              </option>
            ))}
          </select>
        )}
      </div>

      {showEmailPreview && selectedEmails.length > 0 && (
        <div className="mt-2.5 max-h-28 overflow-y-auto rounded-xl border border-slate-100 bg-slate-50 p-2">
          <div className="flex flex-wrap gap-1.5">
            {selectedEmails.slice(0, 80).map((em) => (
              <span
                key={em}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-0.5 font-mono text-[11px] text-slate-700"
              >
                {maskEmail(em, hideEmail)}
                <button
                  type="button"
                  onClick={() => onChangeSelected(selectedEmails.filter((x) => x !== em))}
                  className="text-slate-400 hover:text-rose-600"
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            ))}
            {selectedEmails.length > 80 && (
              <span className="self-center px-2 text-[11px] text-slate-400">
                … 还有 {selectedEmails.length - 80} 个账号
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
