import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Calculator,
  CheckCircle2,
  Crown,
  Globe,
  KeyRound,
  Loader2,
  RefreshCw,
  Search,
  Send,
  ShieldCheck,
  Smartphone,
  Sparkles,
  Trash2,
  Undo2,
  UserCheck,
  UserPlus,
  Users,
} from "lucide-react";
import { api, isAbortError } from "../api/client";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { TeamPullBillingPanel } from "../components/TeamPullBillingPanel";
import { subscribeTaskItemEvents } from "../store/eventStore";
import { maskEmail, usePrivacyMask } from "../store/privacyStore";
import type {
  AccountSummary,
  TaskRecord,
  TeamPullCleanProxyNode,
  TeamSeatStats,
} from "../types";
import { formatOpenaiCreated, formatPlanExpiry, resolvePlanExpUnix } from "../utils/expiry";
import { formatSeatCapacityBreakdown, getTeamSeatTierBadge } from "../utils/teamRole";

interface Props {
  tasks: TaskRecord[];
  isPageVisible?: boolean;
  onRefreshTasks: () => void;
  onInspectAccount: (email: string) => void;
  onDataChanged: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

type SeatCalcMode = "add_premium" | "upgrade_premium" | "add_standard";

const SEAT_MONTHLY_USD: Record<SeatCalcMode, { label: string; rate: number }> = {
  add_premium: { label: "新增高级席位 ($125/月)", rate: 125 },
  upgrade_premium: { label: "标准升高级差价 ($100/月)", rate: 100 },
  add_standard: { label: "新增标准席位 ($25/月)", rate: 25 },
};

export function TeamPullPage({
  tasks,
  isPageVisible = true,
  onRefreshTasks,
  onInspectAccount,
  onDataChanged,
  onToast,
}: Props) {
  const hideEmail = usePrivacyMask();

  // Owners & live workspace snapshot
  const [owners, setOwners] = useState<AccountSummary[]>([]);
  const [loadingOwners, setLoadingOwners] = useState(false);
  const [selectedOwner, setSelectedOwner] = useState<string>("");
  const [refreshingSnap, setRefreshingSnap] = useState(false);
  const [liveStatsByOwner, setLiveStatsByOwner] = useState<Record<string, TeamSeatStats>>({});

  // Clean US IP browser launcher
  const [openingBrowser, setOpeningBrowser] = useState(false);
  const [lastCleanNode, setLastCleanNode] = useState<TeamPullCleanProxyNode | null>(null);
  const [stickyMinutes, setStickyMinutes] = useState<number>(30);

  // Prorated seat price calculator
  const [calcSeats, setCalcSeats] = useState<number>(8);
  const [calcMode, setCalcMode] = useState<SeatCalcMode>("add_premium");

  // Candidate picker
  const [candidates, setCandidates] = useState<AccountSummary[]>([]);
  const [allGroupNames, setAllGroupNames] = useState<string[]>([]);
  const [loadingCandidates, setLoadingCandidates] = useState(false);
  const [candSearchInput, setCandSearchInput] = useState("");
  const [candSearch, setCandSearch] = useState("");
  const [candGroup, setCandGroup] = useState("");
  const [onlyFree, setOnlyFree] = useState(true);
  const [onlyTokenValid, setOnlyTokenValid] = useState(true);
  const [minAgeDays, setMinAgeDays] = useState<number>(0);
  const [candPromoFilter, setCandPromoFilter] = useState<string>("not_eligible");
  const [pickedEmails, setPickedEmails] = useState<Set<string>>(new Set());
  const [extraEmailsText, setExtraEmailsText] = useState("");
  const [showExtraInput, setShowExtraInput] = useState(false);
  const candAbortRef = useRef<AbortController | null>(null);
  const candSeqRef = useRef(0);

  // Automation pipeline options
  const [autoJoin, setAutoJoin] = useState(true);
  const [autoPhone, setAutoPhone] = useState(true);
  const [autoMfa, setAutoMfa] = useState(false);
  const [phoneCountry, setPhoneCountry] = useState<number>(73);
  const [concurrency, setConcurrency] = useState<number>(3);

  // Action busy states
  const [submittingInvite, setSubmittingInvite] = useState(false);
  const [submittingPendingJoin, setSubmittingPendingJoin] = useState(false);
  const [revokingEmail, setRevokingEmail] = useState<string | null>(null);
  const [kickingUserId, setKickingUserId] = useState<string | null>(null);
  const [pendingKickTarget, setPendingKickTarget] = useState<{ userId: string; email: string } | null>(null);
  const [activeTaskId, setActiveTaskId] = useState<string>("");
  const [trackedTaskDetail, setTrackedTaskDetail] = useState<TaskRecord | null>(null);
  const selectedOwnerRef = useRef<string>(selectedOwner);
  selectedOwnerRef.current = selectedOwner;

  const currentOwnerObj = useMemo(
    () => owners.find((o) => o.email === selectedOwner) || null,
    [owners, selectedOwner],
  );

  const currentStats: TeamSeatStats | null = useMemo(() => {
    if (!selectedOwner) return null;
    return liveStatsByOwner[selectedOwner] || currentOwnerObj?.team_seat_stats || null;
  }, [selectedOwner, liveStatsByOwner, currentOwnerObj]);

  const ownerPlanExpInfo = useMemo(() => {
    if (!currentOwnerObj) return null;
    const expIso = currentStats?.active_until || currentStats?.expires_at || currentOwnerObj.plan_expires_at;
    return formatPlanExpiry(currentOwnerObj.plan_exp, expIso, {
      willRenew: currentStats?.will_renew ?? currentOwnerObj.plan_will_renew,
      isDelinquent: currentStats?.is_delinquent ?? currentOwnerObj.plan_is_delinquent,
    });
  }, [currentOwnerObj, currentStats]);

  // Prorated cost estimate based on owner's remaining hours
  const prorationEstimate = useMemo(() => {
    const expIso = currentStats?.active_until || currentStats?.expires_at || currentOwnerObj?.plan_expires_at;
    const expUnix = resolvePlanExpUnix(currentOwnerObj?.plan_exp, expIso);
    if (!expUnix) return null;
    const remainSec = Math.max(0, expUnix - Math.floor(Date.now() / 1000));
    const remainHours = remainSec / 3600;
    const unitRate = SEAT_MONTHLY_USD[calcMode].rate;
    const seats = Math.max(1, Math.min(200, Number(calcSeats) || 1));
    const totalUsd = (unitRate * seats * remainHours) / 720;
    return {
      remainHours,
      totalUsd,
      belowMinCharge: totalUsd > 0 && totalUsd < 0.5,
      inLockWindow: remainHours > 0 && remainHours <= 1.1,
      expired: remainSec <= 0,
    };
  }, [currentOwnerObj, currentStats, calcSeats, calcMode]);

  const occupiedEmails = useMemo(() => {
    const set = new Set<string>();
    if (selectedOwner) set.add(selectedOwner.toLowerCase());
    if (currentStats?.members_detail) {
      for (const m of currentStats.members_detail) {
        if (m.email) set.add(m.email.toLowerCase());
      }
    }
    if (currentStats?.pending_emails) {
      for (const em of currentStats.pending_emails) {
        if (em) set.add(em.toLowerCase());
      }
    }
    return Array.from(set);
  }, [selectedOwner, currentStats]);

  const seatsInUse = Number(currentStats?.seats_in_use || 0);
  const seatsEntitled = Number(currentStats?.seats_entitled || 0);
  const pendingCount = Number(currentStats?.pending_invites || currentStats?.pending_emails?.length || 0);
  const freeSeats = Math.max(0, seatsEntitled - seatsInUse - pendingCount);

  const loadOwners = useCallback(async () => {
    setLoadingOwners(true);
    try {
      const res = await api.teamPullOwners();
      const items = res.items || [];
      setOwners(items);
      setSelectedOwner((prev) => {
        if (prev && items.some((x) => x.email === prev)) return prev;
        return items[0]?.email || "";
      });
    } catch (e) {
      onToast(`加载 Team 母号失败：${String(e)}`, "err");
    } finally {
      setLoadingOwners(false);
    }
  }, [onToast]);

  const refreshSnapshot = useCallback(
    async (ownerEmail: string, silent = false) => {
      if (!ownerEmail) return;
      setRefreshingSnap(true);
      try {
        const res = await api.teamPullSnapshot(ownerEmail);
        if (res.team_seat_stats) {
          setLiveStatsByOwner((prev) => ({ ...prev, [ownerEmail]: res.team_seat_stats }));
        }
        if (!silent) {
          const st = res.team_seat_stats;
          onToast(
            `已刷新母号席位：已用 ${st.seats_in_use}/${st.seats_entitled}，待接受 ${st.pending_invites}`,
          );
        }
        onDataChanged();
      } catch (e) {
        onToast(`刷新母号席位失败：${String(e)}`, "err");
      } finally {
        setRefreshingSnap(false);
      }
    },
    [onToast, onDataChanged],
  );

  // Debounce candidate search input (250ms) to avoid per-keystroke network churn
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setCandSearch(candSearchInput);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [candSearchInput]);

