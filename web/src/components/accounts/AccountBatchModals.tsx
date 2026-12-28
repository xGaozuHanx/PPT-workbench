import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, FolderInput, Sparkles, StickyNote, Trash2, X } from "lucide-react";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import {
  DEFAULT_PROMO_COUPONS,
  PRESET_PROMO_COUPONS,
  parsePromoCouponsInput,
} from "../../utils/promo";

export type BatchModalKind = "group" | "notes" | "delete" | "promo" | null;

export interface BatchPromoSubmitConfig {
  coupons: string[];
  custom_coupons: string;
  include_v4: boolean;
  auto_relogin: boolean;
  only_unchecked: boolean;
  skip_if_checked_within_hours: number;
  merge_promos: boolean;
  use_proxy_pool: boolean;
  concurrency: number;
}

interface Props {
  kind: BatchModalKind;
  selectedEmails: string[];
  groups: { name: string; count: number }[];
  promoDefaults?: {
    concurrency?: number;
    autoRelogin?: boolean;
    useProxyPool?: boolean;
  };
  onClose: () => void;
  onConfirmGroup: (groupName: string) => Promise<void>;
  onConfirmNotes: (notes: string, append: boolean) => Promise<void>;
  onConfirmDelete: () => Promise<void>;
  onConfirmPromo?: (config: BatchPromoSubmitConfig) => void;
}

