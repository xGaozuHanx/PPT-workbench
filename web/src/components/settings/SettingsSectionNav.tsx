import { Clock, Database, Globe, KeyRound, Save, Smartphone } from "lucide-react";

export type SettingsSection = "network" | "herosms" | "automation" | "integrations" | "totp";

interface Props {
  section: SettingsSection;
  loaded: boolean;
  saving: boolean;
  isDirty: boolean;
  dirtyCount: number;
  saveDisabled: boolean;
  heroBalance?: number;
  rtKeeperEnabled?: boolean;
  onSelectSection: (section: SettingsSection) => void;
  onSave: () => void;
}

export function SettingsSectionNav({
  section,
  loaded,
  saving,
  isDirty,
  dirtyCount,
  saveDisabled,
  heroBalance,
  rtKeeperEnabled,
  onSelectSection,
  onSave,
}: Props) {
  const navItems: Array<{
    id: SettingsSection;
    label: string;
    desc: string;
    icon: typeof Globe;
    badge?: string;
    badgeTone?: string;
  }> = [
    {
      id: "network",
      label: "代理与网络",
      desc: "本地代理 / 动态池 / RT 续期",
      icon: Globe,
    },
    {
      id: "herosms",
      label: "HeroSMS 接码",
      desc: "余额 / 选国 / 价格上限",
      icon: Smartphone,
      badge: heroBalance !== undefined ? `$${heroBalance.toFixed(2)}` : undefined,
      badgeTone: "bg-emerald-50 text-emerald-700",
    },
    {
      id: "automation",
      label: "保活与注册默认",
      desc: "后台 RT 续期 / 浏览器参数",
      icon: Clock,
      badge: rtKeeperEnabled ? "已开" : undefined,
      badgeTone: "bg-violet-50 text-violet-700",
    },
    {
      id: "integrations",
      label: "数据与热备",
      desc: "SQLite WAL 备份与维护",
      icon: Database,
    },
    {
      id: "totp",
      label: "2FA 批量取码器",
      desc: "实时 6 位动态验证码",
      icon: KeyRound,
    },
  ];

  return (
    <aside className="lg:col-span-3 space-y-3">
      <div className="rounded-2xl border border-slate-200 bg-white p-3 shadow-2xs space-y-2">
        <div className="flex items-center justify-between px-2 py-1">
          <span className="text-xs font-semibold text-slate-800">配置分区</span>
          <button
            disabled={saveDisabled}
            onClick={onSave}
            className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-indigo-700 disabled:opacity-45"
          >
            <Save className="h-3 w-3" />
            {!loaded ? "载入中…" : saving ? "保存中…" : isDirty ? `保存 (${dirtyCount})` : "已同步"}
          </button>
        </div>

        <nav className="flex gap-1.5 overflow-x-auto pb-1 lg:flex-col lg:overflow-visible lg:pb-0">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = section === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelectSection(item.id)}
                className={`flex shrink-0 items-center justify-between gap-2 rounded-xl px-3 py-2 text-left transition lg:w-full ${
                  active
                    ? "bg-indigo-50 text-indigo-700 ring-1 ring-indigo-200"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                }`}
              >
                <div className="flex items-center gap-2.5 min-w-0">
                  <Icon className="h-4 w-4 shrink-0" />
                  <div className="min-w-0">
                    <div className="text-xs font-semibold leading-tight">{item.label}</div>
                    <div className="hidden text-[10px] text-slate-400 lg:block truncate">{item.desc}</div>
                  </div>
                </div>
                {item.badge && (
                  <span
                    className={`shrink-0 rounded-full px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                      item.badgeTone || "bg-slate-100 text-slate-600"
                    }`}
                  >
                    {item.badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>
      </div>
    </aside>
  );
}
