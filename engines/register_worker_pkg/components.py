"""Explicit phase-oriented collaborator components for OpenAIRegisterPayLinkWorker.

This module exposes stable composition facades over the worker's 7 business
stages without importing ``register_worker`` (zero circular dependencies).
"""
from __future__ import annotations

from typing import Any

from .state import WorkerConfig, WorkerRuntimeState


class _WorkerComponent:
    """Base collaborator holding explicit read-only references to worker, config, and state."""

    __slots__ = ("_worker",)

    def __init__(self, worker: Any) -> None:
        self._worker = worker

    @property
    def worker(self) -> Any:
        return self._worker

    @property
    def config(self) -> WorkerConfig | None:
        cfg = getattr(self._worker, "config", None)
        return cfg if isinstance(cfg, WorkerConfig) else None

    @property
    def state(self) -> WorkerRuntimeState | None:
        st = getattr(self._worker, "state", None)
        return st if isinstance(st, WorkerRuntimeState) else None

    def snapshot(self) -> dict[str, Any]:
        return {}


class BrowserComponent(_WorkerComponent):
    """Browser context lifecycle, fingerprint/proxy exit preparation, and traffic stats."""

    def prepare_fingerprint_for_proxy(
        self, proxy: Any, label: str, *, check_stripe: bool = False
    ) -> Any:
        return self._worker._prepare_fingerprint_for_proxy(
            proxy, label, check_stripe=check_stripe
        )

    def new_context(
        self, playwright: Any, proxy: Any, storage_state: Any = None
    ) -> tuple[Any, Any]:
        return self._worker._new_browser_context(playwright, proxy, storage_state)

    def close_browser(self, context: Any, browser: Any) -> None:
        self._worker._close_browser(context, browser)

    def release_cancellation(self, context: Any, browser: Any) -> None:
        self._worker._release_browser_cancellation(context, browser)

    def log_proxy_status(self, page: Any, proxy: Any, label: str) -> None:
        self._worker._log_browser_proxy_status(page, proxy, label)

    def install_traffic_counter(self, context: Any) -> None:
        self._worker._install_traffic_counter(context)

    def log_traffic_summary(self) -> None:
        self._worker._log_traffic_summary()

    def traffic_summary(self) -> dict[str, Any]:
        state = self.state
        if state is not None:
            return state.traffic.summary()
        raw_bytes = getattr(self._worker, "_traffic_bytes", None) or {}
        down = int(raw_bytes.get("down", 0) or 0)
        up = int(raw_bytes.get("up", 0) or 0)
        return {
            "down_bytes": down,
            "up_bytes": up,
            "total_bytes": down + up,
            "auth_cdn_cache_hits": int(getattr(self._worker, "_auth_cdn_cache_hits", 0) or 0),
            "auth_cdn_cache_saved_bytes": int(
                getattr(self._worker, "_auth_cdn_cache_saved_bytes", 0) or 0
            ),
            "locally_fulfilled_pending": 0,
            "detail": {"down": {}, "up": {}},
        }

    def snapshot(self) -> dict[str, Any]:
        state = self.state
        fp = state.fingerprint if state is not None else getattr(self._worker, "fingerprint", None)
        health = (
            state.current_proxy_health
            if state is not None
            else getattr(self._worker, "current_proxy_health", None)
        )
        fp_summary = None
        if fp is not None:
            fp_summary = {
                "chrome_major": getattr(fp, "chrome_major", None),
                "locale": getattr(fp, "locale", ""),
                "timezone": getattr(fp, "timezone", ""),
            }
        health_summary = None
        if health is not None:
            health_summary = {
                "success": bool(getattr(health, "success", False)),
                "ip": str(getattr(health, "ip", "") or ""),
                "country": str(getattr(health, "country", "") or ""),
            }
        return {
            "headless": bool(getattr(self._worker, "headless", False)),
            "bandwidth_saver": bool(getattr(self._worker, "bandwidth_saver", False)),
            "block_chatgpt_frontend": bool(
                getattr(self._worker, "block_chatgpt_frontend", True)
            ),
            "enable_auth_cdn_cache": bool(
                state.enable_auth_cdn_cache
                if state is not None
                else getattr(self._worker, "enable_auth_cdn_cache", True)
            ),
            "allow_auth_cdn": bool(
                state.allow_auth_cdn
                if state is not None
                else getattr(self._worker, "allow_auth_cdn", False)
            ),
            "allow_turnstile": bool(
                state.allow_turnstile
                if state is not None
                else getattr(self._worker, "allow_turnstile", False)
            ),
            "fingerprint": fp_summary,
            "proxy_health": health_summary,
            "traffic": self.traffic_summary(),
        }


