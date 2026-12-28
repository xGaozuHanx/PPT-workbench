import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { formatOpenaiCreated, formatPlanExpiry, resolvePlanExpUnix } from "../expiry";

describe("expiry utils", () => {
  const BASE_MS = Date.UTC(2026, 5, 15, 12, 0, 0);
  const BASE_SEC = Math.floor(BASE_MS / 1000);

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(BASE_MS);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("resolvePlanExpUnix prefers positive numeric planExp and falls back to ISO string", () => {
    expect(resolvePlanExpUnix(1780000000.9, "2026-01-01T00:00:00Z")).toBe(1780000000);
    expect(resolvePlanExpUnix(0, "2026-06-15T12:00:00Z")).toBe(BASE_SEC);
    expect(resolvePlanExpUnix(undefined, "  2026-06-15T12:00:00Z  ")).toBe(BASE_SEC);
    expect(resolvePlanExpUnix(0, "")).toBe(0);
    expect(resolvePlanExpUnix(-10, "invalid-date")).toBe(0);
  });

  it("formatPlanExpiry returns null when expiry is missing or invalid", () => {
    expect(formatPlanExpiry(undefined, undefined)).toBeNull();
    expect(formatPlanExpiry(0, "")).toBeNull();
    expect(formatPlanExpiry(-5, "not-a-date")).toBeNull();
  });

  it("formats expired plans (<1 day and >=1 day)", () => {
    const expiredHours = formatPlanExpiry(BASE_SEC - 3 * 3600);
    expect(expiredHours).not.toBeNull();
    expect(expiredHours?.expired).toBe(true);
    expect(expiredHours?.urgent).toBe(true);
    expect(expiredHours?.tone).toBe("rose");
    expect(expiredHours?.shortLabel).toBe("已过期");
    expect(expiredHours?.detailLabel).toBe("已过期 3 小时");
    expect(expiredHours?.daysLeft).toBe(-1);

    const expiredDays = formatPlanExpiry(BASE_SEC - 4 * 86400 - 120);
    expect(expiredDays?.shortLabel).toBe("过期 4天");
    expect(expiredDays?.detailLabel).toBe("已过期 4 天");
    expect(expiredDays?.daysLeft).toBe(-4);
    expect(expiredDays?.tooltip).toContain("已过期 4 天");
  });

  it("formats same-day remaining plans in hours or minutes", () => {
    const remHours = formatPlanExpiry(BASE_SEC + 5 * 3600 + 30);
    expect(remHours?.shortLabel).toBe("剩 5h");
    expect(remHours?.detailLabel).toBe("剩余 5 小时");
    expect(remHours?.tone).toBe("rose");
    expect(remHours?.urgent).toBe(true);
    expect(remHours?.expired).toBe(false);
    expect(remHours?.daysLeft).toBe(0);

    const remMins = formatPlanExpiry(BASE_SEC + 25 * 60);
    expect(remMins?.shortLabel).toBe("剩 25m");
    expect(remMins?.detailLabel).toBe("剩余 25 分钟");
    expect(remMins?.tone).toBe("rose");
    expect(remMins?.urgent).toBe(true);
  });

  it("applies rose / amber / emerald tones across day thresholds", () => {
    // < 3 days -> rose + urgent + includes hours
    const twoDays = formatPlanExpiry(BASE_SEC + 2 * 86400 + 4 * 3600);
    expect(twoDays?.shortLabel).toBe("剩 2天4h");
    expect(twoDays?.detailLabel).toBe("剩余 2 天 4 小时");
    expect(twoDays?.tone).toBe("rose");
    expect(twoDays?.urgent).toBe(true);
    expect(twoDays?.daysLeft).toBe(2);

    // Locks display to Asia/Shanghai (Beijing Time UTC+8) regardless of host OS timezone
    const bjCheck = formatPlanExpiry(undefined, "2026-12-25T13:50:24Z", { willRenew: true });
    expect(bjCheck?.exactDate).toBe("2026/12/25 21:50:24");
    expect(bjCheck?.renewTag).toBe("自动续费");

    // 3..7 days -> amber + not urgent
    const fiveDays = formatPlanExpiry(BASE_SEC + 5 * 86400 + 2 * 3600);
    expect(fiveDays?.shortLabel).toBe("剩 5天");
    expect(fiveDays?.detailLabel).toBe("剩余 5 天 2 小时");
    expect(fiveDays?.tone).toBe("amber");
    expect(fiveDays?.urgent).toBe(false);

    // 8..13 days -> emerald + includes hours
    const tenDays = formatPlanExpiry(BASE_SEC + 10 * 86400 + 6 * 3600);
    expect(tenDays?.tone).toBe("emerald");
    expect(tenDays?.detailLabel).toBe("剩余 10 天 6 小时");

    // >= 14 days -> emerald + omits hours
    const twentyDays = formatPlanExpiry(BASE_SEC + 20 * 86400 + 6 * 3600);
    expect(twentyDays?.tone).toBe("emerald");
    expect(twentyDays?.detailLabel).toBe("剩余 20 天");
    expect(twentyDays?.urgent).toBe(false);
  });

  it("formatOpenaiCreated formats Beijing date, age days, and tone thresholds", () => {
    expect(formatOpenaiCreated(0, "")).toBeNull();
    expect(formatOpenaiCreated(undefined, "invalid")).toBeNull();

    // Old account (>= 90 days) -> emerald
    const oldTs = BASE_SEC - 139 * 86400;
    const oldInfo = formatOpenaiCreated(oldTs, "", 139);
    expect(oldInfo?.tone).toBe("emerald");
    expect(oldInfo?.ageBadge).toBe("139天");
    expect(oldInfo?.days).toBe(139);
    expect(oldInfo?.tooltip).toContain("号龄 139 天");

    // Mid-age account (30..89 days) -> sky, ISO fallback, Beijing time UTC+8
    const midInfo = formatOpenaiCreated(0, "2026-05-01T07:09:03Z", null);
    expect(midInfo?.tone).toBe("sky");
    expect(midInfo?.dateShort).toBe("2026-05-01");
    expect(midInfo?.exactDate).toBe("2026-05-01 15:09");
    expect(midInfo?.days).toBe(45);

    // New account (< 30 days) -> amber
    const newInfo = formatOpenaiCreated(BASE_SEC - 5 * 86400);
    expect(newInfo?.tone).toBe("amber");
    expect(newInfo?.ageBadge).toBe("5天");
  });
});
