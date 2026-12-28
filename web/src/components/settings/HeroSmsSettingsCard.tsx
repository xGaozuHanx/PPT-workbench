import { useMemo, useState } from "react";
import { RefreshCw, Search, ShieldCheck, Smartphone, Wallet } from "lucide-react";
import type { HeroSmsCountryQuote, HeroSmsStatusResponse } from "../../types";
import { isMaskedSecret } from "../../utils/heroSmsCache";

interface Props {
  values: Record<string, unknown>;
  loaded?: boolean;
  dirty?: boolean;
  heroKeySet?: boolean;
  saving: boolean;
  heroStatus: HeroSmsStatusResponse | null;
  heroLoading: boolean;
  heroError: string;
  onSetField: (key: string, value: unknown) => void;
  onFetchStatus: () => void;
  onSave: () => void;
}

const fmtUsd = (p: number) => `$${Number(p.toFixed(4))}`;

export function HeroSmsSettingsCard({
  values,
  loaded = true,
  dirty = true,
  heroKeySet = false,
  saving,
  heroStatus,
  heroLoading,
  heroError,
  onSetField,
  onFetchStatus,
  onSave,
}: Props) {
  const [heroCountrySearch, setHeroCountrySearch] = useState("");
  const rawApiKey = String(values.hero_sms_api_key || "");
  const keyIsMasked = isMaskedSecret(rawApiKey);
  const canFetch = Boolean(heroKeySet || rawApiKey.trim());

  const selectedHeroCountry = Math.max(0, Math.floor(Number(values.hero_sms_default_country || 0)));
  const heroMaxPriceNum = useMemo(() => {
    const n = Number(values.hero_sms_max_price);
    return Number.isFinite(n) && n > 0 ? n : 0;
  }, [values.hero_sms_max_price]);

  const heroCountries: HeroSmsCountryQuote[] = heroStatus?.countries || [];
  const selectedHeroCountryInfo = useMemo(
    () => heroCountries.find((c) => c.id === selectedHeroCountry) || null,
    [heroCountries, selectedHeroCountry],
  );

  const filteredHeroCountries = useMemo(() => {
    const q = heroCountrySearch.trim().toLowerCase();
    if (!q) return heroCountries;
    return heroCountries.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        c.chn.toLowerCase().includes(q) ||
        c.eng.toLowerCase().includes(q) ||
        String(c.id) === q ||
        `#${c.id}`.includes(q),
    );
  }, [heroCountries, heroCountrySearch]);

  const topCheapHeroCountries = useMemo(() => {
    const inStock = heroCountries.filter((c) => c.in_stock && c.price !== null);
    if (heroMaxPriceNum > 0) {
      const within = inStock.filter((c) => (c.price as number) <= heroMaxPriceNum);
      if (within.length >= 6) return within.slice(0, 6);
      const rest = inStock.filter((c) => (c.price as number) > heroMaxPriceNum);
      return [...within, ...rest].slice(0, 6);
    }
    return inStock.slice(0, 6);
  }, [heroCountries, heroMaxPriceNum]);

  const formatCountryOptionLabel = (c: HeroSmsCountryQuote) => {
    const engTail = c.eng && c.eng !== c.name ? ` (${c.eng})` : "";
    if (c.in_stock && c.price !== null) {
      const capTag = heroMaxPriceNum > 0 && c.price > heroMaxPriceNum ? " [超上限]" : "";
      return `${c.name}${engTail} (#${c.id}) · ${fmtUsd(c.price)} · 库存 ${c.count.toLocaleString()}${capTag}`;
    }
    return `${c.name}${engTail} (#${c.id}) · 暂无库存`;
  };

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-4 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
            <Smartphone className="h-4 w-4 text-sky-600" /> HeroSMS 手机接码配置
          </div>
          {heroStatus && (
            <span
              title={`账户余额 $${heroStatus.balance} ${heroStatus.currency} · OpenAI (dr) 有库存 ${heroStatus.in_stock_countries}/${heroStatus.total_countries} 国`}
              className="inline-flex items-center gap-1 rounded-full bg-emerald-50 border border-emerald-200 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700"
            >
              <Wallet className="h-3 w-3" />
              余额 ${heroStatus.balance.toFixed(2)}
            </span>
          )}
          {heroError && (
            <span
              title={heroError}
              className="inline-flex max-w-[260px] truncate items-center rounded-full bg-rose-50 border border-rose-200 px-2.5 py-0.5 text-[11px] font-medium text-rose-700"
            >
              {heroError}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={heroLoading || !canFetch}
            onClick={onFetchStatus}
            className="inline-flex items-center gap-1 rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700 hover:bg-sky-100 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${heroLoading ? "animate-spin" : ""}`} />
            {heroLoading ? "拉取中…" : "拉取余额与国家"}
          </button>
          <button
            type="button"
            disabled={!loaded || saving || !dirty}
            onClick={onSave}
            className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-45"
          >
            保存
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <div className="mb-1 flex items-center justify-between gap-2">
            <label className="font-medium text-slate-600">HeroSMS API Key</label>
            {heroKeySet && (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.2 text-[10px] font-medium text-emerald-700 ring-1 ring-emerald-200">
                <ShieldCheck className="h-2.5 w-2.5" />
                {keyIsMasked ? `已安全保存 (${rawApiKey})` : "已配置"}
              </span>
            )}
          </div>
          <input
            type={keyIsMasked ? "text" : "password"}
            value={rawApiKey}
            onFocus={(e) => {
              if (isMaskedSecret(e.target.value)) {
                e.target.select();
              }
            }}
            onChange={(e) => onSetField("hero_sms_api_key", e.target.value)}
            placeholder={heroKeySet ? "保持掩码不变，或直接粘贴新 API Key 覆盖" : "输入 HeroSMS API Key"}
            className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
          />
          {heroKeySet && keyIsMasked && (
            <p className="mt-1 text-[10px] text-slate-400">
              后端已脱敏返回；不修改或保留掩码前缀 <code className="font-mono">••••</code> 时保存将自动保留原密钥。
            </p>
          )}
        </div>
        <div>
          <label className="mb-1 block font-medium text-slate-600">HeroSMS 接口地址</label>
          <input
            value={String(values.hero_sms_base_url || "")}
            onChange={(e) => onSetField("hero_sms_base_url", e.target.value)}
            placeholder="https://hero-sms.com/stubs/handler_api.php"
            className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
          />
        </div>
        <div>
          <label className="mb-1 block font-medium text-slate-600">接码最高单价上限 (USD)</label>
          <input
            value={String(values.hero_sms_max_price ?? "")}
            onChange={(e) => onSetField("hero_sms_max_price", e.target.value)}
            placeholder="例如 0.2（0 或留空为不限）"
            className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
          />
        </div>
        <div>
          <label className="mb-1 block font-medium text-slate-600">余额预警下限 (USD)</label>
          <input
            value={String(values.hero_sms_min_balance ?? "")}
            onChange={(e) => onSetField("hero_sms_min_balance", e.target.value)}
            placeholder="例如 1.0（低于此值自动中止拿号，0=不限）"
            className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono outline-none focus:border-indigo-500"
          />
        </div>
        <div className="sm:col-span-2 flex flex-wrap items-center gap-x-5 gap-y-1.5 pt-0.5">
          <label className="inline-flex items-center gap-2 text-slate-600 cursor-pointer">
            <input
              type="checkbox"
              checked={values.hero_sms_prefer_country_lowest_tier !== false}
              onChange={(e) => onSetField("hero_sms_prefer_country_lowest_tier", e.target.checked)}
              className="rounded border-slate-300"
            />
            指定国家时自动按该国最低价档位拿号（如巴西 $0.045）
          </label>
          <label className="inline-flex items-center gap-2 text-slate-600 cursor-pointer">
            <input
              type="checkbox"
              checked={Boolean(values.hero_sms_auto_lowest_price)}
              onChange={(e) => onSetField("hero_sms_auto_lowest_price", e.target.checked)}
              className="rounded border-slate-300"
            />
            任意国家模式全网自动选最低价
          </label>
        </div>
      </div>

      <div className="pt-2.5 border-t border-slate-100 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="font-medium text-slate-700">
            默认接码国家 <span className="font-normal text-slate-400">(OpenAI / dr)</span>
          </label>
          <div className="flex items-center gap-2">
            {heroStatus && (
              <span className="text-[11px] text-slate-400">
                有库存 {heroStatus.in_stock_countries} / 共 {heroStatus.total_countries} 国
              </span>
            )}
            {heroCountries.length > 0 && (
              <div className="relative">
                <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-400" />
                <input
                  value={heroCountrySearch}
                  onChange={(e) => setHeroCountrySearch(e.target.value)}
                  placeholder="搜索国家 / 英文 / ID"
                  className="w-40 rounded-md border border-slate-200 bg-slate-50 pl-6 pr-2 py-1 text-[11px] outline-none focus:border-sky-500 focus:bg-white"
                />
              </div>
            )}
          </div>
        </div>

        <select
          value={selectedHeroCountry}
          onChange={(e) => onSetField("hero_sms_default_country", Math.max(0, Number(e.target.value) || 0))}
          className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs outline-none focus:border-indigo-500"
        >
          <option value={0}>0 · 自动任意国家（不指定，按最低价选国）</option>
          {selectedHeroCountry > 0 && !filteredHeroCountries.some((c) => c.id === selectedHeroCountry) && (
            <option value={selectedHeroCountry}>
              {selectedHeroCountryInfo
                ? formatCountryOptionLabel(selectedHeroCountryInfo)
                : `已选国家 #${selectedHeroCountry}（点击「拉取余额与国家」加载实时报价）`}
            </option>
          )}
          {filteredHeroCountries.map((c) => (
            <option key={c.id} value={c.id}>
              {formatCountryOptionLabel(c)}
            </option>
          ))}
        </select>

        {topCheapHeroCountries.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] text-slate-400">快捷选择：</span>
            <button
              type="button"
              onClick={() => onSetField("hero_sms_default_country", 0)}
              className={`rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                selectedHeroCountry === 0
                  ? "border-sky-600 bg-sky-600 font-medium text-white"
                  : "border-slate-200 bg-slate-50 text-slate-600 hover:border-sky-300 hover:text-sky-700"
              }`}
            >
              任意国家
            </button>
            {topCheapHeroCountries.map((c) => {
              const active = selectedHeroCountry === c.id;
              const overCap = heroMaxPriceNum > 0 && c.price !== null && c.price > heroMaxPriceNum;
              return (
                <button
                  key={c.id}
                  type="button"
                  title={`#${c.id} ${c.name}${c.eng ? ` (${c.eng})` : ""} · 库存 ${c.count.toLocaleString()}`}
                  onClick={() => onSetField("hero_sms_default_country", c.id)}
                  className={`rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                    active
                      ? "border-sky-600 bg-sky-600 font-medium text-white"
                      : overCap
                        ? "border-amber-200 bg-amber-50 text-amber-800 hover:border-amber-400"
                        : "border-slate-200 bg-slate-50 text-slate-700 hover:border-sky-300 hover:text-sky-700"
                  }`}
                >
                  {c.name} {c.price !== null ? fmtUsd(c.price) : ""}
                </button>
              );
            })}
          </div>
        )}

        {selectedHeroCountry > 0 && selectedHeroCountryInfo && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500">
            <span>
              当前已选：
              <strong className="text-slate-700">
                {selectedHeroCountryInfo.name} (#{selectedHeroCountryInfo.id})
              </strong>
              {selectedHeroCountryInfo.in_stock && selectedHeroCountryInfo.price !== null
                ? ` · 实时最低 ${fmtUsd(selectedHeroCountryInfo.price)} · 库存 ${selectedHeroCountryInfo.count.toLocaleString()}`
                : " · 当前暂无 OpenAI 库存"}
            </span>
            {heroMaxPriceNum > 0 &&
              selectedHeroCountryInfo.price !== null &&
              selectedHeroCountryInfo.price > heroMaxPriceNum && (
                <span className="font-medium text-amber-600">
                  实时单价高于当前上限 {fmtUsd(heroMaxPriceNum)}，拿号可能跳过
                </span>
              )}
          </div>
        )}

        {selectedHeroCountry === 0 && !Boolean(values.hero_sms_auto_lowest_price) && (
          <p className="text-[11px] text-amber-600">
            提示：当前为「自动任意国家」且未勾选「自动优选最低价接码」，建议勾选自动优选或在上方指定具体国家。
          </p>
        )}

        {!heroStatus && !heroLoading && !heroError && (
          <p className="text-[11px] text-slate-400">
            点击右上角「拉取余额与国家」可实时获取账户余额与 OpenAI (dr) 各国单价/库存，选完后点「保存」生效。
          </p>
        )}

        {heroStatus?.warning && <p className="text-[11px] text-amber-600">{heroStatus.warning}</p>}
      </div>
    </div>
  );
}
