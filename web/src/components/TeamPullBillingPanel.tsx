import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  CreditCard,
  Loader2,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
} from "lucide-react";
import { api } from "../api/client";
import { ConfirmDialog, type ConfirmDialogOptions } from "./ConfirmDialog";
import { maskEmail, usePrivacyMask } from "../store/privacyStore";
import type {
  TeamOwnerCardsResponse,
  TeamPullFullJobRecord,
  TeamSavedPaymentCard,
  TeamSeatPreviewResponse,
} from "../types";

interface Props {
  ownerEmail: string;
  targetEmails: string[];
  seatMode: "add_premium" | "upgrade_premium" | "add_standard";
  seatDelta: number;
  stickyMinutes: number;
  autoJoin: boolean;
  autoPhone: boolean;
  autoMfa: boolean;
  phoneCountry: number;
  concurrency: number;
  isPageVisible?: boolean;
  onRefreshOwnerSnapshot: (ownerEmail?: string) => void;
  onRefreshTasks: () => void;
  onClearPicked: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

const STAGE_LABELS: Record<string, string> = {
  init: "初始化",
  resolve_owner: "校验母号",
  screen_proxy: "筛美国住宅IP",
  bind_card: "绑卡设默认",
  expand_seats: "扩容扣款",
  invite_members: "批量邀请",
  join_members: "等待入空间",
  remove_card: "自动删卡复核",
  done: "已完成",
};

export function TeamPullBillingPanel({
  ownerEmail,
  targetEmails,
  seatMode,
  seatDelta,
  stickyMinutes,
  autoJoin,
  autoPhone,
  autoMfa,
  phoneCountry,
  concurrency,
  isPageVisible = true,
  onRefreshOwnerSnapshot,
  onRefreshTasks,
  onClearPicked,
  onToast,
}: Props) {
  const hideEmail = usePrivacyMask();
  const [confirmState, setConfirmState] = useState<{
    options: ConfirmDialogOptions;
    onConfirm: () => void;
  } | null>(null);
  const [expanded, setExpanded] = useState(true);
  const [savedCards, setSavedCards] = useState<TeamSavedPaymentCard[]>([]);
  const [ownerBilling, setOwnerBilling] = useState<TeamOwnerCardsResponse | null>(null);
  const [cardsLoadError, setCardsLoadError] = useState("");
  const [loadingCards, setLoadingCards] = useState(false);
  const ownerEmailRef = useRef(ownerEmail);
  ownerEmailRef.current = ownerEmail;
  const cardsSeqRef = useRef(0);
  const previewSeqRef = useRef(0);

  // Card input state
  const [cardSource, setCardSource] = useState<"raw" | "saved">("raw");
  const [savedCardId, setSavedCardId] = useState("");
  const [cardLine, setCardLine] = useState("");
  const [showAddr, setShowAddr] = useState(false);
  const [addrCountry, setAddrCountry] = useState("US");
  const [addrState, setAddrState] = useState("OR");
  const [addrCity, setAddrCity] = useState("Portland");
  const [addrLine1, setAddrLine1] = useState("1000 SW Broadway");
  const [addrZip, setAddrZip] = useState("97205");

  // Automation safety options
  const [useCleanUsIp, setUseCleanUsIp] = useState(true);
  const [fallbackLocal, setFallbackLocal] = useState(false);
  const [doExpandSeats, setDoExpandSeats] = useState(true);
  const [autoRemoveCard, setAutoRemoveCard] = useState(true);
  const [maxChargeUsdText, setMaxChargeUsdText] = useState("");

  // Action busy states
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewData, setPreviewData] = useState<TeamSeatPreviewResponse | null>(null);
  const [bindingCard, setBindingCard] = useState(false);
  const [expandingSeats, setExpandingSeats] = useState(false);
  const [removingPmId, setRemovingPmId] = useState<string | null>(null);
  const [startingFull, setStartingFull] = useState(false);

  // Full job tracking (per-owner map so starting Owner B never orphans Owner A's running job)
  const [jobsByOwner, setJobsByOwner] = useState<Record<string, TeamPullFullJobRecord>>({});
  const [cancellingJobIds, setCancellingJobIds] = useState<Record<string, boolean>>({});

  const loadSavedCards = useCallback(async () => {
    try {
      const res = await api.teamPullSavedCards();
      const items = res.items || [];
      setSavedCards(items);
      if (items.length > 0) {
        setSavedCardId((prev) => prev || items[0].card_id);
      }
    } catch {
      // Optional local card vault; ignore if empty
    }
  }, []);

