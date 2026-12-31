"""Team Pull Billing Service: pure-HTTP card bind/remove, seat expansion, and full-pull auto-cleanup orchestration."""
from __future__ import annotations

import hashlib
import threading
import time
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Callable

from workbench.protocol.card_utils import CardPayload, parse_card_line
from workbench.protocol.team_billing import (
    bind_owner_payment_card,
    expand_owner_team_seats,
    list_owner_payment_methods,
    preview_owner_seat_expansion,
    remove_owner_payment_method,
)
from workbench.protocol.team_pull import (
    pick_clean_us_proxy_for_browser,
    send_team_workspace_invites,
)
from workbench.services.account_sync_service import (
    AccountSyncService,
    _close_http_sess_safely,
    _fetch_live_v4_with_rt_fallback,
)


class TeamBillingError(RuntimeError):
    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = str(detail)
        self.status_code = int(status_code)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hcaptcha_config_from_settings(rt: Any) -> dict[str, Any]:
    s = rt.settings.get_all() if hasattr(rt, "settings") else {}
    return {
        "enabled": s.get("hcaptcha_enabled") is not False,
        "provider": str(s.get("hcaptcha_provider") or "yescaptcha").strip().lower() or "yescaptcha",
        "api_key": str(s.get("hcaptcha_api_key") or "").strip(),
        "base_url": str(s.get("hcaptcha_base_url") or "").strip(),
    }


def _card_from_saved_dict(raw: dict[str, Any]) -> CardPayload | None:
    if not isinstance(raw, dict):
        return None
    line = str(raw.get("raw") or raw.get("card_line") or "").strip()
    if line and "|" in line:
        try:
            return parse_card_line(line)
        except ValueError:
            pass
    num = str(raw.get("card") or raw.get("number") or raw.get("pan") or "").strip()
    mm = str(raw.get("exp_month") or raw.get("month") or "").strip()
    yy = str(raw.get("exp_year") or raw.get("year") or "").strip()
    exp = str(raw.get("exp") or raw.get("expiry") or "").strip()
    cvc = str(raw.get("cvc") or raw.get("cvv") or "").strip()
    name = str(raw.get("name") or raw.get("holder") or "").strip()
    if exp and "/" in exp and (not mm or not yy):
        mm, yy = [x.strip() for x in exp.split("/", 1)]
    if not (num and mm and yy and cvc):
        return None
    try:
        return parse_card_line(f"{num}|{mm}|{yy}|{cvc}" + (f"|{name}" if name else ""))
    except ValueError:
        return None


def _stable_saved_card_id(cp: CardPayload, idx: int) -> str:
    digest = hashlib.sha256(f"{cp.number}:{cp.exp_month}:{cp.exp_year}:{idx}".encode("utf-8")).hexdigest()[:12]
    return f"saved_{digest}"


def list_saved_payment_cards_masked(rt: Any) -> list[dict[str, Any]]:
    """Return masked summary of locally saved payment cards (never exposing raw PAN or CVC)."""
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(rt.settings.list_payment_cards() or []):
        if not isinstance(raw, dict):
            continue
        cp = _card_from_saved_dict(raw)
        if cp is None:
            continue
        cid = _stable_saved_card_id(cp, idx)
        label = str(raw.get("label") or raw.get("remark") or raw.get("name") or "").strip()
        out.append(
            {
                "card_id": cid,
                "label": label or f"卡 #{idx + 1}",
                "masked": cp.masked,
                "last4": cp.last4,
                "exp_month": cp.exp_month,
                "exp_year": cp.exp_year,
                "name": cp.name,
            }
        )
    return out


def resolve_card_payload(rt: Any, *, card_line: str = "", saved_card_id: str = "") -> CardPayload:
    """Resolve an in-memory CardPayload from either a raw card_line or a saved_card_id."""
    raw_line = str(card_line or "").strip()
    if raw_line:
        try:
            return parse_card_line(raw_line)
        except ValueError as exc:
            raise TeamBillingError(f"银行卡格式错误：{exc}", 400) from exc

    cid = str(saved_card_id or "").strip()
    if cid:
        for idx, raw in enumerate(rt.settings.list_payment_cards() or []):
            if not isinstance(raw, dict):
                continue
            cp = _card_from_saved_dict(raw)
            if cp is None:
                continue
            if _stable_saved_card_id(cp, idx) == cid:
                return cp
        raise TeamBillingError("未找到选定的本地保存银行卡或该卡信息无效", 404)

    raise TeamBillingError("请提供银行卡（选择本地卡或输入 卡号|MM/YY|CVC）", 400)


