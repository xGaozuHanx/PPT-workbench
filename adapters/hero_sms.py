"""HeroSMS automatic SMS verification client facade.

Strict unidirectional DAG layout:
  - ``hero_sms_infra``: config/models, rate limiter, persistent delayed-cancel queue, shared caches
  - ``hero_sms_pricing``: country quotes & free-price tier discovery mixin
  - ``hero_sms_client``: core ``HeroSmsClient`` lifecycle + ``get_hero_sms_client`` factory
  - ``hero_sms_provider``: phone pool adapter (``HeroSmsPhoneProvider``)
  - ``hero_sms`` (this file): pure unidirectional re-export facade
"""
from __future__ import annotations

import requests  # noqa: F401 - preserved for unit tests patching hero_sms.requests.get

from adapters.hero_sms_client import (  # noqa: F401
    HeroSmsClient,
    get_hero_sms_client,
)
from adapters.hero_sms_infra import (  # noqa: F401
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_HERO_SMS_BASE_URL,
    DEFAULT_RATE_LIMIT_INTERVAL_SECONDS,
    EARLY_CANCEL_WINDOW_SECONDS,
    HERO_SMS_OPENAI_SERVICE,
    Activation,
    ActivationStatus,
    HeroSmsConfig,
    HeroSmsLowBalanceError,
    PriceQuote,
    _ACTIVATION_BUY_TS,
    _CLIENT_REGISTRY,
    _DELAYED_CANCEL_QUEUE,
    _DelayedCancelQueue,
    _GLOBAL_RATE_LIMITER,
    _HeroSmsRateLimiter,
    _MAX_429_RETRIES,
    _ORIG_REQUESTS_GET,
    _SHARED_SESSIONS,
    _STATE_LOCK,
    _TTL_CACHE,
    _V2_SUPPORTED_BY_BASE_URL,
    _default_delayed_cancel_path,
    _get_shared_session,
    _lookup_activation_buy_ts,
    _normalize_base_url,
    _parse_retry_after_seconds,
    _record_activation_buy_ts,
    _sanitize_request_exception,
    mask_hero_sms_secrets,
    register_default_client_factory,
    reset_hero_sms_caches,
    restore_pending_hero_sms_cancels,
)
from adapters.hero_sms_pricing import HeroSmsPricingMixin  # noqa: F401
from adapters.hero_sms_provider import HeroSmsPhoneProvider  # noqa: F401

__all__ = [
    "DEFAULT_CACHE_TTL_SECONDS",
    "DEFAULT_HERO_SMS_BASE_URL",
    "DEFAULT_RATE_LIMIT_INTERVAL_SECONDS",
    "EARLY_CANCEL_WINDOW_SECONDS",
    "HERO_SMS_OPENAI_SERVICE",
    "Activation",
    "ActivationStatus",
    "HeroSmsClient",
    "HeroSmsConfig",
    "HeroSmsLowBalanceError",
    "HeroSmsPhoneProvider",
    "HeroSmsPricingMixin",
    "PriceQuote",
    "get_hero_sms_client",
    "mask_hero_sms_secrets",
    "register_default_client_factory",
    "reset_hero_sms_caches",
    "restore_pending_hero_sms_cancels",
]