  // Fetch full group catalog once so selecting one group never hides the other groups
  useEffect(() => {
    api
      .queryAccounts({ page: 1, page_size: 1 })
      .then((res) => {
        const names = (res.groups || []).map((g) => g.name).filter(Boolean);
        setAllGroupNames(names);
      })
      .catch(() => {});
  }, []);

  const loadCandidates = useCallback(async () => {
    candAbortRef.current?.abort();
    const ac = new AbortController();
    candAbortRef.current = ac;
    const seq = ++candSeqRef.current;

    setLoadingCandidates(true);
    try {
      const res = await api.teamPullCandidates(
        {
          search: candSearch.trim(),
          group: candGroup.trim(),
          onlyFree,
          onlyTokenValid,
          minAgeDays,
          promoFilter: candPromoFilter,
          exclude: occupiedEmails,
          limit: 150,
        },
        ac.signal,
      );
      if (seq !== candSeqRef.current) return;
      setCandidates(res.items || []);
    } catch (e) {
      if (seq !== candSeqRef.current || isAbortError(e)) return;
      onToast(`加载候选子号失败：${String(e)}`, "err");
    } finally {
      if (seq === candSeqRef.current) {
        setLoadingCandidates(false);
      }
    }
  }, [candSearch, candGroup, onlyFree, onlyTokenValid, minAgeDays, candPromoFilter, occupiedEmails, onToast]);

  useEffect(() => {
    void loadOwners();
  }, [loadOwners]);

  useEffect(() => {
    void loadCandidates();
  }, [loadCandidates]);

  useEffect(() => {
    return () => {
      candAbortRef.current?.abort();
    };
  }, []);

  // Track active team_join task scoped to selectedOwner from global tasks list
  const trackedTask = useMemo(() => {
    if (activeTaskId) {
      const hit = tasks.find((t) => t.task_id === activeTaskId);
      if (hit) return hit;
    }
    const ownerLow = selectedOwner.trim().toLowerCase();
    return (
      tasks.find((t) => {
        if (t.kind !== "team_join") return false;
        const cfgOwner = String(t.config?.owner_email || t.config?.owner || "").trim().toLowerCase();
        if (ownerLow && cfgOwner && cfgOwner !== ownerLow) return false;
        return true;
      }) || null
    );
  }, [tasks, activeTaskId, selectedOwner]);

  const trackedTaskId = trackedTask?.task_id || "";
  const trackedTaskIsRunning =
    trackedTask?.status === "running" || trackedTask?.status === "queued";

  useEffect(() => {
    if (!isPageVisible) {
      setPendingKickTarget(null);
    }
  }, [isPageVisible]);

