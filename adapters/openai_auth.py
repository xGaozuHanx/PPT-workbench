from __future__ import annotations

"""OpenAI 认证：接口地址、sentinel 计算与 JSON 认证流程。"""

import base64
import hashlib
import json
import random
import re
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
import requests
from core.app_models import AuthAccountStateError
from core.core_utils import (
    DEFAULT_USER_AGENT,
    WIN_CHROME_ACCEPT_LANGUAGE,
    WIN_CHROME_OAI_LANGUAGE,
    WIN_CHROME_SEC_CH_UA,
    WIN_CHROME_SEC_CH_UA_FULL_VERSION_LIST,
    WIN_CHROME_SEC_CH_UA_MOBILE,
    WIN_CHROME_SEC_CH_UA_PLATFORM,
    WIN_CHROME_SEC_CH_UA_PLATFORM_VERSION,
    decode_jwt_payload,
    first_non_empty,
    get_nested_record,
    pkce_code_challenge,
    random_urlsafe_string,
)
from adapters.mail_core import HotmailOtpReader


AUTH_BASE_URL = "https://auth.openai.com"


AUTH_AUTHORIZE_CONTINUE_URL = f"{AUTH_BASE_URL}/api/accounts/authorize/continue"


AUTH_EMAIL_OTP_SEND_URL = f"{AUTH_BASE_URL}/api/accounts/email-otp/send"


AUTH_EMAIL_OTP_VALIDATE_URL = f"{AUTH_BASE_URL}/api/accounts/email-otp/validate"


AUTH_WORKSPACE_SELECT_URL = f"{AUTH_BASE_URL}/api/accounts/workspace/select"


AUTH_PHONE_SEND_URL = f"{AUTH_BASE_URL}/api/accounts/add-phone/send"


AUTH_PHONE_OTP_VALIDATE_URL = f"{AUTH_BASE_URL}/api/accounts/phone-otp/validate"


AUTH_OAUTH_TOKEN_URLS = [
    f"{AUTH_BASE_URL}/api/oauth/oauth2/token",
    f"{AUTH_BASE_URL}/oauth/token",
]


DEFAULT_REDIRECT_URI = "http://localhost:1455/auth/callback"


DEFAULT_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"


AUTH_ACCOUNT_DEACTIVATED_HINT = (
    "OpenAI 返回 account_deactivated：该邮箱对应的 OpenAI 账号已被删除或停用，"
    "不能继续登录/注册。请从邮箱池剔除这个邮箱，换未注册且未封禁的新邮箱。"
)


def is_openai_account_deactivated_error(value) -> bool:
    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False)
        except Exception:
            text = str(value)
    else:
        text = str(value or "")
    lowered = text.lower()
    return "account_deactivated" in lowered or "deleted or deactivated" in lowered


def normalize_openai_auth_record(email_addr: str, payload: dict) -> dict:
    access_token = str(payload.get("access_token") or "")
    refresh_token = str(payload.get("refresh_token") or "")
    id_token = str(payload.get("id_token") or "")
    if not access_token:
        raise RuntimeError(f"token响应缺少 access_token: keys={sorted(payload.keys())}")
    if not refresh_token:
        raise RuntimeError(f"token响应缺少 refresh_token: keys={sorted(payload.keys())}")
    if not id_token:
        raise RuntimeError(f"token响应缺少 id_token: keys={sorted(payload.keys())}")
    access_claims = decode_jwt_payload(access_token)
    id_claims = decode_jwt_payload(id_token)
    auth_claim = get_nested_record(access_claims, "https://api.openai.com/auth")
    id_auth_claim = get_nested_record(id_claims, "https://api.openai.com/auth")
    account_id = first_non_empty(auth_claim.get("chatgpt_account_id"), id_auth_claim.get("chatgpt_account_id"))
    exp = int(access_claims.get("exp") or 0)
    if not account_id:
        raise RuntimeError(f"token中缺少 account_id: keys={sorted(access_claims.keys())}")
    if not exp:
        raise RuntimeError(f"access_token中缺少 exp: keys={sorted(access_claims.keys())}")
    return {
        "access_token": access_token,
        "account_id": account_id,
        "disabled": False,
        "email": first_non_empty(id_claims.get("email"), access_claims.get("email"), email_addr),
        "expired": datetime.fromtimestamp(exp, timezone.utc).isoformat().replace("+00:00", "Z"),
        "id_token": id_token,
        "last_refresh": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "refresh_token": refresh_token,
        "type": "codex",
        "websockets": False,
    }


