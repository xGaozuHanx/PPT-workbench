export interface TeamPendingInviteDetail {
  id?: string;
  email_address?: string;
  created_time?: string;
}

export interface TeamWorkspaceMemberDetail {
  id: string;
  email: string;
  name?: string;
  role?: string;
  created_time?: string;
}

export interface TeamSeatCapacityItem {
  type?: string;
  seat_type?: string;
  paid?: number;
  used?: number;
  quantity?: number;
  entitled?: number;
  seats_in_use?: number;
  seats_entitled?: number;
}

export interface TeamSeatStats {
  status?: string;
  workspace_id?: string;
  workspace_name?: string;
  plan_type?: string;
  seat_capacity?: TeamSeatCapacityItem[];
  seats_in_use: number;
  seats_entitled: number;
  total_invites_sent: number;
  accepted_total: number;
  kicked_or_left: number;
  pending_invites: number;
  kicked_emails?: string[];
  pending_emails?: string[];
  pending_invites_detail?: TeamPendingInviteDetail[];
  members_detail?: TeamWorkspaceMemberDetail[];
  active_until?: string;
  expires_at?: string;
  will_renew?: boolean | null;
  is_delinquent?: boolean;
  checked_at?: string;
}

export interface RevokeTeamInvitesResponse {
  ok: boolean;
  email: string;
  revoked: string[];
  failed: Array<{ email: string; error: string }>;
  revoked_count: number;
  failed_count: number;
  team_seat_stats?: TeamSeatStats;
}

export interface PromoItemDetail {
  campaign_id: string;
  status: string;
  eligible?: boolean | null;
  state?: string;
  detail?: string;
  reason?: string;
  error?: string;
  redeemed?: boolean;
  redeemed_by_user?: boolean;
  redeemed_by_workspace?: boolean;
  redeemed_at?: string;
  checked_at?: string;
}

export interface PromoV4CampaignDetail {
  id: string;
  family?: string;
  plan_type?: string;
  discount_type?: string;
  discount_percent?: number;
  percent_off?: number;
  duration_months?: number;
  duration_days?: number;
  trial_days?: number;
  title?: string;
  description?: string;
  expires_at?: string;
  end_at?: string;
  currency?: string;
  discounted_price?: number | string;
}

export interface PromoAppliedDiscount {
  promo_campaign_id: string;
  plan_type?: string;
  percent_off?: number;
  amount_off?: number;
  currency?: string;
  ends_at?: string;
}

export interface PromoEntitlementTrial {
  id?: string;
  type?: string;
  plan_type?: string;
  expires_at?: string;
}

export interface PromoProbeResponse {
  ok: boolean;
  email: string;
  checked_coupons: string[];
  promo_status: string;
  promo_summary_state: string;
  promo_eligible: boolean | null;
  promo_checked_at: string;
  promo_country: string;
  eligible_coupons: string[];
  redeemed_coupons: string[];
  offline_coupons: string[];
  v4_campaigns: string[];
  v4_campaign_details: PromoV4CampaignDetail[];
  applied_discounts: PromoAppliedDiscount[];
  entitlement_trial?: PromoEntitlementTrial | null;
  promos: Record<string, PromoItemDetail>;
  merged_promos: Record<string, PromoItemDetail>;
}

export interface QuotaWindowInfo {
  label: string;
  limit_window_seconds: number;
  used_percent: number;
  remaining_percent: number;
  reset_after_seconds: number;
  reset_at: number;
}

export interface AccountQuotaInfo {
  plan_type: string;
  account_id?: string;
  workspace_id?: string;
  workspace_name?: string;
  allowed: boolean;
  limit_reached: boolean;
  rate_limit_reached_type?: string;
  primary_window?: QuotaWindowInfo | null;
  secondary_window?: QuotaWindowInfo | null;
  model_usage?: Record<string, { available: boolean; available_at?: number | null; credits_would_enable?: boolean }>;
  credits?: {
    has_credits: boolean;
    unlimited: boolean;
    overage_limit_reached: boolean;
    balance?: number | string | null;
    approx_local_messages?: number | null;
    approx_cloud_messages?: number | null;
  };
  spend_control?: {
    reached: boolean;
    individual_limit?: number | null;
  };
  summary_text?: string;
  checked_at?: string;
}