  useEffect(() => {
    if (!trackedTaskId) {
      setTrackedTaskDetail(null);
      return;
    }
    if (!isPageVisible) return;
    setTrackedTaskDetail((prev) => (prev?.task_id === trackedTaskId ? prev : null));
    let cancelled = false;
    const ac = new AbortController();
    api
      .getTask(trackedTaskId, ac.signal)
      .then((d) => {
        if (!cancelled && !ac.signal.aborted) setTrackedTaskDetail(d);
      })
      .catch(() => {});

    const unsub = subscribeTaskItemEvents((evt) => {
      if (evt.task_id !== trackedTaskId) return;
      const targetLow = evt.email.toLowerCase();
      setTrackedTaskDetail((prev) => {
        if (!prev || prev.task_id !== trackedTaskId) return prev;
        const items = Array.isArray(prev.items) ? prev.items : [];
        let found = false;
        const nextItems = items.map((it) => {
          if (it.email.toLowerCase() !== targetLow) return it;
          found = true;
          return {
            ...it,
            ...(evt.status !== undefined ? { status: evt.status } : {}),
            ...(evt.stage !== undefined ? { stage: evt.stage } : {}),
            ...(evt.message !== undefined ? { message: evt.message } : {}),
            ...(typeof evt.elapsed_ms === "number" ? { elapsed_ms: evt.elapsed_ms } : {}),
          };
        });
        if (!found) {
          nextItems.push({
            email: evt.email,
            status: evt.status || "running",
            stage: evt.stage || "",
            message: evt.message || "",
            elapsed_ms: typeof evt.elapsed_ms === "number" ? evt.elapsed_ms : 0,
            result: {},
            updated_at: "",
          });
        }
        return { ...prev, items: nextItems };
      });
    });

    return () => {
      cancelled = true;
      ac.abort();
      unsub();
    };
  }, [trackedTaskId, trackedTaskIsRunning, isPageVisible]);

  const trackedTaskItems = useMemo(() => {
    if (trackedTaskDetail && trackedTaskDetail.task_id === trackedTaskId && Array.isArray(trackedTaskDetail.items)) {
      return trackedTaskDetail.items;
    }
    return trackedTask?.items || [];
  }, [trackedTaskDetail, trackedTaskId, trackedTask?.items]);

  const parsedExtraEmails = useMemo(() => {
    if (!extraEmailsText.trim()) return [];
    const pickedLower = new Set(Array.from(pickedEmails, (e) => e.trim().toLowerCase()));
    const seen = new Set<string>();
    const out: string[] = [];
    for (const tok of extraEmailsText.split(/[\s,;\r\n]+/)) {
      const em = tok.trim();
      const low = em.toLowerCase();
      if (em && em.includes("@") && !seen.has(low) && !pickedLower.has(low)) {
        seen.add(low);
        out.push(em);
      }
    }
    return out;
  }, [extraEmailsText, pickedEmails]);

  const totalTargetEmails = useMemo(
    () => [...Array.from(pickedEmails), ...parsedExtraEmails],
    [pickedEmails, parsedExtraEmails],
  );

  const handleAutoPickOldest = (count: number) => {
    const n = Math.max(1, count);
    const next = new Set<string>();
    for (const c of candidates) {
      if (next.size >= n) break;
      next.add(c.email);
    }
    setPickedEmails(next);
    onToast(`已按号龄优先自动勾选 ${next.size} 个候选子号`);
  };

  const handleOpenBillingBrowser = async () => {
    const owner = selectedOwner;
    if (!owner || openingBrowser) return;
    setOpeningBrowser(true);
    try {
      const res = await api.teamPullOpenBillingBrowser(owner, {
        sampleCount: 8,
        stickyMinutes,
      });
      if (selectedOwnerRef.current === owner) {
        setLastCleanNode(res.node || null);
      }
      if (res.node) {
        onToast(
          `已筛选 ${res.node.grade} 级美国住宅 IP (${res.node.ip} · ${res.node.region}/${res.node.city} · 欺诈分 ${res.node.scamalytics_score ?? "-"}) 并打开母号浏览器`,
        );
      } else {
        onToast(`已打开母号 ${maskEmail(owner, hideEmail)} 的 Cookie 浏览器`);
      }
    } catch (e) {
      onToast(`筛选干净美国 IP 失败：${String(e)}`, "err");
    } finally {
      setOpeningBrowser(false);
    }
  };

  const handleInviteAndJoin = async () => {
    const owner = selectedOwner;
    if (!owner || submittingInvite) return;
    if (totalTargetEmails.length === 0) {
      onToast("请先勾选或粘贴至少 1 个目标子号邮箱", "err");
      return;
    }
    setSubmittingInvite(true);
    try {
      const res = await api.teamPullInviteAndJoin(owner, {
        emails: totalTargetEmails,
        role: "standard-user",
        resendEmails: true,
        autoJoin,
        autoPhoneVerify: autoPhone,
        autoEnableMfa: autoMfa,
        phoneCountry,
        concurrency,
      });
      if (res.task?.task_id) {
        if (selectedOwnerRef.current === owner) {
          setActiveTaskId(res.task.task_id);
        }
        onRefreshTasks();
      }
      const invCnt = res.invited.length;
      const failCnt = res.failed.length;
      if (invCnt > 0) {
        onToast(
          `已发出 ${invCnt} 份邀请${failCnt > 0 ? `（失败 ${failCnt}）` : ""}${
            res.task ? `，并已启动自动入空间任务 (${res.local_joinable.length} 个本地号)` : ""
          }`,
          failCnt > 0 ? "err" : "ok",
        );
        if (selectedOwnerRef.current === owner) {
          setPickedEmails(new Set());
          setExtraEmailsText("");
        }
        void refreshSnapshot(owner, true);
      } else {
        const firstErr = res.failed[0]?.error || res.error || "发邀请失败";
        onToast(`发邀请失败：${firstErr}`, "err");
      }
    } catch (e) {
      onToast(`拉号执行失败：${String(e)}`, "err");
    } finally {
      setSubmittingInvite(false);
    }
  };

