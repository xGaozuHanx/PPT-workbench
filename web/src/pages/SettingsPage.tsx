import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, RotateCcw, Save } from "lucide-react";
import { api } from "../api/client";
import { DatabaseBackupCard } from "../components/DatabaseBackupCard";
import { HeroSmsSettingsCard } from "../components/settings/HeroSmsSettingsCard";
import { NetworkAndEmailSettingsCard } from "../components/settings/NetworkAndEmailSettingsCard";
import { RtKeeperAndRegCard } from "../components/settings/RtKeeperAndRegCard";
import { SettingsSectionNav, type SettingsSection } from "../components/settings/SettingsSectionNav";
import { SqliteStorageCard } from "../components/settings/SqliteStorageCard";
import { TotpBatchToolCard } from "../components/settings/TotpBatchToolCard";
import type { HeroSmsStatusResponse, RtKeeperStatus } from "../types";
import {
  buildHeroSmsCacheKey,
  getCachedHeroSmsStatus,
  invalidateHeroSmsCache,
  isHeroSmsConfigured,
  isMaskedSecret,
  setCachedHeroSmsStatus,
} from "../utils/heroSmsCache";

interface Props {
  onMigrated: () => void;
  onSettingsSaved?: (values: Record<string, unknown>) => void;
  onDirtyChange?: (dirtyCount: number) => void;
  onRegisterSaveHandler?: (handler: (() => Promise<boolean>) | null) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

const SECTION_STORAGE_KEY = "workbench_settings_section_v1";

function readInitialSection(): SettingsSection {
  try {
    const raw = window.localStorage.getItem(SECTION_STORAGE_KEY);
    if (
      raw === "network" ||
      raw === "herosms" ||
      raw === "automation" ||
      raw === "integrations" ||
      raw === "totp"
    ) {
      return raw;
    }
  } catch {}
  return "network";
}

export function SettingsPage({
  onMigrated,
  onSettingsSaved,
  onDirtyChange,
  onRegisterSaveHandler,
  onToast,
}: Props) {
  const [section, setSection] = useState<SettingsSection>(readInitialSection);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [loaded, setLoaded] = useState(false);
  const [heroSmsKeySet, setHeroSmsKeySet] = useState(false);
  const [dirtyKeys, setDirtyKeys] = useState<string[]>([]);
  const initialValuesRef = useRef<Record<string, unknown>>({});
  const valuesRef = useRef<Record<string, unknown>>({});
  valuesRef.current = values;

  const [meta, setMeta] = useState({ db_path: "", legacy_migrated_at: "", rebind_count: 0 });
  const [saving, setSaving] = useState(false);

  const [heroStatus, setHeroStatus] = useState<HeroSmsStatusResponse | null>(null);
  const [heroLoading, setHeroLoading] = useState(false);
  const [heroError, setHeroError] = useState("");
  const heroAutoLoadedRef = useRef(false);

  const [rtKeeper, setRtKeeper] = useState<RtKeeperStatus | null>(null);
  const [runningRtKeeper, setRunningRtKeeper] = useState(false);

  const isDirty = dirtyKeys.length > 0;
  const saveDisabled = !loaded || saving || !isDirty;
  const saveFnRef = useRef<() => Promise<boolean>>(async () => true);

  useEffect(() => {
    onDirtyChange?.(dirtyKeys.length);
  }, [dirtyKeys.length, onDirtyChange]);

  useEffect(() => {
    onRegisterSaveHandler?.(() => saveFnRef.current());
    return () => {
      onRegisterSaveHandler?.(null);
      onDirtyChange?.(0);
    };
  }, [onRegisterSaveHandler, onDirtyChange]);

  useEffect(() => {
    try {
      window.localStorage.setItem(SECTION_STORAGE_KEY, section);
    } catch {}
  }, [section]);

  useEffect(() => {
    if (!isDirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [isDirty]);

  const loadRtKeeperStatus = useCallback(() => {
    api
      .getRtKeeperStatus()
      .then(setRtKeeper)
      .catch(() => {});
  }, []);

  const handleRunRtKeeperNow = async () => {
    setRunningRtKeeper(true);
    try {
      const res = await api.runRtKeeperNow();
      setRtKeeper(res.status);
      onToast(res.message);
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setRunningRtKeeper(false);
    }
  };

  const fetchHeroSmsStatus = useCallback(
    async (opts?: {
      apiKey?: string;
      baseUrl?: string;
      maxPrice?: unknown;
      silent?: boolean;
      force?: boolean;
    }) => {
      const curVals = valuesRef.current;
      const rawKey = String(opts?.apiKey ?? curVals.hero_sms_api_key ?? "").trim();
      const baseUrl = String(opts?.baseUrl ?? curVals.hero_sms_base_url ?? "").trim();
      const rawMax = opts && "maxPrice" in opts ? opts.maxPrice : curVals.hero_sms_max_price;
      const parsedMax = Number(rawMax);
      const maxPrice =
        Number.isFinite(parsedMax) && parsedMax >= 0 && String(rawMax ?? "").trim() !== "" ? parsedMax : undefined;

      const hasKey = Boolean(rawKey || heroSmsKeySet || curVals.hero_sms_api_key_set === true);
      if (!hasKey) {
        if (!opts?.silent) {
          setHeroError("请先填写 HeroSMS API Key");
          onToast("请先填写 HeroSMS API Key", "err");
        }
        return;
      }

      // Omit masked placeholder so backend uses the stored real API key
      const explicitApiKey = rawKey && !isMaskedSecret(rawKey) ? rawKey : undefined;
      const reqPayload: { api_key?: string; base_url?: string; max_price?: number } = {
        ...(explicitApiKey ? { api_key: explicitApiKey } : {}),
        ...(baseUrl ? { base_url: baseUrl } : {}),
        ...(maxPrice !== undefined ? { max_price: maxPrice } : {}),
      };
      const cacheKey = buildHeroSmsCacheKey(reqPayload);

      if (!opts?.force) {
        const cached = getCachedHeroSmsStatus(cacheKey);
        if (cached) {
          setHeroStatus(cached);
          setHeroError("");
          return;
        }
      }

      setHeroLoading(true);
      setHeroError("");
      try {
        const res = await api.fetchHeroSmsStatus(reqPayload);
        setCachedHeroSmsStatus(cacheKey, res);
        setHeroStatus(res);
        if (!opts?.silent) {
          const warnText = res.warning ? `（${res.warning}）` : "";
          onToast(
            `HeroSMS 余额 $${res.balance.toFixed(2)} · 有库存 ${res.in_stock_countries}/${res.total_countries} 国${warnText}`,
          );
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        setHeroError(msg);
        if (!opts?.silent) {
          onToast(msg, "err");
        }
      } finally {
        setHeroLoading(false);
      }
    },
    [heroSmsKeySet, onToast],
  );

  useEffect(() => {
    api
      .getSettings()
      .then((r) => {
        const fetched = (r.values || {}) as Record<string, unknown>;
        const keySet =
          Boolean((r as Record<string, unknown>).hero_sms_api_key_set) || isHeroSmsConfigured(fetched);
        initialValuesRef.current = { ...fetched };
        setValues(fetched);
        setHeroSmsKeySet(keySet);
        setDirtyKeys([]);
        setLoaded(true);
        setMeta({
          db_path: r.db_path,
          legacy_migrated_at: r.legacy_migrated_at,
          rebind_count: r.rebind_count,
        });
        loadRtKeeperStatus();
      })
      .catch((e) => onToast(String(e), "err"));
  }, [loadRtKeeperStatus, onToast]);

  // On-demand HeroSMS fetch ONLY when user enters the `herosms` section (backed by 60s memory cache)
  useEffect(() => {
    if (!loaded || section !== "herosms" || !heroSmsKeySet || heroAutoLoadedRef.current) return;
    heroAutoLoadedRef.current = true;
    void fetchHeroSmsStatus({ silent: true, force: false });
  }, [loaded, section, heroSmsKeySet, fetchHeroSmsStatus]);

  const setField = (k: string, v: unknown) => {
    setValues((prev) => ({ ...prev, [k]: v }));
    setDirtyKeys((prev) => {
      const orig = initialValuesRef.current[k];
      const same = Object.is(orig, v) || (orig === undefined && v === "");
      const has = prev.includes(k);
      if (same) return has ? prev.filter((x) => x !== k) : prev;
      return has ? prev : [...prev, k];
    });
  };

  const resetDirtyChanges = () => {
    setValues({ ...initialValuesRef.current });
    setDirtyKeys([]);
    onToast("已撤销未保存的配置更改");
  };

  const saveSettings = async (): Promise<boolean> => {
    if (!loaded || saving) return false;
    if (dirtyKeys.length === 0) {
      onToast("当前没有未保存的更改");
      return true;
    }
    const payload: Record<string, unknown> = {};
    for (const key of dirtyKeys) {
      let val = values[key];
      if (key === "hero_sms_default_country") {
        val = Math.max(0, Math.floor(Number(val || 0)));
      }
      if (
        key === "hero_sms_api_key" &&
        isMaskedSecret(val)
      ) {
        continue;
      }
      payload[key] = val;
    }
    if (Object.keys(payload).length === 0) {
      setDirtyKeys([]);
      return true;
    }

    setSaving(true);
    try {
      const res = await api.updateSettings(payload);
      const nextValues = (res.values || { ...values, ...payload }) as Record<string, unknown>;
      initialValuesRef.current = { ...nextValues };
      setValues(nextValues);
      setHeroSmsKeySet(
        Boolean((res as Record<string, unknown>).hero_sms_api_key_set) || isHeroSmsConfigured(nextValues),
      );
      setDirtyKeys([]);
      if (Object.keys(payload).some((k) => k.startsWith("hero_sms_"))) {
        invalidateHeroSmsCache();
      }
      onSettingsSaved?.(nextValues);
      loadRtKeeperStatus();
      onToast(`已差量保存 ${Object.keys(payload).length} 项设置到 SQLite`);
      return true;
    } catch (e) {
      onToast(String(e), "err");
      return false;
    } finally {
      setSaving(false);
    }
  };
  saveFnRef.current = saveSettings;

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      {/* Left Categorized Navigation */}
      <SettingsSectionNav
        section={section}
        loaded={loaded}
        saving={saving}
        isDirty={isDirty}
        dirtyCount={dirtyKeys.length}
        saveDisabled={saveDisabled}
        heroBalance={heroStatus?.balance}
        rtKeeperEnabled={rtKeeper?.enabled}
        onSelectSection={setSection}
        onSave={() => void saveSettings()}
      />

      {/* Right Active Section Content */}
      <div className="lg:col-span-9 space-y-4">
        {isDirty && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-200 bg-amber-50/70 px-4 py-2.5 text-xs">
            <div className="flex items-center gap-2 font-medium text-amber-900">
              <AlertCircle className="h-4 w-4 shrink-0 text-amber-600" />
              <span>
                有 <b className="font-mono">{dirtyKeys.length}</b> 项未保存更改（差量提交，不会覆盖其他页面修改的配置）
              </span>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={saving}
                onClick={resetDirtyChanges}
                className="inline-flex items-center gap-1 rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-medium text-amber-800 hover:bg-amber-100/70 disabled:opacity-50"
              >
                <RotateCcw className="h-3 w-3" /> 撤销更改
              </button>
              <button
                type="button"
                disabled={saveDisabled}
                onClick={() => void saveSettings()}
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                <Save className="h-3 w-3" /> {saving ? "保存中…" : `保存更改 (${dirtyKeys.length})`}
              </button>
            </div>
          </div>
        )}

        {section === "network" && (
          <NetworkAndEmailSettingsCard
            values={values}
            loaded={loaded}
            saving={saving}
            isDirty={isDirty}
            dirtyCount={dirtyKeys.length}
            saveDisabled={saveDisabled}
            onSetField={setField}
            onSave={() => void saveSettings()}
            onToast={onToast}
          />
        )}

        {section === "herosms" && (
          <HeroSmsSettingsCard
            values={values}
            loaded={loaded}
            dirty={isDirty}
            heroKeySet={heroSmsKeySet}
            saving={saving}
            heroStatus={heroStatus}
            heroLoading={heroLoading}
            heroError={heroError}
            onSetField={setField}
            onFetchStatus={() => void fetchHeroSmsStatus({ silent: false, force: true })}
            onSave={() => void saveSettings()}
          />
        )}

        {section === "automation" && (
          <RtKeeperAndRegCard
            values={values}
            saving={saving}
            saveDisabled={saveDisabled}
            rtKeeper={rtKeeper}
            runningRtKeeper={runningRtKeeper}
            onSetField={setField}
            onRunRtKeeperNow={() => void handleRunRtKeeperNow()}
            onSave={() => void saveSettings()}
          />
        )}

        {section === "integrations" && (
          <div className="space-y-4">
            <DatabaseBackupCard onRestored={onMigrated} onToast={onToast} />

            <SqliteStorageCard
              dbPath={meta.db_path}
              legacyMigratedAt={meta.legacy_migrated_at}
              rebindCount={meta.rebind_count}
              onMigrated={onMigrated}
              onToast={onToast}
            />
          </div>
        )}

        {section === "totp" && <TotpBatchToolCard onToast={onToast} />}
      </div>
    </div>
  );
}
