import { RefreshCw } from "lucide-react";
import type { HeroSmsCountryQuote, PipelineStepItem } from "../../types";
import {
  DEFAULT_PROMO_COUPONS,
  PRESET_PROMO_COUPONS,
  formatPromoCouponBadge,
  parsePromoCouponsInput,
} from "../../utils/promo";

export interface PipelineNodeInspectorProps {
  step: PipelineStepItem;
  heroSmsReady: boolean;
  heroCountries: HeroSmsCountryQuote[];
  heroBalance: number | null;
  heroDefaultCountry: number;
  loadingHeroCountries: boolean;
  onRefreshHeroCountries: () => void;
  onUpdateConfig: (patch: Record<string, unknown>) => void;
}

const fmtUsd = (p: number) => `$${Number(p.toFixed(4))}`;

export function summarizeStepConfig(id: string, cfg: Record<string, unknown>): string[] {
  const tags: string[] = [];
  if (id === "register") {
    tags.push(cfg.headless === false ? "有头窗口" : "无头");
    if (cfg.low_traffic_api) tags.push("低流量混合");
    if (cfg.block_chatgpt_frontend !== false) tags.push("拦截冗余前端");
    if (cfg.auto_register_mfa) tags.push("注册后自开2FA");
    if (String(cfg.signup_promo_campaign || "").trim()) {
      tags.push(`活动:${String(cfg.signup_promo_campaign).trim()}`);
    }
  } else if (id === "protocol_login") {
    tags.push(cfg.allow_cookie_refresh === false ? "强制完整重登" : "优先Cookie静默换新");
  } else if (id === "rt_refresh") {
    tags.push(cfg.only_if_expired ? "仅AT过期时刷" : "强制RT换新AT");
    tags.push("自动保存新RT");
  } else if (id === "protocol_mfa") {
    tags.push(cfg.force ? "强制检查" : "已有密钥跳过");
    if (cfg.refresh_session_after_enable !== false) tags.push("开完自动刷Session");
  } else if (id === "rotate_mfa") {
    tags.push("原子替换旧密钥");
    if (cfg.refresh_session_after_enable !== false) tags.push("换完自动刷Session");
  } else if (id === "password_update") {
    const customPw = String(cfg.new_password || "").trim();
    if (customPw) {
      tags.push("指定新密码");
    } else if (cfg.auto_generate !== false) {
      tags.push("自动随机16位强密码");
    } else {
      tags.push("待填写新密码");
    }
    tags.push(cfg.headless === false ? "有头窗口" : "无头");
    if (cfg.enable_mfa) tags.push("顺带开2FA");
  } else if (id === "phone_verify") {
    const c = Number(cfg.country || 0);
    tags.push(c > 0 ? `国家ID:${c}` : "自动最低价国家");
    tags.push(`最多换号 ${Number(cfg.max_attempts || 5)} 次`);
  } else if (id === "logout_devices") {
    if (cfg.mode === "all") {
      tags.push("踢出全部设备");
      if (cfg.relogin_after !== false) tags.push("踢后自动重登");
    } else {
      tags.push("仅踢其他设备(保活当前)");
    }
  } else if (id === "liveness") {
    if (cfg.auto_relogin) tags.push("过期自动重登");
    if (cfg.detect_plan !== false) tags.push("识别Plus/Team");
    if (cfg.auto_delete_deactivated !== false) tags.push("封禁自动删");
  } else if (id === "iq_check") {
    if (cfg.auto_relogin !== false) tags.push("过期自动重登");
    if (cfg.check_models !== false) tags.push("附查模型列表");
    if (cfg.auto_delete_deactivated !== false) tags.push("封禁自动删");
  } else if (id === "quota_check") {
    if (cfg.auto_relogin !== false) tags.push("过期自动重登");
    tags.push("5h / 周剩余额度");
  } else if (id === "promo_check") {
    const presetCoupons = Array.isArray(cfg.coupons) ? cfg.coupons.map(String) : DEFAULT_PROMO_COUPONS;
    const customCoupons = parsePromoCouponsInput(String(cfg.custom_coupons || ""));
    const all = Array.from(new Set([...presetCoupons, ...customCoupons]));
    if (all.length <= 3) {
      tags.push(all.map((c) => formatPromoCouponBadge(c).label).join(" + ") || "默认活动");
    } else {
      tags.push(`${all.slice(0, 2).map((c) => formatPromoCouponBadge(c).label).join(" + ")} +${all.length - 2}项`);
    }
    if (cfg.include_v4 !== false) tags.push("含v4扫描");
    if (cfg.only_unchecked) tags.push("仅未检");
    else if (Number(cfg.skip_if_checked_within_hours || 0) > 0) {
      tags.push(`跳过${Number(cfg.skip_if_checked_within_hours)}h内已检`);
    }
    if (cfg.auto_relogin !== false) tags.push("过期重登");
  } else if (id === "rt_auth") {
    tags.push(cfg.use_browser ? "强制浏览器" : "优先纯 HTTP");
    if (cfg.auto_relogin !== false) tags.push("过期自动重登");
    if (cfg.allow_browser_fallback !== false && !cfg.use_browser) tags.push("失败兜底浏览器");
  } else if (id === "set_group") {
    tags.push(`目标分组:${String(cfg.group || "未设置")}`);
  }
  return tags;
}