  const handleJoinAllPending = async () => {
    const owner = selectedOwner;
    if (!owner || submittingPendingJoin) return;
    setSubmittingPendingJoin(true);
    try {
      const res = await api.teamPullJoinPending(owner, {
        autoPhoneVerify: autoPhone,
        autoEnableMfa: autoMfa,
        phoneCountry,
        concurrency,
      });
      if (res.task?.task_id) {
        if (selectedOwnerRef.current === owner) {
          setActiveTaskId(res.task.task_id);
        }
        onRefreshTasks();
      }
      onToast(res.message || "已提交自动入空间任务");
    } catch (e) {
      onToast(`待接受邀请入空间失败：${String(e)}`, "err");
    } finally {
      setSubmittingPendingJoin(false);
    }
  };

  const handleRevokePending = async (targetEmails: string[]) => {
    if (!selectedOwner || revokingEmail !== null) return;
    setRevokingEmail(targetEmails.length === 0 ? "__all__" : targetEmails[0]);
    try {
      const res = await api.revokeTeamInvites(selectedOwner, targetEmails);
      if (res.team_seat_stats) {
        setLiveStatsByOwner((prev) => ({ ...prev, [selectedOwner]: res.team_seat_stats! }));
      }
      onToast(`已撤回 ${res.revoked_count} 条待接受邀请`, res.failed_count > 0 ? "err" : "ok");
      onDataChanged();
    } catch (e) {
      onToast(`撤回邀请失败：${String(e)}`, "err");
    } finally {
      setRevokingEmail(null);
    }
  };

  const requestKickMember = (userId: string, memberEmail: string) => {
    if (!selectedOwner || kickingUserId !== null) return;
    setPendingKickTarget({ userId, email: memberEmail });
  };

  const confirmKickMember = async () => {
    const target = pendingKickTarget;
    setPendingKickTarget(null);
    if (!selectedOwner || !target || kickingUserId !== null) return;
    setKickingUserId(target.userId);
    try {
      const res = await api.teamPullKickMember(selectedOwner, target.userId, target.email);
      if (res.team_seat_stats) {
        setLiveStatsByOwner((prev) => ({ ...prev, [selectedOwner]: res.team_seat_stats! }));
      }
      onToast(`已将 ${maskEmail(target.email, hideEmail)} 移出工作空间`);
      onDataChanged();
    } catch (e) {
      onToast(`移出成员失败：${String(e)}`, "err");
    } finally {
      setKickingUserId(null);
    }
  };

  const pendingDetailList = useMemo(() => {
    if (!currentStats) return [] as Array<{ email: string; created_time?: string }>;
    const seen = new Set<string>();
    const out: Array<{ email: string; created_time?: string }> = [];
    for (const item of currentStats.pending_invites_detail || []) {
      const em = String(item?.email_address || "").trim();
      if (em && !seen.has(em.toLowerCase())) {
        seen.add(em.toLowerCase());
        out.push({ email: em, created_time: item.created_time });
      }
    }
    for (const em of currentStats.pending_emails || []) {
      const clean = String(em || "").trim();
      if (clean && !seen.has(clean.toLowerCase())) {
        seen.add(clean.toLowerCase());
        out.push({ email: clean });
      }
    }
    return out;
  }, [currentStats]);

  const membersList = currentStats?.members_detail || [];

  const availableGroups = useMemo(() => {
    const s = new Set<string>(allGroupNames);
    for (const c of candidates) {
      if (c.group) s.add(c.group);
    }
    if (candGroup) s.add(candGroup);
    return Array.from(s).sort();
  }, [allGroupNames, candidates, candGroup]);

