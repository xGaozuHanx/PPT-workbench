"""Pure-HTTP Team workspace invitation, member activation, kick, and clean US IP picker."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import secrets
import time
from typing import Any, Callable, Iterable

from curl_cffi import requests as creq

from adapters.token_checker import (
    ME_HEADERS,
    _body,
    _close_session_safely,
    build_token_check_session,
)

_V4_URL = "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27"
_AUTH_SESSION_URL = "https://chatgpt.com/api/auth/session"


def _ws_headers(token: str, workspace_id: str, target_path: str) -> dict[str, str]:
    return {
        **ME_HEADERS,
        "Authorization": f"Bearer {token}",
        "ChatGPT-Account-Id": workspace_id,
        "Origin": "https://chatgpt.com",
        "Referer": "https://chatgpt.com/admin/members",
        "Content-Type": "application/json",
        "x-openai-target-path": target_path,
        "x-openai-target-route": target_path,
    }


def send_team_workspace_invites(
    access_token: str,
    workspace_id: str,
    emails: Iterable[str],
    *,
    role: str = "standard-user",
    resend_emails: bool = True,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 25,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Send Team workspace email invitations in batch via ChatGPT backend-api."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in emails or []:
        em = str(raw or "").strip()
        low = em.lower()
        if em and "@" in em and low not in seen:
            seen.add(low)
            cleaned.append(em)
    if not token or not ws_id:
        return {"ok": False, "http_status": 0, "invited": [], "failed": [], "error": "missing_token_or_workspace_id"}
    if not cleaned:
        return {"ok": True, "http_status": 200, "invited": [], "failed": [], "error": ""}

    owns_session = session is None
    active_session = session
    req_timeout = max(5, int(timeout or 25))
    try:
        factory = session_factory or build_token_check_session
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)

        target_path = f"/backend-api/accounts/{ws_id}/invites"
        url = f"https://chatgpt.com{target_path}"
        payload = {
            "email_addresses": cleaned,
            "role": str(role or "standard-user").strip() or "standard-user",
            "resend_emails": bool(resend_emails),
        }
        resp = active_session.post(
            url,
            headers=_ws_headers(token, ws_id, target_path),
            data=json.dumps(payload, ensure_ascii=False),
            timeout=req_timeout,
        )
        st = int(getattr(resp, "status_code", 0) or 0)
        body = _body(resp)
        if st not in (200, 201):
            detail = ""
            if isinstance(body, dict):
                detail = str(body.get("detail") or (body.get("error") or {}).get("message") or "")
            if not detail:
                detail = str(getattr(resp, "text", "") or "")[:240]
            return {
                "ok": False,
                "http_status": st,
                "invited": [],
                "failed": [{"email": em, "error": f"HTTP {st}: {detail}".strip()} for em in cleaned],
                "error": f"HTTP {st}: {detail}".strip(),
            }

        invited_set: set[str] = set()
        failed_list: list[dict[str, str]] = []
        errored_set: set[str] = set()
        if isinstance(body, dict):
            for item in body.get("account_invites") or []:
                if isinstance(item, dict):
                    em = str(item.get("email_address") or item.get("email") or "").strip().lower()
                    if em:
                        invited_set.add(em)
            for err_item in body.get("errored_emails") or []:
                if isinstance(err_item, dict):
                    em = str(err_item.get("email_address") or err_item.get("email") or "").strip().lower()
                    msg = str(err_item.get("error") or err_item.get("message") or err_item.get("reason") or "邀请失败").strip()
                    if em:
                        errored_set.add(em)
                        failed_list.append({"email": em, "error": msg})
                elif isinstance(err_item, str) and err_item.strip():
                    em = err_item.strip().lower()
                    errored_set.add(em)
                    failed_list.append({"email": em, "error": "邀请失败"})

        invited_list: list[str] = []
        for em in cleaned:
            low = em.lower()
            if low in errored_set:
                continue
            if invited_set and low not in invited_set:
                invited_list.append(em)
            else:
                invited_list.append(em)

        return {
            "ok": len(invited_list) > 0 or len(failed_list) == 0,
            "http_status": st,
            "invited": invited_list,
            "failed": failed_list,
            "error": "" if not failed_list else f"部分失败 ({len(failed_list)}/{len(cleaned)})",
        }
    except Exception as exc:
        return {
            "ok": False,
            "http_status": 0,
            "invited": [],
            "failed": [{"email": em, "error": str(exc)[:200]} for em in cleaned],
            "error": str(exc)[:240],
        }
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def remove_team_workspace_member(
    access_token: str,
    workspace_id: str,
    user_id: str,
    *,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 20,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Remove an active member from a Team workspace by user_id."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    uid = str(user_id or "").strip()
    if not token or not ws_id or not uid:
        return {"ok": False, "http_status": 0, "error": "missing_token_workspace_or_user_id"}

    owns_session = session is None
    active_session = session
    req_timeout = max(5, int(timeout or 20))
    try:
        factory = session_factory or build_token_check_session
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)

        target_path = f"/backend-api/accounts/{ws_id}/users/{uid}"
        url = f"https://chatgpt.com{target_path}"
        resp = active_session.delete(
            url,
            headers=_ws_headers(token, ws_id, target_path),
            timeout=req_timeout,
        )
        st = int(getattr(resp, "status_code", 0) or 0)
        if st in (200, 204):
            return {"ok": True, "http_status": st, "error": ""}
        body = _body(resp)
        detail = str(body.get("detail") or "") if isinstance(body, dict) else ""
        if not detail:
            detail = str(getattr(resp, "text", "") or "")[:200]
        return {"ok": False, "http_status": st, "error": f"HTTP {st}: {detail}".strip()}
    except Exception as exc:
        return {"ok": False, "http_status": 0, "error": str(exc)[:200]}
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def activate_team_workspace_for_member(
    access_token: str,
    workspace_id: str,
    *,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    timeout: int = 25,
    session=None,
    session_factory: Callable | None = None,
) -> dict[str, Any]:
    """Activate a pending Team invitation for a member by hitting /accounts/check/v4."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    if not ws_id:
        return {"joined": False, "http_status": 0, "need_relogin": False, "error": "missing_workspace_id"}

    owns_session = session is None
    active_session = session
    req_timeout = max(5, int(timeout or 25))
    refreshed_at = ""
    try:
        factory = session_factory or build_token_check_session
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)

        def _check_v4(tok: str):
            hdr = {**ME_HEADERS, "Accept": "application/json"}
            if tok:
                hdr["Authorization"] = f"Bearer {tok}"
            return active_session.get(_V4_URL, headers=hdr, timeout=req_timeout)

        resp = _check_v4(token)
        st = int(getattr(resp, "status_code", 0) or 0)
        if st == 401 or not token:
            sr = active_session.get(_AUTH_SESSION_URL, headers={"Accept": "application/json"}, timeout=min(req_timeout, 20))
            if int(getattr(sr, "status_code", 0) or 0) == 200:
                sd = _body(sr)
                new_at = str((sd or {}).get("accessToken") or "").strip()
                if new_at:
                    token = new_at
                    refreshed_at = new_at
                    resp = _check_v4(token)
                    st = int(getattr(resp, "status_code", 0) or 0)

        if st == 401:
            return {
                "joined": False,
                "http_status": 401,
                "need_relogin": True,
                "refreshed_access_token": refreshed_at,
                "role": "",
                "workspace_name": "",
                "plan": "",
                "openai_created_ts": 0,
                "error": "HTTP 401",
            }
        if st != 200:
            return {
                "joined": False,
                "http_status": st,
                "need_relogin": st in (401, 403),
                "refreshed_access_token": refreshed_at,
                "role": "",
                "workspace_name": "",
                "plan": "",
                "openai_created_ts": 0,
                "error": f"HTTP {st}",
            }

        data = _body(resp)
        accts = data.get("accounts") if isinstance(data, dict) and isinstance(data.get("accounts"), dict) else {}
        info = accts.get(ws_id) if isinstance(accts, dict) else None
        raw_created = data.get("user_created_at") if isinstance(data, dict) else 0
        try:
            created_ts = max(0, int(float(raw_created or 0)))
        except (TypeError, ValueError):
            created_ts = 0

        if isinstance(info, dict):
            acct_obj = info.get("account") if isinstance(info.get("account"), dict) else {}
            ent_obj = info.get("entitlement") if isinstance(info.get("entitlement"), dict) else {}
            joined = not bool(acct_obj.get("is_deactivated"))
            return {
                "joined": joined,
                "http_status": 200,
                "need_relogin": not joined,
                "refreshed_access_token": refreshed_at,
                "role": str(acct_obj.get("account_user_role") or ""),
                "workspace_name": str(acct_obj.get("name") or ""),
                "plan": str(ent_obj.get("subscription_plan") or ""),
                "openai_created_ts": created_ts,
                "error": "" if joined else "workspace_deactivated",
            }

        return {
            "joined": False,
            "http_status": 200,
            "need_relogin": True,
            "refreshed_access_token": refreshed_at,
            "role": "",
            "workspace_name": "",
            "plan": "",
            "openai_created_ts": created_ts,
            "error": "workspace_not_in_v4_yet",
        }
    except Exception as exc:
        return {
            "joined": False,
            "http_status": 0,
            "need_relogin": False,
            "refreshed_access_token": refreshed_at,
            "role": "",
            "workspace_name": "",
            "plan": "",
            "openai_created_ts": 0,
            "error": str(exc)[:200],
        }
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def resolve_us_residential_proxy_template(all_settings: dict[str, Any], *, sticky_minutes: int = 30) -> str:
    """Pick the best configured US residential dynamic proxy template from Workbench settings."""
    candidates: list[str] = []
    for key in ("dynamic_proxies", "payment_dynamic_proxies", "payment_dynamic_proxy"):
        raw = str(all_settings.get(key) or "").strip()
        if not raw:
            continue
        for line in raw.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "://" in line:
                candidates.append(line)

    chosen = ""
    for c in candidates:
        if re.search(r"region-us", c, re.I):
            chosen = c
            break
    if not chosen and candidates:
        chosen = candidates[0]

    if not chosen:
        return ""

    chosen = re.sub(r"(-region-)[A-Za-z]{2,3}(?=[-_:@]|$)", r"\1US", chosen, flags=re.I)
    chosen = re.sub(r"(-t-)\d+(?=[:@]|$)", rf"\g<1>{max(5, int(sticky_minutes))}", chosen, flags=re.I)
    return chosen


