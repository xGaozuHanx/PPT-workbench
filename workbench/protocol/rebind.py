"""Pure-HTTP email rebind service facade (uses protocol login for recent-auth refresh)."""
from __future__ import annotations

import threading
from typing import Any, Callable

from core.app_models import MailAccount
from engines.protocol_login_core import login_account_via_protocol
from adapters.rebind_service import RebindFlowError, RebindProtocolClient, execute_rebind_flow
from core.task_control import TaskCancelledError


def run_protocol_rebind(
    account: MailAccount,
    session_payload: dict[str, Any],
    *,
    new_email: str,
    proxy_url: str = "",
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    manual_code_provider: Callable[[str], str] | None = None,
    stage_callback: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    say = log or (lambda _m: None)
    access_token = str((session_payload or {}).get("access_token") or "").strip()
    storage_state_json = str((session_payload or {}).get("storage_state_json") or "")

    with RebindProtocolClient(
        access_token=access_token,
        storage_state_json=storage_state_json,
        proxy_url=proxy_url,
    ) as client:

        def refresher() -> dict[str, Any]:
            return login_account_via_protocol(
                account,
                proxy_url,
                log=say,
                stop_event=stop_event,
                allow_cookie_refresh=False,
            )

        try:
            res = execute_rebind_flow(
                client,
                old_email=account.email,
                new_email=new_email,
                mail_reader=None,
                stop_event=stop_event,
                session_refresher=refresher,
                stage_callback=stage_callback,
                manual_code_provider=manual_code_provider,
            )
        except RebindFlowError as exc:
            if exc.code.upper() in ("CANCELLED", "CANCELED"):
                raise TaskCancelledError(exc.message) from exc
            raise
    return {
        "old_email": account.email,
        "new_email": res.new_email,
        "official_verified": res.official_verified,
        "confirmation": res.confirmation,
        "session_email": res.session_email,
        "session_update": res.session_update,
        "session_refresh_error": res.session_refresh_error,
        "eligibility_type": res.eligibility_type,
    }
