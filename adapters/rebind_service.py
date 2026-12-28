from __future__ import annotations

"""Server-backed ChatGPT email rebind flow.

The mutation is deliberately kept separate from the GUI.  Local account
indexes are migrated by the caller only after ``verify`` has returned a 2xx
response.
"""

from dataclasses import dataclass, field
import json
import re
import time
import uuid
from typing import Any, Callable

from core.core_utils import WIN_CHROME_OAI_LANGUAGE, decode_jwt_payload, first_non_empty, get_nested_record
from adapters.chatgpt_http_transport import (
    build_chatgpt_session as opll_build_chatgpt_session,
    fresh_http_session as opll_fresh_http_session,
    session_get_with_transport_fallback as opll_session_get_with_transport_fallback,
    session_post_with_transport_fallback as opll_session_post_with_transport_fallback,
)


CHATGPT_ORIGIN = "https://chatgpt.com"
ELIGIBILITY_PATH = "/backend-api/accounts/change_email/eligibility"
BEGIN_PATH = "/backend-api/accounts/change_email/begin"
VERIFY_PATH = "/backend-api/accounts/change_email/verify"
SESSION_PATH = "/api/auth/session"
DEFAULT_CLIENT_VERSION = "prod-46437587156517d920436051cb9ab60a95f0503a"
DEFAULT_CLIENT_BUILD = "9723596"


class RebindFlowError(RuntimeError):
    def __init__(self, code: str, message: str, *, http_status: int = 0) -> None:
        super().__init__(f"{code}: {message}")
        self.code = str(code or "REBIND_FAILED")
        self.message = str(message or "邮箱换绑失败")
        self.http_status = int(http_status or 0)


@dataclass
class RebindFlowResult:
    old_email: str
    new_email: str
    eligibility_type: str = ""
    confirmation: str = "verify_response"
    session_email: str = ""
    session_update: dict[str, Any] = field(default_factory=dict, repr=False)
    verification_response: dict[str, Any] = field(default_factory=dict, repr=False)
    session_refresh_error: str = ""
    official_verified: bool = True


def _response_detail(response: Any, limit: int = 360) -> str:
    try:
        payload = response.json()
    except Exception:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            detail = first_non_empty(error.get("code"), error.get("message"), payload.get("detail"))
        else:
            detail = first_non_empty(error, payload.get("detail"), payload.get("message"))
        if detail:
            return detail[:limit]
    text = re.sub(r"\s+", " ", str(getattr(response, "text", "") or "")).strip()
    return text[:limit]


