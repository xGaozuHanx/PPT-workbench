import { useEffect, useRef, useState, type MouseEvent } from "react";
import { Brain, ChevronDown, ChevronUp, Link2, ShieldCheck, Smartphone, Sparkles, Zap } from "lucide-react";
import type { AccountStats } from "../../types";
import type { AccountFilterState } from "../../hooks/useAccountsTable";

interface Props {
  stats?: AccountStats;
  filters: AccountFilterState;
  onSelectView: (next: {
    stage?: string;
    mfa?: string;
    phone?: string;
    iq?: string;
    promo?: string;
    accountType?: string;
  }) => void;
}

const HERO_COLLAPSED_KEY = "workbench_hero_collapsed_v1";

function useAnimatedNumber(target: number, durationMs = 450): number {
  const [display, setDisplay] = useState(target);
  const prevRef = useRef(target);

  useEffect(() => {
    const startVal = prevRef.current;
    if (startVal === target) return;
    let raf = 0;
    const startTime = performance.now();
    const tick = (now: number) => {
      const t = Math.min(1, (now - startTime) / durationMs);
      const eased = 1 - Math.pow(1 - t, 3);
      setDisplay(Math.round(startVal + (target - startVal) * eased));
      if (t < 1) {
        raf = window.requestAnimationFrame(tick);
      } else {
        prevRef.current = target;
      }
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [target, durationMs]);

  return display;
}

/** True CSS 3D multi-axis orbital core with glowing orbiting satellites */
function OrbitalTelemetryCore({
  sessionPct,
  tokenPct,
  mfaPct,
}: {
  sessionPct: number;
  tokenPct: number;
  mfaPct: number;
}) {
  return (
    <div
      className="relative flex h-[96px] w-[96px] shrink-0 items-center justify-center"
      style={{ perspective: "420px" }}
      title={`Session 覆盖 ${sessionPct}% · Token 有效 ${tokenPct}% · 2FA 覆盖 ${mfaPct}%`}
    >
      {/* Outer 3D Orbit Ring 1 */}
      <div className="orbit-ring-1 pointer-events-none absolute inset-0 rounded-full border-2 border-cyan-400/70 shadow-[0_0_16px_rgba(34,211,238,0.45)]">
        <span className="absolute -top-1 left-1/2 h-2.5 w-2.5 -translate-x-1/2 rounded-full bg-cyan-400 shadow-[0_0_12px_#22d3ee]" />
      </div>

      {/* Outer 3D Orbit Ring 2 */}
      <div className="orbit-ring-2 pointer-events-none absolute inset-1.5 rounded-full border-2 border-fuchsia-400/65 shadow-[0_0_16px_rgba(232,121,249,0.4)]">
        <span className="absolute -bottom-1 left-1/2 h-2.5 w-2.5 -translate-x-1/2 rounded-full bg-fuchsia-400 shadow-[0_0_12px_#e879f9]" />
      </div>

      {/* Central Holographic Core Orb */}
      <div className="animate-float-y relative flex h-14 w-14 flex-col items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 via-violet-600 to-cyan-500 text-white shadow-xl shadow-indigo-500/45 ring-2 ring-white/60 dark:ring-cyan-300/50">
        <span className="font-mono text-sm font-black leading-none tracking-tight">{sessionPct}%</span>
        <span className="mt-0.5 text-[8px] font-bold uppercase tracking-widest text-white/80">SESS</span>
      </div>
    </div>
  );
}

function RatioProgressBar({
  ratio,
  barClass,
  subLabel,
  secondaryRatio,
  secondaryBarClass,
}: {
  ratio: number;
  barClass: string;
  subLabel: string;
  secondaryRatio?: number;
  secondaryBarClass?: string;
}) {
  const clamped = Math.max(0, Math.min(100, ratio));
  const clampedSecondary = secondaryRatio ? Math.max(0, Math.min(100 - clamped, secondaryRatio)) : 0;
  return (
    <div className="space-y-1">
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-slate-200/80">
        {clamped > 0 && (
          <div
            className={`h-full transition-all duration-500 ${barClass}`}
            style={{ width: `${Math.max(4, clamped)}%` }}
          />
        )}
        {clampedSecondary > 0 && secondaryBarClass && (
          <div
            className={`h-full transition-all duration-500 ${secondaryBarClass}`}
            style={{ width: `${Math.max(4, clampedSecondary)}%` }}
          />
        )}
      </div>
      <div className="truncate font-mono text-[10px] text-slate-400">{subLabel}</div>
    </div>
  );
}

export function AccountKpiBar({ stats, filters, onSelectView }: Props) {
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(HERO_COLLAPSED_KEY) === "true";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    try {
      window.localStorage.setItem(HERO_COLLAPSED_KEY, collapsed ? "true" : "false");
    } catch {}
  }, [collapsed]);

  const { group, accountType, stage, mfa, phone, iq, promo, rt, timeRange, search } = filters;
  const noExtra = !group && !rt && !timeRange && !search;

  const total = Math.max(0, stats?.total ?? 0);
  const animTotal = useAnimatedNumber(total);
  const withSession = stats?.with_session ?? 0;
  const tokenValid = stats?.token_valid ?? 0;
  const withMfa = stats?.with_mfa ?? 0;
  const withPhone = stats?.with_phone ?? 0;
  const iqHigh = stats?.iq_high ?? 0;
  const iqDegraded = stats?.iq_degraded ?? 0;
  const trialEligible = stats?.trial_eligible ?? 0;
  const withLink = stats?.with_link ?? 0;
  const plusCount = stats?.plus_accounts ?? 0;
  const teamCount = stats?.team_accounts ?? 0;

  const pct = (n: number) => (total > 0 ? Math.min(100, Math.round((n / total) * 100)) : 0);

  const handleTiltMove = (e: MouseEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    const rect = el.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    el.style.setProperty("--mx", `${x}px`);
    el.style.setProperty("--my", `${y}px`);
    const rx = (y / rect.height - 0.5) * -9;
    const ry = (x / rect.width - 0.5) * 9;
    el.style.transform = `perspective(680px) rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg) translateY(-3px)`;
  };

  const handleTiltLeave = (e: MouseEvent<HTMLDivElement>) => {
    e.currentTarget.style.transform = "";
  };

  if (collapsed) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-white px-4 py-2 text-xs shadow-2xs">
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={() => onSelectView({})}
            className="font-mono font-bold text-indigo-700 hover:underline dark:text-cyan-300"
          >
            总账号 {total}
          </button>
          <span className="text-slate-300">|</span>
          <button onClick={() => onSelectView({ accountType: "plus" })} className="text-emerald-700 hover:underline">
            PLUS {plusCount}
          </button>
          <button onClick={() => onSelectView({ stage: "token_valid" })} className="text-emerald-700 hover:underline">
            Token有效 {tokenValid}
          </button>
          <button onClick={() => onSelectView({ mfa: "has_mfa" })} className="text-teal-700 hover:underline">
            2FA {withMfa}
          </button>
          <button onClick={() => onSelectView({ phone: "has_phone" })} className="text-sky-700 hover:underline">
            已接码 {withPhone}
          </button>
          <button onClick={() => onSelectView({ iq: "high" })} className="text-cyan-700 hover:underline dark:text-cyan-300">
            高智商 {iqHigh}
          </button>
          {iqDegraded > 0 && (
            <button onClick={() => onSelectView({ iq: "degraded" })} className="font-semibold text-rose-600 hover:underline">
              降智 {iqDegraded}
            </button>
          )}
        </div>
        <button
          type="button"
          onClick={() => setCollapsed(false)}
          className="inline-flex items-center gap-1 rounded-xl border border-indigo-200 bg-indigo-50/70 px-2.5 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
        >
          <ChevronDown className="h-3.5 w-3.5" /> 展开 3D 驾驶舱
        </button>
      </div>
    );
  }

  const metricCards = [
    {
      id: "token_valid",
      label: "Token 活跃",
      val: tokenValid,
      ratio: pct(tokenValid),
      icon: Zap,
      iconBg: "from-emerald-400 to-teal-500",
      barClass: "bg-gradient-to-r from-emerald-400 to-teal-500",
      tone: "text-emerald-700",
      subLabel: `有效 ${tokenValid} / 总计 ${total}`,
      active: noExtra && !accountType && stage === "token_valid" && !mfa && !phone && !iq && !promo,
      onClick: () => onSelectView({ stage: "token_valid" }),
    },
    {
      id: "with_mfa",
      label: "2FA 安全防护",
      val: withMfa,
      ratio: pct(withMfa),
      icon: ShieldCheck,
      iconBg: "from-teal-400 to-cyan-500",
      barClass: "bg-gradient-to-r from-teal-400 to-cyan-500",
      tone: "text-teal-700",
      subLabel: `已保护 ${withMfa} / 未开 ${Math.max(0, total - withMfa)}`,
      active: noExtra && !accountType && !stage && mfa === "has_mfa" && !phone && !iq && !promo,
      onClick: () => onSelectView({ mfa: "has_mfa" }),
    },
    {
      id: "iq_high",
      label: "高智商矩阵",
      val: iqHigh,
      ratio: pct(iqHigh),
      degraded: iqDegraded,
      secondaryRatio: pct(iqDegraded),
      secondaryBarClass: "bg-rose-500",
      icon: Brain,
      iconBg: "from-indigo-500 to-cyan-400",
      barClass: "bg-gradient-to-r from-indigo-500 to-cyan-400",
      tone: "text-indigo-700",
      subLabel: iqDegraded > 0 ? `高智商 ${iqHigh} · 降智 ${iqDegraded}` : `高智商 ${iqHigh} / 总计 ${total}`,
      active: noExtra && !accountType && !stage && !mfa && !phone && (iq === "high" || iq === "degraded") && !promo,
      onClick: () => onSelectView({ iq: "high" }),
    },
    {
      id: "eligible",
      label: "优惠与长链",
      val: trialEligible,
      ratio: pct(trialEligible),
      extraBadge: withLink > 0 ? `长链 ${withLink}` : undefined,
      icon: Sparkles,
      iconBg: "from-amber-400 to-pink-500",
      barClass: "bg-gradient-to-r from-amber-400 to-pink-500",
      tone: "text-amber-700",
      subLabel: withLink > 0 ? `优惠 ${trialEligible} · 已出链 ${withLink}` : `优惠 ${trialEligible} / 总计 ${total}`,
      active: noExtra && !accountType && !mfa && !phone && !iq && (promo === "eligible" || stage === "has_link"),
      onClick: () => onSelectView({ promo: "eligible" }),
    },
  ];

  return (
    <div className="border-beam-shell rounded-[26px]">
      <div className="hero-stage-surface relative rounded-[24px] p-4">
        <button
          type="button"
          onClick={() => setCollapsed(true)}
          title="收起 3D Hero 展示区以获取更多表格空间"
          className="absolute right-3.5 top-3 inline-flex items-center gap-1 rounded-full border border-slate-200/80 bg-white/75 px-2.5 py-0.5 text-[10px] font-medium text-slate-500 transition hover:border-indigo-300 hover:text-indigo-600"
        >
          <ChevronUp className="h-3 w-3" /> 收起
        </button>

        <div className="grid grid-cols-1 items-center gap-4 xl:grid-cols-12">
          {/* Left 5 cols: 3D Orbital Core + Hero Metric + Holographic Plan Pills */}
          <div className="xl:col-span-5 flex items-center gap-4">
            <OrbitalTelemetryCore
              sessionPct={pct(withSession)}
              tokenPct={pct(tokenValid)}
              mfaPct={pct(withMfa)}
            />

            <div className="min-w-0 flex-1">
              <div className="text-[10px] font-bold uppercase tracking-[0.18em] text-indigo-500 dark:text-cyan-300">
                SPATIAL ACCOUNT MATRIX
              </div>
              <div className="mt-1 flex items-baseline gap-2.5">
                <button
                  type="button"
                  onClick={() => onSelectView({})}
                  className="bg-gradient-to-r from-indigo-700 via-violet-600 to-cyan-600 bg-clip-text font-mono text-4xl font-black leading-none tracking-tight text-transparent transition hover:opacity-85 dark:from-white dark:via-cyan-200 dark:to-fuchsia-300"
                >
                  {animTotal}
                </button>
                <span className="text-xs font-medium text-slate-500">
                  个托管账号 · <span className="font-mono text-indigo-600 dark:text-cyan-300">Sess {withSession}</span>
                </span>
              </div>

              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => onSelectView({ accountType: "plus" })}
                  className={`badge-plus-holo inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-mono text-[10.5px] font-bold text-emerald-700 dark:text-emerald-200 transition hover:scale-105 ${
                    accountType === "plus" ? "ring-2 ring-emerald-400" : ""
                  }`}
                >
                  PLUS {plusCount}
                </button>
                <button
                  type="button"
                  onClick={() => onSelectView({ accountType: "team" })}
                  className={`badge-team-holo inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-mono text-[10.5px] font-bold text-violet-700 dark:text-violet-200 transition hover:scale-105 ${
                    accountType === "team" ? "ring-2 ring-violet-400" : ""
                  }`}
                >
                  TEAM {teamCount}
                </button>
                <button
                  type="button"
                  onClick={() => onSelectView({ phone: "has_phone" })}
                  className={`inline-flex items-center gap-1 rounded-full border border-sky-200 bg-sky-50 px-2.5 py-0.5 font-mono text-[10.5px] font-semibold text-sky-700 transition hover:scale-105 ${
                    phone === "has_phone" ? "ring-2 ring-sky-400" : ""
                  }`}
                >
                  <Smartphone className="h-3 w-3" /> 接码 {withPhone}
                </button>
                {iqDegraded > 0 && (
                  <button
                    type="button"
                    onClick={() => onSelectView({ iq: "degraded" })}
                    className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-mono text-[10.5px] font-bold transition hover:scale-105 ${
                      iq === "degraded"
                        ? "bg-rose-600 text-white shadow-sm shadow-rose-500/50"
                        : "bg-rose-50 text-rose-600 ring-1 ring-rose-300/80"
                    }`}
                  >
                    <span className="status-dot status-dot-rose animate-pulse" />
                    降智 {iqDegraded}
                  </button>
                )}
              </div>
            </div>
          </div>

          {/* Right 7 cols: 4 Large-Radius 3D-Tilt Spotlight Sparkline Cards */}
          <div className="xl:col-span-7 grid grid-cols-2 gap-2.5 sm:grid-cols-4 pt-1 xl:pt-0 xl:pr-12">
            {metricCards.map((card) => {
              const Icon = card.icon;
              return (
                <div
                  key={card.id}
                  role="button"
                  tabIndex={0}
                  onMouseMove={handleTiltMove}
                  onMouseLeave={handleTiltLeave}
                  onClick={card.onClick}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      card.onClick();
                    }
                  }}
                  className={`spotlight-card flex flex-col justify-between cursor-pointer rounded-[20px] border px-3.5 pt-3 pb-2 text-left select-none ${
                    card.active
                      ? "border-indigo-500 bg-white/95 ring-2 ring-indigo-500/25 shadow-lg shadow-indigo-500/15 dark:border-cyan-400/70"
                      : "border-slate-200 bg-white/80 hover:border-indigo-400/70"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span
                      className={`inline-flex h-7 w-7 items-center justify-center rounded-xl bg-gradient-to-br ${card.iconBg} text-white shadow-sm`}
                    >
                      <Icon className="h-3.5 w-3.5" />
                    </span>
                    <span className="rounded-full bg-slate-100/90 px-2 py-0.5 font-mono text-[10px] font-semibold text-slate-500">
                      {card.ratio}%
                    </span>
                  </div>

                  <div className="mt-2 flex items-baseline justify-between gap-1">
                    <div className="min-w-0">
                      <div className="truncate text-[11px] font-medium text-slate-500">{card.label}</div>
                      <div className={`font-mono text-2xl font-extrabold leading-tight tracking-tight ${card.tone}`}>
                        {card.val}
                      </div>
                    </div>
                    {card.extraBadge && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onSelectView({ stage: "has_link" });
                        }}
                        className="inline-flex shrink-0 items-center gap-0.5 whitespace-nowrap rounded-full bg-violet-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-violet-700 ring-1 ring-violet-200 hover:bg-violet-100"
                      >
                        <Link2 className="h-2.5 w-2.5 shrink-0" /> {card.extraBadge}
                      </button>
                    )}
                  </div>

                  <div className="mt-2.5">
                    <RatioProgressBar
                      ratio={card.ratio}
                      barClass={card.barClass}
                      subLabel={card.subLabel}
                      secondaryRatio={card.secondaryRatio}
                      secondaryBarClass={card.secondaryBarClass}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