class AuthComponent(_WorkerComponent):
    """Existing-account login, session probing, and cookie/OTP form verification."""

    def start_session(self, playwright: Any, label: str) -> tuple[Any, Any]:
        return self._worker._start_auth_session(playwright, label)

    def run_protocol_login(
        self, *, check_trial_eligibility: bool = True, allow_cookie_refresh: bool = True
    ) -> dict[str, Any]:
        return self._worker._run_protocol_login(
            check_trial_eligibility=check_trial_eligibility,
            allow_cookie_refresh=allow_cookie_refresh,
        )

    def login_existing_account(self, page: Any, context: Any) -> Any:
        return self._worker._login_existing_account(page, context)

    def login_session_snapshot(self) -> dict[str, Any]:
        return self._worker.login_session_snapshot()

    def has_chatgpt_session(self, page: Any, **kwargs: Any) -> bool:
        return bool(self._worker._has_chatgpt_session(page, **kwargs))

    def cached_session_payload(self, max_age: float | None = None) -> tuple[str, dict[str, Any]]:
        if max_age is None:
            return self._worker._cached_session_payload()
        return self._worker._cached_session_payload(max_age=max_age)

    def submit_email_code(self, page: Any, sent_at: float, *args: Any, **kwargs: Any) -> Any:
        return self._worker._submit_email_code(page, sent_at, *args, **kwargs)

    def preconnect_otp_reader(self) -> None:
        self._worker._preconnect_otp_reader()

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config
        st = self.state
        return {
            "login_only": bool(
                cfg.login_only if cfg is not None else getattr(self._worker, "login_only", False)
            ),
            "use_protocol_login": bool(
                cfg.use_protocol_login
                if cfg is not None
                else getattr(self._worker, "use_protocol_login", False)
            ),
            "account_marked_existing": bool(
                st.account_marked_existing
                if st is not None
                else getattr(self._worker, "_account_marked_existing", False)
            ),
            "password_submit_accepted": bool(
                st.password_submit_accepted
                if st is not None
                else getattr(self._worker, "_password_submit_accepted", False)
            ),
            "otp_timestamp_grace_seconds": float(
                st.otp_timestamp_grace_seconds
                if st is not None
                else getattr(self._worker, "_otp_timestamp_grace_seconds", 30.0)
            ),
            "has_otp_reader": (
                st.otp_reader is not None
                if st is not None
                else getattr(self._worker, "otp_reader", None) is not None
            ),
            "has_session_probe_cache": (
                st.session_probe_cache is not None
                if st is not None
                else getattr(self._worker, "_session_probe_cache", None) is not None
            ),
        }


