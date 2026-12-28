"""Account inspection handlers: promo_check, liveness, iq_check, quota_check."""
from __future__ import annotations

import time
from typing import Any

from adapters.token_checker import DEFAULT_PROMO_COUPONS, parse_coupon_list
from workbench.storage.session_codec import parse_iso_to_unix

from .common import ExecutionContext, TaskHandler, apply_v4_result, make_rt_rotated_callback


def _merge_promo_maps(
    existing_promos: dict[str, Any] | None,
    new_promos: dict[str, Any] | None,
    *,
    merge: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if merge and isinstance(existing_promos, dict):
        for k, v in existing_promos.items():
            if isinstance(v, dict):
                out[str(k)] = dict(v)
    if isinstance(new_promos, dict):
        for k, v in new_promos.items():
            if isinstance(v, dict):
                out[str(k)] = dict(v)
    return out


def _latest_promo_checked_ts(session: dict[str, Any]) -> int:
    promo_obj = session.get("promo_json") if isinstance(session.get("promo_json"), dict) else session
    candidates: list[str] = [
        str(promo_obj.get("promo_checked_at") or "").strip(),
        str(promo_obj.get("promo_check_checked_at") or "").strip(),
    ]
    promos = promo_obj.get("promos") if isinstance(promo_obj.get("promos"), dict) else {}
    for item in promos.values():
        if isinstance(item, dict) and item.get("checked_at"):
            candidates.append(str(item.get("checked_at") or "").strip())
    best = 0
    for c in candidates:
        ts = parse_iso_to_unix(c)
        if ts > best:
            best = ts
    return best


def _format_promo_status_and_msg(
    *,
    me_status: str,
    eligible_coupons: list[str],
    redeemed_coupons: list[str],
    offline_coupons: list[str],
    team_st: str,
    plus_st: str,
    summary_state: str,
    v4_list: list[str],
    checked_coupons: list[str],
) -> tuple[str, str]:
    has_team = "team-1-month-free" in eligible_coupons
    has_plus = "plus-1-month-free" in eligible_coupons
    if me_status != "available":
        new_status = (
            "Token已过期" if me_status == "expired_or_invalid" else f"测活异常:{me_status or 'unknown'}"
        )
        return new_status, f"账号会话不可用 ({me_status})"
    if has_team and has_plus:
        extra = [c for c in eligible_coupons if c not in ("team-1-month-free", "plus-1-month-free")]
        new_status = "Team+Plus优惠"
        msg = f"可用: {', '.join(eligible_coupons)}"
        if extra:
            new_status = f"Team+Plus+{len(extra)}项优惠"
        return new_status, msg
    if has_team:
        new_status = "Team优惠:team-1-month-free"
        extra = [c for c in eligible_coupons if c != "team-1-month-free"]
        msg = f"Team可用 · {', '.join(extra)}" if extra else f"Team可用 · Plus={plus_st or '未检'}"
        return new_status, msg
    if has_plus:
        new_status = "Plus优惠:plus-1-month-free"
        extra = [c for c in eligible_coupons if c != "plus-1-month-free"]
        msg = f"Plus可用 · {', '.join(extra)}" if extra else f"Plus可用 · Team={team_st or '未检'}"
        return new_status, msg
    if eligible_coupons:
        first = eligible_coupons[0]
        low = first.lower()
        if low.startswith("go-"):
            new_status = f"Go优惠:{first}"
        elif low.startswith("plus-"):
            new_status = f"Plus折扣:{first}"
        else:
            new_status = f"优惠:{first}"
        return new_status, f"可用: {', '.join(eligible_coupons)}"
    if summary_state == "redeemed" or redeemed_coupons:
        return "已兑换过", f"已兑换: {', '.join(redeemed_coupons)} · Team={team_st or '-'} · Plus={plus_st or '-'}"
    if summary_state == "offline" or (offline_coupons and team_st in ("offline", "", "skipped") and plus_st in ("offline", "", "skipped")):
        return "活动已下线", f"已下线: {', '.join(offline_coupons)} · v4={'无活动' if not v4_list else ','.join(v4_list)}"
    if summary_state == "skipped":
        return "无优惠资格", f"已跳过（当前套餐不适用） · 已检={','.join(checked_coupons)}"
    extra_parts: list[str] = []
    if team_st:
        extra_parts.append(f"Team={team_st}")
    if plus_st:
        extra_parts.append(f"Plus={plus_st}")
    if not extra_parts:
        extra_parts.append(f"已检={','.join(checked_coupons) or '-'}")
    extra_parts.append(f"v4={'无活动' if not v4_list else ','.join(v4_list)}")
    return "无优惠资格", " · ".join(extra_parts)


def handle_promo_check(ctx: ExecutionContext) -> dict[str, Any]:
    """Check Team/Plus/Go/custom promo eligibility and v4 campaign/workspace status."""
    raw_coupons = ctx.cfg.get("coupons")
    raw_custom = ctx.cfg.get("custom_coupons")
    combined_raw: list[str] = []
    if raw_coupons:
        combined_raw.extend(parse_coupon_list(raw_coupons))
    if raw_custom:
        for cid in parse_coupon_list(raw_custom):
            if cid.lower() not in {x.lower() for x in combined_raw}:
                combined_raw.append(cid)
    coupons = tuple(combined_raw) if combined_raw else DEFAULT_PROMO_COUPONS

    only_unchecked = bool(ctx.cfg.get("only_unchecked", False))
    try:
        skip_within_hours = max(0.0, float(ctx.cfg.get("skip_if_checked_within_hours") or 0.0))
    except (TypeError, ValueError):
        skip_within_hours = 0.0

    last_checked_ts = _latest_promo_checked_ts(ctx.session)
    existing_promo_obj = (
        ctx.session.get("promo_json") if isinstance(ctx.session.get("promo_json"), dict) else ctx.session
    )
    existing_status = str(existing_promo_obj.get("promo_status") or existing_promo_obj.get("promo_check_status") or "").strip()
    if only_unchecked and (last_checked_ts > 0 or existing_status in ("eligible", "not_eligible", "offline")):
        return {
            "skipped": True,
            "promo_status": existing_status or "cached",
            "promo_eligible": existing_promo_obj.get("promo_eligible"),
            "eligible_coupons": list(existing_promo_obj.get("promo_eligible_coupons") or []),
            "message": "已检测过优惠，按配置跳过",
        }
    if skip_within_hours > 0 and last_checked_ts > 0:
        age_hours = (time.time() - last_checked_ts) / 3600.0
        if 0 <= age_hours < skip_within_hours:
            return {
                "skipped": True,
                "promo_status": existing_status or "cached",
                "promo_eligible": existing_promo_obj.get("promo_eligible"),
                "eligible_coupons": list(existing_promo_obj.get("promo_eligible_coupons") or []),
                "message": f"近 {skip_within_hours:g}h 内已检测过（{age_hours:.1f}h前），自动跳过",
            }

    auto_relogin = bool(ctx.cfg.get("auto_relogin", True))
    merge_promos = bool(ctx.cfg.get("merge_promos", False))
    use_rt_refresh = ctx.use_rt_refresh()
    on_rt_rotated = make_rt_rotated_callback(ctx)

    def _do_promo() -> dict[str, Any]:
        res = ctx.with_proxy(
            lambda proxy_url: ctx.deps.check_promo_for_account(
                ctx.account,
                ctx.session,
                coupons=coupons,
                include_v4=bool(ctx.cfg.get("include_v4", True)),
                proxy_url=proxy_url,
                auto_relogin=auto_relogin,
                use_rt_refresh=use_rt_refresh,
                on_rt_rotated=on_rt_rotated,
                stop_event=ctx.stop_event,
                log=ctx.log,
            )
        )
        me_status = str((res.get("me") or {}).get("status") or "")
        if me_status == "deactivated" and bool(ctx.cfg.get("auto_delete_deactivated", True)):
            raise RuntimeError("账号已被 OpenAI 停用 (account_deactivated)")

        merged_promos = _merge_promo_maps(
            existing_promo_obj.get("promos") if isinstance(existing_promo_obj, dict) else None,
            res.get("promos") if isinstance(res.get("promos"), dict) else None,
            merge=merge_promos,
        )
        v4_list = list(res.get("v4_campaigns") or [])
        v4_details = list(res.get("v4_campaign_details") or [])
        eligible_coupons: list[str] = [
            cid
            for cid, item in merged_promos.items()
            if isinstance(item, dict) and (str(item.get("status") or "") == "eligible" or item.get("eligible") is True)
        ]
        for cid in v4_list:
            if cid not in eligible_coupons:
                eligible_coupons.append(cid)
        if not merge_promos:
            for cid in list(res.get("eligible_coupons") or []):
                if cid not in eligible_coupons:
                    eligible_coupons.append(cid)

        redeemed_coupons = [
            cid
            for cid, item in merged_promos.items()
            if isinstance(item, dict)
            and (
                bool(item.get("redeemed"))
                or bool(item.get("redeemed_by_user"))
                or bool(item.get("redeemed_by_workspace"))
                or str(item.get("state") or "").strip().lower() in ("redeemed", "already_redeemed")
            )
        ]
        offline_coupons = [
            cid for cid, item in merged_promos.items() if isinstance(item, dict) and str(item.get("status") or "") == "offline"
        ]
        team_st = str((merged_promos.get("team-1-month-free") or {}).get("status") or res.get("team_status") or "")
        plus_st = str((merged_promos.get("plus-1-month-free") or {}).get("status") or res.get("plus_status") or "")
        summary_state = str(res.get("promo_summary_state") or "")
        if eligible_coupons:
            summary_state = "eligible"
        elif not summary_state:
            summary_state = "redeemed" if redeemed_coupons else ("offline" if offline_coupons else str(res.get("promo_status") or ""))

        promo_eligible_val: bool | None = res.get("promo_eligible")
        if eligible_coupons:
            promo_eligible_val = True
        elif summary_state in ("not_eligible", "redeemed", "offline"):
            promo_eligible_val = False

        sess_patch: dict[str, Any] = {}
        if res.get("refreshed_session"):
            sess_patch.update(res["refreshed_session"])
            ctx.deps.apply_access_token_account_info(ctx.account, sess_patch)
        detected_type = apply_v4_result(ctx.account, sess_patch, res, require_ok_status=False)
        v4_plans = list(sess_patch.get("v4_plan_types") or [])
        team_workspaces = list(sess_patch.get("team_workspaces") or [])
        has_team_ws = bool(sess_patch.get("has_team_workspace"))

        clear_fields: list[str] = []
        if me_status == "available":
            sess_patch["promo_status"] = "eligible" if eligible_coupons else (res.get("promo_status") or "")
            sess_patch["promo_summary_state"] = summary_state
            if promo_eligible_val is None:
                clear_fields.append("promo_eligible")
            else:
                sess_patch["promo_eligible"] = promo_eligible_val
            sess_patch["promo_eligible_coupons"] = eligible_coupons
            sess_patch["promo_redeemed_coupons"] = redeemed_coupons
            sess_patch["promo_offline_coupons"] = offline_coupons
            sess_patch["promo_checked_coupons"] = list(coupons)
            sess_patch["promo_checked_at"] = str(res.get("promo_checked_at") or "")
            if res.get("promo_country"):
                sess_patch["promo_country"] = str(res.get("promo_country") or "")
            if team_st:
                sess_patch["promo_team_status"] = team_st
            elif not merge_promos:
                clear_fields.append("promo_team_status")
            if plus_st:
                sess_patch["promo_plus_status"] = plus_st
            elif not merge_promos:
                clear_fields.append("promo_plus_status")
            sess_patch["promo_v4_campaigns"] = v4_list
            sess_patch["v4_campaigns"] = v4_list
            sess_patch["promo_v4_campaign_details"] = v4_details
            sess_patch["promo_applied_discounts"] = list(res.get("applied_discounts") or [])
            if res.get("entitlement_trial"):
                sess_patch["promo_entitlement_trial"] = res["entitlement_trial"]
            elif not merge_promos:
                clear_fields.append("promo_entitlement_trial")
            sess_patch["promos"] = merged_promos
        sess_patch["me_status"] = me_status
        created_ts = int(res.get("openai_created_ts") or (res.get("me") or {}).get("created") or 0)
        if created_ts > 0:
            sess_patch["openai_created_ts"] = created_ts
        ctx.accounts.upsert_session(ctx.email, sess_patch, merge=True, clear_fields=clear_fields)

        new_status, msg = _format_promo_status_and_msg(
            me_status=me_status,
            eligible_coupons=eligible_coupons,
            redeemed_coupons=redeemed_coupons,
            offline_coupons=offline_coupons,
            team_st=team_st,
            plus_st=plus_st,
            summary_state=summary_state,
            v4_list=v4_list,
            checked_coupons=list(coupons),
        )

        if detected_type == "team":
            ws_names = [
                str(w.get("name") or "").strip()
                for w in team_workspaces
                if str(w.get("name") or "").strip()
            ]
            ws_tag = f"TEAM({ws_names[0]})" if ws_names else "TEAM"
            msg = f"[{ws_tag}] {msg}"
        elif detected_type in ("plus", "pro"):
            msg = f"[{detected_type.upper()}] {msg}"

        detected_phone = str(res.get("phone_number") or (res.get("me") or {}).get("phone_number") or "").strip()
        rotated_rt = str(res.get("rotated_rt") or "").strip()
        promo_upd: dict[str, Any] = {
            "account_type": ctx.account.account_type,
            "status": new_status,
            "last_activity": f"优惠检测: {new_status}"
            + (f" ({detected_type.upper()})" if detected_type in ("team", "plus", "pro") else ""),
        }
        if detected_phone:
            promo_upd["auth_phone_number"] = detected_phone
        if rotated_rt:
            promo_upd["openai_rt"] = rotated_rt
        ctx.accounts.update_account_fields(ctx.email, **promo_upd)
        return {
            "promo_status": "eligible" if eligible_coupons else res.get("promo_status"),
            "promo_summary_state": summary_state,
            "promo_eligible": promo_eligible_val,
            "promo_checked_at": str(res.get("promo_checked_at") or ""),
            "promo_country": str(res.get("promo_country") or ""),
            "checked_coupons": list(coupons),
            "eligible_coupons": eligible_coupons,
            "redeemed_coupons": redeemed_coupons,
            "offline_coupons": offline_coupons,
            "team_status": team_st,
            "plus_status": plus_st,
            "v4_campaigns": v4_list,
            "v4_campaign_details": v4_details,
            "v4_plan_types": v4_plans,
            "has_team_workspace": has_team_ws,
            "account_type": ctx.account.account_type,
            "phone_number": detected_phone,
            "message": msg,
        }

    return ctx.with_mailbox_guard(_do_promo) if auto_relogin else _do_promo()


def handle_liveness(ctx: ExecutionContext) -> dict[str, Any]:
    """Check account liveness, active plan, and optional RT refresh / deactivation detection."""
    use_rt_refresh = ctx.use_rt_refresh()
    on_rt_rotated = make_rt_rotated_callback(ctx)

    res = ctx.with_proxy(
        lambda proxy_url: ctx.deps.check_liveness_for_account(
            ctx.account,
            ctx.session,
            proxy_url=proxy_url,
            auto_relogin=bool(ctx.cfg.get("auto_relogin", False)),
            detect_plan=bool(ctx.cfg.get("detect_plan", True)),
            use_rt_refresh=use_rt_refresh,
            on_rt_rotated=on_rt_rotated,
            stop_event=ctx.stop_event,
            log=ctx.log,
        )
    )
    liveness_status = str(res.get("status") or "unknown").strip().lower()
    if liveness_status == "deactivated" and bool(ctx.cfg.get("auto_delete_deactivated", True)):
        raise RuntimeError("账号已被 OpenAI 停用 (account_deactivated)")

    patch: dict[str, Any] = {"liveness_status": res.get("status") or "unknown"}
    created_ts = int(res.get("openai_created_ts") or 0)
    if created_ts > 0:
        patch["openai_created_ts"] = created_ts
    if res.get("refreshed_session"):
        patch.update(res["refreshed_session"])
        ctx.deps.apply_access_token_account_info(ctx.account, patch)
    detected_type = apply_v4_result(
        ctx.account,
        patch,
        res,
        require_ok_status=False,
        only_write_team_when_plans_present=True,
    )
    ctx.accounts.upsert_session(ctx.email, patch, merge=True)

    detected_phone = str(res.get("phone_number") or "").strip()
    rotated_rt = str(res.get("rotated_rt") or "").strip()
    type_suffix = f" ({ctx.account.account_type.upper()})" if detected_type in ("team", "plus", "pro") else ""
    live_upd: dict[str, Any] = {
        "account_type": ctx.account.account_type,
        "last_activity": f"测活: {res.get('status')}{type_suffix}",
    }
    if detected_phone:
        live_upd["auth_phone_number"] = detected_phone
    if rotated_rt:
        live_upd["openai_rt"] = rotated_rt
    ctx.accounts.update_account_fields(ctx.email, **live_upd)
    return {
        "liveness_status": res.get("status"),
        "account_type": ctx.account.account_type,
        "has_team_workspace": bool(res.get("has_team_workspace")),
        "phone_number": detected_phone,
        "message": f"测活结果: {res.get('status')}{type_suffix}",
    }


def handle_iq_check(ctx: ExecutionContext) -> dict[str, Any]:
    """Run Codex audio-delta + effort-sweep deep IQ probe (default), audio-only probe, or fast Sentinel check."""
    mode = str(ctx.cfg.get("mode") or "deep").strip().lower()
    if mode not in ("deep", "audio", "fast"):
        mode = "deep"
    auto_relogin = bool(ctx.cfg.get("auto_relogin", True))
    check_models = bool(ctx.cfg.get("check_models", True))
    check_audio = bool(ctx.cfg.get("check_audio", True))
    probe_model = str(ctx.cfg.get("model") or "").strip()
    raw_efforts = ctx.cfg.get("efforts")
    if isinstance(raw_efforts, (list, tuple)) and raw_efforts:
        efforts = tuple(str(e).strip().lower() for e in raw_efforts if str(e).strip())
    else:
        efforts = ("low", "high", "max")
    use_rt_refresh = ctx.use_rt_refresh()
    on_rt_rotated = make_rt_rotated_callback(ctx)

    def _do_iq() -> dict[str, Any]:
        res: dict[str, Any]
        if mode in ("deep", "audio"):
            try:
                res = ctx.with_proxy(
                    lambda proxy_url: ctx.deps.probe_codex_deep_iq_for_account(
                        ctx.account,
                        ctx.session,
                        proxy_url=proxy_url,
                        model=probe_model,
                        efforts=efforts,
                        check_audio=True if mode == "audio" else check_audio,
                        audio_only=(mode == "audio"),
                        auto_relogin=auto_relogin,
                        use_rt_refresh=use_rt_refresh,
                        on_rt_rotated=on_rt_rotated,
                        stop_event=ctx.stop_event,
                        log=ctx.log,
                    )
                )
            except Exception as exc:
                err_low = str(exc).lower()
                is_free = str(getattr(ctx.account, "account_type", "") or "").strip().lower() == "free"
                if is_free and ("http 403" in err_low or "http 404" in err_low or "codex 后端不可用" in err_low):
                    ctx.log(f"[深度智商探针] Free 号无 Codex 权限，自动回退 Sentinel 轻检 ({exc})")
                    res = ctx.with_proxy(
                        lambda proxy_url: ctx.deps.check_iq_for_account(
                            ctx.account,
                            ctx.session,
                            proxy_url=proxy_url,
                            auto_relogin=auto_relogin,
                            use_rt_refresh=use_rt_refresh,
                            on_rt_rotated=on_rt_rotated,
                            check_models=check_models,
                            stop_event=ctx.stop_event,
                            log=ctx.log,
                        )
                    )
                else:
                    raise
        else:
            res = ctx.with_proxy(
                lambda proxy_url: ctx.deps.check_iq_for_account(
                    ctx.account,
                    ctx.session,
                    proxy_url=proxy_url,
                    auto_relogin=auto_relogin,
                    use_rt_refresh=use_rt_refresh,
                    on_rt_rotated=on_rt_rotated,
                    check_models=check_models,
                    stop_event=ctx.stop_event,
                    log=ctx.log,
                )
            )

        probe_mode = str(res.get("probe_mode") or "sentinel_pow")
        iq_level = str(res.get("iq_level") or "unknown").strip().lower()
        iq_label = str(res.get("iq_label") or iq_level)
        difficulty = str(res.get("difficulty") or "").strip().lower()
        persona = str(res.get("persona") or "").strip()
        iq_record = {
            "probe_mode": probe_mode,
            "iq_level": iq_level,
            "iq_label": iq_label,
            "iq_score": int(res.get("iq_score") or 0),
            "difficulty": difficulty,
            "leading_zeros": int(res.get("leading_zeros") or 0),
            "expected_hashes": int(res.get("expected_hashes") or 0),
            "persona": persona,
            "pow_required": bool(res.get("pow_required")),
            "turnstile_required": bool(res.get("turnstile_required")),
            "so_required": bool(res.get("so_required")),
            "force_login": bool(res.get("force_login")),
            "persona_mismatch": bool(res.get("persona_mismatch")),
            "models_count": int(res.get("models_count") or 0),
            "top_models": list(res.get("top_models") or []),
            "requested_model": str(res.get("requested_model") or ""),
            "echo_model": str(res.get("echo_model") or ""),
            "sweep_text": str(res.get("sweep_text") or ""),
            "monotonic": bool(res.get("monotonic")),
            "model_mismatch": bool(res.get("model_mismatch")),
            "effort_downgraded": bool(res.get("effort_downgraded")),
            "audio_degraded": bool(res.get("audio_degraded")),
            "audio_status": str(res.get("audio_status") or ""),
            "audio_delta_tokens": res.get("audio_delta_tokens"),
            "audio_probe": dict(res.get("audio_probe") or {}) if isinstance(res.get("audio_probe"), dict) else {},
            "effort_sweep": list(res.get("effort_sweep") or []),
            "workspace_id": str(res.get("workspace_id") or ""),
            "workspace_name": str(res.get("workspace_name") or ""),
            "tested_plan_type": str(res.get("tested_plan_type") or ""),
            "reason": str(res.get("reason") or ""),
            "checked_at": str(res.get("checked_at") or ""),
        }
        patch: dict[str, Any] = {
            "iq_status": iq_level,
            "iq_difficulty": difficulty or str(res.get("sweep_text") or ""),
            "iq_json": iq_record,
        }
        if res.get("refreshed_session"):
            patch.update(res["refreshed_session"])
            if patch.get("access_token"):
                ctx.deps.apply_access_token_account_info(ctx.account, patch)
        apply_v4_result(ctx.account, patch, res.get("v4_detected"), require_ok_status=True)
        ctx.accounts.upsert_session(ctx.email, patch, merge=True)

        if probe_mode == "codex_deep":
            model_tag = iq_record["echo_model"] or iq_record["requested_model"] or "codex"
            aud_st = iq_record["audio_status"]
            aud_d = iq_record["audio_delta_tokens"]
            aud_tag = (
                f"音频+{aud_d}"
                if aud_st == "passed" and aud_d is not None
                else ("音频Δ0" if aud_st == "dropped" else "")
            )
            sweep_tag = iq_record["sweep_text"]
            details = [x for x in (model_tag, aud_tag, sweep_tag) if x]
            summary_msg = f"{iq_label} {iq_record['iq_score']}分 ({' | '.join(details)})"
        else:
            diff_tag = difficulty or "免PoW"
            summary_msg = f"{iq_label} (PoW={diff_tag}" + (f" | {persona}" if persona else "") + ")"
        upd_fields: dict[str, Any] = {
            "account_type": ctx.account.account_type,
            "last_activity": f"智商检测: {summary_msg}",
        }
        rotated_rt = str(res.get("rotated_rt") or "").strip()
        if rotated_rt:
            upd_fields["openai_rt"] = rotated_rt
        ctx.accounts.update_account_fields(ctx.email, **upd_fields)
        return {
            **iq_record,
            "message": summary_msg,
        }

    return ctx.with_mailbox_guard(_do_iq) if auto_relogin else _do_iq()


def handle_quota_check(ctx: ExecutionContext) -> dict[str, Any]:
    """Query live ChatGPT / Codex remaining quota (5h / weekly / credits / reset time)."""
    auto_relogin = bool(ctx.cfg.get("auto_relogin", True))
    use_rt_refresh = ctx.use_rt_refresh()
    on_rt_rotated = make_rt_rotated_callback(ctx)

    def _do_quota() -> dict[str, Any]:
        res = ctx.with_proxy(
            lambda proxy_url: ctx.deps.check_quota_for_account(
                ctx.account,
                ctx.session,
                proxy_url=proxy_url,
                auto_relogin=auto_relogin,
                use_rt_refresh=use_rt_refresh,
                on_rt_rotated=on_rt_rotated,
                stop_event=ctx.stop_event,
                log=ctx.log,
            )
        )
        quota = dict(res.get("quota") or {})
        patch: dict[str, Any] = {"quota_json": quota}
        if res.get("refreshed_session"):
            patch.update(res["refreshed_session"])
            if patch.get("access_token"):
                ctx.deps.apply_access_token_account_info(ctx.account, patch)
        ctx.accounts.upsert_session(ctx.email, patch, merge=True)

        summary_text = str(quota.get("summary_text") or "已查询")
        upd_fields: dict[str, Any] = {
            "last_activity": f"剩余额度: {summary_text}",
        }
        rotated_rt = str(res.get("rotated_rt") or "").strip()
        if rotated_rt:
            upd_fields["openai_rt"] = rotated_rt
        ctx.accounts.update_account_fields(ctx.email, **upd_fields)
        return {
            **quota,
            "message": summary_text,
        }

    return ctx.with_mailbox_guard(_do_quota) if auto_relogin else _do_quota()


CHECK_HANDLERS: dict[str, TaskHandler] = {
    "promo_check": handle_promo_check,
    "liveness": handle_liveness,
    "iq_check": handle_iq_check,
    "quota_check": handle_quota_check,
}

__all__ = [
    "CHECK_HANDLERS",
    "handle_iq_check",
    "handle_liveness",
    "handle_promo_check",
    "handle_quota_check",
]
