import { Save } from "lucide-react";
import { ProxyPoolTextarea } from "../ProxyPoolTextarea";

interface Props {
  values: Record<string, unknown>;
  loaded: boolean;
  saving: boolean;
  isDirty: boolean;
  dirtyCount: number;
  saveDisabled: boolean;
  onSetField: (key: string, value: unknown) => void;
  onSave: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function NetworkAndEmailSettingsCard({
  values,
  loaded,
  saving,
  isDirty,
  dirtyCount,
  saveDisabled,
  onSetField,
  onSave,
  onToast,
}: Props) {
  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold text-slate-900">代理网络基础设施配置</h2>
        <button
          disabled={saveDisabled}
          onClick={onSave}
          className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-45"
        >
          <Save className="h-3.5 w-3.5" />
          {!loaded ? "载入中…" : saving ? "保存中…" : isDirty ? `保存更改 (${dirtyCount})` : "已同步"}
        </button>
      </div>

      <div className="space-y-3 text-xs">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="sm:col-span-2">
            <label className="mb-1 block font-medium text-slate-600">默认本地代理（如 Clash / V2Ray）</label>
            <input
              value={String(values.local_proxy || "")}
              onChange={(e) => onSetField("local_proxy", e.target.value)}
              placeholder="http://127.0.0.1:<port>"
              className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-600">换代理自动重试次数</label>
            <input
              type="number"
              min={0}
              max={5}
              value={Number(values.proxy_auto_retry_count ?? 2)}
              onChange={(e) =>
                onSetField("proxy_auto_retry_count", Math.max(0, Math.min(5, Number(e.target.value) || 0)))
              }
              className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono outline-none focus:border-indigo-500"
            />
          </div>
        </div>

        <label className="inline-flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
          <input
            type="checkbox"
            checked={Boolean(values.auto_use_proxy_pool)}
            onChange={(e) => onSetField("auto_use_proxy_pool", e.target.checked)}
            className="rounded border-slate-300"
          />
          默认启用动态代理池轮换（协议任务遇 TLS/CF/代理超时自动切下一个节点重试）
        </label>

        <label className="flex items-start gap-2 rounded-lg border border-violet-100 bg-violet-50/40 px-2.5 py-2 text-xs text-slate-700 cursor-pointer">
          <input
            type="checkbox"
            checked={values.auto_refresh_at_with_rt !== false}
            onChange={(e) => onSetField("auto_refresh_at_with_rt", e.target.checked)}
            className="mt-0.5 rounded border-slate-300"
          />
          <span>
            <span className="font-medium text-slate-800">AT 过期时优先使用已保存的 RT 自动换新 Access Token</span>
            <span className="block text-[11px] text-amber-700 mt-0.5">
              测活 / 优惠检测 / 智商检测发现 AT 缺失或过期时，直接用 RT 换新并自动覆盖保存轮转后的新 RT；若同一 RT 同时导出给外部号池使用，请关闭此开关避免互相顶废。
            </span>
          </span>
        </label>

        <ProxyPoolTextarea
          label="认证/登录动态代理池"
          value={String(values.dynamic_proxies || "")}
          localProxy={String(values.local_proxy || "")}
          checkStripe={false}
          onChange={(v) => onSetField("dynamic_proxies", v)}
          onToast={onToast}
        />
      </div>
    </div>
  );
}