class SignupComponent(_WorkerComponent):
    """Account registration orchestration and post-signup readiness probes."""

    def register(self, page: Any, context: Any) -> Any:
        return self._worker._register(page, context)

    def register_ui_loop(self, page: Any, context: Any) -> Any:
        return self._worker._register_ui_loop(page, context)

    def finalize_readiness(self, page: Any, context: Any = None) -> dict[str, Any]:
        if context is None:
            return self._worker._finalize_registration_readiness(page)
        return self._worker._finalize_registration_readiness(page, context)

    def probe_account(self, context: Any, access_token: str, page: Any = None) -> dict[str, Any]:
        return self._worker._probe_registration_account(context, access_token, page)

    def record_stage(self, stage: str, **metadata: Any) -> None:
        self._worker._record_registration_stage(stage, **metadata)

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config
        st = self.state
        return {
            "registration_stage": str(
                st.registration_stage
                if st is not None
                else getattr(self._worker, "_registration_stage", "initialized")
            ),
            "account_marked_existing": bool(
                st.account_marked_existing
                if st is not None
                else getattr(self._worker, "_account_marked_existing", False)
            ),
            "is_icloud_signup": bool(cfg.is_icloud_signup) if cfg is not None else False,
            "signup_promo_campaign": (
                cfg.signup_promo_campaign
                if cfg is not None
                else str(getattr(self._worker, "signup_promo_campaign", "") or "")
            ),
            "network_evidence": dict(
                (
                    st.registration_network_evidence
                    if st is not None
                    else getattr(self._worker, "_registration_network_evidence", None)
                )
                or {}
            ),
        }


