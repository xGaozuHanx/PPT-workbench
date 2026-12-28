import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { summarizeStepConfig } from "../pipeline/PipelineNodeInspector";

describe("Block 1 API contracts & split helpers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sends protect_existing_secrets=true by default on importAccounts and allows false", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        parsed_lines: 2,
        imported_accounts: 2,
        imported_sessions: 0,
        protected_secrets_count: 1,
        errors: [],
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const resDefault = await api.importAccounts("a@example.com----pass", "VIP");
    expect(resDefault.protected_secrets_count).toBe(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init1] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(JSON.parse(String(init1.body))).toEqual({
      text: "a@example.com----pass",
      default_group: "VIP",
      protect_existing_secrets: true,
    });

    await api.importAccounts("a@example.com----pass", "", false);
    const [, init2] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(JSON.parse(String(init2.body))).toEqual({
      text: "a@example.com----pass",
      default_group: "",
      protect_existing_secrets: false,
    });
  });

  it("calls team-invites/revoke with empty list for revoke-all and single target list", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ok: true,
        email: "owner+1@example.com",
        revoked: ["guest@example.com"],
        failed: [],
        revoked_count: 1,
        failed_count: 0,
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const allRes = await api.revokeTeamInvites("owner+1@example.com");
    expect(allRes.revoked_count).toBe(1);
    const [url1, init1] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url1).toBe("/api/accounts/owner%2B1%40example.com/team-invites/revoke");
    expect(JSON.parse(String(init1.body))).toEqual({ emails: [] });

    await api.revokeTeamInvites("owner+1@example.com", ["guest@example.com"]);
    const [, init2] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(JSON.parse(String(init2.body))).toEqual({ emails: ["guest@example.com"] });
  });

  it("summarizes password_update step config for auto_generate and explicit password modes", () => {
    expect(summarizeStepConfig("password_update", { auto_generate: true, headless: true })).toEqual([
      "自动随机16位强密码",
      "无头",
    ]);
    expect(
      summarizeStepConfig("password_update", {
        auto_generate: true,
        new_password: "MyStrongPassword!123",
        headless: false,
        enable_mfa: true,
      }),
    ).toEqual(["指定新密码", "有头窗口", "顺带开2FA"]);
    expect(summarizeStepConfig("password_update", { auto_generate: false, new_password: "" })).toEqual([
      "待填写新密码",
      "无头",
    ]);
  });
});
