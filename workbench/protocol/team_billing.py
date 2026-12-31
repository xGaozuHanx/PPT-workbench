"""Pure-HTTP Team owner Stripe Billing Portal card lifecycle & ChatGPT seat expansion protocol.

Supports:
- Inspecting bound cards & subscription state via ChatGPT backend-api + Stripe Billing Portal (`pay.openai.com`)
- Binding a new card via Stripe SetupIntent + Telemetry + optional Radar hCaptcha, setting it as both customer &
  subscription default
- Previewing (read-only proration quote) and committing Team seat expansion / premium seat upgrades
- Restoring any previous default card and detaching the temporary payment card cleanly (with verification)
"""
from __future__ import annotations

import html
import json
import random
import re
import time
import uuid
from typing import Any, Callable
from urllib.parse import quote

from adapters.token_checker import (
    ME_HEADERS,
    _body,
    _close_session_safely,
    build_token_check_session,
)
from workbench.protocol.card_utils import (
    DEFAULT_BILLING_BY_COUNTRY,
    DEFAULT_STRIPE_PK,
    DEFAULT_STRIPE_RUNTIME_VERSION,
    STRIPE_API_BASE,
    STRIPE_VERSION_FULL,
    CardPayload,
    _extract_stripe_error,
)

_CHATGPT_ORIGIN = "https://chatgpt.com"
_PORTAL_API_BASE = "https://pay.openai.com/v1/billing_portal/sessions"
_DEFAULT_PORTAL_VERSION = "2025-06-30.basil"

VALID_SEAT_MODES = frozenset({"add_standard", "add_premium", "upgrade_premium"})


def _chatgpt_headers(token: str, workspace_id: str, target_path: str = "", *, json_body: bool = False) -> dict[str, str]:
    hdr = {
        **ME_HEADERS,
        "Authorization": f"Bearer {token}",
        "ChatGPT-Account-Id": workspace_id,
        "Origin": _CHATGPT_ORIGIN,
        "Referer": f"{_CHATGPT_ORIGIN}/admin/billing",
        "Accept": "application/json",
    }
    if json_body:
        hdr["Content-Type"] = "application/json"
    if target_path:
        hdr["x-openai-target-path"] = target_path
        hdr["x-openai-target-route"] = target_path
    return hdr


def _portal_headers(ek_key: str, stripe_version: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {ek_key}",
        "Stripe-Version": stripe_version or _DEFAULT_PORTAL_VERSION,
        "Accept": "application/json",
        "Origin": "https://pay.openai.com",
        "Referer": "https://pay.openai.com/",
    }


def _stripe_public_headers() -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Origin": "https://js.stripe.com",
        "Referer": "https://js.stripe.com/",
    }


def _subscription_portal_type(sub_id: str) -> str:
    return "product" if str(sub_id or "").startswith("sub_") else "pricing_plan"


