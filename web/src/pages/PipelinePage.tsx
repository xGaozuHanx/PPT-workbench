import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Workflow } from "lucide-react";
import { api } from "../api/client";
import { PipelineLiveMonitor } from "../components/pipeline/PipelineLiveMonitor";
import { PipelineNodeToolbox } from "../components/pipeline/PipelineNodeToolbox";
import { PipelinePresetsBar } from "../components/pipeline/PipelinePresetsBar";
import { PipelineStepCard } from "../components/pipeline/PipelineStepCard";
import { PipelineTargetPreview } from "../components/pipeline/PipelineTargetPreview";
import type { PushToastOptions, ToastTone } from "../hooks/useToastStack";
import {
  buildHeroSmsCacheKey,
  getCachedHeroSmsStatus,
  isHeroSmsConfigured,
  setCachedHeroSmsStatus,
} from "../utils/heroSmsCache";
import type {
  GroupStat,
  HeroSmsCountryQuote,
  PipelineNodeDef,
  PipelinePreset,
  PipelineStepItem,
  TaskRecord,
} from "../types";

interface Props {
  selectedEmails: string[];
  onChangeSelected: (emails: string[]) => void;
  tasks: TaskRecord[];
  focusTaskRequest?: { seq: number; taskId: string } | null;
  onRunTask: (kind: string, emails: string[], config?: Record<string, unknown>) => Promise<TaskRecord | null | void> | void;
  onCancelTask: (taskId: string) => void;
  onRetryFailed: (taskId: string) => void;
  onGoAccounts: () => void;
  onToast: (msg: string, tone?: ToastTone, options?: PushToastOptions) => void;
}

let uidSeq = 1;
const makeUid = (id: string) => `${id}_${Date.now().toString(36)}_${uidSeq++}`;
const PIPELINE_DRAFT_STORAGE_KEY = "workbench_pipeline_draft_v1";

function hydrateSteps(
  rawSteps: Array<{ id: string; enabled?: boolean; config?: Record<string, unknown> }>,
  defMap: Map<string, PipelineNodeDef>,
): PipelineStepItem[] {
  return rawSteps
    .filter((s) => s && typeof s.id === "string" && defMap.has(s.id))
    .map((s) => ({
      uid: makeUid(s.id),
      id: s.id,
      enabled: s.enabled !== false,
      config: { ...(defMap.get(s.id)?.default_config || {}), ...(s.config || {}) },
    }));
}

