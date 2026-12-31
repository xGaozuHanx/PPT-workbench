"""Modular TaskEngine handler registry and shared execution helpers."""
from __future__ import annotations

from .auth import (
    AUTH_HANDLERS,
    handle_device_auth,
    handle_protocol_login,
    handle_register,
    handle_rt_auth,
    handle_rt_refresh,
    launch_cookie_browser_session,
)
from .checks import (
    CHECK_HANDLERS,
    handle_iq_check,
    handle_liveness,
    handle_promo_check,
)
from .common import (
    MAILBOX_GUARDED_KINDS,
    ExecutionContext,
    TaskHandler,
    _PoolLease,
    _apply_v4_result,
    _persist_rotated_rt,
    apply_v4_result,
    build_execution_context,
    make_rt_rotated_callback,
    persist_rotated_rt,
)
from .pipeline import PIPELINE_HANDLERS, handle_pipeline, handle_set_group
from .security import (
    SECURITY_HANDLERS,
    _run_mfa_flow,
    handle_logout_devices,
    handle_password_update,
    handle_phone_verify,
    handle_protocol_mfa,
    handle_rebind,
    handle_rotate_mfa,
)
from .team_pull import TEAM_PULL_HANDLERS, handle_team_join

HANDLER_REGISTRY: dict[str, TaskHandler] = {
    **AUTH_HANDLERS,
    **SECURITY_HANDLERS,
    **CHECK_HANDLERS,
    **PIPELINE_HANDLERS,
    **TEAM_PULL_HANDLERS,
}

__all__ = [
    "AUTH_HANDLERS",
    "CHECK_HANDLERS",
    "HANDLER_REGISTRY",
    "MAILBOX_GUARDED_KINDS",
    "PIPELINE_HANDLERS",
    "SECURITY_HANDLERS",
    "TEAM_PULL_HANDLERS",
    "ExecutionContext",
    "TaskHandler",
    "_PoolLease",
    "_apply_v4_result",
    "_persist_rotated_rt",
    "_run_mfa_flow",
    "apply_v4_result",
    "build_execution_context",
    "handle_device_auth",
    "handle_iq_check",
    "handle_liveness",
    "handle_logout_devices",
    "handle_password_update",
    "handle_phone_verify",
    "handle_pipeline",
    "handle_promo_check",
    "handle_protocol_login",
    "handle_protocol_mfa",
    "handle_rebind",
    "handle_register",
    "handle_rotate_mfa",
    "handle_rt_auth",
    "handle_rt_refresh",
    "handle_set_group",
    "handle_team_join",
    "launch_cookie_browser_session",
    "make_rt_rotated_callback",
    "persist_rotated_rt",
]
