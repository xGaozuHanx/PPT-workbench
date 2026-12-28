from __future__ import annotations

"""Read-only account liveness probes for stored ChatGPT sessions."""

from datetime import datetime
import time
from typing import Any, Callable, Iterable

from core.core_utils import decode_jwt_payload
from adapters.openai_auth import is_openai_account_deactivated_error
from adapters.chatgpt_http_transport import (
    build_chatgpt_session as opll_build_chatgpt_session,
    session_get_with_transport_fallback as opll_session_get_with_transport_fallback,
)
from core.task_control import TaskCancelledError, check_task_cancelled


ACCOUNT_LIVENESS_PROBE_PATHS = (
    "/backend-api/accounts/optimized/check",
    "/backend-api/accounts/check/v4-2023-04-27?timezone_offset_min=0",
    "/backend-api/me",
    "/backend-api/models",
)


def _checked_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _has_storage_state(value: str | dict) -> bool:
    if isinstance(value, dict):
        return bool(value)
    return bool(str(value or "").strip())


def _result(
    status: str,
    reason: str,
    *,
    http_status: int = 0,
    probe_path: str = "",
    session_refreshed: bool = False,
    access_token: str = "",
    session_json: str = "",
    responses: list[dict] | None = None,
) -> dict:
    return {
        "status": status,
        "reason": reason,
        "checked_at": _checked_at(),
        "http_status": int(http_status or 0),
        "probe_path": str(probe_path or ""),
        "session_refreshed": bool(session_refreshed),
        "access_token": str(access_token or ""),
        "session_json": str(session_json or ""),
        "responses": list(responses or []),
    }


def _refresh_failure_reason(exc: Exception) -> tuple[str, str]:
    text = str(exc or "")
    lowered = text.casefold()
    if is_openai_account_deactivated_error(text):
        return "deactivated", "account_deactivated"
    expired_markers = (
        "http 401",
        "token_invalidated",
        "token_expired",
        "session expired",
        "session 已失效",
        "没有 accesstoken",
        "missing accesstoken",
    )
    if any(marker in lowered for marker in expired_markers):
        return "session_expired", "cookie_session_expired"
    return "inconclusive", "cookie_refresh_failed"


def _token_has_fresh_exp(access_token: str, *, min_remaining_seconds: int = 3600) -> bool:
    token = str(access_token or "").strip()
    if len(token.split(".")) < 3:
        return False
    claims = decode_jwt_payload(token)
    if not isinstance(claims, dict):
        return False
    exp = claims.get("exp")
    if exp is None:
        return False
    try:
        exp_ts = float(exp)
    except (TypeError, ValueError):
        return False
    return exp_ts > time.time() + max(0, int(min_remaining_seconds))


