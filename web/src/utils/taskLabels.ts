import { getLocale, type Locale } from "../store/localeStore";

export const TASK_KIND_SHORT_LABELS: Record<string, string> = {
  protocol_login: "协议登录",
  protocol_mfa: "开通 2FA",
  rotate_mfa: "修改 2FA",
  phone_verify: "手机接码",
  logout_devices: "踢出设备",
  promo_check: "优惠检测",
  liveness: "账号测活",
  iq_check: "智商检测",
  quota_check: "剩余额度",
  rebind: "邮箱换绑",
  device_auth: "设备码授权",
  set_group: "修改分组",
  pipeline: "组合流水线",
  register: "新号注册",
  password_update: "改密码",
  rt_auth: "RT 授权",
  rt_refresh: "RT 刷 AT",
  team_join: "Team 入空间",
};

export const TASK_KIND_FULL_LABELS: Record<string, string> = {
  protocol_login: "纯 HTTP 协议登录",
  protocol_mfa: "纯 HTTP 开通 2FA",
  rotate_mfa: "修改 / 换绑 2FA",
  phone_verify: "手机号接码验证",
  logout_devices: "踢出设备会话",
  promo_check: "优惠/Plus 检测",
  liveness: "账号测活",
  iq_check: "智商/降智检测",
  quota_check: "剩余额度查询",
  rebind: "官方邮箱换绑",
  device_auth: "设备码授权",
  set_group: "自动改分组",
  pipeline: "组合流水线",
  register: "浏览器新号注册",
  password_update: "GPT 改密码",
  rt_auth: "RT 授权",
  rt_refresh: "RT 刷新 AT",
  team_join: "Team 自动入空间",
};

export const TASK_KIND_SHORT_LABELS_EN: Record<string, string> = {
  protocol_login: "Login",
  protocol_mfa: "Enable 2FA",
  rotate_mfa: "Rotate 2FA",
  phone_verify: "Phone SMS",
  logout_devices: "Logout",
  promo_check: "Promo",
  liveness: "Liveness",
  iq_check: "IQ Probe",
  quota_check: "Quota",
  rebind: "Rebind",
  device_auth: "Device Auth",
  set_group: "Set Group",
  pipeline: "Pipeline",
  register: "Register",
  password_update: "Password",
  rt_auth: "RT Auth",
  rt_refresh: "RT -> AT",
  team_join: "Team Join",
};

export const TASK_KIND_FULL_LABELS_EN: Record<string, string> = {
  protocol_login: "Pure-HTTP Protocol Login",
  protocol_mfa: "Pure-HTTP Enable 2FA",
  rotate_mfa: "Rotate / Rebind 2FA",
  phone_verify: "Phone SMS Verification",
  logout_devices: "Logout Device Sessions",
  promo_check: "Promo / Plus Check",
  liveness: "Account Liveness Check",
  iq_check: "IQ / Degradation Probe",
  quota_check: "Remaining Quota Check",
  rebind: "Official Email Rebind",
  device_auth: "Device Code Auth",
  set_group: "Auto Set Group",
  pipeline: "Task Pipeline",
  register: "Browser Registration",
  password_update: "Update GPT Password",
  rt_auth: "Acquire Refresh Token",
  rt_refresh: "Refresh AT via RT",
  team_join: "Auto Join Team Workspace",
};

export function getTaskKindLabel(
  kind: string,
  variant: "short" | "full" = "short",
  locale: Locale = getLocale(),
): string {
  if (locale === "en") {
    const table = variant === "full" ? TASK_KIND_FULL_LABELS_EN : TASK_KIND_SHORT_LABELS_EN;
    return table[kind] || TASK_KIND_SHORT_LABELS_EN[kind] || kind;
  }
  const table = variant === "full" ? TASK_KIND_FULL_LABELS : TASK_KIND_SHORT_LABELS;
  return table[kind] || TASK_KIND_SHORT_LABELS[kind] || kind;
}
