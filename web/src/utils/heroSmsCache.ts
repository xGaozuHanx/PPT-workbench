import type { HeroSmsStatusResponse } from "../types";

const HERO_SMS_CACHE_TTL_MS = 60_000;

interface CacheEntry {
  key: string;
  ts: number;
  data: HeroSmsStatusResponse;
}

let _cache: CacheEntry | null = null;

export function isMaskedSecret(val: unknown): boolean {
  return typeof val === "string" && val.startsWith("••••");
}

export function isHeroSmsConfigured(values: Record<string, unknown> | undefined | null): boolean {
  if (!values) return false;
  if (values.hero_sms_api_key_set === true) return true;
  return Boolean(String(values.hero_sms_api_key || "").trim());
}

export function buildHeroSmsCacheKey(params: {
  api_key?: string;
  base_url?: string;
  max_price?: number;
}): string {
  return `${params.api_key || "__saved__"}|${params.base_url || ""}|${params.max_price ?? ""}`;
}

export function getCachedHeroSmsStatus(key: string): HeroSmsStatusResponse | null {
  if (!_cache) return null;
  if (_cache.key !== key) return null;
  if (Date.now() - _cache.ts > HERO_SMS_CACHE_TTL_MS) {
    _cache = null;
    return null;
  }
  return _cache.data;
}

export function setCachedHeroSmsStatus(key: string, data: HeroSmsStatusResponse): void {
  _cache = { key, ts: Date.now(), data };
}

export function invalidateHeroSmsCache(): void {
  _cache = null;
}
