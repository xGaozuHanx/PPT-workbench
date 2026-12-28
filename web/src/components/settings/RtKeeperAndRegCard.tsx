import { Clock, Play, Sliders, Volume2 } from "lucide-react";
import type { RtKeeperStatus } from "../../types";
import { playSuccessChime } from "../../utils/sound";

interface Props {
  values: Record<string, unknown>;
  saving: boolean;
  saveDisabled?: boolean;
  rtKeeper: RtKeeperStatus | null;
  runningRtKeeper: boolean;
  onSetField: (key: string, value: unknown) => void;
  onRunRtKeeperNow: () => void;
  onSave: () => void;
}

export function RtKeeperAndRegCard({
  values,
  saving,
  saveDisabled,
  rtKeeper,
  runningRtKeeper,
  onSetField,
  onRunRtKeeperNow,
  onSave,
}: Props) {
  const isSaveDisabled = saveDisabled ?? saving;
  return (
    <div className="space-y-4 text-xs">
      {/* Scheduled Background RT-to-AT Auto-Refresh Keeper */}
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <Clock className="h-4 w-4 text-violet-600" /> 后台定时 RT 自动续期（AT 保活）
            </div>
            {rtKeeper && (
              <span
                className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                  rtKeeper.enabled
                    ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                    : "bg-slate-100 text-slate-500"
                }`}
              >
                {rtKeeper.enabled ? "已开启" : "未开启"}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={runningRtKeeper}
              onClick={onRunRtKeeperNow}
              className="inline-flex items-center gap-1 rounded-lg border border-violet-200 bg-violet-50 px-2.5 py-1 text-xs font-medium text-violet-700 hover:bg-violet-100 disabled:opacity-50"
            >
              <Play className="h-3 w-3" /> {runningRtKeeper ? "巡检中…" : "立即巡检一次"}
            </button>
            <button
              type="button"
              disabled={isSaveDisabled}
              onClick={onSave}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-45"
            >
              保存
            </button>
          </div>
        </div>

        <label className="flex items-start gap-2 text-slate-700 cursor-pointer">
          <input
            type="checkbox"
            checked={Boolean(values.rt_keeper_enabled)}
            onChange={(e) => onSetField("rt_keeper_enabled", e.target.checked)}
            className="mt-0.5 rounded border-slate-300"
          />
          <span>
            启用后台定时巡检（自动扫描「已有 RT 且 AT 缺失或即将过期」的账号，静默换新 AT 并覆盖保存轮转后的新 RT）
            <span className="block text-[11px] text-amber-600 mt-0.5">
              注意：仅建议给本地工作台自用账号开启；若 RT 已同步导给外部号池请保持关闭。
            </span>
          </span>
        </label>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div>
            <label className="mb-1 block font-medium text-slate-600">巡检周期 (小时)</label>
            <input
              type="number"
              min={1}
              max={72}
              value={Number(values.rt_keeper_interval_hours ?? 6)}
              onChange={(e) =>
                onSetField("rt_keeper_interval_hours", Math.max(1, Math.min(72, Number(e.target.value) || 6)))
              }
              className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-600">提前续期阈值 (小时)</label>
            <input
              type="number"
              min={1}
              max={168}
              value={Number(values.rt_keeper_lead_hours ?? 24)}
              onChange={(e) =>
                onSetField("rt_keeper_lead_hours", Math.max(1, Math.min(168, Number(e.target.value) || 24)))
              }
              className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block font-medium text-slate-600">后台并发数</label>
            <input
              type="number"
              min={1}
              max={4}
              value={Number(values.rt_keeper_concurrency ?? 2)}
              onChange={(e) =>
                onSetField("rt_keeper_concurrency", Math.max(1, Math.min(4, Number(e.target.value) || 2)))
              }
              className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
            />
          </div>
        </div>

        {rtKeeper && (
          <div className="rounded-xl bg-slate-50 px-3 py-2 text-[11px] text-slate-600 space-y-1">
            <div className="flex flex-wrap gap-x-4 gap-y-1">
              <span>
                已有 RT 账号：<b className="font-mono text-slate-800">{rtKeeper.total_rt_accounts}</b>
              </span>
              <span>
                待续期（缺失或 {rtKeeper.lead_hours}h 内过期）：
                <b className={`font-mono ${rtKeeper.due_count > 0 ? "text-violet-700" : "text-emerald-700"}`}>
                  {rtKeeper.due_count}
                </b>
              </span>
              {rtKeeper.next_run_at && <span>下次巡检：{rtKeeper.next_run_at.replace("T", " ").slice(5, 16)}</span>}
            </div>
            {rtKeeper.last_summary && (
              <div className="text-slate-500">
                最近结果（{rtKeeper.last_run_at ? rtKeeper.last_run_at.replace("T", " ").slice(5, 16) : "-"}）：
                {rtKeeper.last_summary}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Browser Registration Defaults & Sound */}
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
            <Sliders className="h-4 w-4 text-violet-600" /> 新号注册默认参数与提示音
          </div>
          <button
            disabled={isSaveDisabled}
            onClick={onSave}
            className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-45"
          >
            保存
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
          <label className="inline-flex items-center gap-2 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={values.headless !== false}
              onChange={(e) => onSetField("headless", e.target.checked)}
              className="rounded border-slate-300"
            />
            无头浏览器 (Headless)
          </label>
          <label className="inline-flex items-center gap-2 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={values.block_chatgpt_frontend !== false}
              onChange={(e) => onSetField("block_chatgpt_frontend", e.target.checked)}
              className="rounded border-slate-300"
            />
            拦截前端冗余资源
          </label>
          <label className="inline-flex items-center gap-2 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(values.bandwidth_saver)}
              onChange={(e) => onSetField("bandwidth_saver", e.target.checked)}
              className="rounded border-slate-300"
            />
            极速省流模式
          </label>
          <label className="inline-flex items-center gap-2 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(values.low_traffic_api)}
              onChange={(e) => onSetField("low_traffic_api", e.target.checked)}
              className="rounded border-slate-300"
            />
            低流量 API 模式
          </label>
          <label className="inline-flex items-center gap-2 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={values.auto_register_mfa !== false}
              onChange={(e) => onSetField("auto_register_mfa", e.target.checked)}
              className="rounded border-slate-300"
            />
            注册后自动开 2FA
          </label>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 pt-2 border-t border-slate-100">
          <div>
            <label className="mb-1 block font-medium text-slate-600">默认注册优惠活动（留空=极速直进）</label>
            <input
              value={String(values.signup_promo_campaign ?? "")}
              onChange={(e) => onSetField("signup_promo_campaign", e.target.value)}
              placeholder="留空极速注册（或填 plus-1-month-free）"
              className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
            />
          </div>
          <div className="flex items-end justify-between gap-2 pb-1">
            <label className="inline-flex items-center gap-2 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={values.success_sound_enabled !== false}
                onChange={(e) => onSetField("success_sound_enabled", e.target.checked)}
                className="rounded border-slate-300"
              />
              任务完成成功提示音
            </label>
            <button
              type="button"
              onClick={() => playSuccessChime()}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
            >
              <Volume2 className="h-3.5 w-3.5 text-indigo-600" /> 试听
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