def resolve_owner_workspace(rt: Any, owner_email: str) -> tuple[Any, dict[str, Any], str, str, str, str, Any]:
    """Fetch live v4 + active workspace_id for a Team owner account."""
    acct = rt.accounts.get_account(owner_email)
    if acct is None:
        raise TeamBillingError(f"母号不存在: {owner_email}", 404)
    sess_data = rt.accounts.get_session(owner_email) or {}
    if not str(sess_data.get("access_token") or "").strip() and not str(acct.openai_rt or "").strip():
        raise TeamBillingError("母号缺少 Access Token 且无 RT，请先执行协议登录", 400)
    proxy_url = rt.proxies.local_proxy("")
    access_token, storage_state, v4, http_sess, _rt_patch = _fetch_live_v4_with_rt_fallback(
        rt, acct, sess_data, proxy_url, auto_rt_refresh=True
    )
    if v4.get("status") != "ok":
        _close_http_sess_safely(http_sess)
        raise TeamBillingError(
            f"拉取母号工作区信息失败（{v4.get('error') or 'unknown'}），请先协议登录",
            401 if v4.get("http_status") == 401 else 502,
        )
    team_workspaces = list(v4.get("team_workspaces") or [])
    ws0 = next((w for w in team_workspaces if isinstance(w, dict) and w.get("account_id")), None)
    if not ws0:
        _close_http_sess_safely(http_sess)
        raise TeamBillingError("该母号未检测到有效的 Team 工作区（可能已到期）", 400)
    team_role = str(v4.get("team_role") or "").strip().lower()
    if team_role not in ("primary_owner", "co_owner", "owner", "admin"):
        _close_http_sess_safely(http_sess)
        raise TeamBillingError("仅 Team 母号或管理员可执行账单与扩容操作", 403)
    ws_id = str(ws0.get("account_id") or "")
    ws_name = str(ws0.get("name") or "MyTeam")
    return acct, sess_data, access_token, storage_state, ws_id, ws_name, http_sess


def get_owner_billing_cards(rt: Any, owner_email: str, *, include_portal: bool = True) -> dict[str, Any]:
    """Read-only fetch of owner's bound Stripe cards & subscription seat capacity."""
    _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = resolve_owner_workspace(rt, owner_email)
    try:
        res = list_owner_payment_methods(
            access_token,
            ws_id,
            proxy_url=rt.proxies.local_proxy(""),
            storage_state_json=storage_state,
            include_portal=include_portal,
            session=http_sess,
        )
    finally:
        _close_http_sess_safely(http_sess)
    return {
        **res,
        "owner_email": owner_email,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
    }


def _open_optional_us_chain(
    rt: Any,
    *,
    use_clean_us_ip: bool,
    sample_count: int = 6,
    sticky_minutes: int = 30,
    fallback_local: bool = False,
    log: Callable[[str], None] | None = None,
):
    say = log or (lambda _m: None)
    lp = rt.proxies.local_proxy("")
    if not use_clean_us_ip:
        return nullcontext(None), lp, "", None

    say(f"[干净美国IP] 正在并发抽样 {sample_count} 个美国住宅节点…")
    pick = pick_clean_us_proxy_for_browser(
        rt.settings.get_all(),
        local_proxy=lp,
        sample_count=sample_count,
        sticky_minutes=sticky_minutes,
    )
    if not pick.get("ok"):
        if not fallback_local:
            raise TeamBillingError(str(pick.get("error") or "未筛到可用 A/B 级美国住宅 IP"), 502)
        say(f"[干净美国IP] 筛选失败（{pick.get('error')}），按设置回退本地代理继续")
        return nullcontext(None), lp, "", None

    node = pick.get("node")
    dp = str(pick.get("dynamic_proxy") or "").strip()
    if node:
        say(
            f"[干净美国IP] 已锁定 {node.get('grade')} 级节点 {node.get('ip')} "
            f"({node.get('region')}/{node.get('city')} | 欺诈分 {node.get('scamalytics_score')})"
        )
    chain_cm = rt.proxies.open_chain(local_proxy=lp, dynamic_proxy=dp, log=say)
    return chain_cm, lp, dp, node