def _json_payload(response: Any) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _session_email(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    account = payload.get("account") if isinstance(payload.get("account"), dict) else {}
    return first_non_empty(
        user.get("email"),
        account.get("email"),
        payload.get("email"),
    )


def session_email_from_update(update: Any) -> str:
    if not isinstance(update, dict):
        return ""
    direct = _session_email(update)
    if direct:
        return direct
    raw = update.get("session_json") or update.get("session")
    if isinstance(raw, dict):
        return _session_email(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return _session_email(json.loads(raw))
        except Exception:
            return ""
    return ""


class RebindProtocolClient:
    def __init__(
        self,
        access_token: str,
        storage_state_json: str | dict,
        *,
        proxy_url: str = "",
        session: Any = None,
        timeout: float = 30.0,
    ) -> None:
        self.access_token = str(access_token or "").strip()
        if not self.access_token:
            raise RebindFlowError("MISSING_SESSION", "当前账号缺少 Access Token")
        self.storage_state_json = storage_state_json
        self.proxy_url = str(proxy_url or "").strip()
        self.timeout = max(5.0, float(timeout or 30.0))
        self.session = session or opll_build_chatgpt_session(
            self.access_token,
            self.proxy_url,
            self.storage_state_json,
        )
        self.session_id = str(uuid.uuid4())
        auth = get_nested_record(decode_jwt_payload(self.access_token), "https://api.openai.com/auth")
        self.account_id = first_non_empty(auth.get("chatgpt_account_id"), auth.get("account_id"))

    def close(self) -> None:
        close_fn = getattr(self.session, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    def __enter__(self) -> "RebindProtocolClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def rebuilt(self, access_token: str, storage_state_json: str | dict) -> "RebindProtocolClient":
        return type(self)(
            access_token,
            storage_state_json,
            proxy_url=self.proxy_url,
            timeout=self.timeout,
        )

    def _headers(self, path: str, *, json_body: bool = False) -> dict[str, str]:
        headers = {
            "Accept": "*/*",
            "Authorization": f"Bearer {self.access_token}",
            "Referer": f"{CHATGPT_ORIGIN}/",
            "oai-session-id": self.session_id,
            "oai-client-version": DEFAULT_CLIENT_VERSION,
            "oai-client-build-number": DEFAULT_CLIENT_BUILD,
            "oai-language": WIN_CHROME_OAI_LANGUAGE,
            "x-openai-target-path": path,
            "x-openai-target-route": path,
        }
        if json_body:
            headers.update({"Content-Type": "application/json", "Origin": CHATGPT_ORIGIN})
        if self.account_id and path != ELIGIBILITY_PATH:
            headers["chatgpt-account-id"] = self.account_id
        return headers

    @staticmethod
    def _raise_http(step: str, response: Any) -> None:
        status = int(getattr(response, "status_code", 0) or 0)
        detail = _response_detail(response) or f"HTTP {status}"
        lowered = detail.casefold()
        if status in {401, 403} or "reauth" in lowered or "recent auth" in lowered:
            raise RebindFlowError("REAUTH_REQUIRED", f"{step} 需要重新登录确认：{detail}", http_status=status)
        raise RebindFlowError(f"{step.upper()}_FAILED", f"{step} HTTP {status}：{detail}", http_status=status)

    def eligibility(self) -> dict[str, Any]:
        response = opll_session_get_with_transport_fallback(
            self.session,
            f"{CHATGPT_ORIGIN}{ELIGIBILITY_PATH}",
            headers=self._headers(ELIGIBILITY_PATH),
            timeout=self.timeout,
        )
        if not 200 <= int(response.status_code) < 300:
            self._raise_http("eligibility", response)
        payload = _json_payload(response)
        if payload.get("eligible") is not True:
            eligibility_type = str(payload.get("eligibility_type") or "unknown")
            raise RebindFlowError("NOT_ELIGIBLE", f"当前账号不允许修改邮箱，类型={eligibility_type}")
        return payload

    def begin(self, new_email: str) -> dict[str, Any]:
        response = opll_session_post_with_transport_fallback(
            self.session,
            f"{CHATGPT_ORIGIN}{BEGIN_PATH}",
            headers=self._headers(BEGIN_PATH, json_body=True),
            json={"email": str(new_email or "").strip()},
            timeout=self.timeout,
        )
        if not 200 <= int(response.status_code) < 300:
            self._raise_http("begin", response)
        return _json_payload(response)

    def verify(self, new_email: str, code: str) -> dict[str, Any]:
        response = opll_session_post_with_transport_fallback(
            self.session,
            f"{CHATGPT_ORIGIN}{VERIFY_PATH}",
            headers=self._headers(VERIFY_PATH, json_body=True),
            json={"email": str(new_email or "").strip(), "code": str(code or "").strip()},
            timeout=self.timeout,
        )
        if not 200 <= int(response.status_code) < 300:
            self._raise_http("verify", response)
        return _json_payload(response)

    def refresh_cookie_session(self, expected_email: str, *, attempts: int = 4) -> dict[str, Any]:
        cookie_session = opll_fresh_http_session(self.session)
        try:
            cookie_session.headers.pop("Authorization", None)
            cookie_session.headers.pop("Content-Type", None)
            last_payload: dict[str, Any] = {}
            for attempt in range(max(1, int(attempts or 1))):
                try:
                    response = opll_session_get_with_transport_fallback(
                        cookie_session,
                        f"{CHATGPT_ORIGIN}{SESSION_PATH}",
                        headers={"Accept": "application/json", "Referer": f"{CHATGPT_ORIGIN}/"},
                        timeout=self.timeout,
                    )
                    if 200 <= int(response.status_code) < 300:
                        last_payload = _json_payload(response)
                        email = _session_email(last_payload)
                        if email and email.casefold() == str(expected_email or "").strip().casefold():
                            return {
                                "access_token": str(last_payload.get("accessToken") or ""),
                                "session_json": json.dumps(last_payload, ensure_ascii=False, indent=2),
                                "email": email,
                            }
                except Exception:
                    pass
                if attempt + 1 < max(1, int(attempts or 1)):
                    time.sleep(1.0 + attempt * 0.5)
            email = _session_email(last_payload)
            return {
                "access_token": str(last_payload.get("accessToken") or ""),
                "session_json": json.dumps(last_payload, ensure_ascii=False, indent=2) if last_payload else "",
                "email": email,
            }
        finally:
            close_fn = getattr(cookie_session, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass


def execute_rebind_flow(
    client: RebindProtocolClient,
    *,
    old_email: str,
    new_email: str,
    mail_reader: Any = None,
    stop_event: Any = None,
    session_refresher: Callable[[], dict[str, Any]] | None = None,
    stage_callback: Callable[[str, str], None] | None = None,
    target_email_callback: Callable[[str], None] | None = None,
    manual_code_provider: Callable[[str], str] | None = None,
    mail_timeout: float = 180.0,
) -> RebindFlowResult:
    def stage(code: str, message: str) -> None:
        if callable(stage_callback):
            stage_callback(code, message)

    def cancelled() -> bool:
        return bool(stop_event is not None and stop_event.is_set())

    resolved_new_email = str(new_email or "").strip()

    def eligibility_and_begin(active_client: RebindProtocolClient) -> tuple[dict[str, Any], set[str]]:
        nonlocal resolved_new_email
        stage("eligibility", "正在检查官方换绑资格")
        eligibility = active_client.eligibility()
        if cancelled():
            raise RebindFlowError("CANCELLED", "邮箱换绑已取消")
        if not resolved_new_email:
            stage("mailbox", "官方资格已通过，正在自动创建 Smailr 邮箱")
        if manual_code_provider is not None:
            baseline: set[str] = set()
        else:
            if mail_reader is None or not hasattr(mail_reader, "snapshot_code_message_ids"):
                raise RebindFlowError("MAIL_FAILED", "未配置验证码读取方式")
            try:
                baseline = set(mail_reader.snapshot_code_message_ids(limit=100))
            except Exception as exc:
                if cancelled():
                    raise RebindFlowError("CANCELLED", "邮箱换绑已取消") from exc
                mail_error = str(exc)
                lowered = mail_error.casefold()
                if "域名或套餐限制" in mail_error or (
                    any(marker in lowered for marker in ("等级", "level", "plan", "套餐"))
                    and any(marker in lowered for marker in ("域名", "domain"))
                ):
                    raise RebindFlowError(
                        "SMAILR_PLAN_RESTRICTED",
                        f"{mail_error}。当前 Smailr 账号不能自动创建该域名邮箱；请关闭“自动创建”并填写已有邮箱，或在 Smailr 使用当前等级可用的域名/套餐。",
                    ) from exc
                if "api key 权限不足" in lowered:
                    raise RebindFlowError(
                        "SMAILR_SCOPE_REQUIRED",
                        f"{mail_error}。API Key 需要 mailbox:read、mailbox:write、mail:read。",
                    ) from exc
                raise RebindFlowError("MAIL_FAILED", mail_error) from exc
        if not resolved_new_email:
            resolved_new_email = str(getattr(mail_reader, "mailbox_address", "") or "").strip()
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", resolved_new_email):
                raise RebindFlowError("MAIL_FAILED", "Smailr 自动创建邮箱后未返回有效地址")
            if resolved_new_email.casefold() == str(old_email or "").strip().casefold():
                raise RebindFlowError("MAIL_FAILED", "Smailr 自动创建的邮箱与当前邮箱相同")
            if callable(target_email_callback):
                target_email_callback(resolved_new_email)
            stage("target", f"Smailr 换绑目标邮箱：{resolved_new_email}")
        if cancelled():
            raise RebindFlowError("CANCELLED", "邮箱换绑已取消")
        stage("begin", "正在向新邮箱发送验证码")
        active_client.begin(resolved_new_email)
        return eligibility, baseline

    active_client = client
    try:
        eligibility, baseline_ids = eligibility_and_begin(active_client)
    except RebindFlowError as exc:
        if exc.code != "REAUTH_REQUIRED" or session_refresher is None:
            raise
        if cancelled():
            raise RebindFlowError("CANCELLED", "邮箱换绑已取消") from exc
        stage("reauth", "当前 Session 需要近期认证，正在重新登录")
        refreshed = session_refresher() or {}
        access_token = str(refreshed.get("access_token") or "").strip()
        storage_state_json = refreshed.get("storage_state_json") or ""
        if not access_token or not str(storage_state_json or "").strip():
            raise RebindFlowError("REAUTH_FAILED", "重新登录后未获得可用 Session") from exc
        active_client = client.rebuilt(access_token, storage_state_json)
        eligibility, baseline_ids = eligibility_and_begin(active_client)

    if manual_code_provider is not None:
        stage("manual-code", "验证码已发送，请输入收到的 6 位验证码")
        try:
            code = str(manual_code_provider(resolved_new_email) or "").strip()
        except Exception as exc:
            if cancelled():
                raise RebindFlowError("CANCELLED", "邮箱换绑已取消") from exc
            raise RebindFlowError("MANUAL_CODE_FAILED", str(exc)) from exc
        if cancelled() and not code:
            raise RebindFlowError("CANCELLED", "邮箱换绑已取消")
        if not code:
            raise RebindFlowError("MANUAL_CODE_REQUIRED", "未输入换绑验证码")
    else:
        stage("mail", "验证码已发送，正在等待 Smailr 新邮件")
        try:
            mail_result = mail_reader.wait_for_code(
                timeout=mail_timeout,
                poll_interval=3.0,
                stop_event=stop_event,
                exclude_message_ids=baseline_ids,
            )
        except TimeoutError as exc:
            raise RebindFlowError("MAIL_TIMEOUT", str(exc)) from exc
        except Exception as exc:
            if cancelled():
                raise RebindFlowError("CANCELLED", "邮箱换绑已取消") from exc
            raise RebindFlowError("MAIL_FAILED", str(exc)) from exc
        code = str((mail_result or {}).get("code") or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        if manual_code_provider is not None:
            raise RebindFlowError("MANUAL_CODE_INVALID", "请输入有效的 6 位换绑验证码")
        raise RebindFlowError("MAIL_FAILED", "Smailr 新邮件中未找到有效的 6 位验证码")
    if cancelled():
        raise RebindFlowError("CANCELLED", "邮箱换绑已取消")

    stage("verify", "正在提交验证码并完成官方换绑")
    verification = active_client.verify(resolved_new_email, code)
    stage("verified", "官方换绑接口已确认成功，正在复用当前 Cookie 刷新 Session")

    confirmation = "verify_response"
    session_email = ""
    session_update: dict[str, Any] = {}
    refresh_error = ""
    try:
        session_update = active_client.refresh_cookie_session(resolved_new_email)
        session_email = session_email_from_update(session_update)
        if session_email.casefold() == resolved_new_email.casefold():
            confirmation = "cookie_session"
    except Exception as exc:
        refresh_error = str(exc)[:300]

    session_update = dict(session_update or {})
    session_update.update({
        "rebind_official_verified": True,
        "rebind_confirmation": confirmation,
        "rebind_old_email": str(old_email or "").strip(),
        "rebind_new_email": resolved_new_email,
        "rebind_session_email": session_email,
        "rebind_verified_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "_quiet_result": True,
        "_preserve_account_status": True,
    })
    return RebindFlowResult(
        old_email=str(old_email or "").strip(),
        new_email=resolved_new_email,
        eligibility_type=str(eligibility.get("eligibility_type") or ""),
        confirmation=confirmation,
        session_email=session_email,
        session_update=session_update,
        verification_response=verification,
        session_refresh_error=refresh_error,
        official_verified=True,
    )
