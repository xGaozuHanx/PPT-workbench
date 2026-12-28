import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  GripVertical,
  SlidersHorizontal,
  Trash2,
  Workflow,
} from "lucide-react";
import type { HeroSmsCountryQuote, PipelineNodeDef, PipelineStepItem } from "../../types";
import { PipelineNodeInspector, summarizeStepConfig } from "./PipelineNodeInspector";
import { NODE_ICONS } from "./PipelineNodeToolbox";

export interface PipelineStepCardProps {
  step: PipelineStepItem;
  def?: PipelineNodeDef;
  index: number;
  totalSteps: number;
  stepNum: number;
  isExpanded: boolean;
  isDragTarget: boolean;
  heroSmsReady: boolean;
  heroCountries: HeroSmsCountryQuote[];
  heroBalance: number | null;
  heroDefaultCountry: number;
  loadingHeroCountries: boolean;
  onDragStart: () => void;
  onDragOver: () => void;
  onDragLeave: () => void;
  onDrop: () => void;
  onDragEnd: () => void;
  onToggleStep: () => void;
  onMoveUp: () => void;
  onMoveDown: () => void;
  onToggleExpand: () => void;
  onRemoveStep: () => void;
  onRefreshHeroCountries: () => void;
  onUpdateConfig: (patch: Record<string, unknown>) => void;
}

export function PipelineStepCard({
  step,
  def,
  index,
  totalSteps,
  stepNum,
  isExpanded,
  isDragTarget,
  heroSmsReady,
  heroCountries,
  heroBalance,
  heroDefaultCountry,
  loadingHeroCountries,
  onDragStart,
  onDragOver,
  onDragLeave,
  onDrop,
  onDragEnd,
  onToggleStep,
  onMoveUp,
  onMoveDown,
  onToggleExpand,
  onRemoveStep,
  onRefreshHeroCountries,
  onUpdateConfig,
}: PipelineStepCardProps) {
  const Icon = NODE_ICONS[step.id] || Workflow;
  const tags = summarizeStepConfig(step.id, step.config);
  const isBrowser = def?.pool === "browser";

  return (
    <div>
      <div
        draggable
        onDragStart={onDragStart}
        onDragOver={(e) => {
          e.preventDefault();
          onDragOver();
        }}
        onDragLeave={onDragLeave}
        onDrop={(e) => {
          e.preventDefault();
          onDrop();
        }}
        onDragEnd={onDragEnd}
        className={`rounded-2xl border transition ${
          isDragTarget
            ? "border-violet-500 ring-2 ring-violet-200 bg-violet-50/40"
            : step.enabled
              ? "border-slate-200 bg-white shadow-2xs"
              : "border-dashed border-slate-200 bg-slate-50/70 opacity-65"
        }`}
      >
        <div className="flex items-center gap-2.5 px-3.5 py-3">
          <span
            title="按住拖拽调整顺序"
            className="cursor-grab text-slate-300 hover:text-slate-500 active:cursor-grabbing"
          >
            <GripVertical className="h-4 w-4" />
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={step.enabled}
            onClick={onToggleStep}
            title={step.enabled ? "点击关闭（跳过此步）" : "点击启用此步"}
            className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition ${
              step.enabled ? "bg-violet-600" : "bg-slate-300"
            }`}
          >
            <span
              className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition ${
                step.enabled ? "translate-x-4.5" : "translate-x-0.5"
              }`}
            />
          </button>

          <div
            className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-xl font-mono text-xs font-bold ${
              step.enabled ? "bg-violet-100 text-violet-700" : "bg-slate-200 text-slate-500"
            }`}
          >
            {step.enabled ? stepNum : "—"}
          </div>

          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <Icon className="h-3.5 w-3.5 text-slate-600 shrink-0" />
              <span className="text-xs font-bold text-slate-900">{def?.label || step.id}</span>
              <span
                className={`rounded-full px-1.5 py-0.2 text-[10px] font-medium ${
                  isBrowser
                    ? "bg-sky-50 text-sky-700 border border-sky-200"
                    : "bg-emerald-50 text-emerald-700 border border-emerald-200"
                }`}
              >
                {isBrowser ? "浏览器" : "纯 HTTP"}
              </span>
              {!step.enabled && (
                <span className="rounded-full bg-slate-200 px-1.5 py-0.2 text-[10px] font-medium text-slate-600">
                  已跳过
                </span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1">
              {tags.map((t) => (
                <span key={t} className="rounded bg-slate-100 px-1.5 py-0.2 text-[10px] text-slate-600">
                  {t}
                </span>
              ))}
            </div>
          </div>

          <div className="flex items-center gap-1 shrink-0">
            <button
              type="button"
              disabled={index === 0}
              onClick={onMoveUp}
              title="上移"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700 disabled:opacity-25"
            >
              <ArrowUp className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              disabled={index === totalSteps - 1}
              onClick={onMoveDown}
              title="下移"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700 disabled:opacity-25"
            >
              <ArrowDown className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={onToggleExpand}
              title="展开/收起节点参数"
              className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition ${
                isExpanded
                  ? "border-indigo-300 bg-indigo-50 text-indigo-700"
                  : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
              }`}
            >
              <SlidersHorizontal className="h-3 w-3" />
              参数
              {isExpanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
            </button>
            <button
              type="button"
              onClick={onRemoveStep}
              title="移除此节点"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {isExpanded && (
          <div className="border-t border-slate-100 bg-slate-50/70 px-4 py-3 rounded-b-2xl">
            {def?.description && <p className="mb-2.5 text-[11px] text-slate-500">{def.description}</p>}
            <PipelineNodeInspector
              step={step}
              heroSmsReady={heroSmsReady}
              heroCountries={heroCountries}
              heroBalance={heroBalance}
              heroDefaultCountry={heroDefaultCountry}
              loadingHeroCountries={loadingHeroCountries}
              onRefreshHeroCountries={onRefreshHeroCountries}
              onUpdateConfig={onUpdateConfig}
            />
          </div>
        )}
      </div>

      {index < totalSteps - 1 && (
        <div className="flex justify-center py-1">
          <div className="flex flex-col items-center">
            <div className="h-2.5 w-0.5 bg-violet-200" />
            <ArrowDown className="h-3.5 w-3.5 -mt-1 text-violet-400" />
          </div>
        </div>
      )}
    </div>
  );
}