def _emit_billing_log(rt: Any, msg: str, *, email: str = "") -> None:
    """Safely publish billing logs via EventBus (with fallback for test doubles)."""
    try:
        bus = getattr(rt, "bus", None)
        if bus is not None and callable(getattr(bus, "emit_log", None)):
            bus.emit_log(msg, email=email)
            return
        logs_repo = getattr(rt, "logs", None)
        if logs_repo is not None:
            if callable(getattr(logs_repo, "append_log", None)):
                logs_repo.append_log(
                    ts=datetime.now().strftime("%H:%M:%S"),
                    epoch=time.time(),
                    level="info",
                    email=email,
                    message=msg,
                )
            elif callable(getattr(logs_repo, "add", None)):
                logs_repo.add(msg, email=email)
    except Exception:
        pass


def bind_owner_card_service(
    rt: Any,
    owner_email: str,
    *,
    card_line: str = "",
    saved_card_id: str = "",
    billing_address: dict[str, Any] | None = None,
    set_default: bool = True,
    use_clean_us_ip: bool = True,
    sample_count: int = 6,
    sticky_minutes: int = 30,
    fallback_local: bool = False,
) -> dict[str, Any]:
    """Bind a payment card to the owner's Stripe Portal using an optional clean Grade-A US residential IP."""
    card = resolve_card_payload(rt, card_line=card_line, saved_card_id=saved_card_id)
    logs: list[str] = []

    def _say(msg: str) -> None:
        logs.append(msg)
        _emit_billing_log(rt, msg, email=owner_email)

    _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = resolve_owner_workspace(rt, owner_email)
    _close_http_sess_safely(http_sess)

    chain_cm, lp, dp, node = _open_optional_us_chain(
        rt,
        use_clean_us_ip=use_clean_us_ip,
        sample_count=sample_count,
        sticky_minutes=sticky_minutes,
        fallback_local=fallback_local,
        log=_say,
    )
    hc_cfg = _hcaptcha_config_from_settings(rt)
    with chain_cm as pcfg:
        eff_proxy = str(getattr(pcfg, "chain_url", "") or lp)
        res = bind_owner_payment_card(
            access_token,
            ws_id,
            card,
            owner_email=owner_email,
            billing_address=billing_address,
            set_default=set_default,
            proxy_url=eff_proxy,
            public_proxy_url=dp,
            hcaptcha_config=hc_cfg,
            storage_state_json=storage_state,
            log=_say,
        )
        cards_after = list_owner_payment_methods(
            access_token,
            ws_id,
            proxy_url=eff_proxy,
            storage_state_json=storage_state,
            include_portal=False,
        )

    return {
        **res,
        "owner_email": owner_email,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
        "node": node,
        "cards": cards_after.get("cards") or [],
        "logs": logs,
    }


def remove_owner_card_service(
    rt: Any,
    owner_email: str,
    *,
    pm_id: str,
    restore_default_pm_id: str = "",
) -> dict[str, Any]:
    """Detach a bound card from the owner's Stripe Portal (optionally restoring a fallback default card first)."""
    logs: list[str] = []

    def _say(msg: str) -> None:
        logs.append(msg)
        _emit_billing_log(rt, msg, email=owner_email)

    _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = resolve_owner_workspace(rt, owner_email)
    try:
        res = remove_owner_payment_method(
            access_token,
            ws_id,
            pm_id,
            restore_default_pm_id=restore_default_pm_id,
            proxy_url=rt.proxies.local_proxy(""),
            storage_state_json=storage_state,
            log=_say,
            session=http_sess,
        )
    finally:
        _close_http_sess_safely(http_sess)
    return {
        **res,
        "owner_email": owner_email,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
        "logs": logs,
    }


def preview_owner_seats_service(
    rt: Any,
    owner_email: str,
    *,
    mode: str = "add_standard",
    seat_delta: int = 1,
) -> dict[str, Any]:
    """Read-only proration preview for expanding or upgrading seats on an owner workspace."""
    _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = resolve_owner_workspace(rt, owner_email)
    try:
        res = preview_owner_seat_expansion(
            access_token,
            ws_id,
            mode=mode,
            seat_delta=seat_delta,
            proxy_url=rt.proxies.local_proxy(""),
            storage_state_json=storage_state,
            session=http_sess,
        )
    finally:
        _close_http_sess_safely(http_sess)
    return {
        **res,
        "owner_email": owner_email,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
    }


