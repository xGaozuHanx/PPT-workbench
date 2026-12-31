import type {
  AccountDetail,
  AccountSummary,
  AccountsQueryResponse,
  BusinessMonitorConfig,
  BusinessMonitorDashboard,
  BusinessMonitorStatus,
  CodexAuthResponse,
  DatabaseBackupItem,
  DatabaseBackupStatus,
  ExportFormat,
  HealthResponse,
  HeroSmsStatusResponse,
  LogEvent,
  PendingCodePrompt,
  PipelineCatalogResponse,
  PromoProbeResponse,
  RevokeTeamInvitesResponse,
  RtKeeperStatus,
  TaskRecord,
  TeamOwnerCardsResponse,
  TeamOwnerPaymentCard,
  TeamPullFullJobRecord,
  TeamPullInviteAndJoinResponse,
  TeamPullJoinPendingResponse,
  TeamPullOpenBrowserResponse,
  TeamSavedPaymentCard,
  TeamSeatPreviewResponse,
  TeamSeatStats,
} from "../types";

export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  return (err as { name?: string }).name === "AbortError";
}

export function formatHttpErrorDetail(status: number, rawBody: string): string {
  const fallback = `HTTP ${status}`;
  const trimmed = String(rawBody || "").trim();
  if (!trimmed) return fallback;
  try {
    const data = JSON.parse(trimmed) as { detail?: unknown };
    const detail = data?.detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail.trim();
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const parts = detail
        .map((item) => {
          if (typeof item === "string") return item.trim();
          if (item && typeof item === "object") {
            const rec = item as { loc?: unknown; msg?: unknown };
            const loc = Array.isArray(rec.loc)
              ? rec.loc
                  .filter((seg) => seg !== "body")
                  .map((seg) => String(seg))
                  .join(".")
              : "";
            const msg = typeof rec.msg === "string" ? rec.msg.trim() : "";
            if (loc && msg) return `${loc}: ${msg}`;
            if (msg) return msg;
          }
          return "";
        })
        .filter(Boolean);
      if (parts.length > 0) {
        return parts.slice(0, 3).join("; ");
      }
    }
    if (detail && typeof detail === "object") {
      return JSON.stringify(detail).slice(0, 200);
    }
  } catch {
    // Non-JSON error body (e.g. HTML 502/504 or plain text)
  }
  return trimmed.slice(0, 200) || fallback;
}

async function req<T>(path: string, init?: RequestInit & { signal?: AbortSignal }): Promise<T> {
  const headers: Record<string, string> = {};
  if (init?.body !== undefined && init?.body !== null) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, {
    ...init,
    signal: init?.signal,
    headers: {
      ...headers,
      ...(init?.headers as Record<string, string> | undefined),
    },
  });
  if (!resp.ok) {
    const raw = await resp.text().catch(() => "");
    throw new Error(formatHttpErrorDetail(resp.status, raw));
  }
  return (await resp.json()) as T;
}

