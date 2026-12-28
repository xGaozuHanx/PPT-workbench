from __future__ import annotations

"""OpenAI 注册与浏览器授权的后台工作线程实现。"""

# ---- 导入 ----
import base64
import hashlib
import json
from pathlib import Path
import random
import re
import shutil
import threading
import time
import uuid
from typing import Any, NamedTuple
from adapters.account_io import split_international_phone_for_form
from adapters.app_common import AUTH_NETWORK_ERROR_STATUS, CHROMIUM_INCOGNITO_ARG, KEPT_REGISTER_BROWSER_SESSIONS, MAX_PHONE_VERIFICATION_ATTEMPTS, _detect_link_proxy_exits_concurrently, _log_link_proxy_group
from core.fingerprint import COUNTRY_PHONE_PREFIX, currency_for_country, generate_fingerprint_for_exit, generate_register_fingerprint, generate_team_fingerprint, random_profile
from core.app_models import AmountMismatchError, AuthAccountStateError, ProxyExitCheckError
from core.core_utils import pkce_code_challenge, random_urlsafe_string
from datetime import datetime, timezone
from html import unescape
from adapters.icloud_auth_capture import install_icloud_auth_capture
from core.login_verification import LoginVerificationError, LoginVerificationObserver, MFAFormSubmissionError
from adapters.mail_core import HotmailOtpReader
from adapters.openai_auth import AUTH_ACCOUNT_DEACTIVATED_HINT, AUTH_AUTHORIZE_CONTINUE_URL, AUTH_BASE_URL, AUTH_EMAIL_OTP_SEND_URL, AUTH_EMAIL_OTP_VALIDATE_URL, AUTH_OAUTH_TOKEN_URLS, AUTH_PHONE_OTP_VALIDATE_URL, AUTH_PHONE_SEND_URL, AUTH_WORKSPACE_SELECT_URL, DEFAULT_CLIENT_ID, DEFAULT_REDIRECT_URI, generate_sentinel_answer, is_openai_account_deactivated_error, normalize_auth_continue_url, normalize_openai_auth_record, openai_browser_headers
from core.paths import APP_DIR
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from core.playwright_cancellation import BrowserCancellation
from adapters.proxy_core import CHATGPT_BASE_URL, detect_proxy_health
from core.task_control import TaskCancelledError, check_task_cancelled, run_cancellable, wait_for_task
from core.totp_2fa import generate_totp, normalize_totp_secret
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlparse
# ---- 导入结束 ----


import sys

_WORKER_FACADE: Any = None


class _DefaultWorkerFacade:
    """Lightweight fallback proxy used when register_worker_pkg submodules are imported standalone."""

    def __getattr__(self, name: str) -> Any:
        common_globals = globals()
        if name in common_globals:
            return common_globals[name]
        pkg_mod = sys.modules.get("engines.register_worker_pkg")
        if pkg_mod is not None and hasattr(pkg_mod, name):
            return getattr(pkg_mod, name)
        raise AttributeError(f"module 'register_worker_pkg._common' has no attribute {name!r}")


_DEFAULT_WORKER_FACADE = _DefaultWorkerFacade()


def register_worker_facade(facade: Any) -> None:
    """Register the top-level worker facade via IoC so subpackages never import it."""
    global _WORKER_FACADE
    _WORKER_FACADE = facade


def _rw() -> Any:
    """Return the registered worker facade (or local fallback proxy) so facade monkeypatches work seamlessly."""
    if _WORKER_FACADE is not None:
        return _WORKER_FACADE
    return _DEFAULT_WORKER_FACADE


__all__ = [
    "APP_DIR",
    "AUTH_ACCOUNT_DEACTIVATED_HINT",
    "AUTH_AUTHORIZE_CONTINUE_URL",
    "AUTH_BASE_URL",
    "AUTH_EMAIL_OTP_SEND_URL",
    "AUTH_EMAIL_OTP_VALIDATE_URL",
    "AUTH_NETWORK_ERROR_STATUS",
    "AUTH_OAUTH_TOKEN_URLS",
    "AUTH_PHONE_OTP_VALIDATE_URL",
    "AUTH_PHONE_SEND_URL",
    "AUTH_WORKSPACE_SELECT_URL",
    "AmountMismatchError",
    "AuthAccountStateError",
    "BrowserCancellation",
    "CHATGPT_BASE_URL",
    "CHROMIUM_INCOGNITO_ARG",
    "COUNTRY_PHONE_PREFIX",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_REDIRECT_URI",
    "HotmailOtpReader",
    "KEPT_REGISTER_BROWSER_SESSIONS",
    "LoginVerificationError",
    "LoginVerificationObserver",
    "MAX_PHONE_VERIFICATION_ATTEMPTS",
    "MFAFormSubmissionError",
    "NamedTuple",
    "Path",
    "PlaywrightError",
    "ProxyExitCheckError",
    "TaskCancelledError",
    "_detect_link_proxy_exits_concurrently",
    "_log_link_proxy_group",
    "_rw",
    "base64",
    "check_task_cancelled",
    "currency_for_country",
    "datetime",
    "detect_proxy_health",
    "generate_fingerprint_for_exit",
    "generate_register_fingerprint",
    "generate_sentinel_answer",
    "generate_team_fingerprint",
    "generate_totp",
    "hashlib",
    "install_icloud_auth_capture",
    "is_openai_account_deactivated_error",
    "json",
    "normalize_auth_continue_url",
    "normalize_openai_auth_record",
    "normalize_totp_secret",
    "openai_browser_headers",
    "parse_qs",
    "parse_qsl",
    "pkce_code_challenge",
    "quote",
    "random",
    "random_profile",
    "random_urlsafe_string",
    "re",
    "register_worker_facade",
    "run_cancellable",
    "shutil",
    "split_international_phone_for_form",
    "sync_playwright",
    "threading",
    "time",
    "timezone",
    "unescape",
    "unquote",
    "urlencode",
    "urlparse",
    "uuid",
    "wait_for_task",
]
