import { useState } from "react";
import { CheckCircle2, Clock, Globe, RefreshCw, Search, Sparkles, Tag } from "lucide-react";
import { api } from "../../api/client";
import type { AccountDetail, PromoItemDetail } from "../../types";
import {
  PRESET_PROMO_COUPONS,
  formatPromoCouponBadge,
  formatPromoItemStatus,
  parsePromoCouponsInput,
  summarizePromoDisplay,
} from "../../utils/promo";

interface Props {
  detail: AccountDetail;
  onPromoUpdated: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function AccountPromoCard({ detail, onPromoUpdated, onToast }: Props) {
  const [probeInput, setProbeInput] = useState("");
  const [probing, setProbing] = useState(false);
  const [probingAll, setProbingAll] = useState(false);
  const [autoRelogin, setAutoRelogin] = useState(false);

  const summary = summarizePromoDisplay(detail);
  const parsedInput = parsePromoCouponsInput(probeInput);
  const detailsMap = (detail.promo_details || {}) as Record<string, PromoItemDetail>;
  const detailEntries = Object.values(detailsMap);
  const v4Details = detail.v4_campaign_details || [];
  const appliedDiscounts = detail.promo_applied_discounts || [];
  const trialInfo = detail.promo_entitlement_trial || null;

  const runProbe = async (coupons: string[], merge: boolean, mode: "custom" | "all") => {
    if (coupons.length === 0) return;
    if (mode === "all") setProbingAll(true);
    else setProbing(true);
    try {
      const res = await api.probeAccountPromo(detail.email, {
        coupons,
        includeV4: true,
        autoRelogin,
        mergePromos: merge,
        saveResult: true,
      });
      const hitList = res.checked_coupons.filter((c) =>
        res.eligible_coupons.some((e) => e.toLowerCase() === c.toLowerCase()),
      );
      if (hitList.length > 0) {
        onToast(`校验通过：可用 ${hitList.join(", ")}`);
      } else if (res.redeemed_coupons.length > 0) {
        onToast(`已校验：检测到曾兑换过 (${res.redeemed_coupons.join(", ")})`);
      } else if (res.offline_coupons.length > 0) {
        onToast(`已校验：活动已下线 (${res.offline_coupons.join(", ")})`);
      } else {
        onToast(`校验完成（共 ${res.checked_coupons.length} 项）：暂无可用资格`);
      }
      if (mode === "custom") setProbeInput("");
      onPromoUpdated();
    } catch (err) {
      onToast(String(err), "err");
    } finally {
      setProbing(false);
      setProbingAll(false);
    }
  };

  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 text-xs space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-semibold text-slate-900">
          <Sparkles className="h-3.5 w-3.5 text-amber-500" />
          优惠资格明细与即时验码
        </div>
        <div className="flex items-center gap-2 text-[11px] text-slate-500">
          {detail.promo_country && (
            <span className="inline-flex items-center gap-0.5 rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-600 ring-1 ring-slate-200">
              <Globe className="h-2.5 w-2.5" /> {detail.promo_country}
            </span>
          )}
          {detail.promo_checked_at && (
            <span className="inline-flex items-center gap-0.5 font-mono text-[10px] text-slate-400">
              <Clock className="h-2.5 w-2.5" /> {detail.promo_checked_at.replace("T", " ").slice(5, 16)}
            </span>
          )}
          <button
            type="button"
            disabled={probing || probingAll}
            onClick={() =>
              void runProbe(
                PRESET_PROMO_COUPONS.map((p) => p.id),
                false,
                "all",
              )
            }
            title="立即检测全部 5 个官方预设活动与 v4 活动列表"
            className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-40"
          >
            <RefreshCw className={`h-3 w-3 ${probingAll ? "animate-spin" : ""}`} />
            {probingAll ? "检测中…" : "全套复检"}
          </button>
        </div>
      </div>

      {/* Summary Badges */}
      <div className="flex flex-wrap items-center gap-1.5">
        {summary.kind === "eligible" ? (
          summary.badges.map((b) => (
            <span
              key={b.id}
              title={b.id}
              className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${b.className}`}
            >
              <CheckCircle2 className="h-3 w-3" />
              {b.label}
              <span className="font-mono text-[10px] opacity-75">({b.id})</span>
            </span>
          ))
        ) : summary.kind !== "unchecked" ? (
          <span
            title={summary.tooltip}
            className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-medium ${summary.fallbackClassName}`}
          >
            {summary.fallbackLabel}
          </span>
        ) : (
          <span className="text-slate-400">尚未检测该账号的优惠资格，点击右上角「全套复检」或在下方输入活动码。</span>
        )}
      </div>

      {/* Instant Custom Code / /p/ Short Link Probe */}
      <div className="space-y-1.5 rounded-lg border border-slate-200 bg-white p-2.5">
        <div className="flex items-center justify-between text-[11px] text-slate-600">
          <span className="font-medium">单号即时验码（支持粘贴 <code className="font-mono text-amber-700">chatgpt.com/p/XXXX</code>，只读不消耗）</span>
          <label className="inline-flex items-center gap-1 text-[10.5px] text-slate-500 cursor-pointer">
            <input
              type="checkbox"
              checked={autoRelogin}
              onChange={(e) => setAutoRelogin(e.target.checked)}
              className="rounded border-slate-300"
            />
            过期自动重登
          </label>
        </div>
        <div className="flex items-center gap-1.5">
          <input
            value={probeInput}
            onChange={(e) => setProbeInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && parsedInput.length > 0 && !probing && !probingAll) {
                void runProbe(parsedInput, true, "custom");
              }
            }}
            placeholder="粘贴 https://chatgpt.com/p/WTHH7YCT5WGTRD6H 或活动 ID"
            className="flex-1 rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-1.5 font-mono text-[11px] text-slate-800 outline-none focus:border-indigo-500 focus:bg-white"
          />
          <button
            type="button"
            disabled={parsedInput.length === 0 || probing || probingAll}
            onClick={() => void runProbe(parsedInput, true, "custom")}
            className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-amber-600 px-3 py-1.5 text-[11px] font-medium text-white hover:bg-amber-700 disabled:opacity-40"
          >
            <Search className="h-3 w-3" />
            {probing ? "校验中…" : "立即验码"}
          </button>
        </div>
        {parsedInput.length > 0 && (
          <div className="flex flex-wrap gap-1 pt-0.5">
            {parsedInput.map((cid) => (
              <span
                key={cid}
                className="inline-flex items-center rounded-full bg-amber-50 px-2 py-0.5 font-mono text-[10px] text-amber-800 ring-1 ring-amber-200"
              >
                待验码: {cid}
              </span>
            ))}
          </div>
        )}
      </div>