def _randomize_proxy_sid(template: str) -> str:
    sid = secrets.token_hex(4)
    if re.search(r"-sid-[A-Za-z0-9]+", template, re.I):
        return re.sub(r"(-sid-)[A-Za-z0-9]+", rf"\g<1>{sid}", template, flags=re.I)
    return template


def _probe_single_proxy_exit(proxy_url: str, timeout: int = 10) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        r = creq.get(
            "https://ipwho.is/",
            proxies={"http": proxy_url, "https": proxy_url},
            impersonate="chrome131",
            timeout=timeout,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        if int(getattr(r, "status_code", 0) or 0) != 200:
            return {"grade": "F", "proxy": proxy_url, "effective_proxy": proxy_url, "latency_ms": latency_ms}
        data = r.json() if hasattr(r, "json") else {}
        ip = str(data.get("ip") or "").strip()
        country = str(data.get("country_code") or "").strip().upper()
        region = str(data.get("region") or "").strip()
        city = str(data.get("city") or "").strip()
        conn = data.get("connection") if isinstance(data.get("connection"), dict) else {}
        isp = str(conn.get("isp") or conn.get("org") or "").strip()
        if not ip:
            return {"grade": "F", "proxy": proxy_url, "effective_proxy": proxy_url, "latency_ms": latency_ms}
        grade = "A" if (country == "US" and latency_ms < 5000) else "B"
        risk_score = 5 if grade == "A" else 20
        return {
            "grade": grade,
            "ip": ip,
            "country": country,
            "region": region,
            "city": city,
            "isp": isp,
            "risk_score": risk_score,
            "latency_ms": latency_ms,
            "verdict": "clean_us" if grade == "A" else "usable",
            "proxy": proxy_url,
            "effective_proxy": proxy_url,
        }
    except Exception:
        return {"grade": "F", "proxy": proxy_url, "effective_proxy": proxy_url, "latency_ms": 99999}


def _screen_proxies_light(
    template: str,
    *,
    local_proxy: str = "",
    sample_count: int = 6,
    concurrency: int = 6,
) -> dict[str, Any]:
    del local_proxy
    n = max(1, min(12, int(sample_count or 6)))
    probes = [_randomize_proxy_sid(template) for _ in range(n)]
    items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(n, int(concurrency or 6)))) as pool:
        futs = [pool.submit(_probe_single_proxy_exit, p) for p in probes]
        for fut in as_completed(futs):
            try:
                items.append(fut.result())
            except Exception:
                pass
    grade_a = sum(1 for x in items if x.get("grade") == "A")
    grade_b = sum(1 for x in items if x.get("grade") == "B")
    failed = sum(1 for x in items if x.get("grade") not in ("A", "B"))
    return {
        "total": len(items),
        "grade_a": grade_a,
        "grade_b": grade_b,
        "dirty": 0,
        "failed": failed,
        "items": items,
    }