export function PipelinePage({
  selectedEmails,
  onChangeSelected,
  tasks,
  focusTaskRequest,
  onRunTask,
  onCancelTask,
  onRetryFailed,
  onGoAccounts,
  onToast,
}: Props) {
  const [catalog, setCatalog] = useState<PipelineNodeDef[]>([]);
  const [builtinPresets, setBuiltinPresets] = useState<PipelinePreset[]>([]);
  const [customPresets, setCustomPresets] = useState<PipelinePreset[]>([]);
  const [groups, setGroups] = useState<GroupStat[]>([]);
  const [heroSmsReady, setHeroSmsReady] = useState(false);
  const [heroCountries, setHeroCountries] = useState<HeroSmsCountryQuote[]>([]);
  const [heroBalance, setHeroBalance] = useState<number | null>(null);
  const [heroDefaultCountry, setHeroDefaultCountry] = useState(0);
  const [loadingHeroCountries, setLoadingHeroCountries] = useState(false);

  const [steps, setSteps] = useState<PipelineStepItem[]>([]);
  const [draftHydrated, setDraftHydrated] = useState(false);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null);
  const [expandedUid, setExpandedUid] = useState<string | null>(null);
  const [concurrency, setConcurrency] = useState(4);
  const [useProxyPool, setUseProxyPool] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [activeTaskId, setActiveTaskId] = useState("");

  const nodeMap = useMemo(() => new Map(catalog.map((n) => [n.id, n])), [catalog]);

  const heroFetchedOnceRef = useRef(false);
  const loadHeroCountries = useCallback(
    (silent = true, force = false) => {
      const cacheKey = buildHeroSmsCacheKey({});
      if (!force) {
        const cached = getCachedHeroSmsStatus(cacheKey);
        if (cached) {
          setHeroCountries(cached.countries || []);
          setHeroBalance(typeof cached.balance === "number" ? cached.balance : null);
          setHeroDefaultCountry(Number(cached.default_country || 0));
          heroFetchedOnceRef.current = true;
          return;
        }
      }
      setLoadingHeroCountries(true);
      api
        .fetchHeroSmsStatus({})
        .then((res) => {
          setCachedHeroSmsStatus(cacheKey, res);
          setHeroCountries(res.countries || []);
          setHeroBalance(typeof res.balance === "number" ? res.balance : null);
          setHeroDefaultCountry(Number(res.default_country || 0));
          heroFetchedOnceRef.current = true;
          if (!silent) onToast(`已刷新 HeroSMS：余额 $${res.balance.toFixed(2)} · 有库存 ${res.in_stock_countries} 国`);
        })
        .catch((e) => {
          if (!silent) onToast(String(e), "err");
        })
        .finally(() => setLoadingHeroCountries(false));
    },
    [onToast],
  );

  useEffect(() => {
    Promise.all([
      api.getPipelineCatalog().catch(() => ({ nodes: [], default_presets: [] })),
      api.getSettings().catch(() => ({ values: {} })),
      api.queryAccounts({ page: 1, page_size: 1 }).catch(() => ({ groups: [] as GroupStat[] })),
    ]).then(([cat, settingsRes, acctRes]) => {
      setCatalog(cat.nodes || []);
      setBuiltinPresets(cat.default_presets || []);
      setGroups(acctRes.groups || []);

      const vals = (settingsRes.values || {}) as Record<string, unknown>;
      if (typeof vals.auto_use_proxy_pool === "boolean") setUseProxyPool(vals.auto_use_proxy_pool);
      setHeroSmsReady(isHeroSmsConfigured(vals));
      setHeroDefaultCountry(Math.max(0, Math.floor(Number(vals.hero_sms_default_country || 0))));
      setCustomPresets(Array.isArray(vals.pipeline_presets) ? (vals.pipeline_presets as PipelinePreset[]) : []);

      const defMap = new Map((cat.nodes || []).map((n) => [n.id, n]));
      let restored = false;
      try {
        const rawDraft = window.localStorage.getItem(PIPELINE_DRAFT_STORAGE_KEY);
        if (rawDraft) {
          const parsed = JSON.parse(rawDraft) as {
            steps?: Array<{ id: string; enabled?: boolean; config?: Record<string, unknown> }>;
            concurrency?: number;
            useProxyPool?: boolean;
          };
          if (Array.isArray(parsed.steps) && parsed.steps.length > 0) {
            setSteps(hydrateSteps(parsed.steps, defMap));
            restored = true;
          }
          if (typeof parsed.concurrency === "number" && parsed.concurrency >= 1 && parsed.concurrency <= 8) {
            setConcurrency(parsed.concurrency);
          }
          if (typeof parsed.useProxyPool === "boolean") setUseProxyPool(parsed.useProxyPool);
        }
      } catch {}

      if (!restored) {
        const initialPreset = (cat.default_presets || [])[1] || (cat.default_presets || [])[0];
        if (initialPreset?.steps?.length) {
          setSteps(hydrateSteps(initialPreset.steps, defMap));
        }
      }
      setDraftHydrated(true);
    });
  }, []);

  useEffect(() => {
    if (!draftHydrated) return;
    try {
      window.localStorage.setItem(
        PIPELINE_DRAFT_STORAGE_KEY,
        JSON.stringify({
          steps: steps.map((s) => ({ id: s.id, enabled: s.enabled, config: s.config })),
          concurrency,
          useProxyPool,
        }),
      );
    } catch {}
  }, [draftHydrated, steps, concurrency, useProxyPool]);

  const pipelineTasks = useMemo(() => tasks.filter((t) => t.kind === "pipeline"), [tasks]);
  useEffect(() => {
    if (!activeTaskId && pipelineTasks.length > 0) setActiveTaskId(pipelineTasks[0].task_id);
  }, [activeTaskId, pipelineTasks]);

  useEffect(() => {
    if (focusTaskRequest?.taskId) {
      setActiveTaskId(focusTaskRequest.taskId);
    }
  }, [focusTaskRequest]);

  const enabledSteps = useMemo(() => steps.filter((s) => s.enabled), [steps]);
  const hasPhoneVerifyStep = useMemo(() => steps.some((s) => s.id === "phone_verify"), [steps]);
  useEffect(() => {
    if (!heroSmsReady || !hasPhoneVerifyStep || heroFetchedOnceRef.current) return;
    loadHeroCountries(true, false);
  }, [heroSmsReady, hasPhoneVerifyStep, loadHeroCountries]);

  const applyPreset = (preset: PipelinePreset) => {
    setSteps(
      preset.steps.map((s) => ({
        uid: makeUid(s.id),
        id: s.id,
        enabled: s.enabled !== false,
        config: { ...(nodeMap.get(s.id)?.default_config || {}), ...(s.config || {}) },
      })),
    );
    setExpandedUid(null);
    onToast(`已载入预设「${preset.name}」`);
  };

  const addNode = (nodeId: string) => {
    const def = nodeMap.get(nodeId);
    setSteps((prev) => [...prev, { uid: makeUid(nodeId), id: nodeId, enabled: true, config: { ...(def?.default_config || {}) } }]);
  };

  const reorderStep = (fromIdx: number, toIdx: number) => {
    if (fromIdx === toIdx || toIdx < 0 || toIdx >= steps.length) return;
    setSteps((prev) => {
      const next = [...prev];
      const [moved] = next.splice(fromIdx, 1);
      next.splice(toIdx, 0, moved);
      return next;
    });
  };

  const handleLaunch = async () => {
    if (selectedEmails.length === 0) return onToast("请先选择要执行的目标账号", "err");
    if (enabledSteps.length === 0) return onToast("请至少启用 1 个流水线节点", "err");
    setSubmitting(true);
    try {
      const rec = await onRunTask("pipeline", selectedEmails, {
        concurrency,
        use_proxy_pool: useProxyPool,
        steps: steps.map((s) => ({ id: s.id, enabled: s.enabled, config: s.config })),
      });
      if (rec && typeof rec === "object" && "task_id" in rec && rec.task_id) setActiveTaskId(rec.task_id);
    } finally {
      setSubmitting(false);
    }
  };

  let enabledCounter = 0;
  const stepNumbers = steps.map((s) => (s.enabled ? ++enabledCounter : 0));

  return (
    <div className="space-y-4">
      <PipelineTargetPreview
        selectedEmails={selectedEmails}
        enabledStepCount={enabledSteps.length}
        groups={groups}
        concurrency={concurrency}
        useProxyPool={useProxyPool}
        submitting={submitting}
        onChangeSelected={onChangeSelected}
        onChangeConcurrency={setConcurrency}
        onChangeUseProxyPool={setUseProxyPool}
        onLaunch={() => void handleLaunch()}
        onGoAccounts={onGoAccounts}
        onToast={onToast}
      />

      <PipelinePresetsBar
        steps={steps}
        enabledStepCount={enabledSteps.length}
        builtinPresets={builtinPresets}
        customPresets={customPresets}
        onChangeCustomPresets={setCustomPresets}
        onApplyPreset={applyPreset}
        onToast={onToast}
      />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="lg:col-span-7 space-y-3">
          <div className="flex items-center justify-between px-1">
            <div className="text-xs font-semibold text-slate-800">
              当前流水线编排（共 {steps.length} 个节点 · 已启用{" "}
              <span className="font-mono text-violet-700">{enabledSteps.length}</span> 个）
            </div>
            {steps.length > 0 && (
              <div className="flex items-center gap-2 text-[11px]">
                <button type="button" onClick={() => setSteps((p) => p.map((s) => ({ ...s, enabled: true })))} className="text-indigo-600 hover:underline">
                  全部开启
                </button>
                <button type="button" onClick={() => setSteps((p) => p.map((s) => ({ ...s, enabled: false })))} className="text-slate-500 hover:underline">
                  全部关闭
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const snapshot = steps.map((s) => ({ ...s, config: { ...s.config } }));
                    const prevExpanded = expandedUid;
                    setSteps([]);
                    setExpandedUid(null);
                    onToast(`已清空画布（原 ${snapshot.length} 个节点）`, "info", {
                      durationMs: 8000,
                      action: {
                        label: "撤销",
                        onClick: () => {
                          setSteps(snapshot);
                          setExpandedUid(prevExpanded);
                          onToast("已恢复流水线画布");
                        },
                      },
                    });
                  }}
                  className="text-rose-600 hover:underline"
                >
                  清空画布
                </button>
              </div>
            )}
          </div>

          {steps.length === 0 ? (
            <div className="flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-slate-200 bg-white py-14 text-center">
              <Workflow className="mb-2 h-8 w-8 text-slate-300" />
              <p className="text-sm font-medium text-slate-600">流水线画布为空</p>
              <p className="mt-1 text-xs text-slate-400">从上方选择一个预设模板，或在右侧「节点库」点击添加步骤</p>
            </div>
          ) : (
            <div className="space-y-0">
              {steps.map((step, idx) => (
                <PipelineStepCard
                  key={step.uid}
                  step={step}
                  def={nodeMap.get(step.id)}
                  index={idx}
                  totalSteps={steps.length}
                  stepNum={stepNumbers[idx]}
                  isExpanded={expandedUid === step.uid}
                  isDragTarget={dragOverIndex === idx && dragIndex !== idx}
                  heroSmsReady={heroSmsReady}
                  heroCountries={heroCountries}
                  heroBalance={heroBalance}
                  heroDefaultCountry={heroDefaultCountry}
                  loadingHeroCountries={loadingHeroCountries}
                  onDragStart={() => setDragIndex(idx)}
                  onDragOver={() => {
                    if (dragOverIndex !== idx) setDragOverIndex(idx);
                  }}
                  onDragLeave={() => {
                    if (dragOverIndex === idx) setDragOverIndex(null);
                  }}
                  onDrop={() => {
                    if (dragIndex !== null && dragIndex !== idx) reorderStep(dragIndex, idx);
                    setDragIndex(null);
                    setDragOverIndex(null);
                  }}
                  onDragEnd={() => {
                    setDragIndex(null);
                    setDragOverIndex(null);
                  }}
                  onToggleStep={() => setSteps((p) => p.map((s) => (s.uid === step.uid ? { ...s, enabled: !s.enabled } : s)))}
                  onMoveUp={() => reorderStep(idx, idx - 1)}
                  onMoveDown={() => reorderStep(idx, idx + 1)}
                  onToggleExpand={() => setExpandedUid(expandedUid === step.uid ? null : step.uid)}
                  onRemoveStep={() => {
                    setSteps((p) => p.filter((s) => s.uid !== step.uid));
                    if (expandedUid === step.uid) setExpandedUid(null);
                  }}
                  onRefreshHeroCountries={() => loadHeroCountries(false, true)}
                  onUpdateConfig={(patch) =>
                    setSteps((p) => p.map((s) => (s.uid === step.uid ? { ...s, config: { ...s.config, ...patch } } : s)))
                  }
                />
              ))}
            </div>
          )}
        </div>

        <div className="lg:col-span-5 space-y-4">
          <PipelineNodeToolbox catalog={catalog} steps={steps} onAddNode={addNode} />
          <PipelineLiveMonitor
            pipelineTasks={pipelineTasks}
            activeTaskId={activeTaskId}
            onChangeActiveTaskId={setActiveTaskId}
            onCancelTask={onCancelTask}
            onRetryFailed={onRetryFailed}
          />
        </div>
      </div>
    </div>
  );
}