class PhoneComponent(_WorkerComponent):
    """Phone number acquisition and SMS verification workflow."""

    def acquire_activation(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._acquire_phone_activation(*args, **kwargs)

    def wait_code(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._wait_phone_activation_code(*args, **kwargs)

    def finish_activation(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._finish_phone_activation(*args, **kwargs)

    def cancel_activation(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._cancel_phone_activation(*args, **kwargs)

    def handle_continue_if_visible(self, page: Any, *args: Any, **kwargs: Any) -> Any:
        return self._worker._handle_phone_continue_if_visible(page, *args, **kwargs)

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config
        st = self.state
        return {
            "has_phone_provider": (
                cfg.phone_provider is not None
                if cfg is not None
                else getattr(self._worker, "phone_provider", None) is not None
            ),
            "has_active_register_phone": (
                st.active_register_phone is not None
                if st is not None
                else getattr(self._worker, "active_register_phone", None) is not None
            ),
        }


class ProfileComponent(_WorkerComponent):
    """About You profile form detection, filling, and submission."""

    def has_about_you_form(self, page: Any) -> bool:
        return bool(self._worker._has_about_you_form(page))

    def fill_about_you(self, page: Any, *args: Any, **kwargs: Any) -> Any:
        return self._worker._fill_about_you(page, *args, **kwargs)

    def submit_about_you(self, page: Any, *args: Any, **kwargs: Any) -> Any:
        return self._worker._submit_about_you(page, *args, **kwargs)

    def snapshot(self) -> dict[str, Any]:
        st = self.state
        profile = (
            st.registration_profile
            if st is not None
            else getattr(self._worker, "_registration_profile", None)
        )
        return {
            "has_registration_profile": profile is not None,
            "registration_stage": str(
                st.registration_stage
                if st is not None
                else getattr(self._worker, "_registration_stage", "initialized")
            ),
        }


class PaylinkComponent(_WorkerComponent):
    """Team SSO/OAuth authorization, session extraction, and payment link generation."""

    def relink(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker.relink(*args, **kwargs)

    def run_team(self) -> dict[str, Any]:
        return self._worker.run_team()

    def extract_session_info(
        self,
        context: Any,
        readiness: Any = None,
        *,
        check_trial_eligibility: bool = True,
    ) -> dict[str, Any]:
        return self._worker._extract_session_info(
            context, readiness, check_trial_eligibility=check_trial_eligibility
        )

    def extract_pay_link(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._extract_pay_link(*args, **kwargs)

    def authorize_rt_from_saved_session(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker.authorize_rt_from_saved_session(*args, **kwargs)

    def authorize_device_code_from_saved_session(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker.authorize_device_code_from_saved_session(*args, **kwargs)

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config
        return {
            "payment_mode": str(
                cfg.payment_mode
                if cfg is not None
                else getattr(self._worker, "payment_mode", "")
            ),
            "has_custom_link_proxies": (
                cfg.has_custom_link_proxies
                if cfg is not None
                else hasattr(self._worker, "link_create_proxy")
            ),
            "require_japan_extract_proxy": bool(
                cfg.require_japan_extract_proxy
                if cfg is not None
                else getattr(self._worker, "require_japan_extract_proxy", False)
            ),
        }


class SecurityComponent(_WorkerComponent):
    """Browser security operations: password setup/reset, authenticator MFA, device auth."""

    def configure_account_security_from_saved_session(
        self, *args: Any, **kwargs: Any
    ) -> Any:
        return self._worker.configure_account_security_from_saved_session(*args, **kwargs)

    def open_account_from_saved_session(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker.open_account_from_saved_session(*args, **kwargs)

    def set_openai_password(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._set_openai_password(*args, **kwargs)

    def enable_authenticator_mfa(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker._enable_openai_authenticator_mfa(*args, **kwargs)

    def authorize_device_code_from_saved_session(self, *args: Any, **kwargs: Any) -> Any:
        return self._worker.authorize_device_code_from_saved_session(*args, **kwargs)

    def snapshot(self) -> dict[str, Any]:
        st = self.state
        return {
            "account_marked_existing": bool(
                st.account_marked_existing
                if st is not None
                else getattr(self._worker, "_account_marked_existing", False)
            ),
            "otp_timestamp_grace_seconds": float(
                st.otp_timestamp_grace_seconds
                if st is not None
                else getattr(self._worker, "_otp_timestamp_grace_seconds", 30.0)
            ),
        }


class WorkerComponents:
    """Explicit composition facade grouping all 7 business-phase collaborators."""

    __slots__ = (
        "_worker",
        "browser",
        "auth",
        "signup",
        "phone",
        "profile",
        "paylink",
        "security",
    )

    def __init__(self, worker: Any) -> None:
        self._worker = worker
        self.browser = BrowserComponent(worker)
        self.auth = AuthComponent(worker)
        self.signup = SignupComponent(worker)
        self.phone = PhoneComponent(worker)
        self.profile = ProfileComponent(worker)
        self.paylink = PaylinkComponent(worker)
        self.security = SecurityComponent(worker)

    @property
    def worker(self) -> Any:
        return self._worker

    @property
    def config(self) -> WorkerConfig | None:
        cfg = getattr(self._worker, "config", None)
        return cfg if isinstance(cfg, WorkerConfig) else None

    @property
    def state(self) -> WorkerRuntimeState | None:
        st = getattr(self._worker, "state", None)
        return st if isinstance(st, WorkerRuntimeState) else None

    def snapshot(self) -> dict[str, Any]:
        """Return a structured snapshot covering stage, traffic, cache hits, and all phases."""
        traffic = self.browser.traffic_summary()
        st = self.state
        cfg = self.config
        stage = str(
            st.registration_stage
            if st is not None
            else getattr(self._worker, "_registration_stage", "initialized")
        )
        return {
            "stage": stage,
            "traffic": traffic,
            "auth_cdn_cache_hits": int(traffic.get("auth_cdn_cache_hits", 0)),
            "auth_cdn_cache_saved_bytes": int(traffic.get("auth_cdn_cache_saved_bytes", 0)),
            "config": cfg.summary() if cfg is not None else {},
            "components": {
                "browser": self.browser.snapshot(),
                "auth": self.auth.snapshot(),
                "signup": self.signup.snapshot(),
                "phone": self.phone.snapshot(),
                "profile": self.profile.snapshot(),
                "paylink": self.paylink.snapshot(),
                "security": self.security.snapshot(),
            },
        }


__all__ = [
    "AuthComponent",
    "BrowserComponent",
    "PaylinkComponent",
    "PhoneComponent",
    "ProfileComponent",
    "SecurityComponent",
    "SignupComponent",
    "WorkerComponents",
]
