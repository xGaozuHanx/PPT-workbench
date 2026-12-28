import { useMemo } from "react";
import {
  Activity,
  Brain,
  FolderInput,
  KeyRound,
  Lock,
  LogIn,
  LogOut,
  Phone,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  UserPlus,
  Workflow,
} from "lucide-react";
import type { PipelineNodeDef, PipelineStepItem } from "../../types";

export const CATEGORY_META: Record<string, { label: string; color: string }> = {
  account: { label: "账号基础", color: "text-indigo-700 bg-indigo-50 border-indigo-200" },
  security: { label: "安全与接码", color: "text-emerald-700 bg-emerald-50 border-emerald-200" },
  check: { label: "测活与资格", color: "text-amber-700 bg-amber-50 border-amber-200" },
  action: { label: "授权与归档", color: "text-violet-700 bg-violet-50 border-violet-200" },
};

export const NODE_ICONS: Record<string, typeof Workflow> = {
  register: UserPlus,
  protocol_login: LogIn,
  rt_refresh: RefreshCw,
  protocol_mfa: ShieldCheck,
  rotate_mfa: RefreshCw,
  password_update: Lock,
  phone_verify: Phone,
  logout_devices: LogOut,
  liveness: Activity,
  iq_check: Brain,
  quota_check: Activity,
  promo_check: Sparkles,
  rt_auth: KeyRound,
  set_group: FolderInput,
};

interface Props {
  catalog: PipelineNodeDef[];
  steps: PipelineStepItem[];
  onAddNode: (nodeId: string) => void;
}

export function PipelineNodeToolbox({ catalog, steps, onAddNode }: Props) {
  const catalogByCategory = useMemo(() => {
    const order = ["account", "security", "check", "action"];
    return order
      .map((cat) => ({
        cat,
        meta: CATEGORY_META[cat] || { label: cat, color: "text-slate-700 bg-slate-50 border-slate-200" },
        nodes: catalog.filter((n) => n.category === cat),
      }))
      .filter((g) => g.nodes.length > 0);
  }, [catalog]);

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-xs font-bold text-slate-900">可用节点库（点击追加到流水线）</h3>
        <span className="text-[11px] text-slate-400">{catalog.length} 个原子节点</span>
      </div>
      <div className="space-y-3">
        {catalogByCategory.map(({ cat, meta, nodes }) => (
          <div key={cat}>
            <div className="mb-1.5 text-[11px] font-semibold text-slate-500">{meta.label}</div>
            <div className="grid grid-cols-2 gap-1.5">
              {nodes.map((node) => {
                const Icon = NODE_ICONS[node.id] || Workflow;
                const countInFlow = steps.filter((s) => s.id === node.id).length;
                return (
                  <button
                    key={node.id}
                    onClick={() => onAddNode(node.id)}
                    title={node.description}
                    className="group flex items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50/50 px-2.5 py-2 text-left text-xs transition hover:border-violet-300 hover:bg-violet-50/50"
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      <Icon className="h-3.5 w-3.5 shrink-0 text-slate-600 group-hover:text-violet-700" />
                      <span className="truncate font-medium text-slate-800 group-hover:text-violet-900">
                        {node.label}
                      </span>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      {countInFlow > 0 && (
                        <span className="rounded bg-violet-100 px-1 font-mono text-[10px] text-violet-700">
                          ×{countInFlow}
                        </span>
                      )}
                      <Plus className="h-3.5 w-3.5 text-slate-400 group-hover:text-violet-600" />
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