export const api = {
  health: () => req<HealthResponse>("/api/health"),

  queryAccounts: (params: Record<string, string | number | undefined>, signal?: AbortSignal) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && String(v).trim() !== "") {
        qs.set(k, String(v));
      }
    }
    return req<AccountsQueryResponse>(`/api/accounts?${qs.toString()}`, { signal });
  },

  listMatchingEmails: (params: Record<string, string | number | undefined>, signal?: AbortSignal) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && String(v).trim() !== "") {
        qs.set(k, String(v));
      }
    }
    return req<{ emails: string[]; total: number }>(`/api/accounts/emails?${qs.toString()}`, { signal });
  },

  getAccountDetail: (email: string, reveal = false, signal?: AbortSignal) =>
    req<AccountDetail>(`/api/accounts/${encodeURIComponent(email)}?reveal=${reveal ? "true" : "false"}`, { signal }),

  getAccountTotp: (email: string, signal?: AbortSignal) =>
    req<{ email: string; code: string; remaining: number }>(`/api/accounts/${encodeURIComponent(email)}/totp`, {
      signal,
    }),

  patchAccount: (email: string, body: Record<string, unknown>) =>
    req<AccountDetail>(`/api/accounts/${encodeURIComponent(email)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  importAccounts: (text: string, defaultGroup = "", protectExistingSecrets = true) =>
    req<{
      parsed_lines: number;
      imported_accounts: number;
      imported_sessions: number;
      protected_secrets_count?: number;
      errors: Array<{ line: string; error: string }>;
    }>("/api/accounts/import", {
      method: "POST",
      body: JSON.stringify({
        text,
        default_group: defaultGroup,
        protect_existing_secrets: protectExistingSecrets,
      }),
    }),

  importSessions: (text: string) =>
    req<{ imported_sessions: number; created_accounts: number; errors: string[] }>(
      "/api/accounts/import-sessions",
      { method: "POST", body: JSON.stringify({ text }) }
    ),

  splitPreview: (text: string, mode = "dot", limit = 50, suffix = "") =>
    req<{ count: number; lines: string[] }>("/api/accounts/split-preview", {
      method: "POST",
      body: JSON.stringify({ text, mode, limit, suffix }),
    }),

  batchDelete: (emails: string[]) =>
    req<{ deleted: number }>("/api/accounts/batch-delete", {
      method: "POST",
      body: JSON.stringify({ emails }),
    }),

  batchGroup: (emails: string[], group: string) =>
    req<{ updated: number; group: string }>("/api/accounts/batch-group", {
      method: "POST",
      body: JSON.stringify({ emails, group }),
    }),

  batchNotes: (emails: string[], notes: string, append = false) =>
    req<{ updated: number; notes: string }>("/api/accounts/batch-notes", {
      method: "POST",
      body: JSON.stringify({ emails, notes, append }),
    }),

  exportFormats: () => req<{ formats: ExportFormat[] }>("/api/export-formats"),

  exportAccounts: (format: string, emails?: string[], namePrefix = "", promoCampaign = "") =>
    req<{ filename: string; content_type: string; count: number; content: string }>("/api/accounts/export", {
      method: "POST",
      body: JSON.stringify({
        format,
        emails: emails && emails.length > 0 ? emails : null,
        name_prefix: namePrefix,
        promo_campaign: promoCampaign,
      }),
    }),

  launchWebLogin: (email: string, localProxy = "", dynamicProxy = "") =>
    req<{ ok: boolean }>(`/api/accounts/${encodeURIComponent(email)}/web-login`, {
      method: "POST",
      body: JSON.stringify({ local_proxy: localProxy, dynamic_proxy: dynamicProxy }),
    }),

  launchCookieLogin: (email: string, localProxy = "", dynamicProxy = "") =>
    req<{ ok: boolean }>(`/api/accounts/${encodeURIComponent(email)}/cookie-login`, {
      method: "POST",
      body: JSON.stringify({ local_proxy: localProxy, dynamic_proxy: dynamicProxy }),
    }),

  refreshTeamSeatStats: (email: string) =>
    req<{ ok: boolean; email: string; team_role: string; team_seat_stats: TeamSeatStats }>(
      `/api/accounts/${encodeURIComponent(email)}/team-seat-stats`,
      { method: "POST" },
    ),

  revokeTeamInvites: (email: string, emails: string[] = []) =>
    req<RevokeTeamInvitesResponse>(
      `/api/accounts/${encodeURIComponent(email)}/team-invites/revoke`,
      {
        method: "POST",
        body: JSON.stringify({ emails }),
      },
    ),

  syncAccountsPlanExpiry: (
    opts: {
      emails?: string[];
      autoRtRefresh?: boolean;
      autoDowngradeExpired?: boolean;
      concurrency?: number;
    } = {},
  ) =>
    req<{
      ok: boolean;
      total: number;
      synced: number;
      downgraded: number;
      rt_refreshed: number;
      auth_failed: number;
      failed: number;
      items: Array<{
        email: string;
        outcome: string;
        rt_refreshed?: boolean;
        account_type?: string;
        team_role?: string;
        plan_exp?: number;
        plan_expires_at?: string;
        will_renew?: boolean | null;
        detail?: string;
      }>;
    }>("/api/accounts/sync-plan-expiry", {
      method: "POST",
      body: JSON.stringify({
        emails: opts.emails || [],
        auto_rt_refresh: opts.autoRtRefresh !== false,
        auto_downgrade_expired: opts.autoDowngradeExpired !== false,
        concurrency: opts.concurrency || 6,
      }),
    }),

  probeAccountPromo: (
    email: string,
    opts: {
      coupons?: string[];
      customCoupons?: string;
      includeV4?: boolean;
      autoRelogin?: boolean;
      mergePromos?: boolean;
      saveResult?: boolean;
    } = {},
  ) =>
    req<PromoProbeResponse>(`/api/accounts/${encodeURIComponent(email)}/promo-probe`, {
      method: "POST",
      body: JSON.stringify({
        coupons: opts.coupons || [],
        custom_coupons: opts.customCoupons || "",
        include_v4: opts.includeV4 !== false,
        auto_relogin: Boolean(opts.autoRelogin),
        merge_promos: opts.mergePromos !== false,
        save_result: opts.saveResult !== false,
      }),
    }),

  startAccountRebind: (
    email: string,
    newEmail: string,
    opts: { localProxy?: string; dynamicProxy?: string; useProxyPool?: boolean; renameAccount?: boolean } = {}
  ) =>
    req<TaskRecord>(`/api/accounts/${encodeURIComponent(email)}/rebind`, {
      method: "POST",
      body: JSON.stringify({
        new_email: newEmail,
        local_proxy: opts.localProxy || "",
        dynamic_proxy: opts.dynamicProxy || "",
        use_proxy_pool: Boolean(opts.useProxyPool),
        rename_account: opts.renameAccount !== false,
      }),
    }),

  exportCodexAuth: (
    email: string,
    opts: {
      mode?: "oauth" | "agent_identity";
      localProxy?: string;
      dynamicProxy?: string;
      useProxyPool?: boolean;
      verifyTask?: boolean;
      autoRelogin?: boolean;
    } = {}
  ) =>
    req<CodexAuthResponse>(`/api/accounts/${encodeURIComponent(email)}/codex-auth`, {
      method: "POST",
      body: JSON.stringify({
        mode: opts.mode || "oauth",
        local_proxy: opts.localProxy || "",
        dynamic_proxy: opts.dynamicProxy || "",
        use_proxy_pool: Boolean(opts.useProxyPool),
        verify_task: opts.verifyTask !== false,
        auto_relogin: opts.autoRelogin !== false,
      }),
    }),

  startDeviceCodeAuth: (
    email: string,
    userCode: string,
    opts: {
      client?: string;
      localProxy?: string;
      dynamicProxy?: string;
      useProxyPool?: boolean;
      autoRelogin?: boolean;
      autoEnableSetting?: boolean;
      useBrowser?: boolean;
      allowBrowserFallback?: boolean;
      headless?: boolean;
    } = {}
  ) =>
    req<TaskRecord>(`/api/accounts/${encodeURIComponent(email)}/device-auth`, {
      method: "POST",
      body: JSON.stringify({
        user_code: userCode,
        client: opts.client || "",
        local_proxy: opts.localProxy || "",
        dynamic_proxy: opts.dynamicProxy || "",
        use_proxy_pool: Boolean(opts.useProxyPool),
        auto_relogin: opts.autoRelogin !== false,
        auto_enable_setting: opts.autoEnableSetting !== false,
        use_browser: Boolean(opts.useBrowser),
        allow_browser_fallback: opts.allowBrowserFallback !== false,
        headless: opts.headless !== false,
      }),
    }),

  exportCodexZip: async (
    emails: string[],
    opts: {
      mode?: "oauth" | "agent_identity";
      concurrency?: number;
      useProxyPool?: boolean;
      verifyTask?: boolean;
      autoRelogin?: boolean;
    } = {}
  ): Promise<{ succeeded: number; failed: number; filename: string }> => {
    const resp = await fetch("/api/accounts/export-codex-zip", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        emails,
        mode: opts.mode || "oauth",
        concurrency: opts.concurrency || 4,
        use_proxy_pool: Boolean(opts.useProxyPool),
        verify_task: opts.verifyTask !== false,
        auto_relogin: opts.autoRelogin !== false,
      }),
    });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const d = await resp.json();
        detail = String(d?.detail || detail);
      } catch {}
      throw new Error(detail);
    }
    const blob = await resp.blob();
    const filename = resp.headers.get("X-Codex-Filename") || "codex_auth_batch.zip";
    const succeeded = Number(resp.headers.get("X-Codex-Succeeded") || 0);
    const failed = Number(resp.headers.get("X-Codex-Failed") || 0);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    return { succeeded, failed, filename };
  },

  listTasks: (limit = 50) => req<{ items: TaskRecord[]; active_task_ids: string[] }>(`/api/tasks?limit=${limit}`),

  getPipelineCatalog: () => req<PipelineCatalogResponse>("/api/pipeline/catalog"),

  listPendingCodes: () => req<{ items: PendingCodePrompt[] }>("/api/tasks/pending-codes"),

  getTask: (taskId: string, signal?: AbortSignal) =>
    req<TaskRecord>(`/api/tasks/${encodeURIComponent(taskId)}`, { signal }),

  submitTask: (kind: string, emails: string[], config: Record<string, unknown> = {}) =>
    req<TaskRecord>(`/api/tasks/${encodeURIComponent(kind)}`, {
      method: "POST",
      body: JSON.stringify({ emails, config }),
    }),

  cancelTask: (taskId: string) =>
    req<{ ok: boolean; task_id: string }>(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: "POST",
    }),

  retryFailedTask: (taskId: string) =>
    req<TaskRecord>(`/api/tasks/${encodeURIComponent(taskId)}/retry-failed`, {
      method: "POST",
    }),

  submitTaskCode: (taskId: string, code: string) =>
    req<{ ok: boolean; task_id: string }>(`/api/tasks/${encodeURIComponent(taskId)}/submit-code`, {
      method: "POST",
      body: JSON.stringify({ code }),
    }),

  getLogs: (
    params: { email?: string; task_id?: string; level?: string; search?: string; limit?: number } = {},
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (params.email) qs.set("email", params.email);
    if (params.task_id) qs.set("task_id", params.task_id);
    if (params.level) qs.set("level", params.level);
    if (params.search) qs.set("search", params.search);
    if (params.limit) qs.set("limit", String(params.limit));
    return req<{ items: LogEvent[] }>(`/api/logs?${qs.toString()}`, { signal });
  },

  exportDiagnosticLogs: (params: { email?: string; task_id?: string; level?: string; search?: string; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    qs.set("download", "false");
    if (params.email) qs.set("email", params.email);
    if (params.task_id) qs.set("task_id", params.task_id);
    if (params.level) qs.set("level", params.level);
    if (params.search) qs.set("search", params.search);
    if (params.limit) qs.set("limit", String(params.limit));
    return req<{ filename: string; content_type: string; count: number; content: string }>(
      `/api/logs/export?${qs.toString()}`
    );
  },

  clearPersistedLogs: (taskId = "") => {
    const qs = taskId ? `?task_id=${encodeURIComponent(taskId)}` : "";
    return req<{ deleted: number; task_id: string }>(`/api/logs${qs}`, { method: "DELETE" });
  },

  precheckProxies: (proxies: string[], localProxy = "", concurrency = 10, checkStripe = false) =>
    req<{ items: Array<Record<string, unknown>>; healthy: number; total: number }>("/api/settings/proxies/precheck", {
      method: "POST",
      body: JSON.stringify({ proxies, local_proxy: localProxy, concurrency, check_stripe: checkStripe }),
    }),

  getSettings: () =>
    req<{ values: Record<string, unknown>; rebind_count: number; db_path: string; legacy_migrated_at: string }>(
      "/api/settings"
    ),

  updateSettings: (values: Record<string, unknown>) =>
    req<{ ok: boolean; values: Record<string, unknown> }>("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ values }),
    }),

  fetchHeroSmsStatus: (params: { api_key?: string; base_url?: string; max_price?: number } = {}) =>
    req<HeroSmsStatusResponse>("/api/settings/hero-sms/status", {
      method: "POST",
      body: JSON.stringify(params),
    }),

  getRtKeeperStatus: () => req<RtKeeperStatus>("/api/settings/rt-keeper/status"),

  runRtKeeperNow: () =>
    req<{
      ok: boolean;
      triggered: boolean;
      task_id: string;
      candidate_count: number;
      message: string;
      status: RtKeeperStatus;
    }>("/api/settings/rt-keeper/run-now", { method: "POST" }),

  getMonitorDashboard: (
    params: {
      group?: string;
      account_type?: string;
      filter_mode?: string;
      search?: string;
      limit?: number;
    } = {},
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (params.group) qs.set("group", params.group);
    if (params.account_type) qs.set("account_type", params.account_type);
    if (params.filter_mode) qs.set("filter_mode", params.filter_mode);
    if (params.search) qs.set("search", params.search);
    if (params.limit) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return req<BusinessMonitorDashboard>(`/api/monitor/dashboard${q ? `?${q}` : ""}`, { signal });
  },

  getMonitorConfig: () =>
    req<{ config: BusinessMonitorConfig; status: BusinessMonitorStatus }>("/api/monitor/config"),

  updateMonitorConfig: (patch: Partial<BusinessMonitorConfig> | Record<string, unknown>) =>
    req<{ ok: boolean; config: BusinessMonitorConfig; status: BusinessMonitorStatus }>("/api/monitor/config", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),

  triggerMonitorScan: (
    kind: "quota" | "liveness",
    body: { groups?: string[]; account_types?: string[]; smart_reset_only_due?: boolean } = {},
  ) =>
    req<{
      ok: boolean;
      triggered: boolean;
      kind: string;
      task_id: string;
      candidate_count: number;
      message: string;
    }>(`/api/monitor/run/${encodeURIComponent(kind)}`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  migrateLegacy: () =>
    req<{ migrated: boolean; accounts_count: number; sessions_count: number; backup_path: string }>(
      "/api/settings/migrate-legacy",
      { method: "POST" }
    ),

  listBackups: () => req<DatabaseBackupStatus>("/api/backups"),

  createBackup: (opts: { label?: string; compress?: boolean; maxKeep?: number } = {}) =>
    req<{ ok: boolean; backup: DatabaseBackupItem; status: DatabaseBackupStatus }>("/api/backups", {
      method: "POST",
      body: JSON.stringify({
        label: opts.label || "manual",
        compress: opts.compress !== false,
        max_keep: opts.maxKeep,
      }),
    }),

  verifyBackup: (filename: string) =>
    req<{ filename: string; size_bytes: number; ok: boolean; quick_check: string[]; counts: Record<string, number> }>(
      `/api/backups/${encodeURIComponent(filename)}/verify`,
      { method: "POST" }
    ),

  restoreBackup: (filename: string) =>
    req<{ ok: boolean; restored_from: string; safety_backup: string; counts: Record<string, number>; status: DatabaseBackupStatus }>(
      `/api/backups/${encodeURIComponent(filename)}/restore`,
      { method: "POST" }
    ),

  deleteBackup: (filename: string) =>
    req<{ ok: boolean; deleted: string; status: DatabaseBackupStatus }>(
      `/api/backups/${encodeURIComponent(filename)}`,
      { method: "DELETE" }
    ),

  runDatabaseMaintenance: (opts: {
    clean_orphans?: boolean;
    sanitize_task_results?: boolean;
    max_event_logs?: number;
    vacuum?: boolean;
    create_safety_backup?: boolean;
  } = {}) =>
    req<{
      ok: boolean;
      safety_backup: string;
      orphan_sessions_deleted: number;
      task_items_sanitized: number;
      event_logs_pruned: number;
      vacuumed: boolean;
      size_before_bytes: number;
      size_after_bytes: number;
      saved_bytes: number;
      status: DatabaseBackupStatus;
    }>("/api/backups/maintenance", {
      method: "POST",
      body: JSON.stringify({
        clean_orphans: opts.clean_orphans !== false,
        sanitize_task_results: opts.sanitize_task_results !== false,
        max_event_logs: opts.max_event_logs ?? 3000,
        vacuum: opts.vacuum !== false,
        create_safety_backup: opts.create_safety_backup !== false,
      }),
    }),

  totpBatch: (text: string, signal?: AbortSignal) =>
    req<{
      items: Array<{ account: string; password?: string; code: string; remaining: number; ok: boolean; error?: string }>;
      invalid_lines: Array<{ line: number; text: string; error: string }>;
    }>("/api/tools/totp-batch", {
      method: "POST",
      body: JSON.stringify({ text }),
      signal,
    }),

  teamPullOwners: () =>
    req<{ items: AccountSummary[]; total: number }>("/api/team-pull/owners"),

  teamPullSnapshot: (ownerEmail: string) =>
    req<{
      email: string;
      workspace_id: string;
      team_seat_stats: TeamSeatStats;
    }>(`/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/snapshot`, {
      method: "POST",
    }),

  teamPullCandidates: (
    params: {
      group?: string;
      search?: string;
      onlyFree?: boolean;
      onlyTokenValid?: boolean;
      minAgeDays?: number;
      promoFilter?: string;
      exclude?: string[];
      limit?: number;
    } = {},
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (params.group) qs.set("group", params.group);
    if (params.search) qs.set("search", params.search);
    if (params.onlyFree !== undefined) qs.set("only_free", String(params.onlyFree));
    if (params.onlyTokenValid !== undefined) qs.set("only_token_valid", String(params.onlyTokenValid));
    if (params.minAgeDays && params.minAgeDays > 0) qs.set("min_age_days", String(params.minAgeDays));
    if (params.promoFilter) qs.set("promo_filter", params.promoFilter);
    if (params.exclude && params.exclude.length > 0) qs.set("exclude", params.exclude.join(","));
    if (params.limit) qs.set("limit", String(params.limit));
    return req<{ items: AccountSummary[]; total: number }>(`/api/team-pull/candidates?${qs.toString()}`, { signal });
  },

  teamPullOpenBillingBrowser: (
    ownerEmail: string,
    opts: { sampleCount?: number; stickyMinutes?: number; fallbackLocal?: boolean } = {},
  ) =>
    req<TeamPullOpenBrowserResponse>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/open-billing-browser`,
      {
        method: "POST",
        body: JSON.stringify({
          sample_count: opts.sampleCount ?? 8,
          sticky_minutes: opts.stickyMinutes ?? 30,
          fallback_local: Boolean(opts.fallbackLocal),
        }),
      },
    ),

  teamPullInviteAndJoin: (
    ownerEmail: string,
    payload: {
      emails: string[];
      role?: string;
      resendEmails?: boolean;
      autoJoin?: boolean;
      autoPhoneVerify?: boolean;
      autoEnableMfa?: boolean;
      phoneCountry?: number | null;
      concurrency?: number;
    },
  ) =>
    req<TeamPullInviteAndJoinResponse>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/invite-and-join`,
      {
        method: "POST",
        body: JSON.stringify({
          emails: payload.emails,
          role: payload.role || "standard-user",
          resend_emails: payload.resendEmails !== false,
          auto_join: payload.autoJoin !== false,
          auto_phone_verify: Boolean(payload.autoPhoneVerify),
          auto_enable_mfa: Boolean(payload.autoEnableMfa),
          phone_country: payload.phoneCountry ?? 73,
          concurrency: payload.concurrency ?? 3,
        }),
      },
    ),

  teamPullJoinPending: (
    ownerEmail: string,
    payload: {
      emails?: string[];
      autoPhoneVerify?: boolean;
      autoEnableMfa?: boolean;
      phoneCountry?: number | null;
      concurrency?: number;
    } = {},
  ) =>
    req<TeamPullJoinPendingResponse>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/join-pending`,
      {
        method: "POST",
        body: JSON.stringify({
          emails: payload.emails || [],
          auto_phone_verify: Boolean(payload.autoPhoneVerify),
          auto_enable_mfa: Boolean(payload.autoEnableMfa),
          phone_country: payload.phoneCountry ?? 73,
          concurrency: payload.concurrency ?? 3,
        }),
      },
    ),

  teamPullKickMember: (ownerEmail: string, userId: string, memberEmail = "") =>
    req<{ ok: boolean; user_id: string; member_email: string; team_seat_stats?: TeamSeatStats }>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/kick`,
      {
        method: "POST",
        body: JSON.stringify({ user_id: userId, member_email: memberEmail }),
      },
    ),

  teamPullSavedCards: () =>
    req<{ items: TeamSavedPaymentCard[]; total: number }>("/api/team-pull/saved-cards"),

  teamPullOwnerCards: (ownerEmail: string, includePortal = true) =>
    req<TeamOwnerCardsResponse>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/cards?include_portal=${includePortal ? "true" : "false"}`,
    ),

  teamPullBindOwnerCard: (
    ownerEmail: string,
    payload: {
      cardLine?: string;
      savedCardId?: string;
      billingAddress?: {
        name?: string;
        country?: string;
        line1?: string;
        city?: string;
        state?: string;
        postal_code?: string;
      };
      setDefault?: boolean;
      useCleanUsIp?: boolean;
      sampleCount?: number;
      stickyMinutes?: number;
      fallbackLocal?: boolean;
    },
  ) =>
    req<{
      ok: boolean;
      pm_id?: string;
      brand?: string;
      last4?: string;
      previous_default_pm_id?: string;
      requires_3ds?: boolean;
      next_action_url?: string;
      cards?: TeamOwnerPaymentCard[];
      error?: string;
    }>(`/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/cards/bind`, {
      method: "POST",
      body: JSON.stringify({
        card_line: payload.cardLine || "",
        saved_card_id: payload.savedCardId || "",
        billing_address: payload.billingAddress || null,
        set_default: payload.setDefault !== false,
        use_clean_us_ip: payload.useCleanUsIp !== false,
        sample_count: payload.sampleCount ?? 6,
        sticky_minutes: payload.stickyMinutes ?? 30,
        fallback_local: Boolean(payload.fallbackLocal),
      }),
    }),

  teamPullRemoveOwnerCard: (ownerEmail: string, pmId: string, restoreDefaultPmId = "") =>
    req<{
      ok: boolean;
      removed_pm_id?: string;
      verified_absent?: boolean;
      restored_default_pm_id?: string;
      remaining_cards?: TeamOwnerPaymentCard[];
      error?: string;
    }>(`/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/cards/remove`, {
      method: "POST",
      body: JSON.stringify({
        pm_id: pmId,
        restore_default_pm_id: restoreDefaultPmId || "",
      }),
    }),

  teamPullPreviewSeats: (ownerEmail: string, mode: string, seatDelta: number) =>
    req<TeamSeatPreviewResponse>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/seats/preview`,
      {
        method: "POST",
        body: JSON.stringify({ mode, seat_delta: seatDelta }),
      },
    ),

  teamPullExpandSeats: (
    ownerEmail: string,
    payload: { mode: string; seatDelta: number; expectedCardLast4?: string; maxChargeUsd?: number | null },
  ) =>
    req<{
      ok: boolean;
      amount_due_major?: number;
      currency?: string;
      seats_entitled?: number;
      team_seat_stats?: TeamSeatStats;
      error?: string;
    }>(`/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/seats/expand`, {
      method: "POST",
      body: JSON.stringify({
        mode: payload.mode,
        seat_delta: payload.seatDelta,
        expected_card_last4: payload.expectedCardLast4 || "",
        max_charge_usd: payload.maxChargeUsd ?? null,
      }),
    }),

  teamPullStartFullJob: (
    ownerEmail: string,
    payload: {
      cardLine?: string;
      savedCardId?: string;
      billingAddress?: {
        name?: string;
        country?: string;
        line1?: string;
        city?: string;
        state?: string;
        postal_code?: string;
      };
      useCleanUsIp?: boolean;
      sampleCount?: number;
      stickyMinutes?: number;
      fallbackLocal?: boolean;
      expandSeats?: boolean;
      seatMode?: string;
      seatDelta?: number;
      maxChargeUsd?: number | null;
      emails?: string[];
      role?: string;
      resendEmails?: boolean;
      autoJoin?: boolean;
      autoPhoneVerify?: boolean;
      autoEnableMfa?: boolean;
      phoneCountry?: number | null;
      concurrency?: number;
      autoRemoveCard?: boolean;
    },
  ) =>
    req<{ ok: boolean; job: TeamPullFullJobRecord }>(
      `/api/team-pull/owners/${encodeURIComponent(ownerEmail)}/full-pull`,
      {
        method: "POST",
        body: JSON.stringify({
          card_line: payload.cardLine || "",
          saved_card_id: payload.savedCardId || "",
          billing_address: payload.billingAddress || null,
          use_clean_us_ip: payload.useCleanUsIp !== false,
          sample_count: payload.sampleCount ?? 6,
          sticky_minutes: payload.stickyMinutes ?? 30,
          fallback_local: Boolean(payload.fallbackLocal),
          expand_seats: payload.expandSeats !== false,
          seat_mode: payload.seatMode || "add_premium",
          seat_delta: payload.seatDelta ?? 0,
          max_charge_usd: payload.maxChargeUsd ?? null,
          emails: payload.emails || [],
          role: payload.role || "standard-user",
          resend_emails: payload.resendEmails !== false,
          auto_join: payload.autoJoin !== false,
          auto_phone_verify: Boolean(payload.autoPhoneVerify),
          auto_enable_mfa: Boolean(payload.autoEnableMfa),
          phone_country: payload.phoneCountry ?? 73,
          concurrency: payload.concurrency ?? 3,
          auto_remove_card: payload.autoRemoveCard !== false,
        }),
      },
    ),

  teamPullGetFullJob: (jobId: string) =>
    req<{ ok: boolean; job: TeamPullFullJobRecord }>(`/api/team-pull/jobs/${encodeURIComponent(jobId)}`),

  teamPullCancelFullJob: (jobId: string) =>
    req<{ ok: boolean; job: TeamPullFullJobRecord }>(`/api/team-pull/jobs/${encodeURIComponent(jobId)}/cancel`, {
      method: "POST",
    }),
};
