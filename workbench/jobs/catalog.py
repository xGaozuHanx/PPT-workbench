"""Task metadata, pipeline node catalog, built-in presets, and error classifiers."""
from __future__ import annotations

from typing import Any

from core.task_control import TaskCancelledError
from workbench.protocol import DeviceAuthNeedsBrowserError, RtAuthNeedsBrowserError

TASK_KINDS: dict[str, dict[str, Any]] = {
    "protocol_login": {"label": "纯 HTTP 协议登录", "pool": "protocol", "default_concurrency": 4},
    "protocol_mfa": {"label": "纯 HTTP 开通 2FA", "pool": "protocol", "default_concurrency": 4},
    "rotate_mfa": {"label": "修改/换绑 2FA", "pool": "protocol", "default_concurrency": 4},
    "phone_verify": {"label": "手机号接码验证", "pool": "protocol", "default_concurrency": 2},
    "logout_devices": {"label": "踢出设备会话", "pool": "protocol", "default_concurrency": 4},
    "promo_check": {"label": "优惠/Plus 资格检测", "pool": "protocol", "default_concurrency": 4},
    "liveness": {"label": "账号测活", "pool": "protocol", "default_concurrency": 6},
    "iq_check": {"label": "账号智商检测", "pool": "protocol", "default_concurrency": 6},
    "quota_check": {"label": "剩余额度查询", "pool": "protocol", "default_concurrency": 6},
    "rebind": {"label": "官方邮箱换绑", "pool": "protocol", "default_concurrency": 1},
    "device_auth": {"label": "设备码授权", "pool": "protocol", "default_concurrency": 1},
    "set_group": {"label": "修改账号分组", "pool": "protocol", "default_concurrency": 8},
    "pipeline": {"label": "组合流水线", "pool": "protocol", "default_concurrency": 4},
    "register": {"label": "浏览器新号注册", "pool": "browser", "default_concurrency": 3},
    "password_update": {"label": "设置/更新 GPT 密码", "pool": "protocol", "default_concurrency": 2},
    "rt_auth": {"label": "获取 RT（纯 HTTP）", "pool": "protocol", "default_concurrency": 4},
    "rt_refresh": {"label": "RT 刷新 AT", "pool": "protocol", "default_concurrency": 6},
    "team_join": {"label": "Team 自动入空间", "pool": "protocol", "default_concurrency": 3},
}

PIPELINE_ALLOWED_STEPS = (
    "register",
    "protocol_login",
    "rt_refresh",
    "protocol_mfa",
    "rotate_mfa",
    "password_update",
    "phone_verify",
    "logout_devices",
    "liveness",
    "iq_check",
    "quota_check",
    "promo_check",
    "rt_auth",
    "set_group",
)

