"""Lazy-loaded Playwright workflows for operations that genuinely need a browser.

Strictly isolated from ``workbench.protocol``: importing this module never imports
Playwright or ``register_worker`` until one of its functions is actually invoked.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from core.app_models import MailAccount
from adapters.proxy_core import ProxyChainServer, ProxyConfig


def run_browser_registration(
    account: MailAccount,
    *,
    local_proxy: str = "",
    dynamic_proxy: str = "",
    payment_mode: str = "无卡长链接 DE/EUR",
    headless: bool = True,
    bandwidth_saver: bool = False,
    block_chatgpt_frontend: bool = True,
    low_traffic_api: bool = False,
    signup_promo_campaign: str = "",
    auto_register_mfa: bool = True,
    skip_post_register_trial_check: bool = True,
    phone_provider: Any = None,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run browser-based OpenAI registration (and optional post-register pure-HTTP 2FA)."""
    from engines.register_worker import OpenAIRegisterPayLinkWorker

    say = log or (lambda _m: None)
    with ProxyChainServer(local_proxy, dynamic_proxy, say) as chain:
        proxy = ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, chain_url=chain.url)
        worker = OpenAIRegisterPayLinkWorker(
            account,
            payment_mode,
            headless,
            proxy,
            proxy,
            say,
            phone_provider,
            bandwidth_saver=bandwidth_saver,
            block_chatgpt_frontend=block_chatgpt_frontend,
            login_only=False,
            stop_event=stop_event,
            low_traffic_api=low_traffic_api,
            signup_promo_campaign=signup_promo_campaign,
        )
        # OpenAI now routes iCloud signups directly to /email-verification before profile setup
        worker.allow_icloud_passwordless_signup = True
        worker.cache_register_proxy_health = True
        worker.skip_post_register_trial_check = bool(skip_post_register_trial_check)
        result = dict(worker.run() or {})
        if auto_register_mfa and result.get("access_token") and not str(account.openai_totp_secret or "").strip():
            try:
                from workbench.protocol import enable_totp_mfa_via_protocol

                mfa_res = enable_totp_mfa_via_protocol(
                    account=account,
                    access_token=str(result.get("access_token") or ""),
                    storage_state_json=str(result.get("storage_state_json") or ""),
                    proxy_url=proxy.chain_url or proxy.dynamic_proxy or proxy.local_proxy,
                    log=say,
                    stop_event=stop_event,
                    allow_protocol_relogin=True,
                )
                if mfa_res.get("mfa_enabled"):
                    account.openai_mfa_enabled = True
                    account.openai_mfa_method = str(mfa_res.get("mfa_method") or "authenticator")
                    if mfa_res.get("totp_secret"):
                        account.openai_totp_secret = str(mfa_res["totp_secret"])
                    result["mfa_enabled"] = True
                    result["mfa_method"] = account.openai_mfa_method
                    result["totp_secret"] = account.openai_totp_secret
                    if mfa_res.get("session_refreshed_after_mfa"):
                        if mfa_res.get("access_token"):
                            result["access_token"] = str(mfa_res["access_token"])
                        if mfa_res.get("session_json"):
                            result["session_json"] = str(mfa_res["session_json"])
                        if mfa_res.get("storage_state_json"):
                            result["storage_state_json"] = str(mfa_res["storage_state_json"])
            except Exception as exc:
                say(f"[注册后MFA] 协议开通失败（注册结果保留）：{exc}")
        return result


def launch_interactive_web_login(
    account: MailAccount,
    *,
    local_proxy: str = "",
    dynamic_proxy: str = "",
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> None:
    """Open a visible Chromium window and run interactive web login (window stays open for user)."""
    from engines.register_worker import OpenAIRegisterPayLinkWorker

    say = log or (lambda _m: None)
    with ProxyChainServer(local_proxy, dynamic_proxy, say) as chain:
        proxy = ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, chain_url=chain.url)
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "网页登录",
            False,
            proxy,
            proxy,
            say,
            bandwidth_saver=False,
            block_chatgpt_frontend=False,
            low_traffic_api=False,
            login_only=True,
            stop_event=stop_event,
            use_protocol_login=False,
        )
        worker.run_auth_only()


def launch_cookie_login(
    account: MailAccount,
    storage_state_json: str,
    *,
    local_proxy: str = "",
    dynamic_proxy: str = "",
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Open a visible Chromium window seeded with saved cookies and return updated storage_state."""
    from engines.register_worker import OpenAIRegisterPayLinkWorker

    say = log or (lambda _m: None)
    with ProxyChainServer(local_proxy, dynamic_proxy, say) as chain:
        proxy = ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, chain_url=chain.url)
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "Cookie 登录",
            False,
            proxy,
            proxy,
            say,
            bandwidth_saver=False,
            block_chatgpt_frontend=False,
            login_only=True,
            stop_event=stop_event,
            use_protocol_login=False,
        )
        return dict(
            worker.open_account_from_saved_session(
                storage_state_json,
                stop_event=stop_event,
                continue_on_proxy_health_error=True,
            )
            or {}
        )


def run_browser_password_update(
    account: MailAccount,
    storage_state_json: str,
    *,
    new_password: str,
    current_password: str = "",
    enable_mfa: bool = False,
    local_proxy: str = "",
    dynamic_proxy: str = "",
    headless: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Update GPT account password (and optionally MFA) via browser settings page."""
    from engines.register_worker import OpenAIRegisterPayLinkWorker

    say = log or (lambda _m: None)
    with ProxyChainServer(local_proxy, dynamic_proxy, say) as chain:
        proxy = ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, chain_url=chain.url)
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "GPT 安全设置",
            headless,
            proxy,
            proxy,
            say,
            bandwidth_saver=False,
            stop_event=stop_event,
            use_protocol_login=False,
        )
        return dict(
            worker.configure_account_security_from_saved_session(
                storage_state_json,
                new_password=new_password,
                current_password=current_password or str(account.openai_password or ""),
                enable_authenticator_mfa=enable_mfa,
            )
            or {}
        )


def run_browser_rt_authorization(
    account: MailAccount,
    storage_state_json: str,
    *,
    local_proxy: str = "",
    dynamic_proxy: str = "",
    headless: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Authorize OpenAI refresh_token from saved session via browser OAuth flow."""
    from engines.register_worker import OpenAIRegisterPayLinkWorker

    say = log or (lambda _m: None)
    with ProxyChainServer(local_proxy, dynamic_proxy, say) as chain:
        proxy = ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, chain_url=chain.url)
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "RT 授权",
            headless,
            proxy,
            proxy,
            say,
            stop_event=stop_event,
        )
        return dict(worker.authorize_rt_from_saved_session(storage_state_json) or {})


def run_browser_device_code_authorization(
    account: MailAccount,
    storage_state_json: str,
    *,
    user_code: str,
    client: str = "",
    local_proxy: str = "",
    dynamic_proxy: str = "",
    headless: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Approve an external OpenAI device user code via Playwright browser flow."""
    from engines.register_worker import OpenAIRegisterPayLinkWorker

    say = log or (lambda _m: None)
    with ProxyChainServer(local_proxy, dynamic_proxy, say) as chain:
        proxy = ProxyConfig(local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, chain_url=chain.url)
        worker = OpenAIRegisterPayLinkWorker(
            account,
            "设备码授权",
            headless,
            proxy,
            proxy,
            say,
            bandwidth_saver=False,
            block_chatgpt_frontend=False,
            stop_event=stop_event,
        )
        return dict(
            worker.authorize_device_code_from_saved_session(
                storage_state_json,
                user_code,
                client=client,
            )
            or {}
        )
