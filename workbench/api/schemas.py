"""Pydantic request models for FastAPI endpoints."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ImportAccountsRequest(BaseModel):
    text: str = Field(..., description="多行账号文本或 JSON")
    default_group: str = Field("", description="可选默认分组")
    protect_existing_secrets: bool = Field(True, description="保护已有密码/2FA/RT 不被重复导入覆盖")


class ImportSessionsRequest(BaseModel):
    text: str = Field(..., description="Session JSON 或多行导出文本")


class SplitEmailsRequest(BaseModel):
    text: str
    mode: str = "dot"
    limit: int = Field(50, ge=1, le=1000)
    suffix: str = ""


class BatchEmailsRequest(BaseModel):
    emails: list[str] = Field(default_factory=list)


class BatchGroupRequest(BaseModel):
    emails: list[str] = Field(default_factory=list)
    group: str = "未分组"


class BatchNotesRequest(BaseModel):
    emails: list[str] = Field(default_factory=list)
    notes: str = ""
    append: bool = False


class AccountPatchRequest(BaseModel):
    group: str | None = None
    status: str | None = None
    account_type: str | None = None
    openai_password: str | None = None
    openai_totp_secret: str | None = None
    mail_api_url: str | None = None
    notes: str | None = None


class ExportRequest(BaseModel):
    format: str
    emails: list[str] | None = None
    name_prefix: str = ""
    promo_campaign: str = ""


class SubmitTaskRequest(BaseModel):
    emails: list[str] = Field(..., min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)


class InteractiveLaunchRequest(BaseModel):
    local_proxy: str = ""
    dynamic_proxy: str = ""


class SettingsUpdateRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class BatchProxyPrecheckRequest(BaseModel):
    proxies: list[str] = Field(default_factory=list)
    local_proxy: str = ""
    concurrency: int = Field(10, ge=1, le=50)
    check_stripe: bool = False


class HeroSmsStatusRequest(BaseModel):
    api_key: str = ""
    base_url: str = ""
    max_price: float | None = None


class TotpBatchRequest(BaseModel):
    text: str = ""


class SubmitCodeRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=12)


class RebindAccountRequest(BaseModel):
    new_email: str = Field(..., min_length=3)
    local_proxy: str = ""
    dynamic_proxy: str = ""
    use_proxy_pool: bool = False
    rename_account: bool = True


class CodexAuthRequest(BaseModel):
    mode: str = Field("oauth", description="oauth (标准 Codex CLI auth.json) / agent_identity (旧版)")
    local_proxy: str = ""
    dynamic_proxy: str = ""
    use_proxy_pool: bool = False
    verify_task: bool = True
    auto_relogin: bool = True


class DeviceCodeAuthRequest(BaseModel):
    user_code: str = Field(..., min_length=8, max_length=512)
    client: str = ""
    local_proxy: str = ""
    dynamic_proxy: str = ""
    use_proxy_pool: bool = False
    auto_relogin: bool = True
    auto_enable_setting: bool = True
    use_browser: bool = False
    allow_browser_fallback: bool = True
    headless: bool = True


class BatchCodexZipRequest(BaseModel):
    emails: list[str] = Field(..., min_length=1)
    mode: str = Field("oauth", description="oauth (标准 Codex CLI auth.json) / agent_identity (旧版)")
    concurrency: int = Field(4, ge=1, le=8)
    local_proxy: str = ""
    use_proxy_pool: bool = False
    verify_task: bool = True
    auto_relogin: bool = True


class CreateBackupRequest(BaseModel):
    label: str = Field("manual", max_length=32)
    compress: bool = True
    max_keep: int | None = Field(None, ge=1, le=100)


class DatabaseMaintenanceRequest(BaseModel):
    clean_orphans: bool = True
    sanitize_task_results: bool = True
    max_event_logs: int = Field(3000, ge=0, le=50000)
    vacuum: bool = True
    create_safety_backup: bool = True


class RevokeTeamInvitesRequest(BaseModel):
    emails: list[str] = Field(default_factory=list, description="要撤回的邀请邮箱列表；留空代表撤回全部待接受邀请")


class SyncPlanExpiryRequest(BaseModel):
    emails: list[str] = Field(default_factory=list, max_length=1000, description="留空则自动同步全部 Team/Plus/Pro 付费账号")
    auto_rt_refresh: bool = Field(True, description="Token 过期或 401 时自动使用已保存的 RT 静默换新")
    auto_downgrade_expired: bool = Field(True, description="若远端确认订阅已彻底失效掉回 Free，自动归位账号类型与状态")
    concurrency: int = Field(6, ge=1, le=12)


class PromoProbeRequest(BaseModel):
    coupons: list[str] = Field(default_factory=list, description="要检测的活动 ID 或 /p/ 短链列表")
    custom_coupons: str = Field("", description="可选逗号/换行分隔的活动 ID 或 chatgpt.com/p/XXXX 链接")
    include_v4: bool = Field(True, description="是否同时查询 v4 活动列表")
    auto_relogin: bool = Field(False, description="Token 过期时是否自动纯 HTTP 重登")
    merge_promos: bool = Field(True, description="是否将本次验证结果合并进账号已有优惠明细")
    save_result: bool = Field(True, description="是否写回数据库 Session")