def parse_portal_preloaded_json(portal_html: str) -> dict[str, Any]:
    """Extract Stripe Billing Portal ephemeral session metadata from portal HTML."""
    raw = str(portal_html or "")
    m = re.search(r'<script[^>]+id=["\']preloaded_json["\'][^>]*>(.*?)</script>', raw, re.S | re.I)
    if not m:
        raise RuntimeError("Stripe 账单门户页面未找到 preloaded_json 配置")
    decoded = html.unescape(m.group(1)).strip()
    try:
        data = json.loads(decoded)
    except Exception as exc:
        raise RuntimeError(f"解析 Stripe 账单门户 preloaded_json 失败: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("Stripe 账单门户 preloaded_json 结构异常")
    bps_id = str(data.get("portal_session_id") or "").strip()
    ek_key = str(data.get("session_api_key") or "").strip()
    if not bps_id or not ek_key:
        raise RuntimeError("Stripe 账单门户缺少 portal_session_id 或 session_api_key")
    return {
        "portal_session_id": bps_id,
        "session_api_key": ek_key,
        "publishable_key": str(data.get("publishable_key") or DEFAULT_STRIPE_PK).strip() or DEFAULT_STRIPE_PK,
        "stripe_version": str(data.get("current_version") or _DEFAULT_PORTAL_VERSION).strip() or _DEFAULT_PORTAL_VERSION,
        "return_url": str(data.get("return_url") or f"{_CHATGPT_ORIGIN}/admin/billing").strip(),
        "site_key": str(data.get("site_key") or data.get("hcaptcha_site_key") or "").strip(),
        "raw": data,
    }


def open_owner_billing_portal(
    access_token: str,
    workspace_id: str,
    *,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 25,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Open an ephemeral Stripe Billing Portal session for a Team owner workspace."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    if not token or not ws_id:
        raise RuntimeError("缺少母号 Access Token 或 workspace_id")

    owns_session = session is None
    active = session
    req_timeout = max(5, int(timeout or 25))
    try:
        factory = session_factory or build_token_check_session
        if active is None:
            active = factory(token, proxy_url, storage_state_json)

        target_path = "/backend-api/payments/customer_portal"
        resp = active.get(
            f"{_CHATGPT_ORIGIN}{target_path}",
            headers=_chatgpt_headers(token, ws_id, target_path),
            timeout=req_timeout,
        )
        st = int(getattr(resp, "status_code", 0) or 0)
        body = _body(resp)
        if st != 200 or not isinstance(body, dict) or not str(body.get("url") or "").strip():
            detail = str((body or {}).get("detail") or getattr(resp, "text", "") or "")[:240]
            raise RuntimeError(f"打开母号 Stripe 账单门户失败 (HTTP {st}): {detail}")

        portal_url = str(body["url"]).strip()
        pr = active.get(portal_url, timeout=req_timeout)
        pst = int(getattr(pr, "status_code", 0) or 0)
        if pst != 200:
            raise RuntimeError(f"加载 pay.openai.com 门户页面失败 (HTTP {pst})")

        ctx = parse_portal_preloaded_json(str(getattr(pr, "text", "") or ""))
        ctx["portal_url"] = portal_url

        # Fetch Stripe Portal customer & active subscriptions (best-effort, read-only)
        shdr = _portal_headers(ctx["session_api_key"], ctx["stripe_version"])
        bps = ctx["portal_session_id"]

        customer: dict[str, Any] = {}
        try:
            cr = active.get(f"{_PORTAL_API_BASE}/{bps}/exp/customer", headers=shdr, timeout=req_timeout)
            if int(getattr(cr, "status_code", 0) or 0) == 200:
                cbody = _body(cr)
                if isinstance(cbody, dict):
                    customer = cbody
        except Exception:
            customer = {}

        subscriptions: list[dict[str, Any]] = []
        try:
            sr = active.get(
                f"{_PORTAL_API_BASE}/{bps}/exp/subscriptions",
                params={"limit": "20"},
                headers=shdr,
                timeout=req_timeout,
            )
            if int(getattr(sr, "status_code", 0) or 0) == 200:
                sbody = _body(sr)
                if isinstance(sbody, dict) and isinstance(sbody.get("data"), list):
                    subscriptions = [x for x in sbody["data"] if isinstance(x, dict)]
        except Exception:
            subscriptions = []

        # Also fetch session object for hcaptcha site_key if missing in preloaded_json
        if not ctx.get("site_key"):
            try:
                sess_r = active.get(f"{_PORTAL_API_BASE}/{bps}", headers=shdr, timeout=req_timeout)
                if int(getattr(sess_r, "status_code", 0) or 0) == 200:
                    sb = _body(sess_r)
                    if isinstance(sb, dict) and sb.get("site_key"):
                        ctx["site_key"] = str(sb["site_key"]).strip()
            except Exception:
                pass

        ctx["customer"] = customer
        ctx["customer_id"] = str(customer.get("id") or "").strip()
        ctx["subscriptions"] = subscriptions
        ctx["subscription_ids"] = [str(x.get("id") or "").strip() for x in subscriptions if str(x.get("id") or "").strip()]
        return ctx
    finally:
        if owns_session and active is not None:
            _close_session_safely(active)


def _normalize_payment_method_item(
    pm: dict[str, Any],
    *,
    default_pm_id: str = "",
    sub_default_pm_id: str = "",
    portal_opt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pm_id = str(pm.get("id") or "").strip()
    card = pm.get("card") if isinstance(pm.get("card"), dict) else {}
    pm_type = str(pm.get("type") or ("card" if card else "other")).strip().lower()
    detach_reason = (portal_opt or {}).get("detach_disabled_reason")
    set_def_reason = (portal_opt or {}).get("set_as_customer_default_disabled_reason")
    return {
        "id": pm_id,
        "type": pm_type,
        "brand": str(card.get("brand") or pm_type).strip().lower(),
        "last4": str(card.get("last4") or "").strip(),
        "exp_month": int(card.get("exp_month") or 0),
        "exp_year": int(card.get("exp_year") or 0),
        "funding": str(card.get("funding") or "").strip(),
        "is_default": bool(pm_id and pm_id == default_pm_id),
        "is_subscription_default": bool(pm_id and pm_id == sub_default_pm_id),
        "in_portal_wallet": portal_opt is not None,
        "can_detach": detach_reason in (None, ""),
        "detach_disabled_reason": str(detach_reason or ""),
        "set_default_disabled_reason": str(set_def_reason or ""),
    }


def list_owner_payment_methods(
    access_token: str,
    workspace_id: str,
    *,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    include_portal: bool = True,
    timeout: int = 25,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Read-only inspection of owner's payment cards, default card, and subscription seat capacity."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    if not token or not ws_id:
        return {"ok": False, "error": "missing_token_or_workspace_id", "cards": []}

    owns_session = session is None
    active = session
    req_timeout = max(5, int(timeout or 25))
    try:
        factory = session_factory or build_token_check_session
        if active is None:
            active = factory(token, proxy_url, storage_state_json)

        # 1. Native ChatGPT payment methods
        pm_path = "/backend-api/payments/payment_methods"
        pm_resp = active.get(
            f"{_CHATGPT_ORIGIN}{pm_path}",
            params={"account_id": ws_id},
            headers=_chatgpt_headers(token, ws_id, pm_path),
            timeout=req_timeout,
        )
        pm_status = int(getattr(pm_resp, "status_code", 0) or 0)
        pm_body = _body(pm_resp) if pm_status == 200 else {}
        if not isinstance(pm_body, dict):
            pm_body = {}

        default_pm_id = str(pm_body.get("default_payment_method_id") or "").strip()
        def_map = pm_body.get("default_payment_methods") if isinstance(pm_body.get("default_payment_methods"), dict) else {}
        sub_default_pm_id = str(def_map.get("subscription") or default_pm_id).strip()

        # 2. Native ChatGPT subscription + seat capacity
        sub_path = "/backend-api/subscriptions"
        sub_resp = active.get(
            f"{_CHATGPT_ORIGIN}{sub_path}",
            params={"account_id": ws_id, "include_renewal_prices": "true"},
            headers=_chatgpt_headers(token, ws_id, sub_path),
            timeout=req_timeout,
        )
        sub_body = _body(sub_resp) if int(getattr(sub_resp, "status_code", 0) or 0) == 200 else {}
        if not isinstance(sub_body, dict):
            sub_body = {}

        # 3. Stripe Billing Portal wallet options & subscription IDs (best-effort)
        portal_opts_by_id: dict[str, dict[str, Any]] = {}
        portal_extra_pms: dict[str, dict[str, Any]] = {}
        portal_sub_ids: list[str] = []
        portal_customer_id = ""
        portal_warning = ""
        if include_portal:
            try:
                pctx = open_owner_billing_portal(
                    token,
                    ws_id,
                    proxy_url=proxy_url,
                    storage_state_json=storage_state_json,
                    timeout=req_timeout,
                    session=active,
                )
                portal_customer_id = str(pctx.get("customer_id") or "")
                portal_sub_ids = list(pctx.get("subscription_ids") or [])
                shdr = _portal_headers(pctx["session_api_key"], pctx["stripe_version"])
                bps = pctx["portal_session_id"]
                pio_r = active.get(
                    f"{_PORTAL_API_BASE}/{bps}/exp/payment_instrument_options",
                    headers=shdr,
                    timeout=req_timeout,
                )
                if int(getattr(pio_r, "status_code", 0) or 0) == 200:
                    pio_body = _body(pio_r)
                    for opt in (pio_body or {}).get("data") or []:
                        if not isinstance(opt, dict):
                            continue
                        pi = opt.get("payment_instrument") if isinstance(opt.get("payment_instrument"), dict) else {}
                        pm_obj = pi.get("payment_method") if isinstance(pi.get("payment_method"), dict) else {}
                        pid = str(pi.get("id") or pm_obj.get("id") or "").strip()
                        if pid:
                            portal_opts_by_id[pid] = opt
                            if pm_obj:
                                portal_extra_pms[pid] = pm_obj
                # Check subscription-bound payment instrument too
                for sub_item in pctx.get("subscriptions") or []:
                    pi = sub_item.get("payment_instrument") if isinstance(sub_item.get("payment_instrument"), dict) else {}
                    pid = str(pi.get("id") or "").strip()
                    if pid and not sub_default_pm_id:
                        sub_default_pm_id = pid
            except Exception as exc:
                portal_warning = str(exc)[:180]

        merged_cards: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for pm in pm_body.get("payment_methods") or []:
            if not isinstance(pm, dict):
                continue
            pid = str(pm.get("id") or "").strip()
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            merged_cards.append(
                _normalize_payment_method_item(
                    pm,
                    default_pm_id=default_pm_id,
                    sub_default_pm_id=sub_default_pm_id,
                    portal_opt=portal_opts_by_id.get(pid),
                )
            )
        for pid, pm_obj in portal_extra_pms.items():
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            merged_cards.append(
                _normalize_payment_method_item(
                    pm_obj,
                    default_pm_id=default_pm_id,
                    sub_default_pm_id=sub_default_pm_id,
                    portal_opt=portal_opts_by_id.get(pid),
                )
            )

        seat_capacity = [c for c in (sub_body.get("seat_capacity") or []) if isinstance(c, dict)]
        return {
            "ok": pm_status == 200 or bool(merged_cards) or bool(sub_body),
            "http_status": pm_status,
            "cards": merged_cards,
            "default_payment_method_id": default_pm_id,
            "subscription_payment_method_id": sub_default_pm_id,
            "portal_customer_id": portal_customer_id,
            "portal_subscription_ids": portal_sub_ids,
            "portal_warning": portal_warning,
            "subscription": {
                "id": str(sub_body.get("id") or ""),
                "plan_type": str(sub_body.get("plan_type") or ""),
                "is_active": bool(sub_body.get("is_active")),
                "is_delinquent": bool(sub_body.get("is_delinquent")),
                "will_renew": sub_body.get("will_renew"),
                "active_until": str(sub_body.get("active_until") or ""),
                "billing_currency": str(sub_body.get("billing_currency") or "USD").upper(),
                "billing_period": str(sub_body.get("billing_period") or "monthly"),
                "seats_in_use": int(sub_body.get("seats_in_use") or 0),
                "seats_entitled": int(sub_body.get("seats_entitled") or 0),
                "seat_capacity": seat_capacity,
            },
            "error": "" if pm_status == 200 else f"payment_methods HTTP {pm_status}",
        }
    except Exception as exc:
        return {"ok": False, "http_status": 0, "cards": [], "error": str(exc)[:240]}
    finally:
        if owns_session and active is not None:
            _close_session_safely(active)


def _resolve_billing_profile(
    email: str,
    card: CardPayload,
    billing_address: dict[str, Any] | None = None,
) -> dict[str, str]:
    base = dict(DEFAULT_BILLING_BY_COUNTRY.get("US", {}))
    addr = billing_address if isinstance(billing_address, dict) else {}
    cc = str(addr.get("country") or base.get("country") or "US").strip().upper()
    if cc in DEFAULT_BILLING_BY_COUNTRY and not addr.get("line1"):
        base = dict(DEFAULT_BILLING_BY_COUNTRY[cc])
    return {
        "name": str(card.name or addr.get("name") or "Alex Mercer").strip() or "Alex Mercer",
        "email": str(addr.get("email") or email or "billing@example.com").strip(),
        "country": cc,
        "line1": str(addr.get("line1") or base.get("line1") or "1000 SW Broadway").strip(),
        "city": str(addr.get("city") or base.get("city") or "Portland").strip(),
        "state": str(addr.get("state") if addr.get("state") is not None else base.get("state") or "OR").strip(),
        "postal_code": str(addr.get("postal_code") or base.get("postal_code") or "97205").strip(),
    }


def _create_stripe_card_pm_for_portal(
    stripe_session: Any,
    *,
    card: CardPayload,
    billing: dict[str, str],
    publishable_key: str,
    portal_url: str,
    guid: str,
    muid: str,
    sid: str,
    timeout: int = 25,
) -> dict[str, Any]:
    form: dict[str, str] = {
        "type": "card",
        "card[number]": card.number,
        "card[exp_month]": card.exp_month,
        "card[exp_year]": card.exp_year,
        "card[cvc]": card.cvc,
        "billing_details[name]": billing["name"],
        "billing_details[email]": billing["email"],
        "billing_details[address][country]": billing["country"],
        "billing_details[address][line1]": billing["line1"],
        "billing_details[address][city]": billing["city"],
        "billing_details[address][postal_code]": billing["postal_code"],
        "allow_redisplay": "always",
        "payment_user_agent": f"stripe.js/{DEFAULT_STRIPE_RUNTIME_VERSION}; stripe-js-v3/{DEFAULT_STRIPE_RUNTIME_VERSION}; payment-element",
        "referrer": "https://pay.openai.com",
        "time_on_page": str(random.randint(12000, 38000)),
        "guid": guid,
        "muid": muid,
        "sid": sid,
        "client_attribution_metadata[client_session_id]": str(uuid.uuid4()),
        "client_attribution_metadata[merchant_integration_source]": "elements",
        "client_attribution_metadata[merchant_integration_version]": "2021",
        "key": publishable_key or DEFAULT_STRIPE_PK,
        "_stripe_version": STRIPE_VERSION_FULL,
    }
    if billing.get("state"):
        form["billing_details[address][state]"] = billing["state"]

    resp = stripe_session.post(
        f"{STRIPE_API_BASE}/payment_methods",
        data=form,
        headers=_stripe_public_headers(),
        timeout=timeout,
    )
    st = int(getattr(resp, "status_code", 0) or 0)
    if st >= 400:
        code, msg = _extract_stripe_error(resp)
        raise RuntimeError(f"Stripe 建卡被拒绝 ({code}): {msg}")
    body = _body(resp)
    if not isinstance(body, dict) or not str(body.get("id") or "").startswith("pm_"):
        raise RuntimeError("Stripe 建卡未返回有效的 payment_method ID")
    return body


def set_owner_default_payment_method(
    portal_ctx: dict[str, Any],
    pm_id: str,
    *,
    subscription_ids: list[str] | None = None,
    session=None,
    timeout: int = 25,
) -> dict[str, Any]:
    """Set a payment method as both customer default and active subscription payment method in Stripe Portal."""
    pid = str(pm_id or "").strip()
    if not pid:
        return {"ok": False, "error": "missing_pm_id"}
    if session is None:
        return {"ok": False, "error": "missing_session"}

    bps = str(portal_ctx.get("portal_session_id") or "").strip()
    ek = str(portal_ctx.get("session_api_key") or "").strip()
    ver = str(portal_ctx.get("stripe_version") or _DEFAULT_PORTAL_VERSION).strip()
    shdr = _portal_headers(ek, ver)
    req_timeout = max(5, int(timeout or 25))

    # Best-effort allow_redisplay=always so the card is visible & manageable in Wallet
    try:
        session.post(
            f"{_PORTAL_API_BASE}/{bps}/exp/payment_instruments/{quote(pid, safe='')}/set_allow_redisplay",
            data={"allow_redisplay": "always"},
            headers=shdr,
            timeout=req_timeout,
        )
    except Exception:
        pass

    # 1. Customer default payment instrument
    cust_r = session.post(
        f"{_PORTAL_API_BASE}/{bps}/exp/set_customer_default_payment_instrument",
        data={"payment_method": pid},
        headers=shdr,
        timeout=req_timeout,
    )
    cust_st = int(getattr(cust_r, "status_code", 0) or 0)
    cust_ok = cust_st in (200, 201)
    cust_err = ""
    if not cust_ok:
        code, msg = _extract_stripe_error(cust_r)
        cust_err = f"set_customer_default HTTP {cust_st} ({code}): {msg}"

    # 2. Subscription-level payment method (so immediate proration charges hit this card!)
    sub_targets = list(subscription_ids if subscription_ids is not None else (portal_ctx.get("subscription_ids") or []))
    sub_results: list[dict[str, Any]] = []
    for sub_id in sub_targets:
        sid = str(sub_id or "").strip()
        if not sid:
            continue
        sr = session.post(
            f"{_PORTAL_API_BASE}/{bps}/exp/subscription/{quote(sid, safe='')}/update_payment_method",
            data={"payment_method": pid, "type": _subscription_portal_type(sid)},
            headers=shdr,
            timeout=req_timeout,
        )
        sst = int(getattr(sr, "status_code", 0) or 0)
        if sst in (200, 201):
            sub_results.append({"subscription_id": sid, "ok": True})
        else:
            code, msg = _extract_stripe_error(sr)
            sub_results.append({"subscription_id": sid, "ok": False, "error": f"HTTP {sst} ({code}): {msg}"})

    sub_ok = all(r["ok"] for r in sub_results) if sub_results else True
    return {
        "ok": cust_ok and sub_ok,
        "customer_default_ok": cust_ok,
        "subscription_updates": sub_results,
        "error": cust_err or "; ".join(r.get("error", "") for r in sub_results if not r.get("ok")),
    }


def bind_owner_payment_card(
    access_token: str,
    workspace_id: str,
    card: CardPayload,
    *,
    owner_email: str = "",
    billing_address: dict[str, Any] | None = None,
    set_default: bool = True,
    proxy_url: str = "",
    public_proxy_url: str = "",
    hcaptcha_config: dict[str, Any] | None = None,
    storage_state_json: str | dict = "",
    timeout: int = 30,
    log: Callable[[str], None] | None = None,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Bind a payment card to a Team owner via Stripe Billing Portal SetupIntent (pure HTTP)."""
    say = log or (lambda _m: None)
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    if not token or not ws_id:
        return {"ok": False, "error": "缺少母号 Access Token 或 workspace_id"}

    owns_session = session is None
    active = session
    req_timeout = max(10, int(timeout or 30))
    try:
        factory = session_factory or build_token_check_session
        if active is None:
            active = factory(token, proxy_url, storage_state_json)

        # Snapshot existing default card before binding so caller can restore it upon cleanup
        say("[协议绑卡] 读取母号当前默认付款卡与 Stripe 账单门户会话…")
        before_info = list_owner_payment_methods(
            token,
            ws_id,
            proxy_url=proxy_url,
            storage_state_json=storage_state_json,
            include_portal=False,
            timeout=req_timeout,
            session=active,
        )
        previous_default_pm_id = str(
            before_info.get("subscription_payment_method_id")
            or before_info.get("default_payment_method_id")
            or ""
        ).strip()

        portal_ctx = open_owner_billing_portal(
            token,
            ws_id,
            proxy_url=proxy_url,
            storage_state_json=storage_state_json,
            timeout=req_timeout,
            session=active,
        )
        bps = portal_ctx["portal_session_id"]
        ek = portal_ctx["session_api_key"]
        ver = portal_ctx["stripe_version"]
        pk = portal_ctx["publishable_key"]
        sub_ids = list(portal_ctx.get("subscription_ids") or [])
        shdr = _portal_headers(ek, ver)

        # 1. Create Portal SetupIntent
        say(f"[协议绑卡] 创建 Stripe SetupIntent（尾号 {card.last4}）…")
        si_form: dict[str, str] = {}
        if sub_ids:
            si_form["subscription"] = sub_ids[0]
        si_resp = active.post(
            f"{_PORTAL_API_BASE}/{bps}/exp/setup_intents",
            data=si_form,
            headers=shdr,
            timeout=req_timeout,
        )
        si_st = int(getattr(si_resp, "status_code", 0) or 0)
        if si_st >= 400:
            code, msg = _extract_stripe_error(si_resp)
            raise RuntimeError(f"创建 SetupIntent 失败 (HTTP {si_st} {code}): {msg}")
        si_body = _body(si_resp)
        if not isinstance(si_body, dict) or not str(si_body.get("id") or "").startswith("seti_"):
            raise RuntimeError("Stripe 门户未返回有效的 setup_intent ID")
        seti_id = str(si_body["id"]).strip()
        client_secret = str(si_body.get("client_secret") or "").strip()

        # 2. Register Stripe telemetry device IDs (m.stripe.com/6)
        billing = _resolve_billing_profile(owner_email, card, billing_address)
        ua = str((getattr(active, "headers", None) or {}).get("User-Agent") or "")
        guid, muid, sid = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex

        # 3. Create PaymentMethod via api.stripe.com/v1/payment_methods
        pm_body = _create_stripe_card_pm_for_portal(
            active,
            card=card,
            billing=billing,
            publishable_key=pk,
            portal_url=str(portal_ctx.get("portal_url") or "https://pay.openai.com/"),
            guid=guid,
            muid=muid,
            sid=sid,
            timeout=req_timeout,
        )
        pm_id = str(pm_body["id"]).strip()
        pm_card = pm_body.get("card") if isinstance(pm_body.get("card"), dict) else {}
        brand = str(pm_card.get("brand") or "card").strip().lower()
        last4 = str(pm_card.get("last4") or card.last4).strip()

        # 4. Public edition skips third-party captcha solver
        hcaptcha_tok = ""

        # 5. Confirm SetupIntent via Portal exp endpoint (with direct Stripe fallback if needed)
        say(f"[协议绑卡] 确认绑卡 {brand.upper()} ****{last4} ({pm_id})…")
        confirm_form: dict[str, str] = {
            "payment_method": pm_id,
            "return_url": str(portal_ctx.get("return_url") or f"{_CHATGPT_ORIGIN}/admin/billing"),
        }
        if hcaptcha_tok:
            confirm_form["passive_captcha_token"] = hcaptcha_tok

        cf_resp = active.post(
            f"{_PORTAL_API_BASE}/{bps}/exp/setup_intents/{quote(seti_id, safe='')}/confirm",
            data=confirm_form,
            headers=shdr,
            timeout=req_timeout,
        )
        cf_st = int(getattr(cf_resp, "status_code", 0) or 0)
        cf_body = _body(cf_resp) if cf_st < 500 else {}

        # Fallback: direct Stripe /v1/setup_intents/{id}/confirm using client_secret + pk
        if cf_st >= 400 and client_secret:
            code0, msg0 = _extract_stripe_error(cf_resp)
            # Only fallback on protocol/parameter mismatch, not explicit card declines
            if code0 not in ("card_declined", "incorrect_cvc", "expired_card", "insufficient_funds", "fraudulent"):
                say(f"[协议绑卡] Portal confirm 返回 {cf_st} ({code0})，尝试直接 confirm SetupIntent…")
                direct_form = {
                    "client_secret": client_secret,
                    "payment_method": pm_id,
                    "return_url": confirm_form["return_url"],
                    "key": pk,
                    "_stripe_version": STRIPE_VERSION_FULL,
                }
                cf_resp = active.post(
                    f"{STRIPE_API_BASE}/setup_intents/{quote(seti_id, safe='')}/confirm",
                    data=direct_form,
                    headers=_stripe_public_headers(),
                    timeout=req_timeout,
                )
                cf_st = int(getattr(cf_resp, "status_code", 0) or 0)
                cf_body = _body(cf_resp) if cf_st < 500 else {}

        if cf_st >= 400:
            code, msg = _extract_stripe_error(cf_resp)
            return {
                "ok": False,
                "status": "declined",
                "error_code": code,
                "error": f"绑卡验证被拒 ({code}): {msg}",
                "pm_id": pm_id,
                "last4": last4,
                "brand": brand,
                "previous_default_pm_id": previous_default_pm_id,
            }

        si_status = str((cf_body or {}).get("status") or "").strip().lower()
        if si_status == "requires_action":
            na = (cf_body or {}).get("next_action") if isinstance((cf_body or {}).get("next_action"), dict) else {}
            rurl = str(
                (na.get("redirect_to_url") or {}).get("url")
                or (na.get("use_stripe_sdk") or {}).get("stripe_js")
                or ""
            ).strip()
            return {
                "ok": False,
                "status": "requires_action",
                "requires_3ds": True,
                "next_action_url": rurl,
                "pm_id": pm_id,
                "last4": last4,
                "brand": brand,
                "setup_intent_id": seti_id,
                "previous_default_pm_id": previous_default_pm_id,
                "error": "发卡行要求 3DS 银行验证，请完成 3DS 或改用免 3DS 卡片 / 网页手动绑卡",
            }
        if si_status not in ("succeeded", "processing"):
            return {
                "ok": False,
                "status": si_status or "failed",
                "pm_id": pm_id,
                "last4": last4,
                "brand": brand,
                "setup_intent_id": seti_id,
                "previous_default_pm_id": previous_default_pm_id,
                "error": f"SetupIntent 未成功（status={si_status or 'unknown'}）",
            }

        # Confirmed PM ID from Stripe response if available
        confirmed_pm = (cf_body or {}).get("payment_method")
        if isinstance(confirmed_pm, str) and confirmed_pm.startswith("pm_"):
            pm_id = confirmed_pm
        elif isinstance(confirmed_pm, dict) and str(confirmed_pm.get("id") or "").startswith("pm_"):
            pm_id = str(confirmed_pm["id"])

        # 6. Set as customer default & subscription default
        def_res: dict[str, Any] = {"ok": True, "customer_default_ok": False, "subscription_updates": []}
        if set_default:
            say(f"[协议绑卡] 将 {brand.upper()} ****{last4} 设为母号及订阅默认付款卡…")
            def_res = set_owner_default_payment_method(
                portal_ctx,
                pm_id,
                subscription_ids=sub_ids,
                session=active,
                timeout=req_timeout,
            )

        say(f"[协议绑卡] 绑卡成功: {brand.upper()} ****{last4} ({pm_id})")
        return {
            "ok": True,
            "status": si_status,
            "pm_id": pm_id,
            "brand": brand,
            "last4": last4,
            "exp_month": int(pm_card.get("exp_month") or int(card.exp_month)),
            "exp_year": int(pm_card.get("exp_year") or int(card.exp_year)),
            "setup_intent_id": seti_id,
            "previous_default_pm_id": previous_default_pm_id,
            "subscription_ids": sub_ids,
            "set_default_ok": bool(def_res.get("ok")),
            "set_default_detail": def_res,
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "status": "error", "error": str(exc)[:260]}
    finally:
        if owns_session and active is not None:
            _close_session_safely(active)


def remove_owner_payment_method(
    access_token: str,
    workspace_id: str,
    pm_id: str,
    *,
    restore_default_pm_id: str = "",
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 25,
    log: Callable[[str], None] | None = None,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Detach (remove) a payment card from Team owner via Stripe Billing Portal, restoring any fallback card first."""
    say = log or (lambda _m: None)
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    target_pm = str(pm_id or "").strip()
    restore_pm = str(restore_default_pm_id or "").strip()
    if not token or not ws_id or not target_pm:
        return {"ok": False, "error": "缺少母号 Token、workspace_id 或要移除的卡片 ID"}

    owns_session = session is None
    active = session
    req_timeout = max(5, int(timeout or 25))
    try:
        factory = session_factory or build_token_check_session
        if active is None:
            active = factory(token, proxy_url, storage_state_json)

        portal_ctx = open_owner_billing_portal(
            token,
            ws_id,
            proxy_url=proxy_url,
            storage_state_json=storage_state_json,
            timeout=req_timeout,
            session=active,
        )
        bps = portal_ctx["portal_session_id"]
        ek = portal_ctx["session_api_key"]
        ver = portal_ctx["stripe_version"]
        sub_ids = list(portal_ctx.get("subscription_ids") or [])
        shdr = _portal_headers(ek, ver)

        restored_ok = False
        if restore_pm and restore_pm != target_pm:
            say(f"[协议删卡] 先将母号默认付款卡切回原底卡 ({restore_pm})…")
            r_res = set_owner_default_payment_method(
                portal_ctx,
                restore_pm,
                subscription_ids=sub_ids,
                session=active,
                timeout=req_timeout,
            )
            restored_ok = bool(r_res.get("ok"))

        say(f"[协议删卡] 正在从 Stripe 账单门户移除卡片 {target_pm}…")
        det_r = active.post(
            f"{_PORTAL_API_BASE}/{bps}/exp/payment_instruments/{quote(target_pm, safe='')}/detach",
            data={},
            headers=shdr,
            timeout=req_timeout,
        )
        det_st = int(getattr(det_r, "status_code", 0) or 0)
        if det_st not in (200, 201, 204):
            code, msg = _extract_stripe_error(det_r)
            return {
                "ok": False,
                "http_status": det_st,
                "removed_pm_id": target_pm,
                "restored_default_pm_id": restore_pm if restored_ok else "",
                "verified_absent": False,
                "error": f"移除卡片失败 (HTTP {det_st} {code}): {msg}",
            }

        # Re-read native payment methods to verify card is genuinely gone
        after = list_owner_payment_methods(
            token,
            ws_id,
            proxy_url=proxy_url,
            storage_state_json=storage_state_json,
            include_portal=False,
            timeout=req_timeout,
            session=active,
        )
        remaining = list(after.get("cards") or [])
        still_present = any(str(c.get("id") or "") == target_pm for c in remaining)
        if not still_present:
            say(f"[协议删卡] 已确认彻底移除付款卡 {target_pm}（当前剩余绑卡 {len(remaining)} 张）")
        else:
            say(f"[协议删卡] 警告：detach 返回 {det_st}，但卡片列表仍包含 {target_pm}")

        return {
            "ok": not still_present,
            "http_status": det_st,
            "removed_pm_id": target_pm,
            "restored_default_pm_id": restore_pm if restored_ok else "",
            "verified_absent": not still_present,
            "remaining_cards": remaining,
            "error": "" if not still_present else "删卡请求已返回成功，但卡列表仍检测到该卡，请手动复核",
        }
    except Exception as exc:
        return {"ok": False, "removed_pm_id": target_pm, "verified_absent": False, "error": str(exc)[:240]}
    finally:
        if owns_session and active is not None:
            _close_session_safely(active)


def compute_updated_seat_quantities(
    seat_capacity: list[dict[str, Any]],
    mode: str,
    seat_delta: int,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, int]]:
    """Compute target `updated_seat_quantities` array from current `seat_capacity`."""
    m = str(mode or "add_standard").strip().lower()
    if m not in VALID_SEAT_MODES:
        raise ValueError(f"不支持的扩容模式: {m}（可选 add_standard / add_premium / upgrade_premium）")
    delta = int(seat_delta or 0)
    if delta < 1 or delta > 200:
        raise ValueError("扩容/升级席位数必须在 1 到 200 之间")

    cur_map: dict[str, int] = {}
    order: list[str] = []
    for entry in seat_capacity or []:
        if not isinstance(entry, dict):
            continue
        stype = str(entry.get("type") or entry.get("seat_type") or "").strip()
        if not stype:
            continue
        paid = int(entry.get("paid") if entry.get("paid") is not None else (entry.get("quantity") or 0))
        cur_map[stype] = max(0, paid)
        if stype not in order:
            order.append(stype)

    if "default" not in cur_map:
        cur_map["default"] = 0
        order.insert(0, "default")
    if "prolite" not in cur_map and m in ("add_premium", "upgrade_premium"):
        cur_map["prolite"] = 0
        order.append("prolite")

    nxt_map = dict(cur_map)
    if m == "add_standard":
        nxt_map["default"] = cur_map["default"] + delta
    elif m == "add_premium":
        nxt_map["prolite"] = cur_map.get("prolite", 0) + delta
    elif m == "upgrade_premium":
        if cur_map["default"] < delta:
            raise ValueError(f"当前标准席位仅 {cur_map['default']} 个，无法将 {delta} 个标准席位升为高级")
        nxt_map["default"] = cur_map["default"] - delta
        nxt_map["prolite"] = cur_map.get("prolite", 0) + delta

    updated = [{"seat_type": st, "quantity": int(nxt_map[st])} for st in order]
    return updated, cur_map, nxt_map


def preview_owner_seat_expansion(
    access_token: str,
    workspace_id: str,
    *,
    mode: str = "add_standard",
    seat_delta: int = 1,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 25,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Read-only proration quote for Team seat expansion / upgrade via `/backend-api/subscriptions/update/preview`."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    if not token or not ws_id:
        return {"ok": False, "error": "缺少母号 Access Token 或 workspace_id"}

    owns_session = session is None
    active = session
    req_timeout = max(5, int(timeout or 25))
    try:
        factory = session_factory or build_token_check_session
        if active is None:
            active = factory(token, proxy_url, storage_state_json)

        sub_path = "/backend-api/subscriptions"
        sub_r = active.get(
            f"{_CHATGPT_ORIGIN}{sub_path}",
            params={"account_id": ws_id, "include_renewal_prices": "true"},
            headers=_chatgpt_headers(token, ws_id, sub_path),
            timeout=req_timeout,
        )
        sub_st = int(getattr(sub_r, "status_code", 0) or 0)
        sub_body = _body(sub_r)
        if sub_st != 200 or not isinstance(sub_body, dict):
            return {"ok": False, "http_status": sub_st, "error": f"读取母号订阅失败 (HTTP {sub_st})"}
        if sub_body.get("is_delinquent"):
            return {
                "ok": False,
                "http_status": 400,
                "is_delinquent": True,
                "error": "该母号当前处于欠费状态（is_delinquent=true），无法扩容席位，请先处理未结账单或更换正常母号",
            }

        seat_cap = sub_body.get("seat_capacity") or []
        if not seat_cap:
            seat_cap = [{"type": "default", "paid": int(sub_body.get("seats_entitled") or 0)}]
        updated_sq, before_map, after_map = compute_updated_seat_quantities(seat_cap, mode, seat_delta)

        prev_path = "/backend-api/subscriptions/update/preview"
        prev_r = active.post(
            f"{_CHATGPT_ORIGIN}{prev_path}",
            headers=_chatgpt_headers(token, ws_id, prev_path, json_body=True),
            data=json.dumps({"account_id": ws_id, "updated_seat_quantities": updated_sq}, ensure_ascii=False),
            timeout=req_timeout,
        )
        prev_st = int(getattr(prev_r, "status_code", 0) or 0)
        prev_body = _body(prev_r)
        if prev_st != 200 or not isinstance(prev_body, dict):
            detail = ""
            if isinstance(prev_body, dict):
                d = prev_body.get("detail")
                detail = str(d.get("message") if isinstance(d, dict) else (d or prev_body.get("error") or ""))
            if not detail:
                detail = str(getattr(prev_r, "text", "") or "")[:240]
            return {"ok": False, "http_status": prev_st, "error": f"席位扩容报价失败 (HTTP {prev_st}): {detail}"}

        amt_obj = prev_body.get("amount_due") if isinstance(prev_body.get("amount_due"), dict) else {}
        amount_minor = int(amt_obj.get("amount") or 0)
        tax_minor = int(amt_obj.get("tax_amount") or 0)
        currency = str(prev_body.get("currency") or sub_body.get("billing_currency") or "usd").strip().upper()
        dpm = prev_body.get("default_payment_method") if isinstance(prev_body.get("default_payment_method"), dict) else {}

        return {
            "ok": True,
            "http_status": 200,
            "mode": mode,
            "seat_delta": int(seat_delta),
            "before_seats": before_map,
            "after_seats": after_map,
            "updated_seat_quantities": updated_sq,
            "amount_due_minor": amount_minor,
            "tax_minor": tax_minor,
            "amount_due_major": (
                float(amount_minor)
                if currency in ("JPY", "KRW", "VND", "CLP", "TWD", "IDR", "ISK", "PYG", "UGX", "HUF", "XOF", "XAF")
                else round(amount_minor / 100.0, 2)
            ),
            "currency": currency,
            "default_payment_method": {
                "card_brand": str(dpm.get("card_brand") or "").strip().lower(),
                "card_last4": str(dpm.get("card_last4") or "").strip(),
            },
            "change_effective_at": str(prev_body.get("change_effective_at") or "now"),
            "active_until": str(sub_body.get("active_until") or ""),
            "raw_preview": prev_body,
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "http_status": 0, "error": str(exc)[:240]}
    finally:
        if owns_session and active is not None:
            _close_session_safely(active)


def expand_owner_team_seats(
    access_token: str,
    workspace_id: str,
    *,
    mode: str = "add_standard",
    seat_delta: int = 1,
    expected_card_last4: str = "",
    max_charge_usd: float | None = None,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 35,
    log: Callable[[str], None] | None = None,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Commit Team seat expansion / premium upgrade via `/backend-api/subscriptions/update` with pre-flight guards."""
    say = log or (lambda _m: None)
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    if not token or not ws_id:
        return {"ok": False, "error": "缺少母号 Access Token 或 workspace_id"}

    owns_session = session is None
    active = session
    req_timeout = max(10, int(timeout or 35))
    try:
        factory = session_factory or build_token_check_session
        if active is None:
            active = factory(token, proxy_url, storage_state_json)

        # Step 1: Live proration preview & safety guards
        say(f"[协议扩容] 正在获取实时按比例报价（mode={mode}, +{seat_delta}）…")
        prev = preview_owner_seat_expansion(
            token,
            ws_id,
            mode=mode,
            seat_delta=seat_delta,
            proxy_url=proxy_url,
            storage_state_json=storage_state_json,
            timeout=req_timeout,
            session=active,
        )
        if not prev.get("ok"):
            return prev

        quoted_last4 = str((prev.get("default_payment_method") or {}).get("card_last4") or "").strip()
        want_last4 = str(expected_card_last4 or "").strip()
        if want_last4 and quoted_last4 and quoted_last4 != want_last4:
            return {
                "ok": False,
                "error": (
                    f"防误扣保护已中止：OpenAI 报价默认扣款卡为 ****{quoted_last4}，"
                    f"与本次绑定的付款卡 ****{want_last4} 不一致"
                ),
                "preview": prev,
            }

        quoted_major = float(prev.get("amount_due_major") or 0.0)
        quoted_cur = str(prev.get("currency") or "USD").upper()
        if max_charge_usd is not None:
            cap_val = float(max_charge_usd)
            if quoted_cur == "USD":
                if quoted_major > cap_val:
                    return {
                        "ok": False,
                        "error": f"金额保护已中止：实时报价 ${quoted_major:.2f} 超过设定上限 ${cap_val:.2f}",
                        "preview": prev,
                    }
            elif quoted_major > 0:
                return {
                    "ok": False,
                    "error": (
                        f"金额保护已中止：母号账单币种为 {quoted_cur}（实付 {quoted_cur} {quoted_major:.2f}），"
                        f"无法按 USD 上限 ${cap_val:.2f} 自动折算放行；请确认实付金额后清空上限重试"
                    ),
                    "preview": prev,
                }

        say(
            f"[协议扩容] 报价确认：{quoted_cur} {quoted_major:.2f}（扣款卡 ****{quoted_last4 or '默认'}），"
            "正在提交席位扩容扣款…"
        )
        upd_path = "/backend-api/subscriptions/update"
        upd_r = active.post(
            f"{_CHATGPT_ORIGIN}{upd_path}",
            headers=_chatgpt_headers(token, ws_id, upd_path, json_body=True),
            data=json.dumps(
                {
                    "account_id": ws_id,
                    "updated_seat_quantities": prev["updated_seat_quantities"],
                },
                ensure_ascii=False,
            ),
            timeout=req_timeout,
        )
        upd_st = int(getattr(upd_r, "status_code", 0) or 0)
        upd_body = _body(upd_r)
        if upd_st not in (200, 201):
            detail = ""
            if isinstance(upd_body, dict):
                d = upd_body.get("detail")
                detail = str(d.get("message") if isinstance(d, dict) else (d or upd_body.get("error") or ""))
            if not detail:
                detail = str(getattr(upd_r, "text", "") or "")[:240]
            return {
                "ok": False,
                "http_status": upd_st,
                "preview": prev,
                "error": f"席位扩容扣款失败 (HTTP {upd_st}): {detail}",
            }

        # Check if OpenAI returned pending payment / 3DS challenge
        if isinstance(upd_body, dict):
            pi_status = str(upd_body.get("payment_status") or upd_body.get("status") or "").strip().lower()
            client_sec = str(upd_body.get("payment_intent_client_secret") or upd_body.get("client_secret") or "").strip()
            if pi_status in ("requires_action", "requires_payment_method") or (client_sec and upd_body.get("requires_action")):
                return {
                    "ok": False,
                    "http_status": upd_st,
                    "requires_action": True,
                    "payment_intent_client_secret": client_sec,
                    "preview": prev,
                    "raw_update": upd_body,
                    "error": f"扩容扣款触发银行额外验证（status={pi_status or 'requires_action'}），请检查卡片或改用网页付款",
                }

        # Read back subscription to verify seats increased
        time.sleep(0.8)
        sub_path = "/backend-api/subscriptions"
        chk_r = active.get(
            f"{_CHATGPT_ORIGIN}{sub_path}",
            params={"account_id": ws_id},
            headers=_chatgpt_headers(token, ws_id, sub_path),
            timeout=req_timeout,
        )
        chk_body = _body(chk_r) if int(getattr(chk_r, "status_code", 0) or 0) == 200 else {}
        new_entitled = int((chk_body or {}).get("seats_entitled") or sum(prev["after_seats"].values()))
        say(f"[协议扩容] 扩容完成！总席位已更新为 {new_entitled}（扣款 {quoted_cur} {quoted_major:.2f}）")
        return {
            "ok": True,
            "http_status": upd_st,
            "mode": mode,
            "seat_delta": int(seat_delta),
            "amount_due_major": quoted_major,
            "amount_due_minor": int(prev.get("amount_due_minor") or 0),
            "currency": quoted_cur,
            "charged_card_last4": quoted_last4,
            "before_seats": prev["before_seats"],
            "after_seats": prev["after_seats"],
            "seats_entitled": new_entitled,
            "raw_update": upd_body if isinstance(upd_body, dict) else {},
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "http_status": 0, "error": str(exc)[:260]}
    finally:
        if owns_session and active is not None:
            _close_session_safely(active)


__all__ = [
    "VALID_SEAT_MODES",
    "bind_owner_payment_card",
    "compute_updated_seat_quantities",
    "expand_owner_team_seats",
    "list_owner_payment_methods",
    "open_owner_billing_portal",
    "parse_portal_preloaded_json",
    "preview_owner_seat_expansion",
    "remove_owner_payment_method",
    "set_owner_default_payment_method",
]
