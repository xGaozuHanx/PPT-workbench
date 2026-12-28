import { useState } from "react";
import { Bookmark, BookmarkPlus, X } from "lucide-react";
import { api } from "../../api/client";
import type { PipelinePreset, PipelineStepItem } from "../../types";
import { ConfirmDialog } from "../ConfirmDialog";

interface Props {
  steps: PipelineStepItem[];
  enabledStepCount: number;
  builtinPresets: PipelinePreset[];
  customPresets: PipelinePreset[];
  onChangeCustomPresets: (next: PipelinePreset[]) => void;
  onApplyPreset: (preset: PipelinePreset) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function PipelinePresetsBar({
  steps,
  enabledStepCount,
  builtinPresets,
  customPresets,
  onChangeCustomPresets,
  onApplyPreset,
  onToast,
}: Props) {
  const [saveDialogOpen, setSaveDialogOpen] = useState(false);

  const handleOpenSaveDialog = () => {
    if (steps.length === 0) {
      onToast("当前流水线没有任何节点，无法保存", "err");
      return;
    }
    setSaveDialogOpen(true);
  };

  const confirmSaveCustomPreset = async (name?: string) => {
    setSaveDialogOpen(false);
    const clean = (name || "").trim();
    if (!clean) return;
    const newPreset: PipelinePreset = {
      id: `custom_${Date.now().toString(36)}`,
      name: clean,
      builtin: false,
      steps: steps.map((s) => ({ id: s.id, enabled: s.enabled, config: s.config })),
    };
    const next = [...customPresets, newPreset];
    try {
      await api.updateSettings({ pipeline_presets: next });
      onChangeCustomPresets(next);
      onToast(`已保存自定义预设「${newPreset.name}」`);
    } catch (e) {
      onToast(String(e), "err");
    }
  };

  const handleDeleteCustomPreset = async (presetId: string) => {
    const next = customPresets.filter((p) => p.id !== presetId);
    try {
      await api.updateSettings({ pipeline_presets: next });
      onChangeCustomPresets(next);
      onToast("已删除该自定义预设");
    } catch (e) {
      onToast(String(e), "err");
    }
  };

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-slate-200 bg-white px-4 py-2.5 text-xs shadow-2xs">
        <span className="inline-flex items-center gap-1 font-semibold text-slate-700">
          <Bookmark className="h-3.5 w-3.5 text-violet-600" />
          预设模板：
        </span>
        {builtinPresets.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => onApplyPreset(p)}
            className="rounded-lg border border-violet-200/80 bg-violet-50/50 px-2.5 py-1 text-[11px] font-medium text-violet-800 hover:bg-violet-100/70"
          >
            {p.name}
          </button>
        ))}
        {customPresets.map((p) => (
          <span
            key={p.id}
            className="inline-flex items-center rounded-lg border border-indigo-200 bg-indigo-50/60 text-[11px] font-medium text-indigo-800"
          >
            <button type="button" onClick={() => onApplyPreset(p)} className="px-2.5 py-1 hover:underline">
              {p.name}
            </button>
            <button
              type="button"
              onClick={() => void handleDeleteCustomPreset(p.id)}
              title="删除自定义预设"
              className="border-l border-indigo-200 px-1.5 py-1 text-indigo-400 hover:text-rose-600"
            >
              <X className="h-3 w-3" />
            </button>
          </span>
        ))}
        <button
          type="button"
          onClick={handleOpenSaveDialog}
          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
        >
          <BookmarkPlus className="h-3.5 w-3.5 text-indigo-600" />
          保存当前为预设
        </button>
      </div>

      <ConfirmDialog
        open={saveDialogOpen}
        options={{
          title: "保存自定义流水线预设",
          description: `将当前编排的 ${steps.length} 个节点（已启用 ${enabledStepCount} 个）保存到预设模板中。`,
          inputLabel: "预设名称",
          inputPlaceholder: "例如：注册 + 2FA + 智商检测",
          defaultValue: "我的流水线",
          confirmLabel: "保存预设",
        }}
        onConfirm={(val) => void confirmSaveCustomPreset(val)}
        onCancel={() => setSaveDialogOpen(false)}
      />
    </>
  );
}