def _close_session_safely(session: Any) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def check_account_liveness(
    access_token: str,
    storage_state_json: str | dict = "",
    proxy_url: str = "",
    *,
    timeout: int = 20,
    probe_paths: Iterable[str] = ACCOUNT_LIVENESS_PROBE_PATHS,
    refresh_access_token_fn: Callable | None = None,
    session=None,
    session_factory: Callable | None = None,
    session_get: Callable | None = None,
    stop_event: Any = None,
    raise_on_transport_error: bool = False,
) -> dict:
    """Classify an account without treating temporary HTTP failures as a dead account.

    A 200 JSON response is authoritative evidence that the account is alive. Only an
    explicit deactivation marker is classified as ``deactivated``. Authentication
    failures describe the saved session, not the account itself.
    """
    check_task_cancelled(stop_event)

    token = str(access_token or "").strip()
    refreshed = False
    refreshed_session_json = ""
    refresh_error: Exception | None = None

    if _has_storage_state(storage_state_json) and not _token_has_fresh_exp(token, min_remaining_seconds=3600):
        if refresh_access_token_fn is not None:
            refresher = refresh_access_token_fn
        else:
            from adapters.chatgpt_http_transport import refresh_access_token_from_storage_state
            refresher = refresh_access_token_from_storage_state
        try:
            check_task_cancelled(stop_event)
            # The refresh helper removes Authorization before calling /api/auth/session;
            # a non-empty placeholder lets cookie-only imports use the same helper.
            refresh_payload = refresher(token or "cookie-session", storage_state_json, proxy_url)
            check_task_cancelled(stop_event)
            refreshed_token = str((refresh_payload or {}).get("access_token") or "").strip()
            if not refreshed_token:
                raise RuntimeError("Cookie Session 已失效，响应中没有 accessToken")
            token = refreshed_token
            refreshed = True
            refreshed_session_json = str((refresh_payload or {}).get("session_json") or "")
        except TaskCancelledError:
            raise
        except Exception as exc:
            refresh_error = exc
            status, reason = _refresh_failure_reason(exc)
            if status == "deactivated":
                return _result(status, reason)

    if not token:
        if refresh_error is not None:
            status, reason = _refresh_failure_reason(refresh_error)
            return _result(status, reason)
        return _result("inconclusive", "missing_credentials")

    factory = session_factory or opll_build_chatgpt_session
    getter = session_get or opll_session_get_with_transport_fallback
    owns_session = session is None or refreshed
    active_session = None if owns_session else session
    if owns_session:
        try:
            active_session = factory(token, proxy_url, storage_state_json)
        except Exception:
            if raise_on_transport_error:
                raise
            return _result(
                "inconclusive",
                "session_build_failed",
                session_refreshed=refreshed,
                access_token=token if refreshed else "",
                session_json=refreshed_session_json,
            )

    responses: list[dict] = []
    temporary_response: dict | None = None
    last_transport_exc: Exception | None = None
    try:
        for endpoint_path in tuple(probe_paths):
            check_task_cancelled(stop_event)
            path = str(endpoint_path or "").strip()
            if not path:
                continue
            capture_path = path.split("?", 1)[0]
            try:
                response = getter(
                    active_session,
                    f"https://chatgpt.com{path}",
                    headers={
                        "Accept": "application/json",
                        "Referer": "https://chatgpt.com/",
                        "Authorization": f"Bearer {token}",
                    },
                    timeout=max(1, int(timeout or 20)),
                )
                check_task_cancelled(stop_event)
                status_code = int(getattr(response, "status_code", 0) or 0)
                try:
                    payload = response.json()
                except Exception:
                    payload = None
                try:
                    response_text = str(getattr(response, "text", "") or "")[:800]
                except Exception:
                    response_text = ""
                summary = {"path": capture_path, "status": status_code, "json": isinstance(payload, (dict, list))}
                responses.append(summary)

                if is_openai_account_deactivated_error(payload if payload is not None else response_text):
                    return _result(
                        "deactivated",
                        "account_deactivated",
                        http_status=status_code,
                        probe_path=capture_path,
                        session_refreshed=refreshed,
                        access_token=token if refreshed else "",
                        session_json=refreshed_session_json,
                        responses=responses,
                    )
                if status_code == 200 and isinstance(payload, (dict, list)):
                    return _result(
                        "alive",
                        "authoritative_json",
                        http_status=status_code,
                        probe_path=capture_path,
                        session_refreshed=refreshed,
                        access_token=token if refreshed else "",
                        session_json=refreshed_session_json,
                        responses=responses,
                    )
                if temporary_response is None and (status_code in {403, 429} or status_code >= 500):
                    temporary_response = summary
            except TaskCancelledError:
                raise
            except Exception as exc:
                last_transport_exc = exc
                responses.append({"path": capture_path, "status": 0, "json": False})
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)

    reached_statuses = [int(item.get("status") or 0) for item in responses if int(item.get("status") or 0) > 0]
    if reached_statuses and all(status == 401 for status in reached_statuses):
        first = responses[0]
        return _result(
            "session_expired",
            "all_probes_unauthorized",
            http_status=401,
            probe_path=str(first.get("path") or ""),
            session_refreshed=refreshed,
            access_token=token if refreshed else "",
            session_json=refreshed_session_json,
            responses=responses,
        )
    if temporary_response is not None:
        status_code = int(temporary_response.get("status") or 0)
        return _result(
            "inconclusive",
            f"temporary_http_{status_code}",
            http_status=status_code,
            probe_path=str(temporary_response.get("path") or ""),
            session_refreshed=refreshed,
            access_token=token if refreshed else "",
            session_json=refreshed_session_json,
            responses=responses,
        )
    if not reached_statuses:
        if raise_on_transport_error and last_transport_exc is not None:
            raise last_transport_exc
        reason = "network_error" if responses else "no_probe_paths"
        return _result(
            "inconclusive",
            reason,
            session_refreshed=refreshed,
            access_token=token if refreshed else "",
            session_json=refreshed_session_json,
            responses=responses,
        )
    last = responses[-1]
    return _result(
        "inconclusive",
        "mixed_or_non_authoritative_responses",
        http_status=int(last.get("status") or 0),
        probe_path=str(last.get("path") or ""),
        session_refreshed=refreshed,
        access_token=token if refreshed else "",
        session_json=refreshed_session_json,
        responses=responses,
    )
