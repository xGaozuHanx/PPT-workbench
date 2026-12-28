import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Activity,
  ArrowUp,
  Brain,
  Check,
  CheckSquare,
  ChevronDown,
  ChevronUp,
  Copy,
  FolderInput,
  Gauge,
  LogIn,
  MoreHorizontal,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  StickyNote,
  Trash2,
  UserPlus,
  Workflow,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import { copyToClipboard } from "../../utils/clipboard";
import { isHeroSmsConfigured } from "../../utils/heroSmsCache";

interface Props {
  selectedEmails: string[];
  total: number;
  selectingAll: boolean;
  onSelectAllMatching: () => void;
  onClearSelected: () => void;
  onBatchGroup: () => void;
  onBatchNotes: () => void;
  onBatchDelete: () => void;
  onBatchPromo: (defaults: { concurrency: number; autoRelogin: boolean; useProxyPool: boolean }) => void;
  onRunTask: (kind: string, emails: string[], config?: Record<string, unknown>) => void;
  onGoPipeline: () => void;
  onDockVisibleChange?: (visible: boolean) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

type MenuId = "" | "copy" | "more" | "manage";
type DockMenuId = "" | "copy" | "more" | "manage" | "params";

export function AccountBatchBar({
  selectedEmails,
  total,
  selectingAll,
  onSelectAllMatching,
  onClearSelected,
  onBatchGroup,
  onBatchNotes,
  onBatchDelete,
  onBatchPromo,
  onRunTask,
  onGoPipeline,
  onDockVisibleChange,
  onToast,
}: Props) {
  const [concurrency, setConcurrency] = useState(4);
  const [autoReloginPromo, setAutoReloginPromo] = useState(true);
  const [useProxyPool, setUseProxyPool] = useState(false);

  const [openMenu, setOpenMenu] = useState<MenuId>("");
  const [dockMenu, setDockMenu] = useState<DockMenuId>("");
  const [showDockRegisterBar, setShowDockRegisterBar] = useState(false);
  const [topBarVisible, setTopBarVisible] = useState(true);
  const barRef = useRef<HTMLDivElement | null>(null);
  const dockRef = useRef<HTMLDivElement | null>(null);

  const [showRegisterBar, setShowRegisterBar] = useState(false);
  const [regHeadless, setRegHeadless] = useState(true);
  const [regLowTraffic, setRegLowTraffic] = useState(false);
  const [regAutoMfa, setRegAutoMfa] = useState(true);
  const [regBlockFrontend, setRegBlockFrontend] = useState(true);
  const [regCampaign, setRegCampaign] = useState("");
  const [heroSmsReady, setHeroSmsReady] = useState(false);

  const [copyingKind, setCopyingKind] = useState<"" | "email" | "at" | "rt" | "session">("");
  const [copiedKind, setCopiedKind] = useState<"" | "email" | "at" | "rt" | "session">("");

  useEffect(() => {
    const el = barRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (entry) setTopBarVisible(entry.isIntersecting);
      },
      { threshold: 0.05 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (!openMenu && !dockMenu && !showDockRegisterBar) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      e.preventDefault();
      e.stopPropagation();
      if (openMenu) setOpenMenu("");
      if (dockMenu) setDockMenu("");
      if (showDockRegisterBar) setShowDockRegisterBar(false);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [openMenu, dockMenu, showDockRegisterBar]);

  useEffect(() => {
    if (!openMenu && !dockMenu) return;
    const onDocDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (openMenu && barRef.current && !barRef.current.contains(target)) {
        setOpenMenu("");
      }
      if (dockMenu && dockRef.current && !dockRef.current.contains(target)) {
        setDockMenu("");
      }
    };
    document.addEventListener("mousedown", onDocDown);
    return () => document.removeEventListener("mousedown", onDocDown);
  }, [openMenu, dockMenu]);

  useEffect(() => {
    if (selectedEmails.length === 0 || topBarVisible) {
      setDockMenu("");
      setShowDockRegisterBar(false);
    }
  }, [selectedEmails.length, topBarVisible]);

  const showFloatingDock = selectedEmails.length > 0 && !topBarVisible;

  useEffect(() => {
    onDockVisibleChange?.(showFloatingDock);
    return () => onDockVisibleChange?.(false);
  }, [showFloatingDock, onDockVisibleChange]);

  const writeClipboard = async (text: string) => {
    const ok = await copyToClipboard(text);
    if (!ok) {
      throw new Error("浏览器剪贴板写入失败");
    }
  };

  const handleBatchCopy = async (kind: "email" | "at" | "rt" | "session") => {
    if (selectedEmails.length === 0 || copyingKind) return;
    setOpenMenu("");
    setDockMenu("");
    setCopyingKind(kind);
    try {
      if (kind === "email") {
        await writeClipboard(selectedEmails.join("\n"));
        onToast(`已复制 ${selectedEmails.length} 个邮箱地址`);
        setCopiedKind("email");
        window.setTimeout(() => setCopiedKind((cur) => (cur === "email" ? "" : cur)), 1800);
        return;
      }

      if (kind === "rt") {
        const res = await api.exportAccounts("email_rt", selectedEmails);
        const rtByEmail = new Map<string, string>();
        for (const rawLine of String(res.content || "").split(/\r?\n/)) {
          const line = rawLine.trim();
          if (!line) continue;
          const sep = line.indexOf("----");
          if (sep > 0) {
            const em = line.slice(0, sep).trim().toLowerCase();
            const rtVal = line.slice(sep + 4).trim();
            if (em && rtVal) rtByEmail.set(em, rtVal);
          }
        }
        const rts: string[] = [];
        for (const em of selectedEmails) {
          const val = rtByEmail.get(em.trim().toLowerCase());
          if (val) rts.push(val);
        }
        if (rts.length === 0) {
          onToast("所选账号均暂无 Refresh Token (RT)", "err");
          return;
        }
        await writeClipboard(rts.join("\n"));
        const skipped = selectedEmails.length - rts.length;
        onToast(
          skipped > 0
            ? `已复制 ${rts.length} 个 RT（跳过 ${skipped} 个无 RT）`
            : `已复制 ${rts.length} 个 Refresh Token (RT)`,
        );
        setCopiedKind("rt");
        window.setTimeout(() => setCopiedKind((cur) => (cur === "rt" ? "" : cur)), 1800);
        return;
      }

      const res = await api.exportAccounts("sessions", selectedEmails);
      const parsed: Array<Record<string, unknown>> = res.content ? JSON.parse(res.content) : [];
      const byEmail = new Map<string, Record<string, unknown>>();
      for (const row of parsed) {
        const em = String(row.email || "").trim().toLowerCase();
        if (em) byEmail.set(em, row);
      }

      if (kind === "at") {
        const tokens: string[] = [];
        for (const em of selectedEmails) {
          const row = byEmail.get(em.trim().toLowerCase());
          const at = String(row?.access_token || "").trim();
          if (at) tokens.push(at);
        }
        if (tokens.length === 0) {
          onToast("所选账号均暂无 Access Token (AT)", "err");
          return;
        }
        await writeClipboard(tokens.join("\n"));
        const skipped = selectedEmails.length - tokens.length;
        onToast(
          skipped > 0
            ? `已复制 ${tokens.length} 个 AT（跳过 ${skipped} 个无 AT）`
            : `已复制 ${tokens.length} 个 Access Token (AT)`,
        );
      } else {
        const sessions: unknown[] = [];
        for (const em of selectedEmails) {
          const row = byEmail.get(em.trim().toLowerCase());
          if (!row) continue;
          const rawSj = row.session_json;
          if (typeof rawSj === "string" && rawSj.trim()) {
            try {
              sessions.push(JSON.parse(rawSj));
              continue;
            } catch {}
          } else if (rawSj && typeof rawSj === "object") {
            sessions.push(rawSj);
            continue;
          }
          const at = String(row.access_token || "").trim();
          if (at) {
            sessions.push({ accessToken: at, user: { email: String(row.email || em) } });
          }
        }
        if (sessions.length === 0) {
          onToast("所选账号均暂无 Session", "err");
          return;
        }
        const payload =
          sessions.length === 1 ? JSON.stringify(sessions[0], null, 2) : JSON.stringify(sessions, null, 2);
        await writeClipboard(payload);
        const skipped = selectedEmails.length - sessions.length;
        onToast(
          skipped > 0
            ? `已复制 ${sessions.length} 条 Session JSON（跳过 ${skipped} 个无 Session）`
            : `已复制 ${sessions.length} 条 Session JSON`,
        );
      }

      setCopiedKind(kind);
      window.setTimeout(() => setCopiedKind((cur) => (cur === kind ? "" : cur)), 1800);
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setCopyingKind("");
    }
  };

  useEffect(() => {
    api
      .getSettings()
      .then((res) => {
        const v = res.values || {};
        if (typeof v.auto_use_proxy_pool === "boolean") setUseProxyPool(v.auto_use_proxy_pool);
        if (typeof v.headless === "boolean") setRegHeadless(v.headless);
        if (typeof v.low_traffic_api === "boolean") setRegLowTraffic(v.low_traffic_api);
        if (typeof v.auto_register_mfa === "boolean") setRegAutoMfa(v.auto_register_mfa);
        if (typeof v.block_chatgpt_frontend === "boolean") setRegBlockFrontend(v.block_chatgpt_frontend);
        if (typeof v.signup_promo_campaign === "string") setRegCampaign(v.signup_promo_campaign.trim());
        setHeroSmsReady(isHeroSmsConfigured(v));
      })
      .catch(() => {});
  }, []);

  const hasSelection = selectedEmails.length > 0;

  const runProtocolLogin = () =>
    onRunTask("protocol_login", selectedEmails, {
      concurrency,
      allow_cookie_refresh: true,
      use_proxy_pool: useProxyPool,
    });

  const runProtocolMfa = () =>
    onRunTask("protocol_mfa", selectedEmails, { concurrency, use_proxy_pool: useProxyPool });

  const runBatchPromo = () =>
    onBatchPromo({ concurrency, autoRelogin: autoReloginPromo, useProxyPool });

  const runDeepIq = () =>
    onRunTask("iq_check", selectedEmails, {
      mode: "deep",
      concurrency: Math.min(Math.max(concurrency, 2), 4),
      auto_relogin: autoReloginPromo,
      check_models: true,
      use_proxy_pool: useProxyPool,
    });

  const runQuotaCheck = () =>
    onRunTask("quota_check", selectedEmails, {
      concurrency: Math.max(concurrency, 4),
      auto_relogin: autoReloginPromo,
      use_proxy_pool: useProxyPool,
    });

  const runRegister = (closeBar: () => void) => {
    onRunTask("register", selectedEmails, {
      concurrency: Math.min(concurrency, 6),
      headless: regHeadless,
      low_traffic_api: regLowTraffic,
      block_chatgpt_frontend: regBlockFrontend,
      auto_register_mfa: regAutoMfa,
      signup_promo_campaign: regCampaign.trim(),
      skip_post_register_trial_check: true,
      use_proxy_pool: useProxyPool,
    });
    closeBar();
  };

  const renderCopyMenu = (posClass: string) => (
    <div className={`absolute ${posClass} w-44 rounded-xl border border-slate-200 bg-white p-1 shadow-2xl`}>
      <button
        type="button"
        onClick={() => void handleBatchCopy("email")}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-100"
      >
        <Copy className="h-3.5 w-3.5 text-slate-400" /> 复制邮箱地址
      </button>
      <button
        type="button"
        onClick={() => void handleBatchCopy("at")}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-emerald-700 hover:bg-emerald-50"
      >
        <Copy className="h-3.5 w-3.5" /> 复制 Access Token (AT)
      </button>
      <button
        type="button"
        onClick={() => void handleBatchCopy("rt")}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-violet-700 hover:bg-violet-50"
      >
        <Copy className="h-3.5 w-3.5" /> 复制 Refresh Token (RT)
      </button>
      <button
        type="button"
        onClick={() => void handleBatchCopy("session")}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-sky-700 hover:bg-sky-50"
      >
        <Copy className="h-3.5 w-3.5" /> 复制 Session JSON
      </button>
    </div>
  );

  const renderMoreMenu = (
    posClass: string,
    closeMenu: () => void,
    isRegOpen: boolean,
    toggleReg: () => void,
  ) => (
    <div className={`absolute ${posClass} w-52 rounded-xl border border-slate-200 bg-white p-1 shadow-2xl`}>
      <button
        type="button"
        disabled={!hasSelection}
        onClick={() => {
          closeMenu();
          onRunTask("liveness", selectedEmails, {
            concurrency: Math.max(concurrency, 4),
            use_proxy_pool: useProxyPool,
          });
        }}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-100 disabled:opacity-40"
      >
        <Activity className="h-3.5 w-3.5 text-sky-600" /> 账号测活
      </button>
      <button
        type="button"
        disabled={!hasSelection}
        onClick={() => {
          closeMenu();
          onRunTask("rt_refresh", selectedEmails, {
            concurrency: Math.max(concurrency, 4),
            only_if_expired: false,
            use_proxy_pool: useProxyPool,
          });
        }}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-violet-700 hover:bg-violet-50 disabled:opacity-40"
      >
        <RefreshCw className="h-3.5 w-3.5" /> RT 批量刷新 AT
      </button>
      <div className="my-1 border-t border-slate-100" />
      <button
        type="button"
        onClick={() => {
          closeMenu();
          toggleReg();
        }}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-sky-700 hover:bg-sky-50"
      >
        <UserPlus className="h-3.5 w-3.5" />
        {isRegOpen ? "收起新号注册配置" : "展开无头/新号注册…"}
      </button>
    </div>
  );

  const renderManageMenu = (posClass: string, closeMenu: () => void) => (
    <div className={`absolute ${posClass} w-40 rounded-xl border border-slate-200 bg-white p-1 shadow-2xl`}>
      <button
        type="button"
        onClick={() => {
          closeMenu();
          onBatchNotes();
        }}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-amber-800 hover:bg-amber-50"
      >
        <StickyNote className="h-3.5 w-3.5 text-amber-600" /> 批量备注
      </button>
      <button
        type="button"
        onClick={() => {
          closeMenu();
          onBatchGroup();
        }}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-100"
      >
        <FolderInput className="h-3.5 w-3.5 text-indigo-600" /> 修改分组
      </button>
      <div className="my-1 border-t border-slate-100" />
      <button
        type="button"
        onClick={() => {
          closeMenu();
          onBatchDelete();
        }}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-rose-600 hover:bg-rose-50"
      >
        <Trash2 className="h-3.5 w-3.5" /> 删除所选
      </button>
    </div>
  );

  return (
    <div ref={barRef} className="space-y-2">
      <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-indigo-100 bg-indigo-50/50 px-3 py-2 text-xs">
        {/* Selection Counter */}
        <span className="font-semibold text-indigo-900">
          已选 <span className="font-mono">{selectedEmails.length}</span>
        </span>
        {total > 0 && selectedEmails.length < total && (
          <button
            disabled={selectingAll}
            onClick={onSelectAllMatching}
            className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-white px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100/60 disabled:opacity-50"
          >
            <CheckSquare className="h-3 w-3" />
            {selectingAll ? "全选中…" : `全选 (${total})`}
          </button>
        )}
        {hasSelection && (
          <button onClick={onClearSelected} className="text-[11px] text-indigo-600 hover:underline">
            清空
          </button>
        )}

        {/* Consolidated Batch Copy Dropdown */}
        {hasSelection && (
          <div className="relative">
            <button
              type="button"
              disabled={Boolean(copyingKind)}
              onClick={() => setOpenMenu((m) => (m === "copy" ? "" : "copy"))}
              className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-indigo-50 disabled:opacity-50"
            >
              {copiedKind ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3 text-indigo-600" />}
              {copyingKind ? "复制中…" : "批量复制"}
              <ChevronDown className="h-3 w-3 opacity-60" />
            </button>
            {openMenu === "copy" && renderCopyMenu("left-0 top-full z-30 mt-1")}
          </div>
        )}

        <div className="mx-0.5 h-4 w-px bg-indigo-200" />

        {/* Concurrency + Runtime Toggles */}
        <label className="inline-flex items-center gap-1 text-[11px] text-slate-600">
          并发
          <input
            type="number"
            min={1}
            max={8}
            value={concurrency}
            onChange={(e) => setConcurrency(Math.max(1, Math.min(8, Number(e.target.value) || 4)))}
            className="w-11 rounded border border-slate-200 bg-white px-1 py-0.5 text-center font-mono text-xs"
          />
        </label>
        <label className="inline-flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={autoReloginPromo}
            onChange={(e) => setAutoReloginPromo(e.target.checked)}
            className="rounded border-slate-300"
          />
          过期重登
        </label>
        <label
          title="开启后从动态代理池轮换代理，遇 TLS/CF/超时自动切下一个节点重试"
          className="inline-flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer select-none"
        >
          <input
            type="checkbox"
            checked={useProxyPool}
            onChange={(e) => setUseProxyPool(e.target.checked)}
            className="rounded border-slate-300"
          />
          代理池
        </label>

        <div className="mx-0.5 h-4 w-px bg-indigo-200" />

        {/* Primary High-Frequency Protocol Actions */}
        <button
          disabled={!hasSelection}
          onClick={runProtocolLogin}
          className="btn-glow-indigo inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 font-medium text-white disabled:opacity-40"
        >
          <LogIn className="h-3.5 w-3.5" /> 协议登录
        </button>

        <button
          disabled={!hasSelection}
          onClick={runProtocolMfa}
          className="btn-glow-emerald inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 font-medium text-white disabled:opacity-40"
        >
          <ShieldCheck className="h-3.5 w-3.5" /> 开通 2FA
        </button>

        <button
          disabled={!hasSelection}
          title="配置要检测的 Team / Plus / Go 活动或自定义 /p/ 兑换码"
          onClick={runBatchPromo}
          className="btn-glow-amber inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 font-medium text-white disabled:opacity-40"
        >
          <Sparkles className="h-3.5 w-3.5" /> 优惠检测
        </button>

        <button
          disabled={!hasSelection}
          title="直连 Codex 后端执行深度真探针（检验模型路由与 low/high/max 思考预算梯度，Free 号自动回退 Sentinel 轻检）"
          onClick={runDeepIq}
          className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50/70 px-2.5 py-1.5 font-medium text-emerald-800 hover:bg-emerald-100 disabled:opacity-40"
        >
          <Brain className="h-3.5 w-3.5 text-emerald-600" /> 深度智商检测
        </button>

        <button
          disabled={!hasSelection}
          title="纯 HTTP 查询 Plus / Team / Pro 账号的 5 小时与周剩余额度、重置时间与限流状态"
          onClick={runQuotaCheck}
          className="inline-flex items-center gap-1 rounded-lg border border-sky-200 bg-sky-50/70 px-2.5 py-1.5 font-medium text-sky-800 hover:bg-sky-100 disabled:opacity-40"
        >
          <Gauge className="h-3.5 w-3.5 text-sky-600" /> 查剩余额度
        </button>

        <button
          onClick={onGoPipeline}
          title="进入独立可视化流水线页编排节点（自动带入当前已勾选账号）"
          className="btn-glow-violet inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 font-medium text-white"
        >
          <Workflow className="h-3.5 w-3.5" />
          {hasSelection ? `流水线 (${selectedEmails.length})` : "流水线"}
        </button>

        {/* Secondary Tasks Dropdown */}
        <div className="relative">
          <button
            type="button"
            onClick={() => setOpenMenu((m) => (m === "more" ? "" : "more"))}
            className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 font-medium transition ${
              openMenu === "more" || showRegisterBar
                ? "border-indigo-400 bg-white text-indigo-700"
                : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
            }`}
          >
            <MoreHorizontal className="h-3.5 w-3.5" /> 更多操作
            <ChevronDown className="h-3 w-3 opacity-60" />
          </button>
          {openMenu === "more" &&
            renderMoreMenu("left-0 top-full z-30 mt-1", () => setOpenMenu(""), showRegisterBar, () =>
              setShowRegisterBar((v) => !v),
            )}
        </div>

        {/* Right-aligned Batch Manage Dropdown */}
        <div className="relative ml-auto">
          <button
            type="button"
            disabled={!hasSelection}
            onClick={() => setOpenMenu((m) => (m === "manage" ? "" : "manage"))}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
          >
            批量管理 <ChevronDown className="h-3 w-3 opacity-60" />
          </button>
          {openMenu === "manage" && renderManageMenu("right-0 top-full z-30 mt-1", () => setOpenMenu(""))}
        </div>
      </div>

      {/* Collapsible New Account Registration Bar */}
      {showRegisterBar && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-sky-200 bg-sky-50/60 px-4 py-2 text-xs">
          <span className="font-semibold text-sky-900">新号注册配置：</span>
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={regHeadless}
              onChange={(e) => setRegHeadless(e.target.checked)}
              className="rounded border-sky-300"
            />
            无头浏览器 (Headless)
          </label>
          <label
            title="开启后在无头上下文内优先直调注册 API 省流，遇人机验证自动回退页面填表"
            className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer select-none"
          >
            <input
              type="checkbox"
              checked={regLowTraffic}
              onChange={(e) => setRegLowTraffic(e.target.checked)}
              className="rounded border-sky-300"
            />
            低流量半协议混合
          </label>
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={regBlockFrontend}
              onChange={(e) => setRegBlockFrontend(e.target.checked)}
              className="rounded border-sky-300"
            />
            拦截冗余前端
          </label>
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={regAutoMfa}
              onChange={(e) => setRegAutoMfa(e.target.checked)}
              className="rounded border-sky-300"
            />
            注册后自动开 2FA
          </label>
          <input
            value={regCampaign}
            onChange={(e) => setRegCampaign(e.target.value)}
            placeholder="留空极速直进（可选活动ID）"
            title="留空可跳过 15~20s 活动落地页预热，直接极速注册"
            className="w-44 rounded-lg border border-sky-200 bg-white px-2 py-1 font-mono text-[11px] outline-none focus:border-sky-500"
          />
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
              heroSmsReady ? "bg-emerald-100 text-emerald-800" : "bg-slate-200/80 text-slate-600"
            }`}
          >
            {heroSmsReady ? "HeroSMS 接码已就绪" : "HeroSMS 未配置"}
          </span>
          <button
            disabled={!hasSelection}
            onClick={() => runRegister(() => setShowRegisterBar(false))}
            className="ml-auto rounded-lg bg-sky-600 px-3.5 py-1.5 font-semibold text-white hover:bg-sky-700 disabled:opacity-40"
          >
            开始{regHeadless ? "无头" : "有头"}注册（{selectedEmails.length} 个）
          </button>
        </div>
      )}
      {/* Full-capability Floating Bottom Action Dock (shown only when top batch bar scrolls out of view) */}
      {showFloatingDock &&
        (() => {
          const dockNode = (
            <div className="pointer-events-none fixed inset-x-0 bottom-4 z-40 flex justify-center px-3">
              <div ref={dockRef} className="animate-dock-in pointer-events-auto relative max-w-[min(1180px,calc(100vw-1.5rem))]">
                {/* Optional Compact Registration Drawer above Dock */}
                {showDockRegisterBar && (
                  <div className="mb-2 flex flex-wrap items-center gap-2.5 rounded-2xl border border-sky-200 bg-white/95 px-3.5 py-2 text-xs shadow-2xl backdrop-blur-xl">
                    <span className="font-semibold text-sky-900">新号注册：</span>
                    <label className="inline-flex cursor-pointer items-center gap-1 text-slate-700 select-none">
                      <input
                        type="checkbox"
                        checked={regHeadless}
                        onChange={(e) => setRegHeadless(e.target.checked)}
                        className="rounded border-sky-300"
                      />
                      无头
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-1 text-slate-700 select-none">
                      <input
                        type="checkbox"
                        checked={regLowTraffic}
                        onChange={(e) => setRegLowTraffic(e.target.checked)}
                        className="rounded border-sky-300"
                      />
                      低流量
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-1 text-slate-700 select-none">
                      <input
                        type="checkbox"
                        checked={regBlockFrontend}
                        onChange={(e) => setRegBlockFrontend(e.target.checked)}
                        className="rounded border-sky-300"
                      />
                      拦截前端
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-1 text-slate-700 select-none">
                      <input
                        type="checkbox"
                        checked={regAutoMfa}
                        onChange={(e) => setRegAutoMfa(e.target.checked)}
                        className="rounded border-sky-300"
                      />
                      自动2FA
                    </label>
                    <input
                      value={regCampaign}
                      onChange={(e) => setRegCampaign(e.target.value)}
                      placeholder="活动ID（留空极速）"
                      className="w-36 rounded-lg border border-sky-200 bg-white px-2 py-1 font-mono text-[11px] outline-none focus:border-sky-500"
                    />
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                        heroSmsReady ? "bg-emerald-100 text-emerald-800" : "bg-slate-200/80 text-slate-600"
                      }`}
                    >
                      {heroSmsReady ? "HeroSMS 就绪" : "HeroSMS 未配"}
                    </span>
                    <button
                      type="button"
                      onClick={() => runRegister(() => setShowDockRegisterBar(false))}
                      className="ml-auto rounded-lg bg-sky-600 px-3 py-1 font-semibold text-white hover:bg-sky-700"
                    >
                      开始{regHeadless ? "无头" : "有头"}注册 ({selectedEmails.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowDockRegisterBar(false)}
                      title="收起注册配置"
                      className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                )}

                <div className="border-beam-shell shadow-2xl">
                  <div className="flex flex-wrap items-center gap-1.5 rounded-[14.5px] bg-white/95 px-3 py-2 text-xs backdrop-blur-xl">
                    {/* Selected Count + Quick Select All */}
                    <span className="inline-flex items-center gap-1 rounded-full bg-gradient-to-r from-indigo-600 to-violet-600 px-2.5 py-0.5 font-mono text-[11px] font-bold text-white shadow-sm">
                      已选 {selectedEmails.length}
                    </span>
                    {total > 0 && selectedEmails.length < total && (
                      <button
                        type="button"
                        disabled={selectingAll}
                        onClick={onSelectAllMatching}
                        title={`选中当前筛选条件下的全部 ${total} 个账号`}
                        className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50/70 px-2 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
                      >
                        <CheckSquare className="h-3 w-3" />
                        {selectingAll ? "全选中…" : `全选(${total})`}
                      </button>
                    )}

                    {/* Runtime Params Popover (Upward) */}
                    <div className="relative">
                      <button
                        type="button"
                        onClick={() => setDockMenu((m) => (m === "params" ? "" : "params"))}
                        title="并发数、过期重登与动态代理池设置"
                        className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition ${
                          dockMenu === "params" || useProxyPool
                            ? "border-indigo-300 bg-indigo-50 text-indigo-700"
                            : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                        }`}
                      >
                        <SlidersHorizontal className="h-3 w-3" />
                        <span className="font-mono">{concurrency}x</span>
                        {useProxyPool && <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />}
                      </button>
                      {dockMenu === "params" && (
                        <div className="absolute bottom-full left-0 z-50 mb-2 w-52 space-y-2 rounded-xl border border-slate-200 bg-white p-3 text-xs shadow-2xl">
                          <div className="flex items-center justify-between">
                            <span className="font-medium text-slate-700">任务并发数</span>
                            <input
                              type="number"
                              min={1}
                              max={8}
                              value={concurrency}
                              onChange={(e) => setConcurrency(Math.max(1, Math.min(8, Number(e.target.value) || 4)))}
                              className="w-14 rounded-lg border border-slate-200 bg-white px-2 py-0.5 text-center font-mono text-xs"
                            />
                          </div>
                          <label className="flex cursor-pointer items-center justify-between text-slate-700 select-none">
                            <span>过期自动重登</span>
                            <input
                              type="checkbox"
                              checked={autoReloginPromo}
                              onChange={(e) => setAutoReloginPromo(e.target.checked)}
                              className="rounded border-slate-300"
                            />
                          </label>
                          <label className="flex cursor-pointer items-center justify-between text-slate-700 select-none">
                            <span>启用动态代理池</span>
                            <input
                              type="checkbox"
                              checked={useProxyPool}
                              onChange={(e) => setUseProxyPool(e.target.checked)}
                              className="rounded border-slate-300"
                            />
                          </label>
                        </div>
                      )}
                    </div>

                    <div className="mx-0.5 h-4 w-px bg-slate-200" />

                    {/* Primary High-Frequency Protocol Actions */}
                    <button
                      type="button"
                      onClick={runProtocolLogin}
                      className="btn-glow-indigo inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium text-white"
                    >
                      <LogIn className="h-3 w-3" /> 协议登录
                    </button>
                    <button
                      type="button"
                      onClick={runProtocolMfa}
                      className="btn-glow-emerald inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium text-white"
                    >
                      <ShieldCheck className="h-3 w-3" /> 开通2FA
                    </button>
                    <button
                      type="button"
                      onClick={runBatchPromo}
                      className="btn-glow-amber inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium text-white"
                    >
                      <Sparkles className="h-3 w-3" /> 优惠检测
                    </button>
                    <button
                      type="button"
                      onClick={runDeepIq}
                      className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50/80 px-2 py-1 text-[11px] font-medium text-emerald-800 hover:bg-emerald-100"
                    >
                      <Brain className="h-3 w-3 text-emerald-600" /> 深度智商
                    </button>
                    <button
                      type="button"
                      onClick={runQuotaCheck}
                      className="inline-flex items-center gap-1 rounded-lg border border-sky-200 bg-sky-50/80 px-2 py-1 text-[11px] font-medium text-sky-800 hover:bg-sky-100"
                    >
                      <Gauge className="h-3 w-3 text-sky-600" /> 查额度
                    </button>
                    <button
                      type="button"
                      onClick={onGoPipeline}
                      className="btn-glow-violet inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-medium text-white"
                    >
                      <Workflow className="h-3 w-3" /> 流水线
                    </button>

                    {/* Upward Copy Dropdown */}
                    <div className="relative">
                      <button
                        type="button"
                        disabled={Boolean(copyingKind)}
                        onClick={() => setDockMenu((m) => (m === "copy" ? "" : "copy"))}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {copiedKind ? (
                          <Check className="h-3 w-3 text-emerald-600" />
                        ) : (
                          <Copy className="h-3 w-3 text-indigo-600" />
                        )}
                        {copyingKind ? "复制中…" : "复制"}
                        <ChevronUp className="h-3 w-3 opacity-60" />
                      </button>
                      {dockMenu === "copy" && renderCopyMenu("bottom-full left-0 z-50 mb-2")}
                    </div>

                    {/* Upward More Actions Dropdown */}
                    <div className="relative">
                      <button
                        type="button"
                        onClick={() => setDockMenu((m) => (m === "more" ? "" : "more"))}
                        className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition ${
                          dockMenu === "more" || showDockRegisterBar
                            ? "border-indigo-400 bg-indigo-50 text-indigo-700"
                            : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                        }`}
                      >
                        <MoreHorizontal className="h-3 w-3" /> 更多
                        <ChevronUp className="h-3 w-3 opacity-60" />
                      </button>
                      {dockMenu === "more" &&
                        renderMoreMenu("bottom-full right-0 z-50 mb-2", () => setDockMenu(""), showDockRegisterBar, () =>
                          setShowDockRegisterBar((v) => !v),
                        )}
                    </div>

                    {/* Upward Manage Dropdown */}
                    <div className="relative">
                      <button
                        type="button"
                        onClick={() => setDockMenu((m) => (m === "manage" ? "" : "manage"))}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                      >
                        管理 <ChevronUp className="h-3 w-3 opacity-60" />
                      </button>
                      {dockMenu === "manage" && renderManageMenu("bottom-full right-0 z-50 mb-2", () => setDockMenu(""))}
                    </div>

                    {/* Back to Top + Clear */}
                    <button
                      type="button"
                      onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
                      title="回到顶部"
                      className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-indigo-600"
                    >
                      <ArrowUp className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={onClearSelected}
                      title="清空勾选 (Esc)"
                      className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-rose-600"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              </div>
            </div>
          );
          return typeof document !== "undefined" ? createPortal(dockNode, document.body) : dockNode;
        })()}
    </div>
  );
}