export interface AccountSummary {
  email: string;
  account_type: string;
  group: string;
  status: string;
  last_activity: string;
  has_openai_password: boolean;
  openai_mfa_enabled: boolean;
  openai_mfa_method: string;
  has_totp_secret: boolean;
  has_rt: boolean;
  has_mail_api: boolean;
  has_mail_oauth: boolean;
  auth_phone_number: string;
  notes?: string;
  link_attempt_count: number;
  has_session: boolean;
  has_access_token: boolean;
  token_exp: number;
  token_valid: boolean;
  plan_exp?: number;
  plan_expires_at?: string;
  plan_days_left?: number | null;
  plan_will_renew?: boolean | null;
  plan_is_delinquent?: boolean;
  openai_created_ts?: number;
  openai_created_at?: string;
  openai_age_days?: number | null;
  liveness_status: string;
  iq_status?: string;
  iq_difficulty?: string;
  iq_label?: string;
  iq_score?: number | null;
  iq_persona?: string;
  iq_reason?: string;
  iq_models_count?: number;
  iq_checked_at?: string;
  iq_mode?: string;
  iq_model?: string;
  iq_sweep_text?: string;
  iq_audio_status?: string;
  iq_audio_delta?: number | null;
  quota?: AccountQuotaInfo | null;
  promo_status: string;
  promo_summary_state?: string;
  promo_eligible: boolean | null;
  promo_checked_at?: string;
  promo_country?: string;
  promo_team_status?: string;
  promo_plus_status?: string;
  eligible_coupons?: string[];
  promo_redeemed_coupons?: string[];
  promo_offline_coupons?: string[];
  promo_details?: Record<string, PromoItemDetail>;
  v4_campaigns: string[];
  v4_campaign_details?: PromoV4CampaignDetail[];
  promo_applied_discounts?: PromoAppliedDiscount[];
  promo_entitlement_trial?: PromoEntitlementTrial | null;
  v4_plan_types?: string[];
  v4_workspaces?: Array<{
    account_id?: string;
    plan_type?: string;
    structure?: string;
    name?: string;
    active?: boolean;
    deactivated?: boolean;
    expires_at?: string;
    role?: string;
    account_owner_id?: string;
    is_primary_owner?: boolean;
    team_role?: string;
  }>;
  has_team_workspace?: boolean;
  team_role?: string;
  team_seat_tier?: string;
  team_seat_stats?: TeamSeatStats | null;
  team_workspaces?: Array<{
    account_id?: string;
    plan_type?: string;
    structure?: string;
    name?: string;
    active?: boolean;
    deactivated?: boolean;
    expires_at?: string;
    role?: string;
    account_owner_id?: string;
    is_primary_owner?: boolean;
    team_role?: string;
  }>;
  trial_status: string;
  trial_eligible: boolean | null;
  paylink_url: string;
  paylink_mode: string;
  created_at: string;
  updated_at: string;
}

export interface AccountDetail extends AccountSummary {
  session_updated_at: string;
  has_session_json?: boolean;
  has_storage_state?: boolean;
  iq?: Record<string, unknown>;
  promo: Record<string, unknown>;
  trial: Record<string, unknown>;
  account_info: Record<string, unknown>;
  openai_password?: string;
  openai_totp_secret?: string;
  openai_rt?: string;
  mail_api_url?: string;
  raw?: string;
  access_token?: string;
  session_json?: string;
  storage_state_json?: string;
}

export interface AccountStats {
  total: number;
  with_session: number;
  token_valid: number;
  with_mfa: number;
  with_rt: number;
  with_phone?: number;
  alive: number;
  iq_high?: number;
  iq_degraded?: number;
  trial_eligible: number;
  with_link: number;
  team_accounts?: number;
  team_owners?: number;
  team_primary_owners?: number;
  plus_accounts?: number;
  expiring_soon?: number;
  plan_expired?: number;
}

export interface GroupStat {
  name: string;
  count: number;
}

export interface AccountsQueryResponse {
  items: AccountSummary[];
  total: number;
  page: number;
  page_size: number;
  stats: AccountStats;
  groups: GroupStat[];
}

export interface TaskItem {
  email: string;
  status: string;
  stage: string;
  message: string;
  result: Record<string, unknown>;
  elapsed_ms: number;
  updated_at: string;
}

export interface TaskRecord {
  task_id: string;
  kind: string;
  status: string;
  total: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  done_count?: number;
  ok_count?: number;
  fail_count?: number;
  cancel_count?: number;
  changed_item?: Partial<TaskItem>;
  config: Record<string, unknown>;
  summary: string;
  created_at: string;
  updated_at: string;
  finished_at: string;
  items?: TaskItem[];
}

export interface LogEvent {
  seq: number;
  type: string;
  ts: string;
  epoch: number;
  data: {
    level?: string;
    email?: string;
    task_id?: string;
    message?: string;
    [key: string]: unknown;
  };
}

export interface ExportFormat {
  id: string;
  label: string;
  ext: string;
}