  const loadOwnerCards = useCallback(
    async (silent = false) => {
      const targetOwner = ownerEmailRef.current;
      if (!targetOwner) return;
      const seq = ++cardsSeqRef.current;
      setLoadingCards(true);
      setCardsLoadError("");
      try {
        const res = await api.teamPullOwnerCards(targetOwner, true);
        if (seq !== cardsSeqRef.current || targetOwner !== ownerEmailRef.current) return;
        setOwnerBilling(res);
        setCardsLoadError("");
        if (!silent) {
          onToast(`已读取母号绑卡列表：共 ${res.cards.length} 张`);
        }
      } catch (e) {
        if (seq !== cardsSeqRef.current || targetOwner !== ownerEmailRef.current) return;
        const errMsg = String(e);
        setCardsLoadError(errMsg);
        if (!silent) {
          onToast(`读取母号卡片失败：${errMsg}`, "err");
        }
      } finally {
        if (seq === cardsSeqRef.current) {
          setLoadingCards(false);
        }
      }
    },
    [onToast],
  );

  const pollCallbacksRef = useRef({
    loadOwnerCards,
    onRefreshOwnerSnapshot,
    onRefreshTasks,
    onToast,
  });
  pollCallbacksRef.current = {
    loadOwnerCards,
    onRefreshOwnerSnapshot,
    onRefreshTasks,
    onToast,
  };

  useEffect(() => {
    void loadSavedCards();
  }, [loadSavedCards]);

  useEffect(() => {
    cardsSeqRef.current += 1;
    previewSeqRef.current += 1;
    setConfirmState(null);
    setOwnerBilling(null);
    setCardsLoadError("");
    setLoadingCards(false);
    setPreviewData(null);
    setPreviewLoading(false);
    if (ownerEmail) {
      void loadOwnerCards(true);
    }
  }, [ownerEmail, loadOwnerCards]);

  useEffect(() => {
    if (!isPageVisible) {
      setConfirmState(null);
    }
  }, [isPageVisible]);

