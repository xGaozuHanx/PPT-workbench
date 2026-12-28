import { useEffect, useState } from "react";
import { Check, Copy, Edit3, Eye, EyeOff, KeyRound, Save } from "lucide-react";
import { api } from "../../api/client";
import type { AccountDetail } from "../../types";

interface Props {
  detail: AccountDetail;
  reveal: boolean;
  copiedKey: string;
  liveTotp: { code: string; remaining: number } | null;
  onToggleReveal: () => void;
  onEnsureRevealed: () => Promise<AccountDetail | null>;
  onReloadRevealed: () => Promise<AccountDetail | null>;
  onCopy: (key: string, val: string, label?: string) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function AccountCredentialsCard({
  detail,
  reveal,
  copiedKey,
  liveTotp,
  onToggleReveal,
  onEnsureRevealed,
  onReloadRevealed,
  onCopy,
  onToast,
}: Props) {
  const [editing, setEditing] = useState(false);
  const [savingEdit, setSavingEdit] = useState(false);
  const [editGroup, setEditGroup] = useState("");
  const [editPassword, setEditPassword] = useState("");
  const [editTotp, setEditTotp] = useState("");
  const [editMailApi, setEditMailApi] = useState("");

  useEffect(() => {
    setEditing(false);
  }, [detail.email]);

  useEffect(() => {
    if (!reveal) setEditing(false);
  }, [reveal]);

  const formatBytes = (text?: string) => {
    if (!text) return "";
    const len = text.length;
    return len >= 1024 ? `${(len / 1024).toFixed(1)} KB` : `${len} B`;
  };

  const handleCopyFourPart = async () => {
    const target = await onEnsureRevealed();
    if (!target) return;
    const parts = [
      target.email,
      target.openai_password || "",
      target.openai_totp_secret || "",
      target.mail_api_url || "",
    ];
    while (parts.length > 2 && !parts[parts.length - 1]) {
      parts.pop();
    }
    onCopy("fourpart", parts.join("----"), "已复制账号四段凭据");
  };

  const handleCopyRt = async () => {
    const target = await onEnsureRevealed();
    if (!target) return;
    const rt = (target.openai_rt || "").trim();
    if (!rt) {
      onToast("当前账号暂无 Refresh Token (RT)", "err");
      return;
    }
    onCopy("rt", rt, "已复制 Refresh Token (RT)");
  };

  const handleCopyAccessToken = async () => {
    const target = await onEnsureRevealed();
    if (!target) return;
    const at = (target.access_token || "").trim();
    if (!at) {
      onToast("当前账号暂无 Access Token", "err");
      return;
    }
    onCopy("at", at, "已复制 Access Token (AT)");
  };

  const handleCopySession = async () => {
    const target = await onEnsureRevealed();
    if (!target) return;
    const rawSession = (target.session_json || "").trim();
    if (rawSession) {
      onCopy("session", rawSession, "已复制 Session JSON");
      return;
    }
    const at = (target.access_token || "").trim();
    if (at) {
      const fallback = JSON.stringify({ accessToken: at, user: { email: target.email } });
      onCopy("session", fallback, "已复制精简 Session JSON");
      return;
    }
    onToast("当前账号暂无 Session", "err");
  };

  const handleCopyStorageState = async () => {
    const target = await onEnsureRevealed();
    if (!target) return;
    const ss = (target.storage_state_json || "").trim();
    if (!ss) {
      onToast("当前账号暂无 StorageState / Cookie", "err");
      return;
    }
    onCopy("storage_state", ss, "已复制 StorageState (Cookie JSON)");
  };

  const startEditing = async () => {
    const target = await onEnsureRevealed();
    if (!target) return;
    setEditGroup(target.group || "未分组");
    setEditPassword(target.openai_password || "");
    setEditTotp(target.openai_totp_secret || "");
    setEditMailApi(target.mail_api_url || "");
    setEditing(true);
  };

  const saveEdit = async () => {
    setSavingEdit(true);
    try {
      await api.patchAccount(detail.email, {
        group: editGroup.trim() || "未分组",
        openai_password: editPassword.trim(),
        openai_totp_secret: editTotp.trim(),
        mail_api_url: editMailApi.trim(),
      });
      await onReloadRevealed();
      setEditing(false);
      onToast("已保存账号编辑");
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setSavingEdit(false);
    }
  };

  return (
    <div className="rounded-xl border border-slate-200 p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
          <KeyRound className="h-3.5 w-3.5 text-slate-500" /> 登录凭据与 2FA 密钥
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {detail.has_rt && (
            <button
              onClick={handleCopyRt}
              className="flex items-center gap-1 rounded-md border border-violet-200 bg-violet-50/70 px-2 py-1 text-xs font-medium text-violet-700 hover:bg-violet-100"
            >
              {copiedKey === "rt" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制 RT
            </button>
          )}
          {detail.has_access_token && (
            <button
              onClick={handleCopyAccessToken}
              className="flex items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50/70 px-2 py-1 text-xs font-medium text-emerald-700 hover:bg-emerald-100"
            >
              {copiedKey === "at" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制 AT
            </button>
          )}
          {(detail.has_session_json || detail.has_access_token) && (
            <button
              onClick={handleCopySession}
              className="flex items-center gap-1 rounded-md border border-sky-200 bg-sky-50/70 px-2 py-1 text-xs font-medium text-sky-700 hover:bg-sky-100"
            >
              {copiedKey === "session" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制 Session
            </button>
          )}
          {detail.has_storage_state && (
            <button
              onClick={handleCopyStorageState}
              className="flex items-center gap-1 rounded-md border border-amber-200 bg-amber-50/70 px-2 py-1 text-xs font-medium text-amber-700 hover:bg-amber-100"
            >
              {copiedKey === "storage_state" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制 Cookie
            </button>
          )}
          <button
            onClick={handleCopyFourPart}
            className="flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/60 px-2 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100"
          >
            {copiedKey === "fourpart" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制四段
          </button>
          {!editing && (
            <button
              onClick={startEditing}
              className="flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-600 hover:bg-slate-50"
            >
              <Edit3 className="h-3 w-3" /> 编辑
            </button>
          )}
          <button
            onClick={onToggleReveal}
            className="flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-600 hover:bg-slate-50"
          >
            {reveal ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
            {reveal ? "隐藏" : "明文"}
          </button>
        </div>
      </div>

      {liveTotp && !editing && (
        <div className="flex items-center justify-between rounded-lg bg-emerald-50 border border-emerald-200 px-3 py-2 text-xs">
          <span className="text-emerald-800 font-medium">实时 6 位 2FA 码（免明文）</span>
          <div className="flex items-center gap-2">
            <span className="font-mono text-base font-bold tracking-widest text-emerald-900">
              {liveTotp.code}
            </span>
            <span className="text-[11px] text-emerald-700 font-mono">{liveTotp.remaining}s</span>
            <button
              onClick={() => onCopy("live_totp", liveTotp.code, `已复制 2FA 验证码 ${liveTotp.code}`)}
              className="rounded bg-emerald-600 px-2 py-0.5 text-[11px] text-white hover:bg-emerald-700"
            >
              {copiedKey === "live_totp" ? "已复制" : "复制"}
            </button>
          </div>
        </div>
      )}

      {editing ? (
        <div className="space-y-2.5 text-xs">
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">分组名</label>
            <input
              value={editGroup}
              onChange={(e) => setEditGroup(e.target.value)}
              className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">GPT 登录密码</label>
            <input
              value={editPassword}
              onChange={(e) => setEditPassword(e.target.value)}
              className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">TOTP 2FA 密钥（Base32）</label>
            <input
              value={editTotp}
              onChange={(e) => setEditTotp(e.target.value)}
              className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium text-slate-500">
              收件 API 地址
            </label>
            <input
              value={editMailApi}
              onChange={(e) => setEditMailApi(e.target.value)}
              className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-indigo-500"
            />
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <button
              onClick={() => setEditing(false)}
              className="rounded-lg border border-slate-200 px-3 py-1.5 text-slate-600 hover:bg-slate-50"
            >
              取消
            </button>
            <button
              disabled={savingEdit}
              onClick={saveEdit}
              className="flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 font-medium text-white hover:bg-indigo-700 disabled:opacity-40"
            >
              <Save className="h-3.5 w-3.5" /> {savingEdit ? "保存中…" : "保存修改"}
            </button>
          </div>
        </div>
      ) : reveal ? (
        <div className="space-y-2.5 text-xs">
          <div className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2">
            <span className="text-slate-500 shrink-0">GPT 密码</span>
            <span className="truncate font-mono text-slate-900">{detail.openai_password || "—"}</span>
            {detail.openai_password && (
              <button
                onClick={() => onCopy("pw", detail.openai_password || "")}
                className="text-indigo-600 hover:underline shrink-0"
              >
                复制
              </button>
            )}
          </div>
          <div className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2">
            <span className="text-slate-500 shrink-0">TOTP 密钥</span>
            <span className="truncate font-mono text-slate-900">{detail.openai_totp_secret || "—"}</span>
            {detail.openai_totp_secret && (
              <button
                onClick={() => onCopy("totp", detail.openai_totp_secret || "")}
                className="text-indigo-600 hover:underline shrink-0"
              >
                复制
              </button>
            )}
          </div>
          {detail.access_token && (
            <div className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2">
              <span className="text-slate-500 shrink-0">Access Token (AT)</span>
              <span className="truncate font-mono text-slate-900">{detail.access_token}</span>
              <button
                onClick={() => onCopy("at", detail.access_token || "", "已复制 Access Token (AT)")}
                className="text-indigo-600 hover:underline shrink-0"
              >
                {copiedKey === "at" ? "已复制" : "复制"}
              </button>
            </div>
          )}
          {detail.session_json && (
            <div className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2">
              <span className="text-slate-500 shrink-0">
                Session JSON <span className="text-[10px] text-slate-400">({formatBytes(detail.session_json)})</span>
              </span>
              <span className="truncate font-mono text-slate-700">{detail.session_json.slice(0, 120)}</span>
              <button
                onClick={() => onCopy("session", detail.session_json || "", "已复制 Session JSON")}
                className="text-indigo-600 hover:underline shrink-0"
              >
                {copiedKey === "session" ? "已复制" : "复制"}
              </button>
            </div>
          )}
          {detail.storage_state_json && (
            <div className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2">
              <span className="text-slate-500 shrink-0">
                Cookie / StorageState{" "}
                <span className="text-[10px] text-slate-400">({formatBytes(detail.storage_state_json)})</span>
              </span>
              <span className="truncate font-mono text-slate-700">{detail.storage_state_json.slice(0, 120)}</span>
              <button
                onClick={() =>
                  onCopy("storage_state", detail.storage_state_json || "", "已复制 StorageState (Cookie JSON)")
                }
                className="text-indigo-600 hover:underline shrink-0"
              >
                {copiedKey === "storage_state" ? "已复制" : "复制"}
              </button>
            </div>
          )}
          {detail.openai_rt && (
            <div className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2">
              <span className="text-slate-500 shrink-0">OpenAI RT</span>
              <span className="truncate font-mono text-slate-900">{detail.openai_rt}</span>
              <button
                onClick={() => onCopy("rt", detail.openai_rt || "")}
                className="text-indigo-600 hover:underline shrink-0"
              >
                复制
              </button>
            </div>
          )}
          {detail.mail_api_url && (
            <div className="rounded-lg bg-slate-50 px-3 py-2">
              <div className="flex items-center justify-between mb-1">
                <span className="text-slate-500">收件 API 地址</span>
                <button
                  onClick={() => onCopy("mail_api", detail.mail_api_url || "")}
                  className="text-indigo-600 hover:underline"
                >
                  复制
                </button>
              </div>
              <div className="break-all font-mono text-[11px] text-slate-700">{detail.mail_api_url}</div>
            </div>
          )}
        </div>
      ) : (
        <p className="text-xs text-slate-400">
          密码、2FA 密钥与 AT/RT/Session 默认脱敏隐藏；上方已直接显示实时 6 位 2FA 码，点击右上角按钮可直接一键复制 RT / AT / Session / Cookie / 四段凭据。
        </p>
      )}
    </div>
  );
}