def expand_owner_seats_service(
    rt: Any,
    owner_email: str,
    *,
    mode: str = "add_standard",
    seat_delta: int = 1,
    expected_card_last4: str = "",
    max_charge_usd: float | None = None,
) -> dict[str, Any]:
    """Commit Team seat expansion and refresh owner seat stats."""
    logs: list[str] = []

    def _say(msg: str) -> None:
        logs.append(msg)
        _emit_billing_log(rt, msg, email=owner_email)

    _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = resolve_owner_workspace(rt, owner_email)
    try:
        res = expand_owner_team_seats(
            access_token,
            ws_id,
            mode=mode,
            seat_delta=seat_delta,
            expected_card_last4=expected_card_last4,
            max_charge_usd=max_charge_usd,
            proxy_url=rt.proxies.local_proxy(""),
            storage_state_json=storage_state,
            log=_say,
            session=http_sess,
        )
    finally:
        _close_http_sess_safely(http_sess)

    refreshed_stats = None
    if res.get("ok"):
        try:
            snap = AccountSyncService(rt).refresh_team_seat_stats(owner_email)
            refreshed_stats = snap.get("team_seat_stats")
        except Exception:
            refreshed_stats = None

    return {
        **res,
        "owner_email": owner_email,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
        "team_seat_stats": refreshed_stats,
        "logs": logs,
    }


