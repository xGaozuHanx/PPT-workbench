import { describe, expect, it } from "vitest";
import { formatPlanExpiry } from "../expiry";
import { formatTeamSeatSummary, formatWorkspaceRoleZh, getTeamBadgeInfo, resolveTeamRole } from "../teamRole";

describe("teamRole utils", () => {
  it("resolves explicit and workspace-derived roles by privilege", () => {
    expect(resolveTeamRole("primary_owner")).toBe("primary_owner");
    expect(
      resolveTeamRole("", [
        { name: "Sub", role: "standard-user", active: true },
        { name: "Main", team_role: "co_owner", active: true },
      ]),
    ).toBe("co_owner");
    expect(resolveTeamRole("", [{ name: "Main", is_primary_owner: true, active: true }])).toBe("primary_owner");
  });

  it("formats Chinese labels and badge styles with local-timezone expiry matching formatPlanExpiry", () => {
    expect(formatWorkspaceRoleZh("primary_owner")).toBe("主母号");
    expect(formatWorkspaceRoleZh("co_owner")).toBe("联席母号");
    expect(formatWorkspaceRoleZh("member")).toBe("子号");

    const iso = "2027-01-08T16:33:35+00:00";
    const expectedLocal = formatPlanExpiry(undefined, iso)?.exactDate || "";
    const primary = getTeamBadgeInfo("primary_owner", [
      { name: "MyTeam", team_role: "primary_owner", expires_at: iso },
    ]);
    expect(primary.badgeText).toBe("TEAM · 母号");
    expect(primary.tooltip).toContain("主母号");
    expect(primary.tooltip).toContain(expectedLocal);

    const co = getTeamBadgeInfo("co_owner", [{ name: "MyTeam", team_role: "co_owner" }]);
    expect(co.badgeText).toBe("TEAM · 联席");

    const sub = getTeamBadgeInfo("member", [{ name: "MyTeam", team_role: "member" }]);
    expect(sub.badgeText).toBe("TEAM · 子号");

    const unknown = getTeamBadgeInfo("", []);
    expect(unknown.badgeText).toBe("TEAM");
  });

  it("formats Team seat & kick-invite summary with optional email masking", () => {
    const info = formatTeamSeatSummary(
      {
        seats_in_use: 4,
        seats_entitled: 5,
        total_invites_sent: 10,
        accepted_total: 7,
        kicked_or_left: 4,
        pending_invites: 3,
        kicked_emails: ["alice@icloud.com", "bob@icloud.com (×2)"],
        pending_emails: ["wait@icloud.com"],
      },
      false,
    );
    expect(info?.compactLabel).toBe("4/5 · 拉7 踢4 · 待3");
    expect(info?.tone).toBe("rose");
    expect(info?.tooltip).toContain("alice@icloud.com");

    const masked = formatTeamSeatSummary(
      {
        seats_in_use: 5,
        seats_entitled: 5,
        total_invites_sent: 6,
        accepted_total: 6,
        kicked_or_left: 2,
        pending_invites: 0,
        kicked_emails: ["alice@icloud.com", "bob@icloud.com (×2)"],
      },
      true,
    );
    expect(masked?.compactLabel).toBe("5/5 · 拉6 踢2");
    expect(masked?.tone).toBe("amber");
    expect(masked?.tooltip).not.toContain("alice@icloud.com");
    expect(masked?.tooltip).toContain("(×2)");

    const detailFallback = formatTeamSeatSummary(
      {
        seats_in_use: 1,
        seats_entitled: 5,
        total_invites_sent: 1,
        accepted_total: 0,
        kicked_or_left: 0,
        pending_invites: 1,
        pending_invites_detail: [
          { id: "inv_1", email_address: "pending.user@icloud.com", created_time: "2026-12-24T00:00:00Z" },
        ],
      },
      true,
    );
    expect(detailFallback?.compactLabel).toBe("1/5 · 拉0 踢0 · 待1");
    expect(detailFallback?.tooltip).toContain("待接受邀请:");
    expect(detailFallback?.tooltip).not.toContain("pending.user@icloud.com");
  });
});