def normalize_auth_continue_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text if text.startswith("http") else urljoin(AUTH_BASE_URL, text)


def performance_now_ms() -> int:
    return time.perf_counter_ns() // 1_000_000


def base64_json(value) -> str:
    return base64.b64encode(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).decode("ascii")


def sentinel_hash_hex(value: str) -> str:
    hash_value = 2166136261
    for char in value:
        hash_value ^= ord(char)
        hash_value = (hash_value * 16777619) & 0xFFFFFFFF
    hash_value ^= hash_value >> 16
    hash_value = (hash_value * 2246822507) & 0xFFFFFFFF
    hash_value ^= hash_value >> 13
    hash_value = (hash_value * 3266489909) & 0xFFFFFFFF
    hash_value ^= hash_value >> 16
    return f"{hash_value & 0xFFFFFFFF:08x}"


def collect_sentinel_fingerprint_data(sid: str) -> list:
    return [
        1366 + 768,
        datetime.now().astimezone().strftime("%a %b %d %Y %H:%M:%S GMT%z (%Z)"),
        4294967296,
        random.random(),
        DEFAULT_USER_AGENT,
        "https://sentinel.openai.com/sentinel/20260219f9f6/sdk.js",
        "20260219f9f6",
        WIN_CHROME_OAI_LANGUAGE,
        "en-US,en",
        random.random(),
        random.choice([
            f"userAgent−{DEFAULT_USER_AGENT}",
            f"language−{WIN_CHROME_OAI_LANGUAGE}",
            "hardwareConcurrency−8",
        ]),
        "location",
        random.choice(["window", "self", "document", "navigator", "location", "screen", "history"]),
        performance_now_ms(),
        sid,
        "sv",
        8,
        int(time.time() * 1000),
        0,
        1,
        1,
        0,
        0,
        0,
        1,
    ]


def generate_sentinel_answer(seed: str, difficulty: str) -> str:
    started = performance_now_ms()
    sid = str(uuid.uuid4())
    data = collect_sentinel_fingerprint_data(sid)
    for attempt in range(500000):
        data[3] = attempt
        data[9] = round(performance_now_ms() - started)
        encoded = base64_json(data)
        digest = sentinel_hash_hex(seed + encoded)
        if digest[:len(difficulty)] <= difficulty:
            return f"{encoded}~S"
    return "wQ8Lk5FbGpA2NcR9dShT6gYjU7VxZ4D" + base64_json("max attempts exceeded")


def openai_browser_headers(extra: dict | None = None) -> dict:
    headers = {
        "user-agent": DEFAULT_USER_AGENT,
        "accept-language": WIN_CHROME_ACCEPT_LANGUAGE,
        "sec-ch-ua": WIN_CHROME_SEC_CH_UA,
        "sec-ch-ua-full-version-list": WIN_CHROME_SEC_CH_UA_FULL_VERSION_LIST,
        "sec-ch-ua-mobile": WIN_CHROME_SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": WIN_CHROME_SEC_CH_UA_PLATFORM,
        "sec-ch-ua-platform-version": WIN_CHROME_SEC_CH_UA_PLATFORM_VERSION,
        "sec-ch-viewport-width": '"1365"',
    }
    if extra:
        headers.update(extra)
    return headers