def pick_clean_us_proxy_for_browser(
    all_settings: dict[str, Any],
    *,
    local_proxy: str = "",
    sample_count: int = 8,
    sticky_minutes: int = 30,
    screener: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Screen configured US residential proxies and return the cleanest Grade-A/B exit node."""
    template = resolve_us_residential_proxy_template(all_settings, sticky_minutes=sticky_minutes)
    lp = str(local_proxy or all_settings.get("local_proxy") or "").strip()
    if not template:
        return {
            "ok": False,
            "error": "未在系统设置中找到可用的美国住宅动态代理配置（请在动态代理池中配置）",
            "local_proxy": lp,
            "dynamic_proxy": "",
        }

    fn = screener or _screen_proxies_light
    res = fn(
        template,
        local_proxy=lp,
        sample_count=max(2, min(12, int(sample_count or 8))),
        concurrency=max(2, min(10, int(sample_count or 8))),
    )
    items = list(res.get("items") or [])
    grade_a = [it for it in items if it.get("grade") == "A" and it.get("ip")]
    grade_b = [it for it in items if it.get("grade") == "B" and it.get("ip")]
    pool = grade_a or grade_b
    if not pool:
        return {
            "ok": False,
            "error": f"抽样 {len(items)} 个美国住宅节点均未达到 A/B 级标准（请重试或检查代理余额/本地代理）",
            "local_proxy": lp,
            "dynamic_proxy": "",
            "summary": {
                "total": res.get("total", len(items)),
                "grade_a": res.get("grade_a", 0),
                "grade_b": res.get("grade_b", 0),
                "dirty": res.get("dirty", 0),
                "failed": res.get("failed", 0),
            },
        }

    pool.sort(
        key=lambda x: (
            x.get("risk_score") if x.get("risk_score") is not None else 999,
            x.get("latency_ms") or 99999,
        )
    )
    best = pool[0]
    chosen_proxy = str(best.get("effective_proxy") or best.get("proxy") or "").strip()
    return {
        "ok": True,
        "local_proxy": lp,
        "dynamic_proxy": chosen_proxy,
        "node": {
            "grade": str(best.get("grade") or ""),
            "ip": str(best.get("ip") or ""),
            "country": str(best.get("country") or ""),
            "region": str(best.get("region") or ""),
            "city": str(best.get("city") or ""),
            "isp": str(best.get("isp") or ""),
            "scamalytics_score": best.get("scamalytics_score"),
            "proxycheck_risk": best.get("proxycheck_risk"),
            "risk_score": best.get("risk_score"),
            "latency_ms": best.get("latency_ms"),
            "verdict": str(best.get("verdict") or ""),
            "sticky_minutes": int(sticky_minutes),
        },
        "summary": {
            "total": res.get("total", len(items)),
            "grade_a": res.get("grade_a", len(grade_a)),
            "grade_b": res.get("grade_b", len(grade_b)),
            "dirty": res.get("dirty", 0),
            "failed": res.get("failed", 0),
        },
    }


__all__ = [
    "activate_team_workspace_for_member",
    "pick_clean_us_proxy_for_browser",
    "remove_team_workspace_member",
    "resolve_us_residential_proxy_template",
    "send_team_workspace_invites",
]
