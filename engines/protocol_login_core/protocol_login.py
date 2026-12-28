"""ChatGPT 协议登录门面模块：邮箱 + 密码 + TOTP → AccessToken。

拆分架构：
  - ``login_helpers``：常量、异常、TOTP/JWT/Session/Cookie/HTTP 与 URL 解析辅助
  - ``login_challenges``：账号/工作区选择、邮箱 OTP 挑战、TOTP 2FA 挑战
  - ``login_flow``：回调状态机（``_walk_to_chatgpt``）与完整登录流程（``login_session``）
  - ``cookie_refresh``：Cookie 静默换新（``refresh_session_via_cookies``）、账号行解析与批量登录

本文件保持 100% 向后兼容的全部公开与私有符号重导出；子模块内部对可被测试
monkeypatch 的顶层符号（如 ``time``、``totp_code``、``_sleep_cancellable``、
``_complete_totp_challenge`` 等）均通过本门面模块动态解析。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import re
import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlparse

from .cookie_refresh import (
    _build_login_fingerprint_for_account,
    _join_wrapped_lines,
    _lock_single_login_proxy,
    _looks_like_continuation,
    _mask_proxy,
    login_batch,
    parse_account_lines,
    refresh_session_via_cookies,
)
from .fingerprint_store import (
    apply_tls_override,
    bind_account_fingerprint_alias,
    chromium_client_hint_headers,
    email_fingerprint_key,
    extractor_profile,
    resolve_sticky_fingerprint,
)
from .http_backend import (
    DEFAULT_BACKEND,
    create_protocol_session,
    is_impersonate_supported,
    normalize_http_client,
)
from .login_challenges import (
    _complete_email_otp_challenge,
    _complete_totp_challenge,
    _select_callback_account,
    _select_workspace,
    _trigger_email_otp_send,
)
from .login_flow import _walk_to_chatgpt, login_session
from .login_helpers import (
    AUTH,
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    MAX_HOPS,
    TIMEOUT,
    ProtocolLoginCancelled,
    ProtocolLoginError,
    SessionBundle,
    Trace,
    _B32_ALPHABET,
    _BARE_SECRET_RE,
    _CC_CAPS,
    _CHATGPT_HOSTS,
    _EMAIL_RE,
    _EXPLICIT_MFA_ID_KEYS,
    _LANG,
    _PASSKEY_CLIENT_CAPABILITIES,
    _SECRET_PARAM_RE,
    _SECRET_PATH_RE,
    _SESSION_COOKIE,
    _SESSION_ID_RE,
    _SPLIT_RE,
    _STALE_CF_COOKIES,
    _STRICT_SPLIT_RE,
    _SUPPORTED_TLS_TARGETS,
    _TAIL_B32_RE,
    _TRANSIENT_TRANSPORT_MARKERS,
    _WORKSPACES_FIRST_RE,
    _WORKSPACES_STREAM_RE,
    _WORKSPACE_FIELD_RE,
    _api_headers,
    _b32_decode,
    _cookie,
    _decode_jwt_dict,
    _effective_timeout,
    _ensure_authorize_context,
    _expect,
    _extract_auth_page,
    _first_string,
    _get_with_retry,
    _has_session_cookie,
    _infer_cookie_domain,
    _is_about_you_step,
    _is_chatgpt_auth_login_landing,
    _is_mfa_challenge,
    _is_transient_transport_error,
    _is_workspace_interstitial_path,
    _json,
    _jwt_exp_unix,
    _lang_pair,
    _mfa_challenge,
    _nav_headers,
    _next_url_from_step_response,
    _normalize_b32,
    _page,
    _read_session_cookies,
    _redact,
    _safe_url_tag,
    _seed_device_cookie,
    _select_tls_target,
    _sleep_cancellable,
    _totp_code,
    _unified_session_ids_from_cookie,
    _workspace_id,
    _workspace_id_from_dict,
    account_id_from_access_token,
    create_login_session,
    curl_requests,
    email_from_access_token,
    export_storage_state_json,
    extract_totp_secret,
    parse_session_bundle,
    totp_code,
)
from .register_profile import (
    _TLS_CHROME_AVAILABLE,
    _TLS_CHROME_SPECIAL,
    _TLS_FIREFOX_AVAILABLE,
)

__all__ = [
    "ProtocolLoginCancelled",
    "ProtocolLoginError",
    "SessionBundle",
    "account_id_from_access_token",
    "create_login_session",
    "email_from_access_token",
    "export_storage_state_json",
    "extract_totp_secret",
    "login_batch",
    "login_session",
    "parse_account_lines",
    "parse_session_bundle",
    "refresh_session_via_cookies",
    "totp_code",
]