class TeamPullFullJobManager:
    """In-memory orchestrator for one-click bind -> expand -> invite/join -> GUARANTEED card removal."""

    def __init__(
        self,
        *,
        bind_fn: Callable[..., dict[str, Any]] | None = None,
        expand_fn: Callable[..., dict[str, Any]] | None = None,
        invite_fn: Callable[..., dict[str, Any]] | None = None,
        remove_fn: Callable[..., dict[str, Any]] | None = None,
        poll_interval_s: float = 1.5,
    ) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._bind_fn = bind_fn or bind_owner_payment_card
        self._expand_fn = expand_fn or expand_owner_team_seats
        self._invite_fn = invite_fn or send_team_workspace_invites
        self._remove_fn = remove_fn or remove_owner_payment_method
        self._poll_interval_s = max(0.05, float(poll_interval_s))

    def _snapshot(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            **job,
            "logs": list(job.get("logs") or []),
            "invited": list(job.get("invited") or []),
            "failed_invites": list(job.get("failed_invites") or []),
            "remaining_cards": list(job.get("remaining_cards") or []),
        }

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return self._snapshot(job) if job else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            ordered = sorted(self._jobs.values(), key=lambda x: str(x.get("created_at") or ""), reverse=True)
            return [self._snapshot(j) for j in ordered[: max(1, int(limit or 20))]]

    def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ev = self._cancel_events.get(job_id)
            job = self._jobs.get(job_id)
            if ev is not None:
                ev.set()
            if job is not None and job.get("status") == "running":
                job["cancel_requested"] = True
            return self._snapshot(job) if job else None

    def stop_all(self) -> int:
        """Signal all running full-pull jobs to cancel cleanly during runtime shutdown."""
        stopped = 0
        with self._lock:
            for jid, ev in self._cancel_events.items():
                job = self._jobs.get(jid)
                if job is not None and job.get("status") == "running":
                    ev.set()
                    job["cancel_requested"] = True
                    stopped += 1
        return stopped

    def _append_log(self, rt: Any, job_id: str, owner_email: str, msg: str) -> None:
        ts_msg = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["logs"].append(ts_msg)
                if len(job["logs"]) > 200:
                    job["logs"] = job["logs"][-200:]
                job["updated_at"] = _now_iso()
        _emit_billing_log(rt, msg, email=owner_email)

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(fields)
                job["updated_at"] = _now_iso()

    def start_job(
        self,
        rt: Any,
        owner_email: str,
        *,
        card: CardPayload,
        billing_address: dict[str, Any] | None = None,
        use_clean_us_ip: bool = True,
        sample_count: int = 6,
        sticky_minutes: int = 30,
        fallback_local: bool = False,
        expand_seats: bool = True,
        seat_mode: str = "add_premium",
        seat_delta: int = 0,
        max_charge_usd: float | None = None,
        emails: list[str] | None = None,
        role: str = "standard-user",
        resend_emails: bool = True,
        auto_join: bool = True,
        auto_phone_verify: bool = False,
        auto_enable_mfa: bool = False,
        phone_country: int | None = 73,
        concurrency: int = 3,
        auto_remove_card: bool = True,
        join_timeout_seconds: int = 900,
        run_sync: bool = False,
    ) -> dict[str, Any]:
        """Launch full-pull pipeline in background (or synchronously in tests) with guaranteed card detach."""
        job_id = f"tpfull-{uuid.uuid4().hex[:10]}"
        cancel_ev = threading.Event()
        targets = [e.strip() for e in (emails or []) if e and "@" in e.strip()]
        now = _now_iso()
        job: dict[str, Any] = {
            "job_id": job_id,
            "owner_email": owner_email,
            "status": "running",
            "stage": "init",
            "cancel_requested": False,
            "created_at": now,
            "updated_at": now,
            "finished_at": "",
            "card_last4": card.last4,
            "bound_pm_id": "",
            "previous_default_pm_id": "",
            "auto_remove_card": bool(auto_remove_card),
            "card_removed": False,
            "card_removal_verified": False,
            "card_removal_error": "",
            "remaining_cards": [],
            "node": None,
            "expand_result": None,
            "invited": [],
            "failed_invites": [],
            "join_task_id": "",
            "join_summary": None,
            "error": "",
            "logs": [],
        }
        with self._lock:
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_ev
            if len(self._jobs) > 60:
                oldest = sorted(self._jobs.keys(), key=lambda k: str(self._jobs[k].get("created_at") or ""))
                for k in oldest[:-40]:
                    if self._jobs[k].get("status") != "running":
                        self._jobs.pop(k, None)
                        self._cancel_events.pop(k, None)

        def _runner() -> None:
            say = lambda m: self._append_log(rt, job_id, owner_email, m)
            bound_pm_id = ""
            previous_default_pm_id = ""
            access_token = ""
            storage_state = ""
            ws_id = ""
            ws_name = ""
            eff_proxy = rt.proxies.local_proxy("")
            dp = ""
            chain_cm = nullcontext(None)

            try:
                self._update(job_id, stage="resolve_owner")
                say(f"[一键全自动] 启动母号 {owner_email} 全流程（付款卡 ****{card.last4}，自动删卡={'开' if auto_remove_card else '关'}）")
                _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = resolve_owner_workspace(rt, owner_email)
                _close_http_sess_safely(http_sess)

                self._update(job_id, stage="screen_proxy")
                chain_cm, lp, dp, node = _open_optional_us_chain(
                    rt,
                    use_clean_us_ip=use_clean_us_ip,
                    sample_count=sample_count,
                    sticky_minutes=sticky_minutes,
                    fallback_local=fallback_local,
                    log=say,
                )
                self._update(job_id, node=node)
                hc_cfg = _hcaptcha_config_from_settings(rt)

                with chain_cm as pcfg:
                    eff_proxy = str(getattr(pcfg, "chain_url", "") or lp)

                    if cancel_ev.is_set():
                        raise RuntimeError("任务已取消（尚未绑卡）")

                    # Step 1: Bind card & set default
                    self._update(job_id, stage="bind_card")
                    bind_res = self._bind_fn(
                        access_token,
                        ws_id,
                        card,
                        owner_email=owner_email,
                        billing_address=billing_address,
                        set_default=True,
                        proxy_url=eff_proxy,
                        public_proxy_url=dp,
                        hcaptcha_config=hc_cfg,
                        storage_state_json=storage_state,
                        log=say,
                    )
                    if not bind_res.get("ok") or not str(bind_res.get("pm_id") or "").strip():
                        raise RuntimeError(str(bind_res.get("error") or "纯协议绑卡失败"))

                    bound_pm_id = str(bind_res["pm_id"]).strip()
                    previous_default_pm_id = str(bind_res.get("previous_default_pm_id") or "").strip()
                    self._update(
                        job_id,
                        bound_pm_id=bound_pm_id,
                        previous_default_pm_id=previous_default_pm_id,
                    )

                    # Everything after binding card MUST be inside try...finally so card is ALWAYS detached!
                    try:
                        if cancel_ev.is_set():
                            raise RuntimeError("任务已取消，准备自动移除已绑付款卡")

                        # Step 2: Expand seats (charging newly bound card)
                        if expand_seats and int(seat_delta or 0) > 0:
                            self._update(job_id, stage="expand_seats")
                            exp_res = self._expand_fn(
                                access_token,
                                ws_id,
                                mode=seat_mode,
                                seat_delta=int(seat_delta),
                                expected_card_last4=card.last4,
                                max_charge_usd=max_charge_usd,
                                proxy_url=eff_proxy,
                                storage_state_json=storage_state,
                                log=say,
                            )
                            self._update(job_id, expand_result=exp_res)
                            if not exp_res.get("ok"):
                                raise RuntimeError(str(exp_res.get("error") or "席位扩容失败"))

                        if cancel_ev.is_set():
                            raise RuntimeError("任务已取消，准备自动移除已绑付款卡")

                        # Step 3: Batch invite sub-accounts
                        if targets:
                            self._update(job_id, stage="invite_members")
                            say(f"[一键全自动] 正在批量邀请 {len(targets)} 个子号进入 {ws_name}…")
                            inv_res = self._invite_fn(
                                access_token,
                                ws_id,
                                targets,
                                role=role,
                                resend_emails=resend_emails,
                                proxy_url=eff_proxy,
                                storage_state_json=storage_state,
                            )
                            invited = list(inv_res.get("invited") or [])
                            failed_inv = list(inv_res.get("failed") or [])
                            self._update(job_id, invited=invited, failed_invites=failed_inv)
                            say(f"[一键全自动] 邀请结果：成功 {len(invited)}，失败 {len(failed_inv)}")
                            if not invited and failed_inv:
                                raise RuntimeError(f"批量邀请全部失败：{failed_inv[0].get('error')}")

                            # Step 4: Wait for local sub-accounts to finish joining workspace
                            local_joinable = [em for em in invited if rt.accounts.get_account(em) is not None]
                            if auto_join and local_joinable:
                                self._update(job_id, stage="join_members")
                                say(f"[一键全自动] 提交 {len(local_joinable)} 个本地子号自动入空间任务并等待全部完成…")
                                task_info = rt.engine.submit_task(
                                    "team_join",
                                    local_joinable,
                                    config={
                                        "workspace_id": ws_id,
                                        "workspace_name": ws_name,
                                        "owner_email": owner_email,
                                        "allow_relogin": True,
                                        "auto_phone_verify": bool(auto_phone_verify),
                                        "auto_enable_mfa": bool(auto_enable_mfa),
                                        "phone_country": phone_country,
                                        "concurrency": concurrency,
                                    },
                                )
                                j_tid = str((task_info or {}).get("task_id") or "")
                                self._update(job_id, join_task_id=j_tid)

                                deadline = time.monotonic() + max(30, int(join_timeout_seconds or 900))
                                last_done = -1
                                while j_tid and time.monotonic() < deadline:
                                    if cancel_ev.is_set():
                                        say("[一键全自动] 收到取消指令，停止等待入空间并立即进入自动删卡阶段")
                                        break
                                    trec = None
                                    if hasattr(rt, "tasks"):
                                        get_detail_fn = getattr(rt.tasks, "get_task_detail", None) or getattr(
                                            rt.tasks, "get_task", None
                                        )
                                        if callable(get_detail_fn):
                                            trec = get_detail_fn(j_tid)
                                    if not isinstance(trec, dict):
                                        break
                                    st_val = str(trec.get("status") or "").lower()
                                    done_cnt = int(trec.get("succeeded") or 0) + int(trec.get("failed") or 0) + int(trec.get("cancelled") or 0)
                                    tot_cnt = int(trec.get("total") or len(local_joinable))
                                    if done_cnt != last_done:
                                        last_done = done_cnt
                                        self._update(
                                            job_id,
                                            join_summary={
                                                "task_id": j_tid,
                                                "status": st_val,
                                                "total": tot_cnt,
                                                "succeeded": int(trec.get("succeeded") or 0),
                                                "failed": int(trec.get("failed") or 0),
                                                "cancelled": int(trec.get("cancelled") or 0),
                                            },
                                        )
                                        say(
                                            f"[一键全自动] 子号入空间进度: {done_cnt}/{tot_cnt} "
                                            f"(成功 {int(trec.get('succeeded') or 0)} / 失败 {int(trec.get('failed') or 0)})"
                                        )
                                    if st_val in ("completed", "failed", "cancelled", "done", "finished"):
                                        break
                                    time.sleep(self._poll_interval_s)
                    finally:
                        # Step 5: GUARANTEED card cleanup!
                        if auto_remove_card and bound_pm_id:
                            self._update(job_id, stage="remove_card")
                            say(f"[一键全自动] 进入安全自动删卡阶段，准备移除付款卡 ****{card.last4} ({bound_pm_id})…")
                            removed_ok = False
                            verified = False
                            last_rem_err = ""
                            remaining_cards: list[dict[str, Any]] = []
                            for attempt in range(1, 4):
                                try:
                                    rem_res = self._remove_fn(
                                        access_token,
                                        ws_id,
                                        bound_pm_id,
                                        restore_default_pm_id=previous_default_pm_id,
                                        proxy_url=eff_proxy,
                                        storage_state_json=storage_state,
                                        log=say,
                                    )
                                except Exception as rem_exc:
                                    rem_res = {"ok": False, "error": str(rem_exc)}
                                remaining_cards = list(rem_res.get("remaining_cards") or [])
                                if rem_res.get("ok"):
                                    removed_ok = True
                                    verified = bool(rem_res.get("verified_absent", True))
                                    last_rem_err = ""
                                    break
                                last_rem_err = str(rem_res.get("error") or "删卡失败")
                                say(f"[一键全自动] 第 {attempt}/3 次移除付款卡未成功（{last_rem_err}）…")
                                if attempt < 3:
                                    time.sleep(float(attempt * 2))

                            self._update(
                                job_id,
                                card_removed=removed_ok,
                                card_removal_verified=verified,
                                card_removal_error=last_rem_err,
                                remaining_cards=remaining_cards,
                            )
                            if removed_ok:
                                say(f"[一键全自动] 付款卡 ****{card.last4} 已彻底移除并复核确认！")
                            else:
                                say(f"[一键全自动] 警告：自动删卡 3 次重试均失败（{last_rem_err}），请立即在界面点击「移除此卡」手动移除！")

                # Best-effort refresh owner seat snapshot after completion
                try:
                    AccountSyncService(rt).refresh_team_seat_stats(owner_email)
                except Exception:
                    pass

                final_status = "cancelled" if cancel_ev.is_set() else "completed"
                self._update(job_id, status=final_status, stage="done", finished_at=_now_iso())
                say(f"[一键全自动] 全流程结束（状态={final_status}）")
            except Exception as exc:
                err_msg = getattr(exc, "detail", None) or str(exc)
                say(f"[一键全自动] 流程异常中止：{err_msg}")
                self._update(
                    job_id,
                    status="cancelled" if cancel_ev.is_set() else "failed",
                    stage="done",
                    error=str(err_msg)[:300],
                    finished_at=_now_iso(),
                )
            finally:
                close_db = getattr(getattr(rt, "db", None), "close_current_thread", None)
                if callable(close_db):
                    try:
                        close_db()
                    except Exception:
                        pass

        if run_sync:
            _runner()
            return self.get_job(job_id) or self._snapshot(job)

        t = threading.Thread(target=_runner, name=f"team-pull-full-{job_id}", daemon=True)
        t.start()
        return self.get_job(job_id) or self._snapshot(job)


_GLOBAL_FULL_JOB_MGR = TeamPullFullJobManager()


def get_full_job_manager() -> TeamPullFullJobManager:
    return _GLOBAL_FULL_JOB_MGR


__all__ = [
    "TeamBillingError",
    "TeamPullFullJobManager",
    "bind_owner_card_service",
    "expand_owner_seats_service",
    "get_full_job_manager",
    "get_owner_billing_cards",
    "list_saved_payment_cards_masked",
    "preview_owner_seats_service",
    "remove_owner_card_service",
    "resolve_card_payload",
    "resolve_owner_workspace",
]
