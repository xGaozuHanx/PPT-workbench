"""Strongly-typed configuration and runtime state models for OpenAIRegisterPayLinkWorker."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_ICLOUD_EMAIL_DOMAINS = ("@icloud.com", "@me.com", "@mac.com")


class BoundWorkerField:
    """Descriptor forwarding legacy ``worker.<attr>`` access to structured config/state fields.

    When an instance is created via ``cls.__new__(cls)`` in unit tests without
    invoking ``__init__``, reads and writes transparently fall back to
    ``instance.__dict__`` so legacy bare-instance fixtures stay 100% compatible.
    """

    __slots__ = ("_container", "_path", "_attr_name")

    def __init__(self, container: str, path: tuple[str, ...], attr_name: str) -> None:
        self._container = container
        self._path = path
        self._attr_name = attr_name

    def _resolve_owner(self, instance: Any) -> Any:
        owner = instance.__dict__.get(self._container)
        if owner is None:
            return None
        for segment in self._path[:-1]:
            owner = getattr(owner, segment, None)
            if owner is None:
                return None
        return owner

    def __get__(self, instance: Any, owner_cls: Any = None) -> Any:
        if instance is None:
            return self
        target_owner = self._resolve_owner(instance)
        if target_owner is not None:
            return getattr(target_owner, self._path[-1])
        if self._attr_name in instance.__dict__:
            return instance.__dict__[self._attr_name]
        raise AttributeError(
            f"{type(instance).__name__!r} object has no attribute {self._attr_name!r}"
        )

    def __set__(self, instance: Any, value: Any) -> None:
        target_owner = self._resolve_owner(instance)
        if target_owner is not None:
            setattr(target_owner, self._path[-1], value)
            return
        instance.__dict__[self._attr_name] = value

    def __delete__(self, instance: Any) -> None:
        if self._attr_name in instance.__dict__:
            del instance.__dict__[self._attr_name]
            return
        raise AttributeError(
            f"{type(instance).__name__!r} object has no attribute {self._attr_name!r}"
        )


@dataclass
class WorkerConfig:
    """Structured configuration snapshot normalized from ``OpenAIRegisterPayLinkWorker.__init__``."""

    account: Any
    payment_mode: Any
    headless: bool = False
    register_proxy: Any = None
    extract_proxy: Any = None
    phone_provider: Any = None
    link_create_proxy: Any = None
    link_followup_proxy: Any = None
    link_approve_proxy: Any = None
    require_japan_extract_proxy: bool = False
    bandwidth_saver: bool = False
    block_chatgpt_frontend: bool = True
    login_only: bool = False
    stop_event: Any = None
    low_traffic_api: bool = False
    signup_promo_campaign: str = ""
    existing_storage_state_json: str = ""
    use_protocol_login: bool = True

    @classmethod
    def from_init_args(
        cls,
        account: Any,
        payment_mode: Any,
        headless: bool,
        register_proxy: Any,
        extract_proxy: Any,
        phone_provider: Any = None,
        link_create_proxy: Any = None,
        link_followup_proxy: Any = None,
        link_approve_proxy: Any = None,
        require_japan_extract_proxy: bool = False,
        bandwidth_saver: bool = False,
        block_chatgpt_frontend: bool = True,
        login_only: bool = False,
        stop_event: Any = None,
        low_traffic_api: bool = False,
        signup_promo_campaign: str = "",
        existing_storage_state_json: str = "",
        use_protocol_login: bool = True,
    ) -> WorkerConfig:
        """Construct a normalized ``WorkerConfig`` from legacy ``__init__`` arguments."""
        return cls(
            account=account,
            payment_mode=payment_mode,
            headless=bool(headless),
            register_proxy=register_proxy,
            extract_proxy=extract_proxy,
            phone_provider=phone_provider,
            link_create_proxy=link_create_proxy,
            link_followup_proxy=link_followup_proxy,
            link_approve_proxy=link_approve_proxy,
            require_japan_extract_proxy=bool(require_japan_extract_proxy),
            bandwidth_saver=bool(bandwidth_saver),
            block_chatgpt_frontend=bool(block_chatgpt_frontend),
            login_only=bool(login_only),
            stop_event=stop_event,
            low_traffic_api=bool(low_traffic_api),
            signup_promo_campaign=str(signup_promo_campaign or "").strip(),
            existing_storage_state_json=str(existing_storage_state_json or ""),
            use_protocol_login=bool(use_protocol_login),
        )

    @property
    def email_lower(self) -> str:
        """Normalized lowercase email address from the configured account."""
        return str(getattr(self.account, "email", "") or "").lower()

    @property
    def is_icloud_signup(self) -> bool:
        """Return True when running full registration for an Apple iCloud/Me/Mac mailbox."""
        return (not self.login_only) and self.email_lower.endswith(_ICLOUD_EMAIL_DOMAINS)

    @property
    def has_custom_link_proxies(self) -> bool:
        """Return True when any link-stage proxy override or Japan exit constraint is configured."""
        return (
            self.link_create_proxy is not None
            or self.link_followup_proxy is not None
            or self.link_approve_proxy is not None
            or bool(self.require_japan_extract_proxy)
        )

    def resolved_link_proxies(self) -> tuple[Any, Any, Any]:
        """Resolve chained ``(create, followup, approve)`` proxies using legacy fallback order."""
        create_proxy = self.link_create_proxy or self.extract_proxy
        followup_proxy = self.link_followup_proxy or create_proxy
        approve_proxy = self.link_approve_proxy or followup_proxy
        return create_proxy, followup_proxy, approve_proxy

    @property
    def effective_register_proxy_url(self) -> str:
        """Best-effort URL string for the configured register proxy."""
        proxy = self.register_proxy
        if proxy is None:
            return ""
        return str(
            getattr(proxy, "chain_url", "")
            or getattr(proxy, "dynamic_proxy", "")
            or getattr(proxy, "local_proxy", "")
            or ""
        )

    def summary(self) -> dict[str, Any]:
        """Return a non-sensitive structured summary of worker configuration."""
        return {
            "email": self.email_lower,
            "payment_mode": str(self.payment_mode or ""),
            "headless": bool(self.headless),
            "login_only": bool(self.login_only),
            "use_protocol_login": bool(self.use_protocol_login),
            "bandwidth_saver": bool(self.bandwidth_saver),
            "block_chatgpt_frontend": bool(self.block_chatgpt_frontend),
            "low_traffic_api": bool(self.low_traffic_api),
            "signup_promo_campaign": self.signup_promo_campaign,
            "is_icloud_signup": self.is_icloud_signup,
            "has_custom_link_proxies": self.has_custom_link_proxies,
            "require_japan_extract_proxy": bool(self.require_japan_extract_proxy),
            "has_phone_provider": self.phone_provider is not None,
            "has_existing_storage_state": bool(self.existing_storage_state_json),
        }


@dataclass
class WorkerTrafficStats:
    """Mutable browser traffic counters and auth-cdn local cache savings."""

    bytes_map: dict[str, int] = field(default_factory=lambda: {"down": 0, "up": 0})
    detail_map: dict[str, dict[str, int]] = field(
        default_factory=lambda: {"down": {}, "up": {}}
    )
    locally_fulfilled_counts: dict[str, int] = field(default_factory=dict)
    auth_cdn_cache_hits: int = 0
    auth_cdn_cache_saved_bytes: int = 0

    def summary(self) -> dict[str, Any]:
        """Return a structured summary snapshot of recorded wire traffic and cache savings."""
        down = int(self.bytes_map.get("down", 0) or 0)
        up = int(self.bytes_map.get("up", 0) or 0)
        total = down + up
        return {
            "down_bytes": down,
            "up_bytes": up,
            "total_bytes": total,
            "auth_cdn_cache_hits": int(self.auth_cdn_cache_hits or 0),
            "auth_cdn_cache_saved_bytes": int(self.auth_cdn_cache_saved_bytes or 0),
            "locally_fulfilled_pending": sum(
                int(v or 0) for v in self.locally_fulfilled_counts.values()
            ),
            "detail": {
                "down": dict(self.detail_map.get("down") or {}),
                "up": dict(self.detail_map.get("up") or {}),
            },
        }


@dataclass
class WorkerRuntimeState:
    """Mutable runtime state owned by a single ``OpenAIRegisterPayLinkWorker`` execution."""

    active_register_phone: Any = None
    otp_reader: Any = None
    fingerprint: Any = None
    current_proxy_health: Any = None
    traffic: WorkerTrafficStats = field(default_factory=WorkerTrafficStats)
    enable_auth_cdn_cache: bool = True
    cache_register_proxy_health: bool = True
    allow_auth_cdn: bool = False
    allow_turnstile: bool = False
    account_marked_existing: bool = False
    registration_profile: Any = None
    registration_stage: str = "initialized"
    registration_network_evidence: dict[str, Any] = field(default_factory=dict)
    session_probe_cache: Any = None
    password_submit_accepted: bool = False
    otp_timestamp_grace_seconds: float = 30.0

    @classmethod
    def create_default(cls, *, fingerprint: Any = None) -> WorkerRuntimeState:
        """Create a fresh runtime state with default traffic counters and optional fingerprint."""
        return cls(
            fingerprint=fingerprint,
            traffic=WorkerTrafficStats(),
        )

    def snapshot(self) -> dict[str, Any]:
        """Return a structured, JSON-friendly snapshot of the current runtime state."""
        health = self.current_proxy_health
        proxy_health_summary = None
        if health is not None:
            proxy_health_summary = {
                "success": bool(getattr(health, "success", False)),
                "ip": str(getattr(health, "ip", "") or ""),
                "country": str(getattr(health, "country", "") or ""),
                "timezone": str(getattr(health, "timezone", "") or ""),
            }
        return {
            "registration_stage": str(self.registration_stage or ""),
            "account_marked_existing": bool(self.account_marked_existing),
            "password_submit_accepted": bool(self.password_submit_accepted),
            "otp_timestamp_grace_seconds": float(self.otp_timestamp_grace_seconds or 0.0),
            "has_active_register_phone": self.active_register_phone is not None,
            "has_otp_reader": self.otp_reader is not None,
            "has_fingerprint": self.fingerprint is not None,
            "has_registration_profile": self.registration_profile is not None,
            "has_session_probe_cache": self.session_probe_cache is not None,
            "enable_auth_cdn_cache": bool(self.enable_auth_cdn_cache),
            "cache_register_proxy_health": bool(self.cache_register_proxy_health),
            "allow_auth_cdn": bool(self.allow_auth_cdn),
            "allow_turnstile": bool(self.allow_turnstile),
            "proxy_health": proxy_health_summary,
            "registration_network_evidence": dict(self.registration_network_evidence or {}),
            "traffic": self.traffic.summary(),
        }


__all__ = [
    "BoundWorkerField",
    "WorkerConfig",
    "WorkerTrafficStats",
    "WorkerRuntimeState",
]