PIPELINE_NODE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "register",
        "label": "新号注册",
        "category": "account",
        "pool": "browser",
        "description": "使用浏览器/低流量混合模式自动注册 OpenAI 新号（支持 HeroSMS 接码与注册后自动开 2FA）",
        "default_config": {
            "headless": True,
            "low_traffic_api": False,
            "block_chatgpt_frontend": True,
            "auto_register_mfa": False,
            "signup_promo_campaign": "",
            "skip_post_register_trial_check": True,
        },
    },
    {
        "id": "protocol_login",
        "label": "协议登录 / 刷新 Session",
        "category": "account",
        "pool": "protocol",
        "description": "纯 HTTP 刷新或重新登录获取最新 Access Token 与 Cookie Session",
        "default_config": {
            "allow_cookie_refresh": True,
        },
    },
    {
        "id": "rt_refresh",
        "label": "RT 刷新 AT",
        "category": "account",
        "pool": "protocol",
        "description": "使用已保存的 Refresh Token (RT) 纯 HTTP 直接换取全新 Access Token，并自动覆盖保存轮转后的新 RT（无需 Cookie/2FA）",
        "default_config": {
            "only_if_expired": False,
        },
    },
    {
        "id": "protocol_mfa",
        "label": "开通 2FA",
        "category": "security",
        "pool": "protocol",
        "description": "纯 HTTP 绑定验证器 TOTP 2FA（已有密钥时默认跳过，激活后自动刷新 Session）",
        "default_config": {
            "force": False,
            "refresh_session_after_enable": True,
        },
    },
    {
        "id": "rotate_mfa",
        "label": "修改 / 换绑 2FA",
        "category": "security",
        "pool": "protocol",
        "description": "纯 HTTP 重新签发全新 TOTP 密钥并原子替换旧 2FA（旧密钥立即失效），自动重登刷新 Session",
        "default_config": {
            "refresh_session_after_enable": True,
        },
    },
    {
        "id": "password_update",
        "label": "设置 / 更新 GPT 密码",
        "category": "security",
        "pool": "protocol",
        "description": "优先通过纯 HTTP 邮箱 OTP 极速设置/重置 OpenAI 登录密码（无浏览器，自动生成 16 位强密码并落库），无邮箱来源或受阻时自动回退浏览器流程",
        "default_config": {
            "new_password": "",
            "auto_generate": True,
            "prefer_protocol": True,
            "allow_browser_fallback": True,
            "headless": True,
            "enable_mfa": False,
        },
    },
    {
        "id": "phone_verify",
        "label": "手机号接码",
        "category": "security",
        "pool": "protocol",
        "description": "纯 HTTP 探测是否需要手机验证，若触发 /add-phone 则自动通过 HeroSMS 取号接码完成验证（已验证自动跳过不扣费）",
        "default_config": {
            "country": 0,
            "max_attempts": 5,
            "sms_timeout": 90,
            "allow_protocol_relogin": True,
        },
    },
    {
        "id": "logout_devices",
        "label": "踢出设备",
        "category": "security",
        "pool": "protocol",
        "description": "纯 HTTP 踢出其他在线设备（保活当前会话）或一键注销全部设备并自动重登刷新干净 Session",
        "default_config": {
            "mode": "others",
            "relogin_after": True,
        },
    },
    {
        "id": "liveness",
        "label": "账号测活",
        "category": "check",
        "pool": "protocol",
        "description": "检测账号存活状态并识别最新套餐类型（Free / Plus / Team / Pro），可选自动清理已封禁号",
        "default_config": {
            "auto_relogin": False,
            "detect_plan": True,
            "auto_delete_deactivated": True,
        },
    },
    {
        "id": "iq_check",
        "label": "智商 / 降智检测",
        "category": "check",
        "pool": "protocol",
        "description": "默认使用 Codex 深度真探针校验模型路由与 low/high/max 思考预算梯度（识别真降智）；支持切换快速 Sentinel 体检（零额度消耗）",
        "default_config": {
            "mode": "deep",
            "auto_relogin": True,
            "check_models": True,
            "auto_delete_deactivated": True,
        },
    },
    {
        "id": "quota_check",
        "label": "剩余额度查询",
        "category": "check",
        "pool": "protocol",
        "description": "纯 HTTP 查询 Plus / Team / Pro 账号的 5 小时与周剩余额度、重置时间、限流状态与附加积分（不消耗对话额度）",
        "default_config": {
            "auto_relogin": True,
        },
    },
    {
        "id": "promo_check",
        "label": "优惠资格检测",
        "category": "check",
        "pool": "protocol",
        "description": "检测 Team / Plus / Go 预设活动及自定义兑换码（支持粘贴 chatgpt.com/p/XXXX 链接），同步拉取 v4 活动详情、历史兑换时间与账号地区",
        "default_config": {
            "coupons": ["team-1-month-free", "plus-1-month-free"],
            "custom_coupons": "",
            "auto_relogin": True,
            "include_v4": True,
            "only_unchecked": False,
            "skip_if_checked_within_hours": 0,
        },
    },
    {
        "id": "rt_auth",
        "label": "获取 RT（纯 HTTP）",
        "category": "action",
        "pool": "protocol",
        "description": "优先纯 HTTP PKCE 授权获取 Refresh Token (RT)，遇风控自动回退浏览器（支持批量并发）",
        "default_config": {
            "auto_relogin": True,
            "allow_browser_fallback": True,
            "headless": True,
        },
    },
    {
        "id": "set_group",
        "label": "自动改分组",
        "category": "action",
        "pool": "protocol",
        "description": "流水线执行到此步时自动将账号归类到指定分组（例如 已养号 / 已换绑）",
        "default_config": {
            "group": "已养号",
        },
    },
)