class OpenAIJsonAuthFlow:
    def __init__(self, account: MailAccount, log, phone_provider=None, input_callback=None, proxy_url: str = ""):
        self.account = account
        self.log = log
        self.phone_provider = phone_provider
        self.input_callback = input_callback
        self.session = requests.Session()
        self.session.trust_env = False
        self.proxy_url = proxy_url
        if proxy_url:
            self.session.proxies.update({"http": proxy_url, "https": proxy_url})
        self.state = ""
        self.code_verifier = ""
        self.device_id = ""
        self.email_otp_requested_at = 0.0

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    def __enter__(self) -> "OpenAIJsonAuthFlow":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _headers(self, extra: dict | None = None) -> dict:
        return openai_browser_headers(extra)

    def _format_error_response(self, response: requests.Response) -> str:
        body = response.text
        try:
            payload = response.json()
            error = payload.get("error") if isinstance(payload, dict) else None
            code = error.get("code") if isinstance(error, dict) else error
            if code:
                return f"{response.status_code} code={code}"
        except Exception:
            pass
        return f"{response.status_code} body={body[:500]}"

    def _read_cookie(self, url: str, key: str) -> str:
        host = str(urlparse(url).hostname or "").strip().lower()
        for cookie in self.session.cookies:
            if cookie.name != key:
                continue
            domain = str(cookie.domain or "").lstrip(".").lower()
            if not domain or (host and (host == domain or host.endswith(f".{domain}"))):
                return cookie.value
        return ""

    def _prepare_login_url(self) -> str:
        self.state = random_urlsafe_string(24)
        self.code_verifier = random_urlsafe_string(64)
        query = urlencode({
            "client_id": DEFAULT_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": DEFAULT_REDIRECT_URI,
            "scope": "openid email profile offline_access",
            "state": self.state,
            "code_challenge": pkce_code_challenge(self.code_verifier),
            "code_challenge_method": "S256",
            "prompt": "login",
            "id_token_add_organizations": "true",
            "codex_cli_simplified_flow": "true",
            "login_hint": self.account.email,
        })
        return f"{AUTH_BASE_URL}/oauth/authorize?{query}"

    def _fetch_sentinel_token(self, flow: str) -> str:
        requirement_seed = str(random.random())
        req_token = f"gAAAAAC{generate_sentinel_answer(requirement_seed, '0')}"
        response = self.session.post(
            "https://sentinel.openai.com/backend-api/sentinel/req",
            headers={"content-type": "application/json", "user-agent": DEFAULT_USER_AGENT},
            json={"p": req_token, "id": self.device_id, "flow": flow},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"请求 sentinel requirements 失败: {response.status_code} body={response.text[:300]}")
        requirements = response.json()
        if (requirements.get("turnstile") or {}).get("dx"):
            raise RuntimeError("当前 OpenAI 登录触发 Turnstile，服务器无浏览器模式暂不能自动通过")
        pow_data = requirements.get("proofofwork") or {}
        proof = None
        if pow_data.get("required") and pow_data.get("seed") and pow_data.get("difficulty"):
            proof = f"gAAAAAB{generate_sentinel_answer(str(pow_data['seed']), str(pow_data['difficulty']))}"
        return json.dumps({"p": proof, "t": None, "c": requirements.get("token"), "id": self.device_id, "flow": flow}, separators=(",", ":"))

    def _authorize_continue(self) -> str:
        sentinel_token = self._fetch_sentinel_token("authorize_continue")
        response = self.session.post(
            AUTH_AUTHORIZE_CONTINUE_URL,
            headers=self._headers({
                "content-type": "application/json",
                "openai-sentinel-token": sentinel_token,
            }),
            json={"username": {"kind": "email", "value": self.account.email}},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"AuthorizeContinue请求失败: {self._format_error_response(response)}")
        return normalize_auth_continue_url(str(response.json().get("continue_url") or ""))

    def _send_email_otp(self) -> str:
        response = self.session.get(
            AUTH_EMAIL_OTP_SEND_URL,
            headers=self._headers({"accept": "application/json", "referer": f"{AUTH_BASE_URL}/log-in"}),
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"EmailOtpSend请求失败: {self._format_error_response(response)}")
        self.email_otp_requested_at = time.time()
        return normalize_auth_continue_url(str(response.json().get("continue_url") or ""))

    def _email_otp_validate(self) -> str:
        last_error = ""
        for attempt in range(1, 3):
            otp_reader = HotmailOtpReader(
                self.account,
                self.log,
                "",
                fallback_proxy_url=self.proxy_url,
            )
            try:
                code = otp_reader.wait_for_code(self.email_otp_requested_at or time.time() - 10)
            except Exception as exc:
                self.log(f"获取验证码失败: {exc}")
                raise
            finally:
                otp_reader.close()
            response = self.session.post(
                AUTH_EMAIL_OTP_VALIDATE_URL,
                headers=self._headers({
                    "accept": "application/json",
                    "content-type": "application/json",
                    "origin": AUTH_BASE_URL,
                    "referer": f"{AUTH_BASE_URL}/email-verification",
                }),
                json={"code": code},
                timeout=30,
            )
            if response.ok:
                return normalize_auth_continue_url(str(response.json().get("continue_url") or ""))
            last_error = self._format_error_response(response)
            if is_openai_account_deactivated_error(last_error):
                raise AuthAccountStateError(f"EmailOtpValidate请求失败: {AUTH_ACCOUNT_DEACTIVATED_HINT}")
            if "wrong_email_otp_code" not in last_error or attempt >= 2:
                raise RuntimeError(f"EmailOtpValidate请求失败: {last_error}")
            self.log("验证码疑似过期或取错，重新发码后重试")
            self._send_email_otp()
            time.sleep(2)
        raise RuntimeError(f"EmailOtpValidate请求失败: {last_error or 'unknown'}")

    def _resolve_workspace_id(self) -> str:
        cookie = self._read_cookie(AUTH_BASE_URL, "oai-client-auth-session")
        if not cookie:
            raise RuntimeError("未找到 oai-client-auth-session cookie，无法提取 workspace")
        encoded = cookie.split(".")[0]
        encoded += "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded).decode("utf-8"))
        workspaces = payload.get("workspaces") or []
        workspace = next((item for item in workspaces if isinstance(item, dict) and item.get("kind") == "personal"), None)
        if not workspace and workspaces:
            workspace = workspaces[0]
        workspace_id = workspace.get("id") if isinstance(workspace, dict) else ""
        if not workspace_id:
            raise RuntimeError(f"当前会话未发现 workspace: keys={sorted(payload.keys())}")
        return str(workspace_id)

    def _select_workspace(self, consent_url: str) -> str:
        self.session.get(
            consent_url,
            headers=self._headers({
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "referer": f"{AUTH_BASE_URL}/email-verification",
            }),
            timeout=30,
        )
        workspace_id = self._resolve_workspace_id()
        response = self.session.post(
            AUTH_WORKSPACE_SELECT_URL,
            headers=self._headers({
                "accept": "application/json",
                "content-type": "application/json",
                "origin": AUTH_BASE_URL,
                "referer": consent_url,
            }),
            json={"workspace_id": workspace_id},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"WorkspaceSelect请求失败: {self._format_error_response(response)}")
        return normalize_auth_continue_url(str(response.json().get("continue_url") or ""))

    def _send_phone_otp(self, phone_number: str) -> str:
        response = self.session.post(
            AUTH_PHONE_SEND_URL,
            headers=self._headers({
                "accept": "application/json",
                "content-type": "application/json",
                "origin": AUTH_BASE_URL,
                "referer": f"{AUTH_BASE_URL}/add-phone",
            }),
            json={"phone_number": phone_number},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"SendPhoneOtp请求失败: {self._format_error_response(response)}")
        return normalize_auth_continue_url(str(response.json().get("continue_url") or ""))

    def _validate_phone_otp(self, code: str) -> str:
        response = self.session.post(
            AUTH_PHONE_OTP_VALIDATE_URL,
            headers=self._headers({
                "accept": "application/json",
                "content-type": "application/json",
                "origin": AUTH_BASE_URL,
                "referer": f"{AUTH_BASE_URL}/phone-verification",
            }),
            json={"code": code},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"PhoneOtpValidate请求失败: {self._format_error_response(response)}")
        return normalize_auth_continue_url(str(response.json().get("continue_url") or ""))

    def _handle_add_phone(self) -> str:
        if self.phone_provider:
            last_error = ""
            for _attempt in range(10):
                phone = self.phone_provider("next", self.account.email, "")
                if not phone:
                    if last_error:
                        self.log(f"手机号池没有可用手机号，改为手动输入: {last_error}")
                    else:
                        self.log("手机号池为空或没有可用手机号，改为手动输入")
                    break
                phone_number = str(phone.get("number") or "").strip()
                self.log(f"提交手机号: {phone_number}")
                try:
                    self._send_phone_otp(phone_number)
                    code = self.phone_provider("code", self.account.email, phone)
                    if not code:
                        raise RuntimeError("短信链接未读取到验证码")
                    self.log(f"读取到短信验证码: {code}")
                    return self._validate_phone_otp(str(code))
                except Exception as exc:
                    last_error = str(exc)
                    self.phone_provider("bad", self.account.email, {**phone, "error": last_error})
                    self.log(f"手机号 {phone_number} 不可用，切换下一个: {last_error}")
                    continue

        if not self.input_callback:
            raise RuntimeError("未配置手机号池，也未配置手动输入回调")
        phone_number = self.input_callback("phone", self.account.email, "请输入手机号（包含国家码，例如 +1xxxxxxxxxx）")
        if not phone_number:
            raise RuntimeError("已取消手机号输入")
        self.log(f"提交手机号: {phone_number}")
        self._send_phone_otp(phone_number)
        code = self.input_callback("phone-code", self.account.email, f"请输入 {phone_number} 收到的短信验证码")
        if not code:
            raise RuntimeError("已取消短信验证码输入")
        self.log("提交短信验证码")
        return self._validate_phone_otp(code)

    def _extract_auth_result(self, callback_url: str) -> dict:
        parsed = urlparse(callback_url)
        query = parse_qs(parsed.query)
        code = (query.get("code") or [""])[0]
        state = (query.get("state") or [""])[0]
        if not code:
            raise RuntimeError(f"callback 中缺少 code: {callback_url}")
        if not state:
            raise RuntimeError(f"callback 中缺少 state: {callback_url}")
        if self.state and state != self.state:
            raise RuntimeError(f"callback state 不匹配: expected={self.state} actual={state}")
        return {"callback_url": callback_url, "code": code, "state": state}

    def _follow_oauth_redirects(self, start_url: str) -> dict:
        current_url = start_url
        for _ in range(10):
            response = self.session.get(
                current_url,
                allow_redirects=False,
                headers=self._headers({"accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}),
                timeout=30,
            )
            location = response.headers.get("location")
            if location:
                next_url = urljoin(current_url, location)
                if next_url.startswith(f"{AUTH_BASE_URL}/add-phone"):
                    current_url = self._handle_add_phone()
                    continue
                if next_url.startswith(DEFAULT_REDIRECT_URI):
                    return self._extract_auth_result(next_url)
                current_url = next_url
                continue
            if response.url.startswith(f"{AUTH_BASE_URL}/add-phone"):
                current_url = self._handle_add_phone()
                continue
            if response.url.startswith(DEFAULT_REDIRECT_URI):
                return self._extract_auth_result(response.url)
            raise RuntimeError(f"OAuth跳转未到达callback: status={response.status_code} url={response.url}")
        raise RuntimeError(f"OAuth跳转次数过多，最后停在: {current_url}")

    def _exchange_code_for_token(self, code: str) -> dict:
        last_error = ""
        for token_url in AUTH_OAUTH_TOKEN_URLS:
            response = self.session.post(
                token_url,
                headers=self._headers({
                    "accept": "application/json",
                    "content-type": "application/x-www-form-urlencoded",
                    "sec-fetch-dest": "empty",
                    "sec-fetch-mode": "cors",
                    "sec-fetch-site": "same-site",
                }),
                data={
                    "grant_type": "authorization_code",
                    "client_id": DEFAULT_CLIENT_ID,
                    "code": code,
                    "redirect_uri": DEFAULT_REDIRECT_URI,
                    "code_verifier": self.code_verifier,
                },
                timeout=30,
            )
            if not response.ok:
                last_error = f"endpoint={token_url} {self._format_error_response(response)}"
                continue
            return normalize_openai_auth_record(self.account.email, response.json())
        raise RuntimeError(f"Code换Token失败: {last_error}")

    def run(self) -> dict:
        self.log(f"开始 OpenAI 邮箱验证码授权: {self.account.email}")
        oauth_url = self._prepare_login_url()
        response = self.session.get(
            oauth_url,
            allow_redirects=True,
            headers=self._headers({
                "accept-encoding": "gzip, deflate",
                "sec-fetch-dest": "document",
                "sec-fetch-mode": "navigate",
                "sec-fetch-site": "none",
            }),
            timeout=60,
        )
        if not response.ok:
            raise RuntimeError(f"OauthUrl请求失败: {response.status_code}")
        if response.url.startswith(DEFAULT_REDIRECT_URI):
            result = self._extract_auth_result(response.url)
            return self._exchange_code_for_token(result["code"])

        allowed_start_urls = {
            f"{AUTH_BASE_URL}/log-in",
            f"{AUTH_BASE_URL}/email-verification",
            f"{AUTH_BASE_URL}/sign-in-with-chatgpt/codex/consent",
            f"{AUTH_BASE_URL}/add-phone",
        }
        if response.url not in allowed_start_urls and not response.url.startswith(f"{AUTH_BASE_URL}/add-phone"):
            raise RuntimeError(f"OauthUrl重定向到错误的URL: {response.url}")

        self.device_id = self._read_cookie("https://openai.com", "oai-did")
        if not self.device_id:
            self.device_id = str(uuid.uuid4())

        continue_url = response.url
        if continue_url == f"{AUTH_BASE_URL}/email-verification":
            self.email_otp_requested_at = time.time() - 10
        if continue_url == f"{AUTH_BASE_URL}/log-in":
            self.log("提交登录邮箱")
            continue_url = self._authorize_continue()
        if continue_url == f"{AUTH_BASE_URL}/log-in/password":
            raise RuntimeError("该账号进入密码登录页，无法无密码获取 RT")
        if continue_url == AUTH_EMAIL_OTP_SEND_URL:
            self.log("发送邮箱验证码")
            continue_url = self._send_email_otp()
        if continue_url == f"{AUTH_BASE_URL}/email-verification":
            self.log("等待并提交邮箱验证码")
            continue_url = self._email_otp_validate()
        if continue_url.startswith(f"{AUTH_BASE_URL}/add-phone"):
            self.log("遇到 add-phone，等待手动输入手机号和短信验证码")
            continue_url = self._handle_add_phone()
        if continue_url == f"{AUTH_BASE_URL}/sign-in-with-chatgpt/codex/consent":
            self.log("选择默认工作区")
            continue_url = self._select_workspace(continue_url)

        if continue_url.startswith(f"{AUTH_BASE_URL}/add-phone"):
            self.log("遇到 add-phone，等待手动输入手机号和短信验证码")
            continue_url = self._handle_add_phone()
        if continue_url == f"{AUTH_BASE_URL}/sign-in-with-chatgpt/codex/consent":
            self.log("选择默认工作区")
            continue_url = self._select_workspace(continue_url)

        self.log("交换授权 code 获取 refresh_token")
        result = self._follow_oauth_redirects(continue_url)
        return self._exchange_code_for_token(result["code"])