export function AccountBatchModals({
  kind,
  selectedEmails,
  groups,
  promoDefaults,
  onClose,
  onConfirmGroup,
  onConfirmNotes,
  onConfirmDelete,
  onConfirmPromo,
}: Props) {
  const [groupInput, setGroupInput] = useState("iCloud");
  const [notesInput, setNotesInput] = useState("");
  const [notesMode, setNotesMode] = useState<"replace" | "append" | "clear">("replace");
  const [promoCoupons, setPromoCoupons] = useState<string[]>([...DEFAULT_PROMO_COUPONS]);
  const [promoCustomRaw, setPromoCustomRaw] = useState("");
  const [promoIncludeV4, setPromoIncludeV4] = useState(true);
  const [promoAutoRelogin, setPromoAutoRelogin] = useState(true);
  const [promoOnlyUnchecked, setPromoOnlyUnchecked] = useState(false);
  const [promoSkipHours, setPromoSkipHours] = useState(0);
  const [promoMerge, setPromoMerge] = useState(false);
  const [promoUseProxyPool, setPromoUseProxyPool] = useState(false);
  const [promoConcurrency, setPromoConcurrency] = useState(4);
  const [submitting, setSubmitting] = useState(false);
  const hideEmail = usePrivacyMask();
  const groupsRef = useRef(groups);
  groupsRef.current = groups;
  const promoDefaultsRef = useRef(promoDefaults);
  promoDefaultsRef.current = promoDefaults;
  const prevKindRef = useRef<BatchModalKind>(null);

  // Initialize form ONLY when kind switches to a non-null modal; never reset on SSE `groups` updates
  useEffect(() => {
    const prevKind = prevKindRef.current;
    prevKindRef.current = kind;
    if (!kind || kind === prevKind) return;
    setSubmitting(false);
    if (kind === "group") {
      setGroupInput(groupsRef.current[0]?.name || "iCloud");
    } else if (kind === "notes") {
      setNotesInput("");
      setNotesMode("replace");
    } else if (kind === "promo") {
      const d = promoDefaultsRef.current;
      if (d?.concurrency) setPromoConcurrency(Math.max(1, Math.min(8, d.concurrency)));
      if (d?.autoRelogin !== undefined) setPromoAutoRelogin(d.autoRelogin);
      if (d?.useProxyPool !== undefined) setPromoUseProxyPool(d.useProxyPool);
    }
  }, [kind]);

  useEffect(() => {
    if (!kind) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [kind, onClose]);

  if (!kind) return null;

  const submitGroup = async () => {
    const clean = groupInput.trim();
    if (!clean) return;
    setSubmitting(true);
    try {
      await onConfirmGroup(clean);
      onClose();
    } finally {
      setSubmitting(false);
    }
  };

  const submitNotes = async () => {
    setSubmitting(true);
    try {
      if (notesMode === "clear") {
        await onConfirmNotes("", false);
      } else {
        await onConfirmNotes(notesInput.trim(), notesMode === "append");
      }
      onClose();
    } finally {
      setSubmitting(false);
    }
  };

  const submitDelete = async () => {
    setSubmitting(true);
    try {
      await onConfirmDelete();
      onClose();
    } finally {
      setSubmitting(false);
    }
  };

  const parsedCustomPromoCodes = parsePromoCouponsInput(promoCustomRaw);
  const effectivePromoCount = new Set([
    ...promoCoupons.map((x) => x.toLowerCase()),
    ...parsedCustomPromoCodes.map((x) => x.toLowerCase()),
  ]).size;

  const togglePromoPreset = (id: string) => {
    setPromoCoupons((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const submitPromo = () => {
    if (effectivePromoCount === 0 || !onConfirmPromo) return;
    onConfirmPromo({
      coupons: promoCoupons,
      custom_coupons: promoCustomRaw.trim(),
      include_v4: promoIncludeV4,
      auto_relogin: promoAutoRelogin,
      only_unchecked: promoOnlyUnchecked,
      skip_if_checked_within_hours: Math.max(0, promoSkipHours),
      merge_promos: promoMerge,
      use_proxy_pool: promoUseProxyPool,
      concurrency: Math.max(1, Math.min(8, promoConcurrency)),
    });
    onClose();
  };

  const modalNode = (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        className={`animate-modal-in w-full ${kind === "promo" ? "max-w-lg" : "max-w-md"} overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl`}
        onClick={(e) => e.stopPropagation()}
      >
        {kind === "group" && (
          <>
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <FolderInput className="h-4 w-4 text-indigo-600" />
                批量修改分组（{selectedEmails.length} 个账号）
              </div>
              <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-3 p-5 text-xs">
              <div>
                <label className="mb-1.5 block font-medium text-slate-700">输入目标分组名（或点击下方已有分组）</label>
                <input
                  autoFocus
                  value={groupInput}
                  onChange={(e) => setGroupInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void submitGroup();
                  }}
                  placeholder="例如 iCloud / Plus主力 / 巴西接码"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs outline-none focus:border-indigo-500"
                />
              </div>
              {groups.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[11px] text-slate-400">快速选择已有分组：</div>
                  <div className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto">
                    {groups.map((g) => (
                      <button
                        key={g.name}
                        type="button"
                        onClick={() => setGroupInput(g.name)}
                        className={`rounded-full border px-2.5 py-0.5 text-[11px] transition ${
                          groupInput.trim() === g.name
                            ? "border-indigo-600 bg-indigo-600 font-medium text-white"
                            : "border-slate-200 bg-slate-50 text-slate-700 hover:border-indigo-300"
                        }`}
                      >
                        {g.name} <span className="opacity-70">({g.count})</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
            <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3 text-xs">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-200 bg-white px-3.5 py-1.5 font-medium text-slate-600 hover:bg-slate-100"
              >
                取消
              </button>
              <button
                type="button"
                disabled={submitting || !groupInput.trim()}
                onClick={() => void submitGroup()}
                className="rounded-lg bg-indigo-600 px-4 py-1.5 font-medium text-white hover:bg-indigo-700 disabled:opacity-40"
              >
                {submitting ? "更新中…" : "确认移入分组"}
              </button>
            </div>
          </>
        )}

        {kind === "notes" && (
          <>
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <StickyNote className="h-4 w-4 text-amber-500" />
                批量设置备注（{selectedEmails.length} 个账号）
              </div>
              <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-3 p-5 text-xs">
              <div className="grid grid-cols-3 gap-1.5 rounded-xl bg-slate-100 p-1">
                {[
                  { id: "replace", label: "覆盖备注" },
                  { id: "append", label: "追加备注" },
                  { id: "clear", label: "清空备注" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setNotesMode(opt.id as "replace" | "append" | "clear")}
                    className={`rounded-lg py-1.5 font-medium transition ${
                      notesMode === opt.id
                        ? "bg-white text-indigo-700 shadow-2xs"
                        : "text-slate-600 hover:text-slate-900"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
              {notesMode !== "clear" ? (
                <div>
                  <label className="mb-1.5 block font-medium text-slate-700">
                    {notesMode === "append" ? "要追加的备注内容（以 | 自动拼接）" : "新备注内容（不会被测活/优惠任务覆盖）"}
                  </label>
                  <textarea
                    autoFocus
                    rows={3}
                    value={notesInput}
                    onChange={(e) => setNotesInput(e.target.value)}
                    placeholder="例如：巴西接码 Plus · 已上中转池"
                    className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs outline-none focus:border-indigo-500"
                  />
                </div>
              ) : (
                <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-amber-800">
                  确认将清空已选 <b>{selectedEmails.length}</b> 个账号的自定义备注。
                </div>
              )}
            </div>
            <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3 text-xs">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-200 bg-white px-3.5 py-1.5 font-medium text-slate-600 hover:bg-slate-100"
              >
                取消
              </button>
              <button
                type="button"
                disabled={submitting || (notesMode !== "clear" && !notesInput.trim())}
                onClick={() => void submitNotes()}
                className="rounded-lg bg-amber-600 px-4 py-1.5 font-medium text-white hover:bg-amber-700 disabled:opacity-40"
              >
                {submitting ? "保存中…" : notesMode === "clear" ? "确认清空" : "保存备注"}
              </button>
            </div>
          </>
        )}

        {kind === "delete" && (
          <>
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-rose-600">
                <Trash2 className="h-4 w-4" />
                确认删除账号（{selectedEmails.length} 个）
              </div>
              <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-3 p-5 text-xs">
              <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3 text-rose-700">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>此操作会永久删除所选账号及其保存的 Session / Token / 2FA 记录（建议删除前确认已做热备）。</span>
              </div>
              <div className="max-h-40 space-y-1 overflow-y-auto rounded-xl border border-slate-200 bg-slate-50 p-2.5 font-mono text-[11px] text-slate-700">
                {selectedEmails.slice(0, 12).map((em) => (
                  <div key={em} className="truncate">
                    {maskEmail(em, hideEmail)}
                  </div>
                ))}
                {selectedEmails.length > 12 && (
                  <div className="pt-1 font-sans text-slate-400">… 及另外 {selectedEmails.length - 12} 个账号</div>
                )}
              </div>
            </div>
            <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3 text-xs">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-200 bg-white px-3.5 py-1.5 font-medium text-slate-600 hover:bg-slate-100"
              >
                取消
              </button>
              <button
                type="button"
                disabled={submitting}
                onClick={() => void submitDelete()}
                className="rounded-lg bg-rose-600 px-4 py-1.5 font-medium text-white hover:bg-rose-700 disabled:opacity-40"
              >
                {submitting ? "删除中…" : `永久删除 (${selectedEmails.length})`}
              </button>
            </div>
          </>
        )}

        {kind === "promo" && (
          <>
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <Sparkles className="h-4 w-4 text-amber-500" />
                批量优惠资格检测（{selectedEmails.length} 个账号）
              </div>
              <button onClick={onClose} className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="space-y-3.5 p-5 text-xs">
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-slate-700">选择要检测的官方预设活动</span>
                  <div className="flex items-center gap-2 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setPromoCoupons([...DEFAULT_PROMO_COUPONS])}
                      className="text-indigo-600 hover:underline"
                    >
                      默认(Team+Plus)
                    </button>
                    <button
                      type="button"
                      onClick={() => setPromoCoupons(PRESET_PROMO_COUPONS.map((p) => p.id))}
                      className="text-indigo-600 hover:underline"
                    >
                      全选({PRESET_PROMO_COUPONS.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setPromoCoupons([])}
                      className="text-slate-400 hover:text-slate-600"
                    >
                      清空
                    </button>
                  </div>
                </div>
                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                  {PRESET_PROMO_COUPONS.map((preset) => {
                    const checked = promoCoupons.includes(preset.id);
                    return (
                      <label
                        key={preset.id}
                        title={preset.desc}
                        className={`flex items-start gap-2 rounded-xl border px-2.5 py-2 cursor-pointer transition ${
                          checked
                            ? "border-indigo-300 bg-indigo-50/70 text-indigo-900"
                            : "border-slate-200 bg-slate-50/50 text-slate-700 hover:border-slate-300"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => togglePromoPreset(preset.id)}
                          className="mt-0.5 rounded border-slate-300"
                        />
                        <span className="min-w-0">
                          <span className="block font-medium">{preset.label}</span>
                          <span className="block truncate font-mono text-[10px] text-slate-500">{preset.id}</span>
                        </span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="block font-medium text-slate-700">
                  自定义活动 ID 或 ChatGPT 兑换链接（支持粘贴 <code className="font-mono text-amber-700">https://chatgpt.com/p/XXXX</code>）
                </label>
                <input
                  value={promoCustomRaw}
                  onChange={(e) => setPromoCustomRaw(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && effectivePromoCount > 0) submitPromo();
                  }}
                  placeholder="可选，空格或逗号分隔多个活动 ID 或 /p/ 短链（只读资格校验，不消耗码）"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 font-mono text-[11px] outline-none focus:border-indigo-500"
                />
                {parsedCustomPromoCodes.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {parsedCustomPromoCodes.map((cid) => (
                      <span
                        key={cid}
                        className="inline-flex items-center rounded-full bg-amber-50 px-2 py-0.5 font-mono text-[10px] font-medium text-amber-800 ring-1 ring-amber-200"
                      >
                        已提取: {cid}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="grid grid-cols-2 gap-2 rounded-xl border border-slate-200 bg-slate-50/70 p-3 text-slate-700">
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={promoIncludeV4}
                    onChange={(e) => setPromoIncludeV4(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  同步扫描 v4 活动列表
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={promoAutoRelogin}
                    onChange={(e) => setPromoAutoRelogin(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  Token 过期自动重登
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={promoOnlyUnchecked}
                    onChange={(e) => setPromoOnlyUnchecked(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  仅测未检测过的账号
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={promoMerge}
                    onChange={(e) => setPromoMerge(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  保留已有活动明细(增量合并)
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={promoUseProxyPool}
                    onChange={(e) => setPromoUseProxyPool(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  使用动态代理池轮换
                </label>
                <div className="flex items-center gap-3">
                  <label className="inline-flex items-center gap-1 text-[11px] text-slate-600">
                    并发
                    <input
                      type="number"
                      min={1}
                      max={8}
                      value={promoConcurrency}
                      onChange={(e) => setPromoConcurrency(Math.max(1, Math.min(8, Number(e.target.value) || 4)))}
                      className="w-11 rounded border border-slate-200 bg-white px-1 py-0.5 text-center font-mono text-xs"
                    />
                  </label>
                  <label className="inline-flex items-center gap-1 text-[11px] text-slate-600">
                    跳过
                    <input
                      type="number"
                      min={0}
                      max={720}
                      value={promoSkipHours}
                      onChange={(e) => setPromoSkipHours(Math.max(0, Number(e.target.value) || 0))}
                      className="w-12 rounded border border-slate-200 bg-white px-1 py-0.5 text-center font-mono text-xs"
                    />
                    h内已检
                  </label>
                </div>
              </div>
            </div>
            <div className="flex items-center justify-between gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3 text-xs">
              <span className="text-[11px] text-slate-500">
                本次共查 <b className="text-slate-800">{effectivePromoCount}</b> 项活动
                {promoIncludeV4 ? " + v4 账号活动" : ""}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={onClose}
                  className="rounded-lg border border-slate-200 bg-white px-3.5 py-1.5 font-medium text-slate-600 hover:bg-slate-100"
                >
                  取消
                </button>
                <button
                  type="button"
                  disabled={effectivePromoCount === 0}
                  onClick={submitPromo}
                  className="btn-glow-amber rounded-lg px-4 py-1.5 font-medium text-white disabled:opacity-40"
                >
                  开始检测 ({selectedEmails.length})
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modalNode, document.body) : modalNode;
}
