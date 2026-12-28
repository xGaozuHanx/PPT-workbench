import { describe, expect, it } from "vitest";
import type { AccountSummary } from "../../types";
import {
  formatPromoCouponBadge,
  formatPromoItemStatus,
  normalizePromoCouponInput,
  parsePromoCouponsInput,
  summarizePromoDisplay,
} from "../promo";

function makeAccount(partial: Partial<AccountSummary> = {}): AccountSummary {
  return {
    email: "a@test.com",
    account_type: "free",
    group: "iCloud",
    status: "",
    last_activity: "",
    has_openai_password: false,
    openai_mfa_enabled: false,
    openai_mfa_method: "",
    has_totp_secret: false,
    has_rt: false,
    has_mail_api: false,
    has_mail_oauth: false,
    auth_phone_number: "",
    link_attempt_count: 0,
    has_session: true,
    has_access_token: true,
    token_exp: 0,
    token_valid: true,
    liveness_status: "alive",
    promo_status: "",
    promo_eligible: null,
    v4_campaigns: [],
    trial_status: "",
    trial_eligible: null,
    paylink_url: "",
    paylink_mode: "",
    created_at: "",
    updated_at: "",
    ...partial,
  };
}

describe("promo utils", () => {
  it("extracts campaign IDs and /p/ partner codes from URLs and lists", () => {
    expect(normalizePromoCouponInput("https://chatgpt.com/p/WTHH7YCT5WGTRD6H")).toBe("WTHH7YCT5WGTRD6H");
    expect(normalizePromoCouponInput("chatgpt.com/p/WTHH7YCT5WGTRD6H?ref=1")).toBe("WTHH7YCT5WGTRD6H");
    expect(normalizePromoCouponInput("https://chatgpt.com/?promo_campaign=plus-1-month-50-pct-off#pricing")).toBe(
      "plus-1-month-50-pct-off",
    );
    expect(
      parsePromoCouponsInput("https://chatgpt.com/p/WTHH7YCT5WGTRD6H, plus-1-month-free\nPLUS-1-MONTH-FREE"),
    ).toEqual(["WTHH7YCT5WGTRD6H", "plus-1-month-free"]);
  });

  it("formats badges distinctly for Team, Plus free, Plus discount, Go, and custom codes", () => {
    expect(formatPromoCouponBadge("team-1-month-free").label).toBe("Team免费");
    expect(formatPromoCouponBadge("plus-1-month-free").label).toBe("Plus免费");
    expect(formatPromoCouponBadge("plus-1-month-50-pct-off").label).toBe("Plus半价");
    expect(formatPromoCouponBadge("go-2-months-50-pct-off").label).toBe("Go两月半价");
    expect(formatPromoCouponBadge("WTHH7YCT5WGTRD6H").label).toContain("码:WTHH7YCT");
  });

  it("summarizes multi-campaign eligible, redeemed, offline, not_eligible, and unchecked states", () => {
    const multi = summarizePromoDisplay(
      makeAccount({
        promo_eligible: true,
        eligible_coupons: ["plus-1-month-free", "go-2-months-50-pct-off"],
        promo_country: "JP",
        promo_checked_at: "2026-12-24T12:00:00+08:00",
      }),
    );
    expect(multi.kind).toBe("eligible");
    expect(multi.badges.map((b) => b.label)).toEqual(["Plus免费", "Go两月半价"]);
    expect(multi.tooltip).toContain("JP");

    const redeemed = summarizePromoDisplay(
      makeAccount({
        promo_eligible: false,
        promo_summary_state: "redeemed",
        promo_redeemed_coupons: ["team-1-month-free"],
      }),
    );
    expect(redeemed.kind).toBe("redeemed");
    expect(redeemed.fallbackLabel).toBe("已兑换过");

    const offline = summarizePromoDisplay(
      makeAccount({
        promo_eligible: false,
        promo_summary_state: "offline",
        promo_offline_coupons: ["team-1-month-free"],
      }),
    );
    expect(offline.kind).toBe("offline");
    expect(offline.fallbackLabel).toBe("活动下线");

    const unchecked = summarizePromoDisplay(makeAccount());
    expect(unchecked.kind).toBe("unchecked");

    expect(
      formatPromoItemStatus({
        campaign_id: "team-1-month-free",
        status: "not_eligible",
        redeemed_by_user: true,
      }).label,
    ).toBe("已兑换");
  });
});