      {/* Per-Coupon Check Matrix */}
      {detailEntries.length > 0 && (
        <div className="space-y-1">
          <div className="text-[11px] font-medium text-slate-600">已检测活动明细 ({detailEntries.length})</div>
          <div className="divide-y divide-slate-200/70 overflow-hidden rounded-lg border border-slate-200 bg-white">
            {detailEntries.map((item) => {
              const badge = formatPromoCouponBadge(item.campaign_id);
              const st = formatPromoItemStatus(item);
              const metaParts = [
                item.detail || "",
                item.redeemed_at ? `兑换于 ${item.redeemed_at.replace("T", " ").slice(0, 16)}` : "",
                item.reason || "",
                item.error && item.error !== "non_free_account" ? item.error : "",
              ].filter(Boolean);
              return (
                <div
                  key={item.campaign_id}
                  className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-[11px]"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className="font-medium text-slate-800">{badge.label}</span>
                      <span className="truncate font-mono text-[10px] text-slate-400">{item.campaign_id}</span>
                    </div>
                    {metaParts.length > 0 && (
                      <div className="truncate text-[10px] text-slate-500" title={metaParts.join(" · ")}>
                        {metaParts.join(" · ")}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {item.checked_at && (
                      <span className="hidden sm:inline font-mono text-[10px] text-slate-400">
                        {item.checked_at.replace("T", " ").slice(5, 16)}
                      </span>
                    )}
                    <span className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${st.className}`}>
                      {st.label}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* v4 Campaign Details / Entitlement Trial / Applied Discounts */}
      {(v4Details.length > 0 || trialInfo || appliedDiscounts.length > 0) && (
        <div className="space-y-1.5 border-t border-slate-200/80 pt-2 text-[11px]">
          {v4Details.length > 0 && (
            <div className="space-y-1">
              <div className="inline-flex items-center gap-1 font-medium text-slate-600">
                <Tag className="h-3 w-3 text-indigo-500" /> v4 服务端下发活动详情
              </div>
              <div className="flex flex-wrap gap-1.5">
                {v4Details.map((d) => {
                  const pct = d.percent_off ?? d.discount_percent;
                  const meta = [
                    d.family ? `族:${d.family}` : "",
                    pct ? `${pct}% OFF` : "",
                    d.duration_months ? `${d.duration_months}个月` : d.duration_days ? `${d.duration_days}天` : "",
                    d.expires_at ? `截止:${String(d.expires_at).slice(0, 10)}` : "",
                  ]
                    .filter(Boolean)
                    .join(" · ");
                  return (
                    <span
                      key={d.id}
                      title={d.description || d.title || d.id}
                      className="rounded-lg border border-indigo-200/80 bg-indigo-50/70 px-2 py-0.5 font-mono text-[10.5px] text-indigo-800"
                    >
                      {d.id}
                      {meta ? <span className="ml-1 font-sans text-indigo-600">({meta})</span> : null}
                    </span>
                  );
                })}
              </div>
            </div>
          )}
          {trialInfo && (trialInfo.id || trialInfo.type) && (
            <div className="text-emerald-700">
              账号试用标记：<span className="font-mono">{trialInfo.id || trialInfo.type}</span>
              {trialInfo.expires_at ? `（至 ${trialInfo.expires_at.slice(0, 10)}）` : ""}
            </div>
          )}
          {appliedDiscounts.length > 0 && (
            <div className="text-amber-700">
              历史已生效折扣：
              {appliedDiscounts.map((ad) => (
                <span key={ad.promo_campaign_id} className="ml-1 font-mono">
                  {ad.promo_campaign_id}
                  {ad.ends_at ? `(止${ad.ends_at.slice(0, 10)})` : ""}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
