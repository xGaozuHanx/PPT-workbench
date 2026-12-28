from __future__ import annotations

import dataclasses
import re
from datetime import datetime


def current_local_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclasses.dataclass
class MailAccount:
    email: str
    password: str
    client_id: str
    refresh_token: str
    raw: str
    account_type: str = "free"
    status: str = ""
    openai_rt: str = ""
    auth_phone_number: str = ""
    auth_phone_sms_url: str = ""
    group: str = "未分组"
    imported_session: dict = dataclasses.field(default_factory=dict)
    mail_api_url: str = ""
    # GPT/OpenAI 登录凭据与邮箱凭据必须分开保存。现有 MFA 只能识别为已启用，
    # 验证器密钥仅在本程序新开通 MFA 时记录。
    openai_password: str = ""
    openai_mfa_enabled: bool = False
    openai_mfa_method: str = ""
    openai_totp_secret: str = ""
    created_at: str = dataclasses.field(default_factory=current_local_iso)
    updated_at: str = dataclasses.field(default_factory=current_local_iso)
    last_activity: str = "加入账号列表"
    notes: str = ""


@dataclasses.dataclass
class PhoneEntry:
    number: str
    sms_url: str
    status: str = "可用"
    last_code: str = ""
    last_error: str = ""
    receive_count: int = 0


@dataclasses.dataclass
class PaymentCard:
    card: str
    month: str
    year: str
    cvv: str
    status: str = "未用"


@dataclasses.dataclass(frozen=True)
class ProxyHealthResult:
    success: bool
    ip: str = ""
    country: str = ""
    region: str = ""
    city: str = ""
    timezone: str = ""
    org: str = ""
    chatgpt_status: int = 0
    stripe_status: int = 0
    failed_stage: str = ""
    error: str = ""

    @property
    def location(self) -> str:
        return "/".join(part for part in (self.country, self.region, self.city) if part)

    @property
    def summary(self) -> str:
        if not self.success:
            detail = f": {self.error}" if self.error else ""
            return f"检测失败[{self.failed_stage or 'unknown'}]{detail}"
        return " ".join(
            part
            for part in (
                self.ip,
                self.location,
                self.timezone,
                self.org,
                f"ChatGPT={self.chatgpt_status}",
                f"Stripe={self.stripe_status}",
            )
            if part
        )


@dataclasses.dataclass
class LogRecord:
    seq: int
    time_text: str
    message: str
    email: str = ""
    scope: str = "global"


@dataclasses.dataclass
class DeviceFingerprint:
    user_agent: str
    locale: str
    languages: list[str]
    timezone: str
    viewport_width: int
    viewport_height: int
    screen_width: int
    screen_height: int
    outer_width: int
    outer_height: int
    device_scale_factor: float
    hardware_concurrency: int
    device_memory: int
    platform: str
    vendor: str = "Google Inc."
    max_touch_points: int = 0

    @property
    def accept_language(self) -> str:
        if not self.languages:
            return self.locale
        return ",".join([self.languages[0], *[f"{lang};q={max(0.5, 0.9 - i * 0.1):.1f}" for i, lang in enumerate(self.languages[1:], start=0)]])

    @property
    def chrome_major(self) -> str:
        match = re.search(r"Chrome/(\d+)", self.user_agent)
        return match.group(1) if match else "146"

    @property
    def chrome_full(self) -> str:
        match = re.search(r"Chrome/([\d.]+)", self.user_agent)
        return match.group(1) if match else "146.0.0.0"


class AmountMismatchError(RuntimeError):
    def __init__(self, target_amount: str, actual_amount: str, stripe_amount_source: str):
        self.target_amount = target_amount
        self.actual_amount = actual_amount
        self.stripe_amount_source = stripe_amount_source
        super().__init__(f"金额不匹配: 目标 {target_amount}, 实际 {actual_amount}")


class ProxyExitCheckError(RuntimeError):
    def __init__(self, message: str, status: str = "代理检测失败"):
        self.status = status
        super().__init__(message)


class AuthAccountStateError(RuntimeError):
    def __init__(self, message: str, status: str = "邮箱不可用"):
        self.status = status
        super().__init__(message)


class AccountFatalError(RuntimeError):
    """账号级致命错误（停用/密码不可用等），GUI 应将该账号从列表移除。"""