PIPELINE_DEFAULT_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "preset_new_account",
        "name": "新号一条龙（注册 → 2FA → 查优惠）",
        "builtin": True,
        "steps": [
            {"id": "register", "enabled": True, "config": {"headless": True, "block_chatgpt_frontend": True, "auto_register_mfa": False}},
            {"id": "protocol_mfa", "enabled": True, "config": {"refresh_session_after_enable": True}},
            {"id": "promo_check", "enabled": True, "config": {"coupons": ["team-1-month-free", "plus-1-month-free"], "auto_relogin": True}},
        ],
    },
    {
        "id": "preset_phone_and_rt",
        "name": "接码拿 RT（手机号接码 → 纯 HTTP 获取 RT）",
        "builtin": True,
        "steps": [
            {"id": "phone_verify", "enabled": True, "config": {"country": 0, "max_attempts": 5, "sms_timeout": 90}},
            {"id": "rt_auth", "enabled": True, "config": {"auto_relogin": True, "allow_browser_fallback": True, "headless": True}},
        ],
    },
    {
        "id": "preset_takeover_hardening",
        "name": "安全接管（登录 → 改2FA → 踢设备 → 测活）",
        "builtin": True,
        "steps": [
            {"id": "protocol_login", "enabled": True, "config": {"allow_cookie_refresh": False}},
            {"id": "rotate_mfa", "enabled": True, "config": {"refresh_session_after_enable": True}},
            {"id": "logout_devices", "enabled": True, "config": {"mode": "others", "relogin_after": True}},
            {"id": "liveness", "enabled": True, "config": {"auto_relogin": False, "detect_plan": True}},
        ],
    },
    {
        "id": "preset_sms_codex_prep",
        "name": "接码养号（登录 → 手机接码 → 开通2FA）",
        "builtin": True,
        "steps": [
            {"id": "protocol_login", "enabled": True, "config": {"allow_cookie_refresh": True}},
            {"id": "phone_verify", "enabled": True, "config": {"country": 0, "max_attempts": 5, "sms_timeout": 90}},
            {"id": "protocol_mfa", "enabled": True, "config": {"refresh_session_after_enable": True}},
        ],
    },
    {
        "id": "preset_health_and_promo",
        "name": "老号体检（测活 → 补2FA → 查优惠）",
        "builtin": True,
        "steps": [
            {"id": "liveness", "enabled": True, "config": {"auto_relogin": True, "detect_plan": True, "auto_delete_deactivated": True}},
            {"id": "protocol_mfa", "enabled": True, "config": {"force": False, "refresh_session_after_enable": True}},
            {"id": "promo_check", "enabled": True, "config": {"coupons": ["team-1-month-free", "plus-1-month-free"], "auto_relogin": True}},
        ],
    },
    {
        "id": "preset_buy_account_wash",
        "name": "买号彻底洗白（登录 → 改2FA → 随机改密 → 全设备登出 → 拿RT → 测活）",
        "builtin": True,
        "steps": [
            {"id": "protocol_login", "enabled": True, "config": {"allow_cookie_refresh": False}},
            {"id": "rotate_mfa", "enabled": True, "config": {"refresh_session_after_enable": True}},
            {"id": "password_update", "enabled": True, "config": {"auto_generate": True, "headless": True}},
            {"id": "logout_devices", "enabled": True, "config": {"mode": "all", "relogin_after": True}},
            {"id": "rt_auth", "enabled": True, "config": {"auto_relogin": False, "allow_browser_fallback": True, "headless": True}},
            {"id": "liveness", "enabled": True, "config": {"auto_relogin": False, "detect_plan": True}},
        ],
    },
    {
        "id": "preset_batch_rt_prep",
        "name": "批量补齐 RT（纯 HTTP 拿 RT → 测活验证）",
        "builtin": True,
        "steps": [
            {"id": "rt_auth", "enabled": True, "config": {"auto_relogin": True, "allow_browser_fallback": True, "headless": True}},
            {"id": "liveness", "enabled": True, "config": {"auto_relogin": False, "detect_plan": True}},
        ],
    },
)