export function PipelineNodeInspector({
  step,
  heroSmsReady,
  heroCountries,
  heroBalance,
  heroDefaultCountry,
  loadingHeroCountries,
  onRefreshHeroCountries,
  onUpdateConfig,
}: PipelineNodeInspectorProps) {
  const cfg = step.config || {};
  const set = onUpdateConfig;

  switch (step.id) {
    case "register":
      return (
        <div className="grid grid-cols-2 gap-2.5 text-xs">
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.headless !== false}
              onChange={(e) => set({ headless: e.target.checked })}
              className="rounded border-slate-300"
            />
            无头浏览器 (Headless)
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(cfg.low_traffic_api)}
              onChange={(e) => set({ low_traffic_api: e.target.checked })}
              className="rounded border-slate-300"
            />
            低流量半协议混合
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.block_chatgpt_frontend !== false}
              onChange={(e) => set({ block_chatgpt_frontend: e.target.checked })}
              className="rounded border-slate-300"
            />
            拦截冗余前端省流
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(cfg.auto_register_mfa)}
              onChange={(e) => set({ auto_register_mfa: e.target.checked })}
              className="rounded border-slate-300"
            />
            注册内自带开 2FA
          </label>
          <label className="col-span-2 flex items-center gap-2 text-slate-600">
            <span className="shrink-0">活动 ID（可选）：</span>
            <input
              value={String(cfg.signup_promo_campaign || "")}
              onChange={(e) => set({ signup_promo_campaign: e.target.value })}
              placeholder="留空极速直进（如 plus-1-month-free）"
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-[11px] outline-none focus:border-indigo-500"
            />
          </label>
        </div>
      );

    case "protocol_login":
      return (
        <div className="space-y-1.5 text-xs">
          <label className="flex items-center gap-2 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.allow_cookie_refresh !== false}
              onChange={(e) => set({ allow_cookie_refresh: e.target.checked })}
              className="rounded border-slate-300"
            />
            优先复用历史 Cookie 静默换新（取消勾选则强制走完整密码/2FA/邮箱重登）
          </label>
        </div>
      );

    case "rt_refresh":
      return (
        <div className="space-y-1.5 text-xs text-slate-700">
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(cfg.only_if_expired)}
              onChange={(e) => set({ only_if_expired: e.target.checked })}
              className="rounded border-slate-300"
            />
            仅在 Access Token 缺失或已过期时刷新（当前 AT 仍有效则跳过，避免无谓轮转 RT）
          </label>
          <p className="text-[11px] text-amber-600">
            说明：刷新成功后会自动覆盖保存轮转后的新 RT；如果 RT 同步导给了外部号池请勿同时刷新。
          </p>
        </div>
      );

    case "protocol_mfa":
      return (
        <div className="flex flex-wrap gap-4 text-xs">
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(cfg.force)}
              onChange={(e) => set({ force: e.target.checked })}
              className="rounded border-slate-300"
            />
            忽略本地密钥记录强制检查服务端
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.refresh_session_after_enable !== false}
              onChange={(e) => set({ refresh_session_after_enable: e.target.checked })}
              className="rounded border-slate-300"
            />
            开通后自动重登刷新带 MFA 的 Session
          </label>
        </div>
      );

    case "rotate_mfa":
      return (
        <div className="space-y-1.5 text-xs">
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.refresh_session_after_enable !== false}
              onChange={(e) => set({ refresh_session_after_enable: e.target.checked })}
              className="rounded border-slate-300"
            />
            换绑成功后自动使用新 2FA 密钥重登刷新 Session（推荐开启）
          </label>
          <p className="text-[11px] text-slate-500">
            说明：会向 OpenAI 重新签发全新 32 位 TOTP 密钥并原子覆盖旧因子，旧密钥立即作废（403）。
          </p>
        </div>
      );

    case "password_update": {
      const autoGenerate = cfg.auto_generate !== false;
      const newPassword = String(cfg.new_password || "");
      return (
        <div className="space-y-2 text-xs">
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={autoGenerate}
                onChange={(e) => set({ auto_generate: e.target.checked })}
                className="rounded border-slate-300"
              />
              留空自动随机生成 16 位强密码
            </label>
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={cfg.headless !== false}
                onChange={(e) => set({ headless: e.target.checked })}
                className="rounded border-slate-300"
              />
              无头浏览器 (Headless)
            </label>
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(cfg.enable_mfa)}
                onChange={(e) => set({ enable_mfa: e.target.checked })}
                className="rounded border-slate-300"
              />
              改密后顺带检查/开通 2FA
            </label>
          </div>
          <label className="flex items-center gap-2 text-slate-600">
            <span className="shrink-0">指定新密码（可选）：</span>
            <input
              type="text"
              value={newPassword}
              onChange={(e) => set({ new_password: e.target.value })}
              placeholder={
                autoGenerate
                  ? "留空自动随机生成 16 位强密码（也可填 ≥12 位统一密码）"
                  : "请输入至少 12 位新密码"
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-mono text-[11px] outline-none focus:border-indigo-500"
            />
          </label>
          <p className={`text-[11px] ${!newPassword.trim() && !autoGenerate ? "text-amber-600" : "text-slate-500"}`}>
            {newPassword.trim()
              ? "已填写自定义密码，执行时将使用该密码更新并自动落库保存。"
              : autoGenerate
                ? "留空自动随机生成 16 位强密码（含大小写字母、数字与特殊符号），一账号一密并自动写入本地数据库。"
                : "已关闭自动随机生成，请填写至少 12 位新密码，否则改密步骤会校验失败。"}
          </p>
        </div>
      );
    }

    case "phone_verify": {
      const selectedCountry = Math.max(0, Math.floor(Number(cfg.country || 0)));
      const inStockList = heroCountries.filter((c) => c.in_stock && c.price !== null);
      const selectedMeta = heroCountries.find((c) => c.id === selectedCountry);
      const defaultMeta = heroCountries.find((c) => c.id === heroDefaultCountry);
      const defaultLabel =
        heroDefaultCountry > 0
          ? `跟随设置页默认国家 (${defaultMeta ? `${defaultMeta.name} #${defaultMeta.id}` : `#${heroDefaultCountry}`})`
          : "跟随设置页默认国家（自动最低价）";
      return (
        <div className="space-y-2 text-xs">
          <div className="flex flex-wrap items-center gap-2.5">
            <label className="flex items-center gap-1.5 text-slate-700">
              接码国家
              <select
                value={selectedCountry}
                onChange={(e) => set({ country: Math.max(0, Number(e.target.value) || 0) })}
                className="max-w-[280px] rounded border border-slate-200 bg-white px-2 py-1 text-xs outline-none focus:border-indigo-500"
              >
                <option value={0}>0 · {defaultLabel}</option>
                {selectedCountry > 0 && !inStockList.some((c) => c.id === selectedCountry) && (
                  <option value={selectedCountry}>
                    {selectedMeta
                      ? `${selectedMeta.name} (#${selectedMeta.id}) · 暂无库存`
                      : `指定国家 #${selectedCountry}`}
                  </option>
                )}
                {inStockList.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name} (#{c.id}) · {fmtUsd(c.price as number)} · 库存 {c.count.toLocaleString()}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              disabled={!heroSmsReady || loadingHeroCountries}
              onClick={onRefreshHeroCountries}
              title="刷新 HeroSMS 余额与实时国家价格"
              className="inline-flex items-center gap-1 rounded border border-sky-200 bg-sky-50 px-2 py-1 text-[11px] font-medium text-sky-700 hover:bg-sky-100 disabled:opacity-40"
            >
              <RefreshCw className={`h-3 w-3 ${loadingHeroCountries ? "animate-spin" : ""}`} />
              {loadingHeroCountries ? "拉取中" : "刷新报价"}
            </button>
            <label className="flex items-center gap-1 text-slate-700">
              最多换号
              <input
                type="number"
                min={1}
                max={10}
                value={Number(cfg.max_attempts || 5)}
                onChange={(e) => set({ max_attempts: Math.max(1, Math.min(10, Number(e.target.value) || 5)) })}
                className="w-12 rounded border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-xs"
              />
              次
            </label>
            <label className="flex items-center gap-1 text-slate-700">
              超时
              <input
                type="number"
                min={20}
                max={240}
                value={Number(cfg.sms_timeout || 90)}
                onChange={(e) => set({ sms_timeout: Math.max(20, Math.min(240, Number(e.target.value) || 90)) })}
                className="w-14 rounded border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-xs"
              />
              秒
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span
              className={`rounded-full px-2 py-0.5 font-medium ${
                heroSmsReady ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-700"
              }`}
            >
              {heroSmsReady
                ? heroBalance !== null
                  ? `HeroSMS 余额 $${heroBalance.toFixed(2)}`
                  : "HeroSMS API Key 已配置"
                : "未配置 HeroSMS API Key（需先到设置页填写）"}
            </span>
            <span className="text-slate-500">已验证过的账号会自动跳过，不扣接码费；指定国家时默认按该国最低价档位拿号。</span>
          </div>
        </div>
      );
    }

    case "logout_devices":
      return (
        <div className="space-y-2 text-xs">
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="radio"
                name={`logout_mode_${step.uid}`}
                checked={(cfg.mode || "others") === "others"}
                onChange={() => set({ mode: "others" })}
              />
              仅踢出其他设备（保留当前会话，顺带撤销远程信任设备）
            </label>
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="radio"
                name={`logout_mode_${step.uid}`}
                checked={cfg.mode === "all"}
                onChange={() => set({ mode: "all" })}
              />
              踢出全部设备（调用 logout_all 注销全部会话）
            </label>
          </div>
          {cfg.mode === "all" && (
            <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={cfg.relogin_after !== false}
                onChange={(e) => set({ relogin_after: e.target.checked })}
                className="rounded border-slate-300"
              />
              踢出全部后立即自动协议重登，刷新一份全新干净 Session
            </label>
          )}
        </div>
      );

    case "liveness":
      return (
        <div className="flex flex-wrap gap-4 text-xs">
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(cfg.auto_relogin)}
              onChange={(e) => set({ auto_relogin: e.target.checked })}
              className="rounded border-slate-300"
            />
            Session 失效时自动协议重登
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.detect_plan !== false}
              onChange={(e) => set({ detect_plan: e.target.checked })}
              className="rounded border-slate-300"
            />
            顺带识别 Plus / Team 套餐
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.auto_delete_deactivated !== false}
              onChange={(e) => set({ auto_delete_deactivated: e.target.checked })}
              className="rounded border-slate-300"
            />
            封禁号自动删除
          </label>
        </div>
      );

    case "iq_check":
      return (
        <div className="flex flex-wrap gap-4 text-xs">
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.auto_relogin !== false}
              onChange={(e) => set({ auto_relogin: e.target.checked })}
              className="rounded border-slate-300"
            />
            AT 过期自动重登（有 RT 优先走 RT 换新）
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.check_models !== false}
              onChange={(e) => set({ check_models: e.target.checked })}
              className="rounded border-slate-300"
            />
            附查可用模型列表
          </label>
          <label className="flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.auto_delete_deactivated !== false}
              onChange={(e) => set({ auto_delete_deactivated: e.target.checked })}
              className="rounded border-slate-300"
            />
            封禁号自动删除
          </label>
        </div>
      );

    case "promo_check": {
      const coupons = Array.isArray(cfg.coupons) ? cfg.coupons.map(String) : [...DEFAULT_PROMO_COUPONS];
      const customRaw = String(cfg.custom_coupons || "");
      const parsedCustom = parsePromoCouponsInput(customRaw);
      const toggleCoupon = (cid: string) => {
        const next = coupons.includes(cid) ? coupons.filter((x) => x !== cid) : [...coupons, cid];
        if (next.length > 0 || parsedCustom.length > 0) set({ coupons: next });
      };
      return (
        <div className="space-y-2.5 text-xs">
          <div className="flex flex-wrap gap-2">
            {PRESET_PROMO_COUPONS.map((preset) => {
              const checked = coupons.includes(preset.id);
              return (
                <label
                  key={preset.id}
                  title={preset.desc}
                  className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 cursor-pointer transition ${
                    checked
                      ? "border-indigo-300 bg-indigo-50/70 text-indigo-800"
                      : "border-slate-200 bg-white text-slate-600 hover:border-slate-300"
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleCoupon(preset.id)}
                    className="rounded border-slate-300"
                  />
                  <span className="font-medium">{preset.label}</span>
                  <span className="font-mono text-[10px] opacity-70">{preset.id}</span>
                </label>
              );
            })}
          </div>
          <label className="block space-y-1 text-slate-600">
            <span>自定义活动 ID 或 ChatGPT /p/ 兑换链接（可选，空格或逗号分隔）：</span>
            <input
              value={customRaw}
              onChange={(e) => set({ custom_coupons: e.target.value })}
              placeholder="例如 https://chatgpt.com/p/WTHH7YCT5WGTRD6H 或自定义活动 ID"
              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px] outline-none focus:border-indigo-500"
            />
            {parsedCustom.length > 0 && (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {parsedCustom.map((cid) => (
                  <span
                    key={cid}
                    className="inline-flex items-center rounded-full bg-amber-50 px-2 py-0.5 font-mono text-[10px] text-amber-800 ring-1 ring-amber-200"
                  >
                    已识别: {cid}
                  </span>
                ))}
              </div>
            )}
          </label>
          <div className="flex flex-wrap items-center gap-4 text-slate-700">
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={cfg.include_v4 !== false}
                onChange={(e) => set({ include_v4: e.target.checked })}
                className="rounded border-slate-300"
              />
              同步扫描 v4 活动列表
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={cfg.auto_relogin !== false}
                onChange={(e) => set({ auto_relogin: e.target.checked })}
                className="rounded border-slate-300"
              />
              AT 过期自动重登
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(cfg.only_unchecked)}
                onChange={(e) => set({ only_unchecked: e.target.checked })}
                className="rounded border-slate-300"
              />
              仅测未检测账号
            </label>
            <label className="inline-flex items-center gap-1.5 text-slate-600">
              跳过近期已检(小时)
              <input
                type="number"
                min={0}
                max={720}
                value={Number(cfg.skip_if_checked_within_hours || 0)}
                onChange={(e) =>
                  set({ skip_if_checked_within_hours: Math.max(0, Number(e.target.value) || 0) })
                }
                className="w-16 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-center font-mono text-[11px]"
              />
            </label>
          </div>
        </div>
      );
    }

    case "rt_auth":
      return (
        <div className="flex flex-wrap items-center gap-4 text-xs text-slate-700">
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.auto_relogin !== false}
              onChange={(e) => set({ auto_relogin: e.target.checked })}
              className="rounded border-slate-300"
            />
            登录态过期自动协议重登
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.allow_browser_fallback !== false}
              onChange={(e) => set({ allow_browser_fallback: e.target.checked })}
              className="rounded border-slate-300"
            />
            遇风控自动回退浏览器
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={cfg.headless !== false}
              onChange={(e) => set({ headless: e.target.checked })}
              className="rounded border-slate-300"
            />
            浏览器兜底使用无头模式
          </label>
        </div>
      );

    case "set_group":
      return (
        <label className="flex items-center gap-2 text-xs text-slate-700">
          <span className="shrink-0">目标分组名称：</span>
          <input
            value={String(cfg.group || "")}
            onChange={(e) => set({ group: e.target.value })}
            placeholder="例如 已养号 / 已换绑 / Plus可用"
            className="w-56 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-indigo-500"
          />
        </label>
      );

    default:
      return <p className="text-[11px] text-slate-500">该节点无额外参数，开关启用即按默认策略执行。</p>;
  }
}
