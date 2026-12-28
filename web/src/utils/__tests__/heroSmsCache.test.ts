import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HeroSmsStatusResponse } from "../../types";
import {
  buildHeroSmsCacheKey,
  getCachedHeroSmsStatus,
  invalidateHeroSmsCache,
  isHeroSmsConfigured,
  isMaskedSecret,
  setCachedHeroSmsStatus,
} from "../heroSmsCache";

function sampleStatus(balance = 12.5): HeroSmsStatusResponse {
  return {
    ok: true,
    balance,
    currency: "USD",
    service: "dr",
    default_country: 4,
    max_price: 0.05,
    total_countries: 2,
    in_stock_countries: 1,
    countries: [
      {
        id: 4,
        name: "菲律宾",
        chn: "菲律宾",
        eng: "Philippines",
        price: 0.03,
        count: 100,
        in_stock: true,
        within_cap: true,
      },
    ],
  };
}

describe("heroSmsCache utils", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(Date.UTC(2026, 5, 1, 0, 0, 0));
    invalidateHeroSmsCache();
  });

  afterEach(() => {
    invalidateHeroSmsCache();
    vi.useRealTimers();
  });

  it("detects masked secrets and HeroSMS configuration state", () => {
    expect(isMaskedSecret("••••1234")).toBe(true);
    expect(isMaskedSecret("raw-secret")).toBe(false);
    expect(isMaskedSecret(1234)).toBe(false);
    expect(isMaskedSecret(null)).toBe(false);

    expect(isHeroSmsConfigured(null)).toBe(false);
    expect(isHeroSmsConfigured(undefined)).toBe(false);
    expect(isHeroSmsConfigured({})).toBe(false);
    expect(isHeroSmsConfigured({ hero_sms_api_key: "   " })).toBe(false);
    expect(isHeroSmsConfigured({ hero_sms_api_key: "abc" })).toBe(true);
    expect(isHeroSmsConfigured({ hero_sms_api_key_set: true })).toBe(true);
  });

  it("builds stable cache keys from parameters", () => {
    expect(buildHeroSmsCacheKey({})).toBe("__saved__||");
    expect(
      buildHeroSmsCacheKey({
        api_key: "k1",
        base_url: "https://hero-sms.com/api",
        max_price: 0.04,
      }),
    ).toBe("k1|https://hero-sms.com/api|0.04");
  });

  it("caches by key with 60s TTL and supports explicit invalidation", () => {
    const keyA = buildHeroSmsCacheKey({ max_price: 0.05 });
    const keyB = buildHeroSmsCacheKey({ max_price: 0.1 });
    const data = sampleStatus(15.6);

    expect(getCachedHeroSmsStatus(keyA)).toBeNull();
    setCachedHeroSmsStatus(keyA, data);
    expect(getCachedHeroSmsStatus(keyA)).toEqual(data);
    expect(getCachedHeroSmsStatus(keyB)).toBeNull();

    // Still valid just before 60s
    vi.advanceTimersByTime(59_999);
    expect(getCachedHeroSmsStatus(keyA)).toEqual(data);

    // Expires past 60s
    vi.advanceTimersByTime(2);
    expect(getCachedHeroSmsStatus(keyA)).toBeNull();

    // Manual invalidation clears immediately
    setCachedHeroSmsStatus(keyA, data);
    expect(getCachedHeroSmsStatus(keyA)).toEqual(data);
    invalidateHeroSmsCache();
    expect(getCachedHeroSmsStatus(keyA)).toBeNull();
  });
});
