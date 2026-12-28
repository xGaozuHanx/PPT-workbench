import { useEffect, useState } from "react";
import {
  Activity,
  Brain,
  Download,
  ExternalLink,
  Gauge,
  Globe,
  KeyRound,
  Lock,
  LogIn,
  LogOut,
  Mail,
  Phone,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  Sparkles,
} from "lucide-react";
import { api } from "../../api/client";
import { PRESET_PROMO_COUPONS } from "../../utils/promo";
import type { AccountDetail } from "../../types";

interface Props {
  detail: AccountDetail;
  onRunTask: (kind: string, emails: string[], config?: Record<string, unknown>) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function AccountQuickActions({ detail, onRunTask, onToast }: Props) {
  const [showPwForm, setShowPwForm] = useState(false);
  const [newPassword, setNewPassword] = useState("");
  const [pwEnableMfa, setPwEnableMfa] = useState(false);

  const [showRebindForm, setShowRebindForm] = useState(false);
  const [rebindNewEmail, setRebindNewEmail] = useState("");
  const [rebindRename, setRebindRename] = useState(true);
  const [submittingRebind, setSubmittingRebind] = useState(false);

  const [showDeviceForm, setShowDeviceForm] = useState(false);
  const [deviceCode, setDeviceCode] = useState("");
  const [deviceAutoRelogin, setDeviceAutoRelogin] = useState(true);
  const [deviceUseBrowser, setDeviceUseBrowser] = useState(false);
  const [deviceVisibleBrowser, setDeviceVisibleBrowser] = useState(false);
  const [submittingDevice, setSubmittingDevice] = useState(false);

  const [exportingCodex, setExportingCodex] = useState(false);

  useEffect(() => {
    setShowPwForm(false);
    setShowRebindForm(false);
    setShowDeviceForm(false);
    setNewPassword("");
    setRebindNewEmail("");
    setDeviceCode("");
  }, [detail.email]);

  const handleSubmitPasswordUpdate = () => {
    const pw = newPassword.trim();
    if (pw.length < 12) {
      onToast("新密码至少需要 12 位", "err");
      return;
    }
    onRunTask("password_update", [detail.email], {
      new_password: pw,
      enable_mfa: pwEnableMfa,
      concurrency: 1,
    });
    setShowPwForm(false);
    setNewPassword("");
  };

  const handleStartRebind = async () => {
    const target = rebindNewEmail.trim();
    if (!target || !target.includes("@")) {
      onToast("请输入有效的新邮箱地址", "err");
      return;
    }
    setSubmittingRebind(true);
    try {
      const task = await api.startAccountRebind(detail.email, target, {
        renameAccount: rebindRename,
      });
      onToast(`已启动换绑任务 ${task.task_id}，发码后请在顶部输入 6 位验证码`);
      setShowRebindForm(false);
      setRebindNewEmail("");
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setSubmittingRebind(false);
    }
  };

  const handleStartDeviceAuth = async () => {
    const raw = deviceCode.trim();
    if (!raw) {
      onToast("请输入设备码（例如 ABCD-EFGH9）", "err");
      return;
    }
    setSubmittingDevice(true);
    try {
      const task = await api.startDeviceCodeAuth(detail.email, raw, {
        autoRelogin: deviceAutoRelogin,
        autoEnableSetting: true,
        useBrowser: deviceUseBrowser,
        allowBrowserFallback: true,
        headless: !deviceVisibleBrowser,
      });
      onToast(`已提交设备码授权任务 ${task.task_id}，可在实时日志查看进度`);
      setShowDeviceForm(false);
      setDeviceCode("");
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setSubmittingDevice(false);
    }
  };

  const handleExportCodexAuth = async () => {
    setExportingCodex(true);
    try {
      const res = await api.exportCodexAuth(detail.email, { mode: "oauth", autoRelogin: true });
      const blob = new Blob([res.content], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = res.filename || `${detail.email}_auth.json`;
      a.click();
      URL.revokeObjectURL(url);
      const tag = res.account_id
        ? `account=${res.account_id.slice(0, 12)}…`
        : res.agent_runtime_id
          ? `runtime=${res.agent_runtime_id.slice(0, 14)}…`
          : res.auth_mode || "chatgpt";
      onToast(`已生成并下载标准 Codex auth.json (${res.filename}, ${tag})`);
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setExportingCodex(false);
    }
  };

  return (
    <div>
      <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">单号快捷工具</div>
      <div className="grid grid-cols-2 gap-2">
        <button
          onClick={() => onRunTask("protocol_login", [detail.email])}
          className="flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-700"
        >
          <LogIn className="h-3.5 w-3.5" /> 纯 HTTP 协议登录
        </button>
        <button
          onClick={() => onRunTask("protocol_mfa", [detail.email])}
          className="flex items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-medium text-white hover:bg-emerald-700"
        >
          <ShieldCheck className="h-3.5 w-3.5" /> 纯 HTTP 开通 2FA
        </button>
        <button
          onClick={() =>
            onRunTask("rotate_mfa", [detail.email], { refresh_session_after_enable: true })
          }
          title="重新签发全新 TOTP 密钥并原子替换旧 2FA（旧密钥立即失效）"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-xs font-medium text-emerald-800 hover:bg-emerald-100/80"
        >
          <RefreshCw className="h-3.5 w-3.5 text-emerald-600" /> 修改 / 换绑 2FA
        </button>
        <button
          onClick={() =>
            onRunTask("logout_devices", [detail.email], { mode: "others", relogin_after: true })
          }
          title="踢出其他所有在线设备并撤销远程信任设备（保留当前会话）"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50/60 px-3 py-2 text-xs font-medium text-rose-700 hover:bg-rose-100/70"
        >
          <LogOut className="h-3.5 w-3.5 text-rose-600" /> 踢出其他设备
        </button>
        <button
          onClick={() =>
            onRunTask("phone_verify", [detail.email], { country: 0, max_attempts: 5, sms_timeout: 90 })
          }
          title="探测是否需要 OpenAI 手机验证，若需要则自动用 HeroSMS 接码通过"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-cyan-200 bg-cyan-50/70 px-3 py-2 text-xs font-medium text-cyan-800 hover:bg-cyan-100/80"
        >
          <Phone className="h-3.5 w-3.5 text-cyan-600" /> 手机号接码
        </button>
        <button
          onClick={() =>
            onRunTask("promo_check", [detail.email], {
              auto_relogin: true,
              coupons: PRESET_PROMO_COUPONS.map((p) => p.id),
              include_v4: true,
            })
          }
          title="检测全部预设活动（Team/Plus免费、Plus半价、Go半价）与 v4 活动列表"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <Sparkles className="h-3.5 w-3.5 text-amber-500" /> 检测全部优惠
        </button>
        <button
          onClick={() => onRunTask("liveness", [detail.email], { auto_relogin: false })}
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <Activity className="h-3.5 w-3.5 text-sky-500" /> 单号测活
        </button>
        <button
          onClick={() => onRunTask("iq_check", [detail.email], { mode: "deep", auto_relogin: true, check_models: true })}
          title="直连 Codex 后端跑 low/high/max 真实思考预算梯度探针，识别模型替换与 effort 暗降（Free 号自动回退 Sentinel）"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50/60 px-3 py-2 text-xs font-medium text-emerald-800 hover:bg-emerald-100/80"
        >
          <Brain className="h-3.5 w-3.5 text-emerald-600" /> 深度智商探针
        </button>
        <button
          onClick={() => onRunTask("quota_check", [detail.email], { auto_relogin: true })}
          title="纯 HTTP 查询 Plus / Team / Pro 5 小时与周剩余额度、重置时间及附加积分"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-sky-200 bg-sky-50/70 px-3 py-2 text-xs font-medium text-sky-800 hover:bg-sky-100/80"
        >
          <Gauge className="h-3.5 w-3.5 text-sky-600" /> 查询剩余额度
        </button>
        <button
          onClick={() =>
            api
              .launchWebLogin(detail.email)
              .then(() => onToast("已唤起可见浏览器网页登录窗口"))
              .catch((e) => onToast(String(e), "err"))
          }
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <Globe className="h-3.5 w-3.5 text-sky-500" /> 网页登录（保留窗口）
        </button>
        <button
          disabled={!detail.has_session}
          onClick={() =>
            api
              .launchCookieLogin(detail.email)
              .then(() => onToast("已唤起 Cookie 登录窗口"))
              .catch((e) => onToast(String(e), "err"))
          }
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
        >
          <ExternalLink className="h-3.5 w-3.5 text-slate-500" /> Cookie 登录打开
        </button>
        <button
          onClick={() => onRunTask("rt_auth", [detail.email], { concurrency: 1, auto_relogin: true, allow_browser_fallback: true })}
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
        >
          <KeyRound className="h-3.5 w-3.5 text-violet-500" /> 纯 HTTP 获取 RT
        </button>
        <button
          disabled={!detail.has_rt}
          title={detail.has_rt ? "使用已保存的 RT 直接换取全新 Access Token，并自动保存轮转后的新 RT" : "该账号暂无 RT，请先执行获取 RT"}
          onClick={() => onRunTask("rt_refresh", [detail.email], { concurrency: 1, only_if_expired: false })}
          className="flex items-center justify-center gap-1.5 rounded-lg border border-violet-200 bg-violet-50/70 px-3 py-2 text-xs font-medium text-violet-700 hover:bg-violet-100/80 disabled:opacity-40"
        >
          <RefreshCw className="h-3.5 w-3.5 text-violet-600" /> RT 刷新 AT
        </button>
        <button
          disabled={(!detail.has_access_token && !detail.has_session && !detail.has_rt) || exportingCodex}
          onClick={handleExportCodexAuth}
          title="导出标准 Codex CLI ~/.codex/auth.json（含 id_token / access_token / refresh_token / account_id）"
          className="flex items-center justify-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50/50 px-3 py-2 text-xs font-medium text-indigo-700 hover:bg-indigo-100/70 disabled:opacity-40"
        >
          <Download className="h-3.5 w-3.5" />
          {exportingCodex ? "生成 auth.json 中…" : "导出 Codex auth.json"}
        </button>
        <button
          onClick={() => {
            setShowDeviceForm((v) => !v);
            setShowPwForm(false);
            setShowRebindForm(false);
          }}
          className="flex items-center justify-center gap-1.5 rounded-lg border border-violet-200 bg-violet-50/70 px-3 py-2 text-xs font-medium text-violet-700 hover:bg-violet-100/80"
        >
          <Smartphone className="h-3.5 w-3.5 text-violet-600" /> 设备码授权
        </button>
        <button
          onClick={() => {
            setShowPwForm((v) => !v);
            setShowRebindForm(false);
            setShowDeviceForm(false);
          }}
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <Lock className="h-3.5 w-3.5 text-amber-600" /> 修改 GPT 密码
        </button>
        <button
          onClick={() => {
            setShowRebindForm((v) => !v);
            setShowPwForm(false);
            setShowDeviceForm(false);
          }}
          className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <Mail className="h-3.5 w-3.5 text-teal-600" /> 官方邮箱换绑
        </button>
      </div>

      {showDeviceForm && (
        <div className="mt-2.5 rounded-xl border border-violet-200 bg-violet-50/50 p-3.5 space-y-2.5 text-xs">
          <div className="font-semibold text-violet-900">设备码代授权（支持直接粘贴 9 位码或 CLI 输出）</div>
          <input
            type="text"
            value={deviceCode}
            onChange={(e) => setDeviceCode(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !submittingDevice) {
                e.preventDefault();
                handleStartDeviceAuth();
              }
            }}
            placeholder="例如 ABCD-EFGH9 或直接粘贴 codex login --device-auth 输出"
            className="w-full rounded-lg border border-violet-200 bg-white px-3 py-1.5 font-mono text-xs uppercase outline-none focus:border-violet-500"
          />
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-slate-700">
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={deviceAutoRelogin}
                onChange={(e) => setDeviceAutoRelogin(e.target.checked)}
                className="rounded border-slate-300"
              />
              过期自动协议重登
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={deviceUseBrowser}
                onChange={(e) => {
                  const checked = e.target.checked;
                  setDeviceUseBrowser(checked);
                  if (!checked) setDeviceVisibleBrowser(false);
                }}
                className="rounded border-slate-300"
              />
              强制浏览器模式
            </label>
            {deviceUseBrowser && (
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={deviceVisibleBrowser}
                  onChange={(e) => setDeviceVisibleBrowser(e.target.checked)}
                  className="rounded border-slate-300"
                />
                显示浏览器窗口
              </label>
            )}
          </div>
          <div className="flex items-center justify-between pt-0.5">
            <span className="text-[11px] text-slate-500">
              默认走纯 HTTP，遇安全校验自动回退无头浏览器
            </span>
            <div className="flex gap-1.5">
              <button
                onClick={() => setShowDeviceForm(false)}
                className="rounded-md px-2.5 py-1 text-slate-600 hover:bg-white"
              >
                取消
              </button>
              <button
                disabled={submittingDevice}
                onClick={handleStartDeviceAuth}
                className="rounded-md bg-violet-600 px-3 py-1 font-medium text-white hover:bg-violet-700 disabled:opacity-40"
              >
                {submittingDevice ? "提交中…" : "确认授权"}
              </button>
            </div>
          </div>
        </div>
      )}

      {showPwForm && (
        <div className="mt-2.5 rounded-xl border border-amber-200 bg-amber-50/50 p-3.5 space-y-2.5 text-xs">
          <div className="font-semibold text-amber-900">设置 / 修改 OpenAI 登录密码</div>
          <input
            type="text"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            placeholder="输入新密码（至少 12 位）"
            className="w-full rounded-lg border border-amber-200 bg-white px-3 py-1.5 font-mono text-xs outline-none focus:border-amber-500"
          />
          <div className="flex items-center justify-between">
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={pwEnableMfa}
                onChange={(e) => setPwEnableMfa(e.target.checked)}
                className="rounded border-slate-300"
              />
              改密后顺带开启 2FA
            </label>
            <div className="flex gap-1.5">
              <button
                onClick={() => setShowPwForm(false)}
                className="rounded-md px-2.5 py-1 text-slate-600 hover:bg-white"
              >
                取消
              </button>
              <button
                onClick={handleSubmitPasswordUpdate}
                className="rounded-md bg-amber-600 px-3 py-1 font-medium text-white hover:bg-amber-700"
              >
                提交改密任务
              </button>
            </div>
          </div>
        </div>
      )}

      {showRebindForm && (
        <div className="mt-2.5 rounded-xl border border-teal-200 bg-teal-50/50 p-3.5 space-y-2.5 text-xs">
          <div className="font-semibold text-teal-900">纯 HTTP 官方邮箱换绑（支持网页输入 6 位验证码）</div>
          <input
            type="email"
            value={rebindNewEmail}
            onChange={(e) => setRebindNewEmail(e.target.value)}
            placeholder="输入目标新邮箱，例如 new-mail@icloud.com"
            className="w-full rounded-lg border border-teal-200 bg-white px-3 py-1.5 font-mono text-xs outline-none focus:border-teal-500"
          />
          <div className="flex items-center justify-between">
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={rebindRename}
                onChange={(e) => setRebindRename(e.target.checked)}
                className="rounded border-slate-300"
              />
              换绑验证成功后自动迁移本地账本邮箱
            </label>
            <div className="flex gap-1.5">
              <button
                onClick={() => setShowRebindForm(false)}
                className="rounded-md px-2.5 py-1 text-slate-600 hover:bg-white"
              >
                取消
              </button>
              <button
                disabled={submittingRebind}
                onClick={handleStartRebind}
                className="rounded-md bg-teal-600 px-3 py-1 font-medium text-white hover:bg-teal-700 disabled:opacity-40"
              >
                {submittingRebind ? "提交中…" : "开始官方换绑"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