_RETRYABLE_PROXY_KEYWORDS = (
    "proxy",
    "代理",
    "curl: (",
    "tls",
    "ssl",
    "openssl",
    "timed out",
    "timeout",
    "connection reset",
    "connection refused",
    "connection aborted",
    "remote end closed",
    "cloudflare",
    "just a moment",
    "cf-mitigated",
    "bad gateway",
    "gateway timeout",
    "service unavailable",
    "too many requests",
    "429",
    "502",
    "503",
    "504",
    "eof occurred",
    "tunnel connection failed",
    "socks",
    "could not resolve",
)

_NON_RETRYABLE_AUTH_KEYWORDS = (
    "密码错误",
    "incorrect password",
    "wrong password",
    "invalid_grant",
    "account_deactivated",
    "account_deleted",
    "deactivated",
    "banned",
    "已封禁",
    "已停用",
    "缺少 access token",
    "新密码至少",
    "验证码无效",
    "invalid code",
    "wrong_email_otp_code",
    "max_check_attempts",
    "未提供 totp 密钥",
    "deviceauth_",
    "设备码已过期",
    "设备码无效",
    "设备码错误",
    "设备码格式无效",
    "要求手机验证",
    "codex 设备码登录",
    "余额保护触发",
)

_ACCOUNT_DEACTIVATED_MARKERS = (
    "account_deactivated",
    "account_deleted",
    "deleted or deactivated",
    "account has been deactivated",
    "已被 openai 停用",
    "已删除或停用",
)

_MFA_CREDENTIAL_ERROR_MARKERS = (
    "2fa 验证码被拒绝",
    "incorrect_code",
    "已开启 2fa，但未提供 totp",
    "缺少 totp 密钥",
)


def is_account_deactivated_error(text: str) -> bool:
    """Return True only when text explicitly reports an OpenAI account deactivation/ban."""
    msg = str(text or "").strip().lower()
    if not msg:
        return False
    return any(marker in msg for marker in _ACCOUNT_DEACTIVATED_MARKERS)


def is_mfa_credential_error(text: str) -> bool:
    """Return True when login failed due to missing or rejected TOTP 2FA secret."""
    msg = str(text or "").strip().lower()
    if not msg:
        return False
    return any(marker in msg for marker in _MFA_CREDENTIAL_ERROR_MARKERS)


def is_retryable_proxy_error(exc: Exception) -> bool:
    """Return True if an exception looks like a transient proxy/TLS/CF/network failure."""
    if isinstance(exc, (TaskCancelledError, ValueError, DeviceAuthNeedsBrowserError, RtAuthNeedsBrowserError)):
        return False
    if any(cls.__name__.startswith("HeroSms") for cls in type(exc).__mro__):
        return False
    msg = str(exc or "").lower()
    if "herosms" in msg or "hero-sms" in msg or "hero_sms" in msg:
        return False
    if any(k in msg for k in _NON_RETRYABLE_AUTH_KEYWORDS):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
        return True
    return any(k in msg for k in _RETRYABLE_PROXY_KEYWORDS)