  // Poll all running full-pull jobs across owners (keyed by sorted running job IDs to avoid timer resets)
  const runningJobIds = Object.values(jobsByOwner)
    .filter((j) => j.status === "running")
    .map((j) => j.job_id)
    .sort();
  const runningJobsKey = runningJobIds.join(",");
  useEffect(() => {
    if (!runningJobsKey) return;
    const ids = runningJobsKey.split(",").filter(Boolean);
    let cancelled = false;
    let inFlight = false;
    const timer = window.setInterval(async () => {
      if (cancelled || inFlight) return;
      inFlight = true;
      try {
        await Promise.all(
          ids.map(async (jid) => {
            try {
              const res = await api.teamPullGetFullJob(jid);
              if (cancelled) return;
              const job = res.job;
              setJobsByOwner((prev) => ({ ...prev, [job.owner_email]: job }));
              if (job.join_task_id) {
                pollCallbacksRef.current.onRefreshTasks();
              }
              if (job.status !== "running") {
                setCancellingJobIds((prev) => {
                  if (!prev[jid]) return prev;
                  const next = { ...prev };
                  delete next[jid];
                  return next;
                });
                pollCallbacksRef.current.onRefreshOwnerSnapshot(job.owner_email);
                if (job.owner_email === ownerEmailRef.current) {
                  void pollCallbacksRef.current.loadOwnerCards(true);
                }
                if (job.status === "completed") {
                  pollCallbacksRef.current.onToast(
                    job.auto_remove_card
                      ? job.card_removed
                        ? `全自动拉号完成，付款卡 ****${job.card_last4} 已彻底移除`
                        : `全自动拉号结束，但付款卡 ****${job.card_last4} 自动删卡未确认，请手动移除！`
                      : "全自动拉号完成",
                    job.auto_remove_card && !job.card_removed ? "err" : "ok",
                  );
                } else {
                  pollCallbacksRef.current.onToast(
                    `全自动流程结束 (${job.status})${job.error ? `：${job.error}` : ""}`,
                    "err",
                  );
                }
              }
            } catch {
              // transient poll error for single job
            }
          }),
        );
      } finally {
        inFlight = false;
      }
    }, 1800);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [runningJobsKey]);

  const buildBillingAddress = () => ({
    country: addrCountry.trim() || "US",
    state: addrState.trim(),
    city: addrCity.trim(),
    line1: addrLine1.trim(),
    postal_code: addrZip.trim(),
  });

  const parseMaxCharge = (): { ok: true; value: number | null } | { ok: false; error: string } => {
    const raw = maxChargeUsdText.trim();
    if (!raw) return { ok: true, value: null };
    const n = Number(raw);
    if (!Number.isFinite(n) || n < 0) {
      return { ok: false, error: "单次扣款上限必须为大于等于 0 的数字（或留空表示不限）" };
    }
    return { ok: true, value: n };
  };

  const getCardRequestFields = (): { cardLine?: string; savedCardId?: string } | null => {
    if (cardSource === "saved") {
      if (!savedCardId) {
        onToast("请先选择一张本地保存的付款卡，或切换为临时粘贴卡号", "err");
        return null;
      }
      return { savedCardId };
    }
    if (!cardLine.trim()) {
      onToast("请输入付款卡（格式：卡号|MM/YY|CVC 或 卡号|MM|YYYY|CVC）", "err");
      return null;
    }
    return { cardLine: cardLine.trim() };
  };

  const handlePreviewSeats = async () => {
    const targetOwner = ownerEmailRef.current;
    if (!targetOwner || previewLoading) return;
    const seq = ++previewSeqRef.current;
    setPreviewLoading(true);
    try {
      const res = await api.teamPullPreviewSeats(targetOwner, seatMode, Math.max(1, seatDelta));
      if (seq !== previewSeqRef.current || targetOwner !== ownerEmailRef.current) return;
      setPreviewData(res);
      if (res.ok) {
        onToast(
          `实时报价：${res.currency || "USD"} ${(res.amount_due_major ?? 0).toFixed(2)}（扣款卡 ****${
            res.default_payment_method?.card_last4 || "未知"
          }）`,
        );
      } else {
        onToast(`获取报价失败：${res.error || "未知错误"}`, "err");
      }
    } catch (e) {
      if (seq === previewSeqRef.current && targetOwner === ownerEmailRef.current) {
        onToast(`获取报价失败：${String(e)}`, "err");
      }
    } finally {
      if (seq === previewSeqRef.current) {
        setPreviewLoading(false);
      }
    }
  };

  const handleBindOnly = async () => {
    if (!ownerEmail || bindingCard) return;
    const cf = getCardRequestFields();
    if (!cf) return;
    setBindingCard(true);
    try {
      const res = await api.teamPullBindOwnerCard(ownerEmail, {
        ...cf,
        billingAddress: buildBillingAddress(),
        setDefault: true,
        useCleanUsIp,
        stickyMinutes,
        fallbackLocal,
      });
      if (res.ok) {
        onToast(`纯协议绑卡成功：${(res.brand || "CARD").toUpperCase()} ****${res.last4 || ""}（已设默认）`);
        void loadOwnerCards(true);
      } else {
        onToast(`纯协议绑卡失败：${res.error || "未知错误"}`, "err");
      }
    } catch (e) {
      onToast(`纯协议绑卡异常：${String(e)}`, "err");
    } finally {
      setBindingCard(false);
    }
  };

  const executeExpandOnly = async (delta: number, maxCap: number | null) => {
    const targetOwner = ownerEmailRef.current;
    if (!targetOwner || expandingSeats) return;
    setExpandingSeats(true);
    try {
      const res = await api.teamPullExpandSeats(targetOwner, {
        mode: seatMode,
        seatDelta: delta,
        maxChargeUsd: maxCap,
      });
      if (res.ok) {
        onToast(
          `扩容成功：扣款 ${res.currency || "USD"} ${(res.amount_due_major ?? 0).toFixed(2)}，总席位 ${
            res.seats_entitled ?? "-"
          }`,
        );
        onRefreshOwnerSnapshot(targetOwner);
        if (targetOwner === ownerEmailRef.current) {
          void loadOwnerCards(true);
        }
      } else {
        onToast(`扩容失败：${res.error || "未知错误"}`, "err");
      }
    } catch (e) {
      onToast(`扩容异常：${String(e)}`, "err");
    } finally {
      setExpandingSeats(false);
    }
  };

  const handleExpandOnly = () => {
    if (!ownerEmail || expandingSeats || ownerJobRunning) return;
    const delta = Math.max(1, seatDelta);
    const parsedCap = parseMaxCharge();
    if (!parsedCap.ok) {
      onToast(parsedCap.error, "err");
      return;
    }
    const maxCap = parsedCap.value;
    setConfirmState({
      options: {
        title: "确认执行席位扩容扣款",
        description: `确认立即对母号 ${maskEmail(ownerEmail, hideEmail)} 执行扩容（模式=${seatMode}，数量=${delta}${
          maxCap !== null ? `，上限 $${maxCap}` : ""
        }）？将使用当前默认卡扣款。`,
        confirmLabel: "确认扩容",
        tone: "danger",
      },
      onConfirm: () => void executeExpandOnly(delta, maxCap),
    });
  };

  const executeRemoveCard = async (pmId: string, last4: string, restoreId: string) => {
    if (!ownerEmail || removingPmId) return;
    setRemovingPmId(pmId);
    try {
      const res = await api.teamPullRemoveOwnerCard(ownerEmail, pmId, restoreId);
      if (res.ok) {
        onToast(`已彻底移除付款卡 ****${last4} 并复核确认`);
        void loadOwnerCards(true);
      } else {
        onToast(`移除卡片失败：${res.error || "未知错误"}`, "err");
      }
    } catch (e) {
      onToast(`移除卡片异常：${String(e)}`, "err");
    } finally {
      setRemovingPmId(null);
    }
  };

  const handleRemoveCard = (pmId: string, last4: string) => {
    if (!ownerEmail || removingPmId || ownerJobRunning) return;
    const otherCards = (ownerBilling?.cards || []).filter((c) => c.id !== pmId);
    const restoreId = otherCards[0]?.id || "";
    setConfirmState({
      options: {
        title: "确认移除付款卡",
        description: `确认从母号 ${maskEmail(ownerEmail, hideEmail)} 移除付款卡 ****${last4} (${pmId})？${
          restoreId ? `\n（会先将默认卡切回 ****${otherCards[0].last4}）` : ""
        }`,
        confirmLabel: "确认移除",
        tone: "danger",
      },
      onConfirm: () => void executeRemoveCard(pmId, last4, restoreId),
    });
  };

  const executeStartFullPull = async (
    cf: NonNullable<ReturnType<typeof getCardRequestFields>>,
    effDelta: number,
    maxCap: number | null,
  ) => {
    const targetOwner = ownerEmailRef.current;
    if (!targetOwner || startingFull) return;
    setStartingFull(true);
    try {
      const res = await api.teamPullStartFullJob(targetOwner, {
        ...cf,
        billingAddress: buildBillingAddress(),
        useCleanUsIp,
        stickyMinutes,
        fallbackLocal,
        expandSeats: doExpandSeats,
        seatMode,
        seatDelta: effDelta,
        maxChargeUsd: maxCap,
        emails: targetEmails,
        role: "standard-user",
        resendEmails: true,
        autoJoin,
        autoPhoneVerify: autoPhone,
        autoEnableMfa: autoMfa,
        phoneCountry,
        concurrency,
        autoRemoveCard,
      });
      setJobsByOwner((prev) => ({ ...prev, [res.job.owner_email]: res.job }));
      if (targetEmails.length > 0 && targetOwner === ownerEmailRef.current) {
        onClearPicked();
      }
      onToast("已启动纯协议全自动任务：绑卡 -> 扩容 -> 拉号入空间 -> 自动删卡");
    } catch (e) {
      onToast(`启动全自动流程失败：${String(e)}`, "err");
    } finally {
      setStartingFull(false);
    }
  };

  const handleStartFullPull = () => {
    if (!ownerEmail || startingFull || ownerJobRunning) return;
    const cf = getCardRequestFields();
    if (!cf) return;
    const effDelta = doExpandSeats ? Math.max(1, seatDelta) : 0;
    const parsedCap = parseMaxCharge();
    if (!parsedCap.ok) {
      onToast(parsedCap.error, "err");
      return;
    }
    const maxCap = parsedCap.value;
    const summaryLines = [
      `母号：${maskEmail(ownerEmail, hideEmail)}`,
      `扩容：${doExpandSeats ? `${seatMode} (+${effDelta} 席)` : "跳过扩容（仅绑卡+拉号）"}`,
      `金额上限保护：${maxCap !== null ? `$${maxCap}` : "不限"}`,
      `待拉子号：${targetEmails.length} 个`,
      `网络出口：${useCleanUsIp ? "自动筛 A 级美国住宅 IP" : "当前本地代理"}`,
      `自动删卡：${autoRemoveCard ? "开启（无论成功或异常均自动移除付款卡）" : "关闭（保留卡片）"}`,
    ];
    setConfirmState({
      options: {
        title: "确认启动纯协议全自动流程",
        description: summaryLines.join("\n"),
        confirmLabel: "立即启动",
        tone: doExpandSeats ? "danger" : "primary",
      },
      onConfirm: () => void executeStartFullPull(cf, effDelta, maxCap),
    });
  };

  const handleCancelJob = async (jobId: string) => {
    if (!jobId || cancellingJobIds[jobId]) return;
    const targetJob = Object.values(jobsByOwner).find((j) => j.job_id === jobId);
    if (!targetJob || targetJob.status !== "running" || targetJob.cancel_requested) return;
    setCancellingJobIds((prev) => ({ ...prev, [jobId]: true }));
    try {
      const res = await api.teamPullCancelFullJob(jobId);
      setJobsByOwner((prev) => ({ ...prev, [res.job.owner_email]: res.job }));
      onToast("已发送中止指令：若已绑卡将立即执行自动删卡兜底");
    } catch (e) {
      onToast(`取消任务失败：${String(e)}`, "err");
    } finally {
      setCancellingJobIds((prev) => {
        const next = { ...prev };
        delete next[jobId];
        return next;
      });
    }
  };

  const boundCards = ownerBilling?.cards || [];
  const subInfo = ownerBilling?.subscription;
  const seatCap = subInfo?.seat_capacity || [];
  const activeJobForOwner = ownerEmail ? jobsByOwner[ownerEmail] || null : null;
  const ownerJobRunning = activeJobForOwner?.status === "running";
  const otherOwnerRunningJobs = Object.values(jobsByOwner).filter(
    (j) => j.status === "running" && j.owner_email !== ownerEmail,
  );

  return (
    <div className="rounded-2xl border border-emerald-200/90 bg-gradient-to-br from-emerald-50/50 via-white to-teal-50/40 p-4 shadow-xs space-y-3">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <div className="flex h-7 w-7 items-center justify-center rounded-xl bg-emerald-600 text-white shadow-xs">
            <CreditCard className="h-4 w-4" />
          </div>
          <div>
            <h3 className="text-xs font-bold text-slate-900">
              纯协议绑卡扩容 & 完成后自动删卡（Stripe Portal + ChatGPT Billing）
            </h3>
            <p className="text-[11px] text-slate-500">
              自动绑卡设默认 → 扣款加席位 → 批量邀请并等所有子号进空间 → 彻底移除付款卡并复核（异常同样兜底删卡）
            </p>
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!ownerEmail || loadingCards}
            onClick={() => void loadOwnerCards(false)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${loadingCards ? "animate-spin" : ""}`} />
            刷新母号卡列表
          </button>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-50"
          >
            {expanded ? "收起" : "展开"}
          </button>
        </div>
      </div>

      {expanded && (
        <div className="space-y-3">
          {/* Owner Bound Cards Live Strip */}
          <div className="rounded-xl border border-slate-200/80 bg-white/90 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-700">母号当前已绑付款卡 ({boundCards.length})</span>
                {seatCap.length > 0 && (
                  <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[10.5px] text-slate-600">
                    席位构成：
                    {seatCap
                      .map((c) => `${c.type === "prolite" ? "高级" : c.type === "default" ? "标准" : c.type}:${c.paid ?? 0}`)
                      .join(" / ")}
                  </span>
                )}
                {subInfo?.is_delinquent && (
                  <span className="inline-flex items-center gap-1 rounded bg-rose-50 px-2 py-0.5 font-semibold text-rose-700">
                    <AlertTriangle className="h-3 w-3" /> 母号当前欠费 (delinquent)，无法直接扩容
                  </span>
                )}
              </div>
              {ownerBilling?.portal_warning && (
                <span className="text-[10.5px] text-amber-700">门户提示：{ownerBilling.portal_warning}</span>
              )}
            </div>

            {loadingCards && boundCards.length === 0 ? (
              <div className="flex items-center gap-1.5 text-xs text-slate-400">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> 正在只读拉取母号绑卡与订阅信息…
              </div>
            ) : cardsLoadError ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50/70 px-2.5 py-1.5 text-xs text-rose-700">
                <span className="min-w-0 truncate">读取母号卡片失败：{cardsLoadError}</span>
                <button
                  type="button"
                  disabled={loadingCards}
                  onClick={() => void loadOwnerCards(false)}
                  className="shrink-0 rounded bg-white px-2 py-0.5 text-[11px] font-medium text-rose-700 ring-1 ring-rose-200 hover:bg-rose-50 disabled:opacity-40"
                >
                  重试
                </button>
              </div>
            ) : boundCards.length === 0 ? (
              <div className="text-xs text-slate-400">
                {ownerEmail ? "当前母号未检测到已保存银行卡" : "请先选择上方 Team 母号"}
              </div>
            ) : (
              <div className="flex flex-wrap gap-2">
                {boundCards.map((c) => (
                  <div
                    key={c.id}
                    className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/80 px-2.5 py-1.5 text-xs"
                  >
                    <CreditCard className="h-3.5 w-3.5 text-slate-500" />
                    <span className="font-mono font-semibold text-slate-800">
                      {(c.brand || "CARD").toUpperCase()} ****{c.last4}
                    </span>
                    <span className="font-mono text-[10.5px] text-slate-500">
                      {String(c.exp_month).padStart(2, "0")}/{String(c.exp_year).slice(-2)}
                    </span>
                    {c.is_default && (
                      <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700">
                        默认
                      </span>
                    )}
                    {c.is_subscription_default && (
                      <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                        订阅扣款
                      </span>
                    )}
                    <button
                      type="button"
                      disabled={Boolean(removingPmId) || ownerJobRunning}
                      title={ownerJobRunning ? "全自动任务执行中，已锁定手动删卡" : undefined}
                      onClick={() => void handleRemoveCard(c.id, c.last4)}
                      className="ml-1 inline-flex items-center gap-0.5 rounded bg-rose-50 px-1.5 py-0.5 text-[10.5px] font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-40"
                    >
                      {removingPmId === c.id ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Trash2 className="h-3 w-3" />
                      )}
                      移除此卡
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Card Selection + Expansion Settings */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
            {/* Left: Payment Card Input */}
            <div className="lg:col-span-6 min-w-0 rounded-xl border border-slate-200/80 bg-white/90 p-3 space-y-2">
              <div className="flex items-center justify-between text-[11px]">
                <span className="font-semibold text-slate-700">付款卡（仅内存使用，完成后自动移除）</span>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setCardSource("raw")}
                    className={`rounded px-2 py-0.5 text-[10.5px] font-medium ${
                      cardSource === "raw"
                        ? "bg-emerald-600 text-white"
                        : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                    }`}
                  >
                    临时粘贴一张卡
                  </button>
                  <button
                    type="button"
                    onClick={() => setCardSource("saved")}
                    className={`rounded px-2 py-0.5 text-[10.5px] font-medium ${
                      cardSource === "saved"
                        ? "bg-emerald-600 text-white"
                        : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                    }`}
                  >
                    本地卡库 ({savedCards.length})
                  </button>
                </div>
              </div>

              {cardSource === "saved" ? (
                <select
                  value={savedCardId}
                  onChange={(e) => setSavedCardId(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-xs text-slate-800"
                >
                  {savedCards.length === 0 ? (
                    <option value="">本地卡库为空，请切回「临时粘贴一张卡」</option>
                  ) : (
                    savedCards.map((sc) => (
                      <option key={sc.card_id} value={sc.card_id}>
                        {sc.label} | {sc.masked} | {sc.exp_month}/{sc.exp_year.slice(-2)}
                      </option>
                    ))
                  )}
                </select>
              ) : (
                <input
                  type="text"
                  autoComplete="off"
                  spellCheck={false}
                  value={cardLine}
                  onChange={(e) => setCardLine(e.target.value)}
                  placeholder="卡号|MM/YY|CVC 或 卡号|MM|YYYY|CVC|持卡人（内存解析，不落盘）"
                  className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 font-mono text-xs text-slate-800 outline-none focus:border-emerald-500 focus:bg-white"
                />
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                <span>
                  免税账单地址：{addrCountry} / {addrState || "-"} / {addrZip}
                </span>
                <button
                  type="button"
                  onClick={() => setShowAddr((v) => !v)}
                  className="text-emerald-700 hover:underline"
                >
                  {showAddr ? "收起地址" : "修改账单地址"}
                </button>
              </div>

              {showAddr && (
                <div className="grid grid-cols-2 gap-1.5 pt-1 text-xs">
                  <input
                    value={addrCountry}
                    onChange={(e) => setAddrCountry(e.target.value.toUpperCase())}
                    placeholder="国家(US)"
                    className="rounded border border-slate-200 px-2 py-1 font-mono text-[11px]"
                  />
                  <input
                    value={addrState}
                    onChange={(e) => setAddrState(e.target.value)}
                    placeholder="州(OR)"
                    className="rounded border border-slate-200 px-2 py-1 font-mono text-[11px]"
                  />
                  <input
                    value={addrCity}
                    onChange={(e) => setAddrCity(e.target.value)}
                    placeholder="城市(Portland)"
                    className="rounded border border-slate-200 px-2 py-1 text-[11px]"
                  />
                  <input
                    value={addrZip}
                    onChange={(e) => setAddrZip(e.target.value)}
                    placeholder="邮编(97205)"
                    className="rounded border border-slate-200 px-2 py-1 font-mono text-[11px]"
                  />
                  <input
                    value={addrLine1}
                    onChange={(e) => setAddrLine1(e.target.value)}
                    placeholder="街道地址"
                    className="col-span-2 rounded border border-slate-200 px-2 py-1 text-[11px]"
                  />
                </div>
              )}
            </div>

            {/* Right: Safety Switches + Preview + Action Buttons */}
            <div className="lg:col-span-6 min-w-0 rounded-xl border border-slate-200/80 bg-white/90 p-3 space-y-2.5">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[11px] text-slate-700">
                <label className="inline-flex cursor-pointer items-center gap-1 font-semibold text-emerald-800">
                  <input
                    type="checkbox"
                    checked={autoRemoveCard}
                    onChange={(e) => setAutoRemoveCard(e.target.checked)}
                    className="rounded border-emerald-400"
                  />
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                  子号全进空间后自动移除付款卡
                </label>
                <label className="inline-flex cursor-pointer items-center gap-1">
                  <input
                    type="checkbox"
                    checked={useCleanUsIp}
                    onChange={(e) => setUseCleanUsIp(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  A 级美国住宅 IP
                </label>
                <label className="inline-flex cursor-pointer items-center gap-1">
                  <input
                    type="checkbox"
                    checked={doExpandSeats}
                    onChange={(e) => setDoExpandSeats(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  执行扩容 ({seatMode === "add_premium" ? "新增高级" : seatMode === "upgrade_premium" ? "升高级" : "新增标准"} +{seatDelta})
                </label>
                {useCleanUsIp && (
                  <label className="inline-flex cursor-pointer items-center gap-1 text-slate-500">
                    <input
                      type="checkbox"
                      checked={fallbackLocal}
                      onChange={(e) => setFallbackLocal(e.target.checked)}
                      className="rounded border-slate-300"
                    />
                    无干净IP时回退本地代理
                  </label>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <span className="text-slate-500">单次扣款上限 ($)</span>
                <input
                  type="number"
                  min={0}
                  step="0.5"
                  value={maxChargeUsdText}
                  onChange={(e) => setMaxChargeUsdText(e.target.value)}
                  placeholder="留空不限，例如 10"
                  className="w-36 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 font-mono text-xs text-slate-800"
                />
                <button
                  type="button"
                  disabled={!ownerEmail || previewLoading}
                  onClick={() => void handlePreviewSeats()}
                  className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 font-semibold text-indigo-700 hover:bg-indigo-100 disabled:opacity-45"
                >
                  {previewLoading ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
                  只读查官方实时报价
                </button>
                {previewData?.ok && (
                  <span className="rounded bg-emerald-50 px-2 py-0.5 font-mono font-bold text-emerald-700">
                    实扣 {previewData.currency} {(previewData.amount_due_major ?? 0).toFixed(2)} (卡 ****
                    {previewData.default_payment_method?.card_last4 || "-"})
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <button
                  type="button"
                  disabled={!ownerEmail || startingFull || activeJobForOwner?.status === "running"}
                  onClick={() => void handleStartFullPull()}
                  className="inline-flex flex-1 min-w-[230px] items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-emerald-600 to-teal-600 px-3 py-2 text-xs font-bold text-white shadow-sm hover:from-emerald-700 hover:to-teal-700 disabled:opacity-45"
                >
                  {startingFull || activeJobForOwner?.status === "running" ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      全自动执行中 ({STAGE_LABELS[activeJobForOwner?.stage || "init"] || activeJobForOwner?.stage})…
                    </>
                  ) : (
                    <>
                      <Play className="h-3.5 w-3.5" />
                      一键全自动：绑卡 → {doExpandSeats ? `扩容+${seatDelta}` : "跳过扩容"} → 拉 {targetEmails.length} 号
                      {autoRemoveCard ? " → 自动删卡" : ""}
                    </>
                  )}
                </button>
                <button
                  type="button"
                  disabled={!ownerEmail || bindingCard || ownerJobRunning}
                  title={ownerJobRunning ? "全自动任务执行中，已锁定手动绑卡" : undefined}
                  onClick={() => void handleBindOnly()}
                  className="rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-[11px] font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-45"
                >
                  {bindingCard ? "绑卡中…" : "仅绑卡"}
                </button>
                <button
                  type="button"
                  disabled={!ownerEmail || expandingSeats || ownerJobRunning}
                  title={ownerJobRunning ? "全自动任务执行中，已锁定手动扩容" : undefined}
                  onClick={() => void handleExpandOnly()}
                  className="rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-[11px] font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-45"
                >
                  {expandingSeats ? "扩容中…" : "仅扩容"}
                </button>
              </div>
            </div>
          </div>

          {otherOwnerRunningJobs.map((otherJob) => (
            <div
              key={otherJob.job_id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-sky-200 bg-sky-50/70 px-3 py-2 text-xs text-sky-900"
            >
              <span className="inline-flex items-center gap-1.5">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-600" />
                另一母号 <code className="font-mono font-semibold">{maskEmail(otherJob.owner_email, hideEmail)}</code>{" "}
                的全自动任务 ({otherJob.job_id}) 正在后台执行：
                {STAGE_LABELS[otherJob.stage] || otherJob.stage}
              </span>
              <button
                type="button"
                disabled={Boolean(cancellingJobIds[otherJob.job_id]) || otherJob.cancel_requested}
                onClick={() => void handleCancelJob(otherJob.job_id)}
                className="inline-flex items-center gap-1 rounded-lg bg-rose-50 px-2 py-0.5 text-[11px] font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
              >
                <Square className="h-3 w-3" />{" "}
                {cancellingJobIds[otherJob.job_id] || otherJob.cancel_requested ? "正在中止…" : "中止"}
              </button>
            </div>
          ))}

          {/* Active Full-Pull Job Live Status (scoped to current owner) */}
          {activeJobForOwner && (
            <div className="rounded-xl border border-teal-200 bg-white p-3 space-y-2 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono font-bold text-slate-800">{activeJobForOwner.job_id}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10.5px] font-semibold ${
                      activeJobForOwner.status === "completed"
                        ? "bg-emerald-100 text-emerald-800"
                        : activeJobForOwner.status === "running"
                          ? "bg-sky-100 text-sky-800"
                          : "bg-rose-100 text-rose-800"
                    }`}
                  >
                    {activeJobForOwner.status} | {STAGE_LABELS[activeJobForOwner.stage] || activeJobForOwner.stage}
                  </span>
                  {activeJobForOwner.bound_pm_id && (
                    <span
                      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold ${
                        activeJobForOwner.card_removed
                          ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                          : activeJobForOwner.status === "running"
                            ? "bg-amber-50 text-amber-800"
                            : "bg-rose-100 text-rose-800 ring-1 ring-rose-300"
                      }`}
                    >
                      {activeJobForOwner.card_removed ? (
                        <>
                          <CheckCircle2 className="h-3 w-3" /> 付款卡 ****{activeJobForOwner.card_last4} 已彻底移除并复核
                        </>
                      ) : activeJobForOwner.status === "running" ? (
                        <>付款卡 ****{activeJobForOwner.card_last4} 使用中（完成后自动删卡）</>
                      ) : (
                        <>
                          <AlertTriangle className="h-3 w-3" /> 付款卡 ****{activeJobForOwner.card_last4} 尚未移除，请在上方点击「移除此卡」
                        </>
                      )}
                    </span>
                  )}
                </div>
                {activeJobForOwner.status === "running" && (
                  <button
                    type="button"
                    disabled={Boolean(cancellingJobIds[activeJobForOwner.job_id]) || activeJobForOwner.cancel_requested}
                    onClick={() => void handleCancelJob(activeJobForOwner.job_id)}
                    className="inline-flex items-center gap-1 rounded-lg bg-rose-50 px-2.5 py-1 text-[11px] font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                  >
                    <Square className="h-3 w-3" />{" "}
                    {cancellingJobIds[activeJobForOwner.job_id] || activeJobForOwner.cancel_requested
                      ? "正在中止…"
                      : "中止并立即删卡"}
                  </button>
                )}
              </div>

              {activeJobForOwner.error && (
                <div className="rounded-lg bg-rose-50 px-2.5 py-1.5 text-[11px] font-medium text-rose-700">
                  {activeJobForOwner.error}
                </div>
              )}

              {activeJobForOwner.logs.length > 0 && (
                <div className="max-h-36 overflow-y-auto rounded-lg bg-slate-900 p-2 font-mono text-[10.5px] leading-relaxed text-slate-200">
                  {activeJobForOwner.logs.slice(-14).map((line, i) => (
                    <div key={i} className="break-all whitespace-pre-wrap">
                      {line}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      <ConfirmDialog
        open={confirmState !== null}
        options={confirmState?.options || null}
        onConfirm={() => {
          const fn = confirmState?.onConfirm;
          setConfirmState(null);
          fn?.();
        }}
        onCancel={() => setConfirmState(null)}
      />
    </div>
  );
}