export interface HealthResponse {
  ok: boolean;
  version: string;
  db_path: string;
  active_tasks: number;
  stats: AccountStats;
  rt_keeper?: RtKeeperStatus;
}

export interface RtKeeperStatus {
  enabled: boolean;
  running: boolean;
  interval_hours: number;
  lead_hours: number;
  concurrency: number;
  total_rt_accounts: number;
  due_count: number;
  last_run_at: string;
  next_run_at: string;
  last_task_id: string;
  last_candidate_count: number;
  last_summary: string;
}

export interface PendingCodePrompt {
  task_id: string;
  email: string;
  target_email: string;
  prompt: string;
}

export interface CodexAuthResponse {
  email: string;
  filename: string;
  content: string;
  auth: Record<string, unknown>;
  auth_mode?: string;
  account_id?: string;
  workspace_name?: string;
  rt_source?: string;
  agent_runtime_id: string;
  plan_type: string;
}

export interface DatabaseBackupItem {
  filename: string;
  path: string;
  size_bytes: number;
  created_at: string;
  compressed: boolean;
  label: string;
  verified?: boolean;
  account_count?: number | null;
  session_count?: number | null;
}

export interface DatabaseBackupStatus {
  backup_dir: string;
  db_path: string;
  db_size_bytes: number;
  wal_size_bytes: number;
  orphan_sessions_count?: number;
  event_logs_count?: number;
  max_keep: number;
  auto_interval_hours: number;
  last_backup_at: string;
  last_backup_file: string;
  total_backups: number;
  total_backup_bytes: number;
  backups: DatabaseBackupItem[];
}

export interface PipelineNodeDef {
  id: string;
  label: string;
  category: "account" | "security" | "check" | "action" | string;
  pool: "protocol" | "browser" | string;
  description: string;
  default_config: Record<string, unknown>;
}

export interface PipelineStepItem {
  uid: string;
  id: string;
  enabled: boolean;
  config: Record<string, unknown>;
}

export interface PipelinePreset {
  id: string;
  name: string;
  builtin?: boolean;
  steps: Array<{
    id: string;
    enabled?: boolean;
    config?: Record<string, unknown>;
  }>;
}

export interface PipelineCatalogResponse {
  nodes: PipelineNodeDef[];
  default_presets: PipelinePreset[];
}

export interface HeroSmsCountryQuote {
  id: number;
  name: string;
  chn: string;
  eng: string;
  price: number | null;
  count: number;
  in_stock: boolean;
  within_cap: boolean;
}

export interface HeroSmsStatusResponse {
  ok: boolean;
  balance: number;
  currency: string;
  service: string;
  default_country: number;
  max_price: number;
  total_countries: number;
  in_stock_countries: number;
  countries: HeroSmsCountryQuote[];
  warning?: string;
}

export interface BusinessMonitorConfig {
  quota: {
    enabled: boolean;
    interval_minutes: number;
    groups: string[];
    account_types: string[];
    concurrency: number;
    smart_reset_recheck: boolean;
    low_threshold_pct: number;
    use_proxy_pool: boolean;
  };
  liveness: {
    enabled: boolean;
    interval_hours: number;
    groups: string[];
    account_types: string[];
    concurrency: number;
    only_with_session: boolean;
    use_proxy_pool: boolean;
  };
}

export interface BusinessMonitorKindStatus {
  enabled: boolean;
  last_run_at: string;
  next_run_at: string;
  last_task_id: string;
  last_candidate_count: number;
  last_summary: string;
}

export interface BusinessMonitorStatus {
  running: boolean;
  quota: BusinessMonitorKindStatus;
  liveness: BusinessMonitorKindStatus;
}

export interface BusinessMonitorItem {
  email: string;
  group: string;
  account_type: string;
  status: string;
  last_activity: string;
  liveness_status: string;
  has_session: boolean;
  has_rt: boolean;
  plan_exp: number;
  plan_expires_at: string;
  expiring_soon: boolean;
  quota_bucket: "healthy" | "medium" | "low" | "limited" | "unchecked" | string;
  quota_summary: string;
  quota_checked_at: string;
  primary_label: string;
  primary_remaining_pct: number | null;
  secondary_label: string;
  secondary_remaining_pct: number | null;
  min_remaining_pct: number | null;
  limit_reached: boolean;
  reset_at: number;
  reset_in_seconds: number;
}

