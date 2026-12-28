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
};

export function getTaskKindLabel(kind: string, variant: "short" | "full" = "short"): string {
  const table = variant === "full" ? TASK_KIND_FULL_LABELS : TASK_KIND_SHORT_LABELS;
  return table[kind] || TASK_KIND_SHORT_LABELS[kind] || kind;
}