  return (
    <div className="space-y-4">
      {/* Top Bar: Owner selector + Seat Dashboard + Clean US IP Billing Browser & Proration Calc */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* Owner Seat Dashboard */}
        <div className="xl:col-span-7 min-w-0 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-violet-600 to-indigo-600 text-white shadow-sm">
                <Crown className="h-4 w-4" />
              </div>
              <div>
                <h2 className="text-sm font-bold text-slate-900">Team 母号与实时席位</h2>
                <p className="text-[11px] text-slate-500">
                  选定母号后，付钱扩容点右侧筛干净美国 IP 打开网页；发邀请、进空间、接码与 2FA 全部一键全自动
                </p>
              </div>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => void loadOwners()}
                disabled={loadingOwners}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${loadingOwners ? "animate-spin" : ""}`} />
                重载母号
              </button>
              <button
                type="button"
                onClick={() => void refreshSnapshot(selectedOwner)}
                disabled={!selectedOwner || refreshingSnap}
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-40"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${refreshingSnap ? "animate-spin" : ""}`} />
                {refreshingSnap ? "同步中…" : "实时刷新席位"}
              </button>
            </div>
          </div>

          {/* Owner selector dropdown + quick stats */}
          <div className="flex flex-wrap items-center gap-2.5">
            <select
              value={selectedOwner}
              onChange={(e) => {
                setSelectedOwner(e.target.value);
                setPickedEmails(new Set());
                setExtraEmailsText("");
                setLastCleanNode(null);
                setPendingKickTarget(null);
                setActiveTaskId("");
                setTrackedTaskDetail(null);
              }}
              className="min-w-[260px] flex-1 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs font-semibold text-slate-800 outline-none focus:border-indigo-500 focus:bg-white"
            >
              {owners.length === 0 ? (
                <option value="">暂无 Team 母号（请先对母号执行测活）</option>
              ) : (
                owners.map((o) => {
                  const st = liveStatsByOwner[o.email] || o.team_seat_stats;
                  const seatTxt = st ? ` [${st.seats_in_use}/${st.seats_entitled}]` : "";
                  const tierBadge = getTeamSeatTierBadge(
                    o.team_seat_tier,
                    o.team_workspaces,
                    o.quota?.plan_type,
                    o.v4_plan_types,
                  );
                  const tierTxt = tierBadge ? ` (${tierBadge.shortLabel})` : "";
                  return (
                    <option key={o.email} value={o.email}>
                      {maskEmail(o.email, hideEmail)}
                      {tierTxt}
                      {seatTxt} {o.token_valid ? "" : "(Token过期)"}
                    </option>
                  );
                })
              )}
            </select>
            {selectedOwner && (
              <button
                type="button"
                onClick={() => onInspectAccount(selectedOwner)}
                className="rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-xs font-medium text-slate-600 hover:border-indigo-300 hover:text-indigo-700"
              >
                母号详情
              </button>
            )}
          </div>

          {/* Seat KPI Tiles */}
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 px-3 py-2">
              <div className="text-[10.5px] text-slate-500">已用 / 总席位</div>
              <div className="mt-0.5 font-mono text-base font-bold text-slate-900">
                {seatsInUse} / {seatsEntitled || "—"}
              </div>
              {(() => {
                const capText = formatSeatCapacityBreakdown(currentStats?.seat_capacity);
                return capText ? (
                  <div className="mt-0.5 truncate font-mono text-[10px] text-slate-500" title={`席位构成: ${capText}`}>
                    {capText}
                  </div>
                ) : null;
              })()}
            </div>
            <div className="rounded-xl border border-emerald-200/80 bg-emerald-50/60 px-3 py-2">
              <div className="text-[10.5px] text-emerald-700">当前可拉空位</div>
              <div className="mt-0.5 font-mono text-base font-bold text-emerald-700">
                {seatsEntitled > 0 ? freeSeats : "—"}
              </div>
            </div>
            <div className="rounded-xl border border-amber-200/80 bg-amber-50/60 px-3 py-2">
              <div className="text-[10.5px] text-amber-800">待接受邀请</div>
              <div className="mt-0.5 font-mono text-base font-bold text-amber-700">{pendingCount}</div>
            </div>
            <div className="rounded-xl border border-violet-200/80 bg-violet-50/60 px-3 py-2">
              <div className="text-[10.5px] text-violet-700">账单周期截止</div>
              <div
                title={ownerPlanExpInfo?.tooltip || ""}
                className="mt-0.5 truncate font-mono text-xs font-bold text-violet-800"
              >
                {ownerPlanExpInfo ? ownerPlanExpInfo.shortLabel : "未同步"}
              </div>
              {ownerPlanExpInfo && (
                <div className="truncate font-mono text-[10px] text-violet-600/90">
                  {ownerPlanExpInfo.exactDate.slice(5, 16)} 北京
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Clean US Residential IP Billing Launcher + Proration Calculator */}
        <div className="xl:col-span-5 min-w-0 rounded-2xl border border-indigo-200/80 bg-gradient-to-br from-indigo-50/70 via-white to-sky-50/60 p-4 shadow-xs space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Globe className="h-4 w-4 text-indigo-600" />
              <h3 className="text-xs font-bold text-slate-900">手动付钱扩容专用 · 干净美国住宅 IP</h3>
            </div>
            <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
              <span>粘性</span>
              <select
                value={stickyMinutes}
                onChange={(e) => setStickyMinutes(Number(e.target.value))}
                className="rounded-lg border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-[11px] text-slate-700"
              >
                <option value={20}>20m</option>
                <option value={30}>30m</option>
                <option value={60}>60m</option>
              </select>
            </div>
          </div>

          <button
            type="button"
            disabled={!selectedOwner || openingBrowser}
            onClick={() => void handleOpenBillingBrowser()}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 px-3.5 py-2.5 text-xs font-semibold text-white shadow-sm hover:from-indigo-700 hover:to-violet-700 disabled:opacity-45"
          >
            {openingBrowser ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                正在并发筛 8 个美国住宅 IP（检测欺诈分与 Stripe 连通）…
              </>
            ) : (
              <>
                <Sparkles className="h-4 w-4" />
                筛选最优 A 级美国住宅 IP 并打开母号浏览器（去手动付钱）
              </>
            )}
          </button>

          {lastCleanNode && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/80 px-3 py-2 text-[11px] text-emerald-900">
              <div className="flex flex-wrap items-center justify-between gap-1 font-mono font-semibold">
                <span>
                  [{lastCleanNode.grade}级] {lastCleanNode.ip}
                </span>
                <span>
                  {lastCleanNode.country}/{lastCleanNode.region}/{lastCleanNode.city}
                </span>
              </div>
              <div className="mt-0.5 text-[10.5px] text-emerald-700">
                Scamalytics 欺诈分 {lastCleanNode.scamalytics_score ?? "-"} | ProxyCheck 风险{" "}
                {lastCleanNode.proxycheck_risk ?? 0} | 延迟 {lastCleanNode.latency_ms ?? "-"}ms | 粘性{" "}
                {lastCleanNode.sticky_minutes ?? 30}m
              </div>
            </div>
          )}

          {/* Live Proration Estimator */}
          <div className="rounded-xl border border-slate-200/80 bg-white/90 p-2.5 space-y-2">
            <div className="flex items-center justify-between text-[11px] font-semibold text-slate-700">
              <span className="inline-flex items-center gap-1">
                <Calculator className="h-3.5 w-3.5 text-indigo-500" />
                尾期按比例加席位算价器
              </span>
              {prorationEstimate && !prorationEstimate.expired && (
                <span className="font-mono text-[10.5px] text-slate-500">
                  剩余 {prorationEstimate.remainHours.toFixed(1)}h
                </span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <select
                value={calcMode}
                onChange={(e) => setCalcMode(e.target.value as SeatCalcMode)}
                className="flex-1 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] text-slate-700"
              >
                {Object.entries(SEAT_MONTHLY_USD).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v.label}
                  </option>
                ))}
              </select>
              <input
                type="number"
                min={1}
                max={200}
                value={calcSeats}
                onChange={(e) => setCalcSeats(Math.min(200, Math.max(1, Math.floor(Number(e.target.value) || 1))))}
                className="w-16 rounded-lg border border-slate-200 bg-white px-2 py-1 text-center font-mono text-xs font-semibold text-slate-800"
              />
              <span className="text-[11px] text-slate-500">席</span>
            </div>
            {prorationEstimate ? (
              <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]">
                <span className="text-slate-600">
                  理论实扣：
                  <b className="ml-1 font-mono text-sm text-indigo-700">
                    ${prorationEstimate.totalUsd.toFixed(2)}
                  </b>
                  <span className="ml-1 text-[10px] text-slate-400">（不含州税）</span>
                </span>
                {prorationEstimate.inLockWindow ? (
                  <span className="inline-flex items-center gap-0.5 rounded bg-rose-50 px-1.5 py-0.5 text-[10px] font-medium text-rose-700">
                    <AlertTriangle className="h-3 w-3" /> 临近锁单红线(&lt;1h)
                  </span>
                ) : prorationEstimate.belowMinCharge ? (
                  <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800">
                    低于 $0.50 门槛(可能挂账)
                  </span>
                ) : (
                  <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                    安全窗口(立即出账)
                  </span>
                )}
              </div>
            ) : (
              <div className="text-[11px] text-slate-400">先刷新母号席位获取准确到期时间后自动算价</div>
            )}
          </div>
        </div>
      </div>

      {/* Pure-HTTP Billing Card Lifecycle + Seat Expansion + Auto Card Removal Panel */}
      <TeamPullBillingPanel
        ownerEmail={selectedOwner}
        targetEmails={totalTargetEmails}
        seatMode={calcMode}
        seatDelta={calcSeats}
        stickyMinutes={stickyMinutes}
        autoJoin={autoJoin}
        autoPhone={autoPhone}
        autoMfa={autoMfa}
        phoneCountry={phoneCountry}
        concurrency={concurrency}
        isPageVisible={isPageVisible}
        onRefreshOwnerSnapshot={(targetOwner) => {
          const emailToRefresh = targetOwner || selectedOwnerRef.current;
          if (emailToRefresh) void refreshSnapshot(emailToRefresh, true);
        }}
        onRefreshTasks={onRefreshTasks}
        onClearPicked={() => {
          setPickedEmails(new Set());
          setExtraEmailsText("");
        }}
        onToast={onToast}
      />

      {/* Main Dual-Column Workspace: Left = Candidate Picker + One-Click Pipeline, Right = Pending & Members */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* Left: Candidate Sub-account Picker & One-Click Pull */}
        <div className="xl:col-span-7 min-w-0 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <UserPlus className="h-4 w-4 text-indigo-600" />
              <h3 className="text-sm font-bold text-slate-900">1. 智能挑子号（老号优先）</h3>
              <span className="rounded-full bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-600">
                候选 {candidates.length} · 已选 {totalTargetEmails.length}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {freeSeats > 0 && (
                <button
                  type="button"
                  onClick={() => handleAutoPickOldest(freeSeats)}
                  className="rounded-lg bg-emerald-50 px-2.5 py-1 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200 hover:bg-emerald-100"
                >
                  按空位一键勾选 {freeSeats} 个老号
                </button>
              )}
              <button
                type="button"
                onClick={() => handleAutoPickOldest(8)}
                className="rounded-lg bg-indigo-50 px-2.5 py-1 text-[11px] font-semibold text-indigo-700 ring-1 ring-indigo-200 hover:bg-indigo-100"
              >
                勾选 8 个老号
              </button>
              {totalTargetEmails.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setPickedEmails(new Set());
                    setExtraEmailsText("");
                  }}
                  className="rounded-lg border border-slate-200 px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-50"
                >
                  清空
                </button>
              )}
            </div>
          </div>

          {/* Filter bar */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="relative flex-1 min-w-[160px]">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
              <input
                value={candSearchInput}
                onChange={(e) => setCandSearchInput(e.target.value)}
                placeholder="搜子号邮箱 / 备注…"
                className="w-full rounded-lg border border-slate-200 bg-slate-50 pl-8 pr-2.5 py-1.5 text-xs outline-none focus:border-indigo-500 focus:bg-white"
              />
            </div>
            <select
              value={candGroup}
              onChange={(e) => setCandGroup(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700"
            >
              <option value="">全部分组</option>
              {availableGroups.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
            <select
              value={minAgeDays}
              onChange={(e) => setMinAgeDays(Number(e.target.value))}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700"
            >
              <option value={0}>不限号龄</option>
              <option value={30}>号龄 &gt;= 30 天</option>
              <option value={90}>老号 &gt;= 90 天</option>
              <option value={120}>老号 &gt;= 120 天</option>
            </select>
            <select
              value={candPromoFilter}
              onChange={(e) => setCandPromoFilter(e.target.value)}
              title="按试用/优惠资格筛选候选子号"
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700"
            >
              <option value="not_eligible">仅无试用资格</option>
              <option value="exclude_eligible">排除有试用（含未测）</option>
              <option value="">不限试用资格</option>
              <option value="eligible">仅有试用资格</option>
              <option value="unchecked">未测试用资格</option>
            </select>
            <label className="inline-flex cursor-pointer items-center gap-1 text-[11px] text-slate-600">
              <input
                type="checkbox"
                checked={onlyFree}
                onChange={(e) => setOnlyFree(e.target.checked)}
                className="rounded border-slate-300"
              />
              仅 Free
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1 text-[11px] text-slate-600">
              <input
                type="checkbox"
                checked={onlyTokenValid}
                onChange={(e) => setOnlyTokenValid(e.target.checked)}
                className="rounded border-slate-300"
              />
              Token 有效
            </label>
            <button
              type="button"
              onClick={() => setShowExtraInput((v) => !v)}
              className="rounded-lg border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
            >
              {showExtraInput ? "收起手动粘贴" : "+ 手动粘贴邮箱"}
            </button>
          </div>

          {showExtraInput && (
            <textarea
              rows={3}
              value={extraEmailsText}
              onChange={(e) => setExtraEmailsText(e.target.value)}
              placeholder="可选：粘贴额外邮箱（每行或空格分隔，本地库内的会自动入空间，外部邮箱仅发送邀请）"
              className="w-full rounded-xl border border-slate-200 bg-slate-50 p-2.5 font-mono text-xs outline-none focus:border-indigo-500 focus:bg-white"
            />
          )}

          {/* Candidate list */}
          <div className="max-h-[340px] overflow-auto rounded-xl border border-slate-200/80 divide-y divide-slate-100">
            {loadingCandidates ? (
              <div className="py-10 text-center text-xs text-slate-400">正在加载候选子号…</div>
            ) : candidates.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-400">
                暂无符合条件的候选子号（可尝试放宽「试用资格」「号龄」或「Token 有效」筛选）
              </div>
            ) : (
              candidates.map((row) => {
                const checked = pickedEmails.has(row.email);
                const createdInfo = formatOpenaiCreated(
                  row.openai_created_ts,
                  row.openai_created_at,
                  row.openai_age_days,
                );
                return (
                  <div
                    key={row.email}
                    onClick={() => {
                      setPickedEmails((prev) => {
                        const next = new Set(prev);
                        if (next.has(row.email)) next.delete(row.email);
                        else next.add(row.email);
                        return next;
                      });
                    }}
                    className={`flex cursor-pointer items-center justify-between gap-2 px-3 py-2 text-xs transition hover:bg-indigo-50/40 ${
                      checked ? "bg-indigo-50/50" : ""
                    }`}
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => {}}
                        className="rounded border-slate-300"
                      />
                      <span className="truncate font-mono font-medium text-slate-800">
                        {maskEmail(row.email, hideEmail)}
                      </span>
                      <span className="rounded bg-slate-100 px-1.5 py-0.2 text-[10px] text-slate-500">
                        {row.group}
                      </span>
                      {createdInfo ? (
                        <span
                          title={createdInfo.tooltip}
                          className={`rounded-full px-1.5 py-0.2 font-mono text-[10px] font-semibold ring-1 ${
                            createdInfo.tone === "emerald"
                              ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                              : createdInfo.tone === "sky"
                                ? "bg-sky-50 text-sky-700 ring-sky-200"
                                : "bg-amber-50 text-amber-800 ring-amber-200"
                          }`}
                        >
                          号龄 {createdInfo.ageBadge}
                        </span>
                      ) : (
                        <span className="text-[10px] text-slate-300">未测号龄</span>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0 text-[10px]">
                      {row.promo_eligible === true ? (
                        <span
                          title={(row.eligible_coupons || []).join(", ") || "有试用/优惠资格"}
                          className="rounded bg-amber-50 px-1.5 py-0.5 font-medium text-amber-700 ring-1 ring-amber-200"
                        >
                          有试用
                        </span>
                      ) : row.promo_eligible === false ? (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-500">无试用</span>
                      ) : null}
                      {row.has_openai_password && (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">密</span>
                      )}
                      {row.has_totp_secret && (
                        <span className="rounded bg-teal-50 px-1.5 py-0.5 font-medium text-teal-700">2FA</span>
                      )}
                      {row.auth_phone_number && (
                        <span className="rounded bg-sky-50 px-1.5 py-0.5 font-medium text-sky-700">已接码</span>
                      )}
                      {row.token_valid ? (
                        <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">有效</span>
                      ) : (
                        <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-700">需重登</span>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </div>

          {/* Pipeline automation switches + Execute CTA */}
          <div className="rounded-xl border border-indigo-100 bg-indigo-50/40 p-3 space-y-2.5">
            <div className="text-xs font-bold text-slate-800">2. 全自动拉号流水线开关</div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-slate-700">
              <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium">
                <input
                  type="checkbox"
                  checked={autoJoin}
                  onChange={(e) => setAutoJoin(e.target.checked)}
                  className="rounded border-slate-300"
                />
                <UserCheck className="h-3.5 w-3.5 text-indigo-600" />
                发完邀请立即自动进空间（401自动重登）
              </label>
              <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium">
                <input
                  type="checkbox"
                  checked={autoPhone}
                  onChange={(e) => setAutoPhone(e.target.checked)}
                  disabled={!autoJoin}
                  className="rounded border-slate-300"
                />
                <Smartphone className="h-3.5 w-3.5 text-sky-600" />
                入空间后自动巴西(73)切 SMS 接码
              </label>
              <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium">
                <input
                  type="checkbox"
                  checked={autoMfa}
                  onChange={(e) => setAutoMfa(e.target.checked)}
                  disabled={!autoJoin}
                  className="rounded border-slate-300"
                />
                <KeyRound className="h-3.5 w-3.5 text-teal-600" />
                入空间后自动纯 HTTP 开 2FA
              </label>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div className="flex items-center gap-3 text-[11px] text-slate-500">
                <span className="inline-flex items-center gap-1">
                  接码国家码
                  <input
                    type="number"
                    min={0}
                    max={500}
                    value={phoneCountry}
                    onChange={(e) => {
                      const raw = e.target.value.trim();
                      if (raw === "") {
                        setPhoneCountry(0);
                        return;
                      }
                      const n = Number(raw);
                      if (Number.isFinite(n)) setPhoneCountry(Math.min(500, Math.max(0, Math.floor(n))));
                    }}
                    className="w-14 rounded border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-xs text-slate-700"
                  />
                </span>
                <span className="inline-flex items-center gap-1">
                  并发
                  <select
                    value={concurrency}
                    onChange={(e) => setConcurrency(Number(e.target.value))}
                    className="rounded border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-xs text-slate-700"
                  >
                    {[1, 2, 3, 4, 5].map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                </span>
              </div>

              <button
                type="button"
                disabled={!selectedOwner || totalTargetEmails.length === 0 || submittingInvite}
                onClick={() => void handleInviteAndJoin()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-sm hover:bg-indigo-700 disabled:opacity-45"
              >
                {submittingInvite ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Send className="h-3.5 w-3.5" />
                )}
                {submittingInvite
                  ? "正在批量发邀请…"
                  : autoJoin
                    ? `一键发邀请并自动入空间 (${totalTargetEmails.length})`
                    : `仅批量发送邀请 (${totalTargetEmails.length})`}
              </button>
            </div>
          </div>

          {/* Live team_join task progress card */}
          {trackedTask && (
            <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 space-y-2 text-xs">
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 font-semibold text-slate-800">
                  {trackedTask.status === "running" || trackedTask.status === "queued" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-600" />
                  ) : (
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                  )}
                  最近入空间任务 ({trackedTask.task_id})
                </span>
                <span className="font-mono text-[11px] text-slate-600">
                  成功 {trackedTask.succeeded} / 失败 {trackedTask.failed} / 共 {trackedTask.total}
                </span>
              </div>
              {trackedTaskItems.length > 0 && (
                <div className="max-h-36 overflow-auto space-y-1">
                  {trackedTaskItems.map((it, idx) => (
                    <div
                      key={`${it.email}-${idx}`}
                      className="flex items-center justify-between gap-2 rounded-lg bg-white px-2.5 py-1 text-[11px] border border-slate-100"
                    >
                      <span className="font-mono text-slate-700">{maskEmail(it.email, hideEmail)}</span>
                      <span
                        className={
                          it.status === "ok"
                            ? "text-emerald-700 font-medium"
                            : it.status === "failed"
                              ? "text-rose-600 font-medium"
                              : "text-indigo-600"
                        }
                      >
                        {it.message || it.stage || it.status}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Right: Pending Invites One-Click Join & Active Members Manager */}
        <div className="xl:col-span-5 min-w-0 space-y-4">
          {/* Pending invites panel */}
          <div className="rounded-2xl border border-amber-200/80 bg-white p-4 shadow-xs space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <ShieldCheck className="h-4 w-4 text-amber-600" />
                <h3 className="text-sm font-bold text-slate-900">待接受邀请 ({pendingDetailList.length})</h3>
              </div>
              <div className="flex items-center gap-1.5">
                {pendingDetailList.length > 0 && (
                  <>
                    <button
                      type="button"
                      disabled={submittingPendingJoin}
                      onClick={() => void handleJoinAllPending()}
                      className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1.5 text-[11px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      {submittingPendingJoin ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <UserCheck className="h-3 w-3" />
                      )}
                      一键全部进空间
                    </button>
                    <button
                      type="button"
                      disabled={revokingEmail !== null}
                      onClick={() => void handleRevokePending([])}
                      className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2 py-1.5 text-[11px] font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                    >
                      <Undo2 className="h-3 w-3" />
                      撤回全部
                    </button>
                  </>
                )}
              </div>
            </div>

            {pendingDetailList.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-200 py-6 text-center text-xs text-slate-400">
                当前没有待接受邀请（若刚在网页发过邀请，点上方「实时刷新席位」即可一键全部拉进空间）
              </div>
            ) : (
              <div className="max-h-56 overflow-auto space-y-1.5">
                {pendingDetailList.map((inv) => (
                  <div
                    key={inv.email}
                    className="flex items-center justify-between gap-2 rounded-xl border border-amber-100 bg-amber-50/40 px-3 py-1.5 text-xs"
                  >
                    <div className="min-w-0">
                      <div className="truncate font-mono font-medium text-slate-800">
                        {maskEmail(inv.email, hideEmail)}
                      </div>
                      {inv.created_time && (
                        <div className="font-mono text-[10px] text-slate-400">
                          {inv.created_time.replace("T", " ").slice(0, 19)}
                        </div>
                      )}
                    </div>
                    <button
                      type="button"
                      disabled={revokingEmail !== null}
                      onClick={() => void handleRevokePending([inv.email])}
                      className="rounded-md px-2 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-40"
                    >
                      {revokingEmail === inv.email ? "撤回中" : "撤回"}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Active workspace members panel */}
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-1.5">
                <Users className="h-4 w-4 text-violet-600" />
                <h3 className="text-sm font-bold text-slate-900">
                  空间正式成员 ({membersList.length || seatsInUse})
                </h3>
              </div>
              {currentStats && (
                <span className="font-mono text-[11px] text-slate-500">
                  累计拉 {currentStats.accepted_total} | 踢/离 {currentStats.kicked_or_left}
                </span>
              )}
            </div>

            {membersList.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-200 py-6 text-center text-xs text-slate-400">
                点击上方「实时刷新席位」加载最新空间正式成员名单
              </div>
            ) : (
              <div className="max-h-72 overflow-auto divide-y divide-slate-100 rounded-xl border border-slate-200/70">
                {membersList.map((m) => {
                  const isOwnerRole = (m.role || "").includes("owner");
                  return (
                    <div
                      key={m.id || m.email}
                      className="flex items-center justify-between gap-2 px-3 py-2 text-xs hover:bg-slate-50"
                    >
                      <div className="min-w-0 flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => onInspectAccount(m.email)}
                          className="truncate font-mono font-medium text-slate-800 hover:text-indigo-600 hover:underline text-left"
                        >
                          {maskEmail(m.email, hideEmail)}
                        </button>
                        <span
                          className={`shrink-0 rounded-full px-1.5 py-0.2 font-mono text-[10px] font-semibold ${
                            isOwnerRole
                              ? "bg-amber-100 text-amber-800"
                              : "bg-violet-50 text-violet-700"
                          }`}
                        >
                          {m.role || "member"}
                        </span>
                      </div>
                      {!isOwnerRole && m.id && (
                        <button
                          type="button"
                          disabled={kickingUserId !== null}
                          onClick={() => requestKickMember(m.id, m.email)}
                          title="移出工作空间"
                          className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-40"
                        >
                          {kickingUserId === m.id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Trash2 className="h-3.5 w-3.5" />
                          )}
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={pendingKickTarget !== null}
        options={
          pendingKickTarget
            ? {
                title: "移出 Team 空间成员",
                description: `确认将 ${maskEmail(pendingKickTarget.email, hideEmail)} 移出当前 Team 工作空间吗？`,
                confirmLabel: "确认移出",
                tone: "danger",
              }
            : null
        }
        onConfirm={() => void confirmKickMember()}
        onCancel={() => setPendingKickTarget(null)}
      />
    </div>
  );
}