export interface BusinessMonitorDashboard {
  liveness_summary: {
    total: number;
    checked: number;
    unchecked: number;
    available: number;
    session_expired: number;
    deactivated: number;
    other_error: number;
    alive_rate_pct: number;
    with_rt: number;
    expiring_7d: number;
  };
  quota_summary: {
    checked: number;
    unchecked: number;
    healthy: number;
    medium: number;
    low: number;
    limited: number;
    reset_due_count: number;
    next_reset_at: number;
    next_reset_in_seconds: number;
    low_threshold_pct: number;
  };
  groups: Array<{
    group: string;
    total: number;
    available: number;
    limited: number;
    low_quota: number;
    deactivated: number;
  }>;
  total_filtered: number;
  items: BusinessMonitorItem[];
  config: BusinessMonitorConfig;
  status: BusinessMonitorStatus;
  generated_at: string;
}

export interface TeamPullCleanProxyNode {
  grade: string;
  ip: string;
  country: string;
  region: string;
  city: string;
  isp?: string;
  scamalytics_score?: number | null;
  proxycheck_risk?: number | null;
  risk_score?: number | null;
  latency_ms?: number | null;
  verdict?: string;
  sticky_minutes?: number;
}

export interface TeamPullOpenBrowserResponse {
  ok: boolean;
  fallback_local: boolean;
  warning?: string;
  node?: TeamPullCleanProxyNode | null;
  summary?: {
    total: number;
    grade_a: number;
    grade_b: number;
    dirty: number;
    failed: number;
  };
  launch?: { ok: boolean; mode: string; email: string };
}

export interface TeamPullInviteAndJoinResponse {
  ok: boolean;
  owner_email: string;
  workspace_id: string;
  workspace_name: string;
  invited: string[];
  failed: Array<{ email: string; error: string }>;
  local_joinable: string[];
  external_only: string[];
  task?: TaskRecord | null;
  error?: string;
}

export interface TeamPullJoinPendingResponse {
  ok: boolean;
  workspace_id: string;
  workspace_name: string;
  local_joinable: string[];
  external_only: string[];
  task?: TaskRecord | null;
  message: string;
}

export interface TeamSavedPaymentCard {
  card_id: string;
  label: string;
  masked: string;
  last4: string;
  exp_month: string;
  exp_year: string;
  name: string;
}

export interface TeamOwnerPaymentCard {
  id: string;
  type: string;
  brand: string;
  last4: string;
  exp_month: number;
  exp_year: number;
  funding?: string;
  is_default: boolean;
  is_subscription_default: boolean;
  in_portal_wallet: boolean;
  can_detach: boolean;
  detach_disabled_reason?: string;
  set_default_disabled_reason?: string;
}

export interface TeamOwnerSeatCapacityItem {
  type?: string;
  seat_type?: string;
  paid?: number;
  held?: number;
  available?: number;
}

export interface TeamOwnerCardsResponse {
  ok: boolean;
  owner_email: string;
  workspace_id: string;
  workspace_name: string;
  cards: TeamOwnerPaymentCard[];
  default_payment_method_id: string;
  subscription_payment_method_id: string;
  portal_customer_id?: string;
  portal_subscription_ids?: string[];
  portal_warning?: string;
  subscription?: {
    id: string;
    plan_type: string;
    is_active: boolean;
    is_delinquent: boolean;
    will_renew?: boolean | null;
    active_until: string;
    billing_currency: string;
    billing_period: string;
    seats_in_use: number;
    seats_entitled: number;
    seat_capacity: TeamOwnerSeatCapacityItem[];
  };
  error?: string;
}

export interface TeamSeatPreviewResponse {
  ok: boolean;
  mode: string;
  seat_delta: number;
  before_seats?: Record<string, number>;
  after_seats?: Record<string, number>;
  amount_due_minor?: number;
  tax_minor?: number;
  amount_due_major?: number;
  currency?: string;
  default_payment_method?: {
    card_brand?: string;
    card_last4?: string;
  };
  change_effective_at?: string;
  active_until?: string;
  is_delinquent?: boolean;
  error?: string;
}

export interface TeamPullFullJobRecord {
  job_id: string;
  owner_email: string;
  status: "running" | "completed" | "failed" | "cancelled" | string;
  stage: string;
  cancel_requested?: boolean;
  created_at: string;
  updated_at: string;
  finished_at?: string;
  card_last4: string;
  bound_pm_id: string;
  previous_default_pm_id: string;
  auto_remove_card: boolean;
  card_removed: boolean;
  card_removal_verified: boolean;
  card_removal_error?: string;
  remaining_cards?: TeamOwnerPaymentCard[];
  node?: TeamPullCleanProxyNode | null;
  expand_result?: Record<string, unknown> | null;
  invited: string[];
  failed_invites: Array<{ email: string; error: string }>;
  join_task_id?: string;
  join_summary?: {
    task_id: string;
    status: string;
    total: number;
    succeeded: number;
    failed: number;
    cancelled: number;
  } | null;
  error?: string;
  logs: string[];
}
