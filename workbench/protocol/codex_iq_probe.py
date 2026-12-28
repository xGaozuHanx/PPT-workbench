"""Pure-HTTP Codex deep IQ / degradation probe via real ``/backend-api/codex/responses`` effort sweep.

Verifies real backend behavior instead of relying solely on Sentinel PoW difficulty:
  1. Queries ``GET /backend-api/codex/models`` to inspect live available Codex models & supported efforts.
  2. Sends a tiny deterministic reasoning prompt across an effort sweep (e.g. ``low`` -> ``high`` -> ``max``)
     to ``POST /backend-api/codex/responses`` (``store: false``, ``stream: true``).
  3. Checks:
     - Model route fidelity (``echo_model`` matches requested model / snapshot)
     - Reasoning effort fidelity (``echo_effort`` not silently downgraded)
     - Reasoning token budget monotonicity (``reasoning_tokens`` increases with effort)
     - Final answer correctness on the benchmark arithmetic puzzle
"""
from __future__ import annotations

import base64
import io
import json
import re
import threading
import time
import wave
from datetime import datetime
from typing import Any, Callable

from core.app_models import MailAccount
from core.core_utils import (
    WIN_CHROME_ACCEPT_LANGUAGE,
    open_win_chrome_curl_session,
)
from core.task_control import TaskCancelledError, check_task_cancelled
from adapters.token_checker import token_is_expired

from .quota_check import (
    _probe_v4_team_workspace,
    _resolve_team_workspace_from_session,
)
from .rt_auth import (
    RtAuthError,
    RtRefreshError,
    authorize_rt_via_protocol,
    refresh_access_token_via_rt,
)

CODEX_MODELS_URL = "https://chatgpt.com/backend-api/codex/models"
CODEX_RESPONSES_URL = "https://chatgpt.com/backend-api/codex/responses"
CODEX_CLIENT_VERSION = "0.199.0"
CODEX_USER_AGENT = f"codex_cli_rs/{CODEX_CLIENT_VERSION} (Windows 10.0.22631; x86_64)"

DEFAULT_PROBE_EFFORTS: tuple[str, ...] = ("low", "high", "max")
_EFFORT_RANK: dict[str, int] = {
    "none": 0,
    "minimal": 1,
    "low": 2,
    "medium": 3,
    "high": 4,
    "xhigh": 5,
    "max": 6,
    "ultra": 7,
}

# Small, deterministic Chinese Remainder Theorem puzzle (exact answer = 23).
# Requires genuine multi-step reasoning so higher efforts allocate visibly more reasoning tokens.
BENCHMARK_PROMPT = (
    "Find the smallest positive integer n such that n % 3 == 2, n % 5 == 3, and n % 7 == 2. "
    "Double-check all three remainders, then end your reply with just the integer."
)
BENCHMARK_ANSWER = "23"


def _checked_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _make_silent_wav_data_uri(seconds: float = 1.0, sample_rate: int = 16000) -> str:
    """Build a tiny 16kHz 16-bit mono silent WAV as a data URI for audio-token delta probing."""
    buf = io.BytesIO()
    frame_count = max(1600, int(sample_rate * max(0.2, float(seconds or 1.0))))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * frame_count)
    return "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _is_native_audio_flagship_model(model: str) -> bool:
    low = str(model or "").strip().lower()
    return "6.3-astra" in low or low.startswith("gpt-6.3")


def _run_audio_delta_probe(
    http: Any,
    *,
    token: str,
    workspace_id: str,
    model: str,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """Compare ``input_tokens`` between identical text-only vs text+1s-WAV requests.

    On a genuine native-audio flagship (e.g. full ``gpt-6.3-astra``), ``audio_url``
    consumes real audio tokens (typically ``+31`` for 1s WAV). On silently downgraded
    accounts, the backend returns HTTP 200 with ``delta_tokens == 0`` (audio silently dropped).
    """
    headers = _codex_headers(token, workspace_id=workspace_id, sse=True)
    wav_uri = _make_silent_wav_data_uri(1.0)

    p_text = {
        "model": model,
        "instructions": "Reply with OK.",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Reply with OK."}]}],
        "reasoning": {"effort": "low"},
        "store": False,
        "stream": True,
    }
    p_audio = {
        "model": model,
        "instructions": "Reply with OK.",
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Reply with OK."},
                    {"type": "input_audio", "audio_url": wav_uri},
                ],
            }
        ],
        "reasoning": {"effort": "low"},
        "store": False,
        "stream": True,
    }

    r_txt = http.post(CODEX_RESPONSES_URL, headers=headers, data=json.dumps(p_text), timeout=min(timeout, 40.0))
    st_txt = int(getattr(r_txt, "status_code", 0) or 0)
    if st_txt != 200:
        return {
            "status": "error",
            "model": model,
            "http_status": st_txt,
            "text_input_tokens": None,
            "audio_input_tokens": None,
            "delta_tokens": None,
            "detail": f"纯文本对照请求 HTTP {st_txt}: {str(getattr(r_txt, 'text', '') or '')[:140]}",
        }
    c_txt, _ = _parse_codex_sse_response(str(getattr(r_txt, "text", "") or ""))
    in_txt = (c_txt.get("usage") or {}).get("input_tokens")
    echo_txt_model = str(c_txt.get("model") or model).strip()

    r_aud = http.post(CODEX_RESPONSES_URL, headers=headers, data=json.dumps(p_audio), timeout=min(timeout, 40.0))
    st_aud = int(getattr(r_aud, "status_code", 0) or 0)
    if st_aud != 200:
        raw_err = str(getattr(r_aud, "text", "") or "")
        low_err = raw_err.lower()
        if st_aud == 400 and ("not supported" in low_err or "audio" in low_err):
            return {
                "status": "unsupported",
                "model": model,
                "echo_model": echo_txt_model,
                "http_status": st_aud,
                "text_input_tokens": in_txt,
                "audio_input_tokens": None,
                "delta_tokens": None,
                "detail": "模型不支持音频输入 (HTTP 400)",
            }
        return {
            "status": "error",
            "model": model,
            "echo_model": echo_txt_model,
            "http_status": st_aud,
            "text_input_tokens": in_txt,
            "audio_input_tokens": None,
            "delta_tokens": None,
            "detail": f"音频对照请求 HTTP {st_aud}: {raw_err[:140]}",
        }

    c_aud, _ = _parse_codex_sse_response(str(getattr(r_aud, "text", "") or ""))
    in_aud = (c_aud.get("usage") or {}).get("input_tokens")
    echo_aud_model = str(c_aud.get("model") or echo_txt_model or model).strip()
    if isinstance(in_txt, int) and isinstance(in_aud, int):
        delta = in_aud - in_txt
        status = "passed" if delta > 0 else "dropped"
        detail = (
            f"原生音频已消费 (Δtokens=+{delta}, {in_txt}->{in_aud})"
            if delta > 0
            else f"音频输入被静默丢弃 (Δtokens=0, {in_txt} vs {in_aud})"
        )
        return {
            "status": status,
            "model": model,
            "echo_model": echo_aud_model,
            "http_status": 200,
            "text_input_tokens": in_txt,
            "audio_input_tokens": in_aud,
            "delta_tokens": delta,
            "detail": detail,
        }

    return {
        "status": "error",
        "model": model,
        "echo_model": echo_aud_model,
        "http_status": 200,
        "text_input_tokens": in_txt,
        "audio_input_tokens": in_aud,
        "delta_tokens": None,
        "detail": "音频对照响应缺少 input_tokens 字段",
    }


def _codex_headers(token: str, workspace_id: str = "", *, sse: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "OpenAI-Beta": "responses=experimental",
        "originator": "codex_cli_rs",
        "User-Agent": CODEX_USER_AGENT,
        "Accept": "text/event-stream" if sse else "application/json",
        "Accept-Language": WIN_CHROME_ACCEPT_LANGUAGE,
    }
    if sse:
        headers["Content-Type"] = "application/json"
    if workspace_id:
        headers["chatgpt-account-id"] = workspace_id
    return headers


def _extract_model_supported_efforts(model_item: dict[str, Any]) -> list[str]:
    raw = (
        model_item.get("supported_reasoning_levels")
        or model_item.get("reasoning_levels")
        or model_item.get("supported_efforts")
        or []
    )
    out: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                eff = str(entry.get("effort") or entry.get("level") or "").strip().lower()
            else:
                eff = str(entry or "").strip().lower()
            if eff and eff not in out:
                out.append(eff)
    return out


def _select_probe_model_and_efforts(
    models_list: list[dict[str, Any]],
    requested_model: str = "",
    requested_efforts: tuple[str, ...] = DEFAULT_PROBE_EFFORTS,
) -> tuple[str, list[str], list[str]]:
    """Choose the top priority visible (list) Codex flagship reasoning model and valid effort sweep."""
    valid_items = [m for m in models_list if isinstance(m, dict) and str(m.get("slug") or m.get("id") or "").strip()]
    valid_items.sort(
        key=lambda m: (
            0 if str(m.get("visibility") or "list").strip().lower() == "list" else 1,
            int(m.get("priority") or 999),
            str(m.get("slug") or m.get("id") or ""),
        )
    )
    top_slugs = [str(m.get("slug") or m.get("id") or "").strip() for m in valid_items[:12]]

    chosen_item: dict[str, Any] | None = None
    req_m = str(requested_model or "").strip()
    if req_m:
        for m in valid_items:
            slug = str(m.get("slug") or m.get("id") or "").strip()
            if slug.lower() == req_m.lower():
                chosen_item = m
                break
    if chosen_item is None:
        # Prefer highest-priority visible flagship model that supports at least 2 reasoning levels
        for m in valid_items:
            if len(_extract_model_supported_efforts(m)) >= 2:
                chosen_item = m
                break
    if chosen_item is None and valid_items:
        chosen_item = valid_items[0]

    chosen_slug = str((chosen_item or {}).get("slug") or (chosen_item or {}).get("id") or req_m or "gpt-6.3-astra").strip()
    supported = _extract_model_supported_efforts(chosen_item or {})

    sweep: list[str] = []
    if supported:
        for eff in requested_efforts:
            e = str(eff or "").strip().lower()
            if e in supported and e not in sweep:
                sweep.append(e)
        # If requested sweep didn't yield >= 2 levels, pick lowest + highest supported
        if len(sweep) < 2:
            ranked = sorted(supported, key=lambda x: _EFFORT_RANK.get(x, 50))
            if len(ranked) >= 3:
                sweep = [ranked[0], ranked[len(ranked) // 2], ranked[-1]]
            else:
                sweep = ranked
    else:
        sweep = [str(e).strip().lower() for e in requested_efforts if str(e).strip()] or ["low", "high"]

    return chosen_slug, sweep, top_slugs


def _parse_codex_sse_response(raw_sse: str) -> tuple[dict[str, Any], str]:
    """Parse SSE text stream from ``/backend-api/codex/responses`` and return ``(completed_response, output_text)``."""
    completed: dict[str, Any] = {}
    text_chunks: list[str] = []
    for line in str(raw_sse or "").splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            ev = json.loads(payload)
        except Exception:
            continue
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get("type") or "")
        if ev_type == "response.output_text.delta":
            delta = ev.get("delta")
            if isinstance(delta, str):
                text_chunks.append(delta)
        elif ev_type == "response.completed":
            resp_obj = ev.get("response")
            if isinstance(resp_obj, dict):
                completed = resp_obj
        elif ev_type == "response.failed":
            resp_obj = ev.get("response") if isinstance(ev.get("response"), dict) else {}
            err = resp_obj.get("error") if isinstance(resp_obj.get("error"), dict) else {}
            msg = str(err.get("message") or err.get("code") or ev.get("message") or "response.failed")
            raise RuntimeError(f"Codex 探针推理失败: {msg[:200]}")

    output_text = "".join(text_chunks).strip()
    if not output_text and isinstance(completed.get("output"), list):
        parts: list[str] = []
        for item in completed["output"]:
            if not isinstance(item, dict):
                continue
            for c in item.get("content") or []:
                if isinstance(c, dict) and isinstance(c.get("text"), str):
                    parts.append(c["text"])
        output_text = "".join(parts).strip()
    return completed, output_text


def _is_model_match(requested: str, echoed: str) -> bool:
    req = str(requested or "").strip().lower()
    echo = str(echoed or "").strip().lower()
    if not req or not echo:
        return True
    if req == echo:
        return True
    # Allow dated snapshot suffix of the exact same model (e.g. gpt-5.4 -> gpt-5.4-2026-08-01)
    if echo.startswith(f"{req}-"):
        return True
    return False


def _answer_contains_expected(text: str, expected: str = BENCHMARK_ANSWER) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    nums = re.findall(r"\b\d+\b", raw)
    if not nums:
        return False
    return nums[-1] == expected


def score_codex_deep_iq(
    *,
    requested_model: str,
    steps: list[dict[str, Any]],
    models_count: int = 0,
    audio_probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score real Codex deep-probe (audio delta + effort sweep) into ``high`` / ``medium`` / ``degraded``."""
    aud = audio_probe if isinstance(audio_probe, dict) else {}
    aud_status = str(aud.get("status") or "").strip().lower()
    aud_delta = aud.get("delta_tokens")
    aud_echo_model = str(aud.get("echo_model") or "").strip()
    audio_degraded = (
        aud_status == "dropped"
        or (aud_status == "unsupported" and _is_native_audio_flagship_model(requested_model))
    )

    if not steps:
        if aud_status == "passed":
            return {
                "iq_level": "high",
                "iq_label": "高智商(音频验真)",
                "iq_score": 98,
                "monotonic": True,
                "strictly_increasing": False,
                "model_mismatch": not _is_model_match(requested_model, aud_echo_model),
                "effort_downgraded": False,
                "audio_degraded": False,
                "echo_model": aud_echo_model or requested_model,
                "sweep_text": f"音频 Δ=+{aud_delta}",
                "reason": f"{aud.get('detail') or '原生音频已消费'}"
                + (f"；Codex 可用模型 {models_count} 个" if models_count > 0 else ""),
            }
        if audio_degraded:
            return {
                "iq_level": "degraded",
                "iq_label": "真降智(音频未消费)",
                "iq_score": 25,
                "monotonic": False,
                "strictly_increasing": False,
                "model_mismatch": not _is_model_match(requested_model, aud_echo_model),
                "effort_downgraded": False,
                "audio_degraded": True,
                "echo_model": aud_echo_model or requested_model,
                "sweep_text": "音频 Δ=0" if aud_status == "dropped" else "音频拒收",
                "reason": f"{aud.get('detail') or '音频输入未消费'}（疑似账号级暗降）"
                + (f"；Codex 可用模型 {models_count} 个" if models_count > 0 else ""),
            }
        return {
            "iq_level": "unknown",
            "iq_label": "探针无数据",
            "iq_score": 50,
            "monotonic": False,
            "model_mismatch": False,
            "effort_downgraded": False,
            "audio_degraded": False,
            "echo_model": requested_model,
            "sweep_text": "",
            "reason": "未获取到有效的 Codex 探针响应",
        }

    model_mismatch = False
    effort_downgraded = False
    zero_reasoning_high = False
    wrong_answers = 0

    tokens_seq: list[int] = []
    sweep_parts: list[str] = []
    echo_model_last = ""

    for st in steps:
        req_eff = str(st.get("requested_effort") or "").strip().lower()
        echo_eff = str(st.get("echo_effort") or "").strip().lower()
        echo_m = str(st.get("echo_model") or "").strip()
        if echo_m:
            echo_model_last = echo_m
        r_tok = int(st.get("reasoning_tokens") or 0)
        tokens_seq.append(r_tok)
        sweep_parts.append(f"{req_eff} {r_tok}")

        if not _is_model_match(requested_model, echo_m):
            model_mismatch = True
        if echo_eff and req_eff and _EFFORT_RANK.get(echo_eff, 99) < _EFFORT_RANK.get(req_eff, 0):
            effort_downgraded = True
        if _EFFORT_RANK.get(req_eff, 0) >= _EFFORT_RANK.get("high", 4) and r_tok <= 0:
            zero_reasoning_high = True
        if st.get("answer_ok") is False:
            wrong_answers += 1

    sweep_text = " -> ".join(sweep_parts)
    strictly_increasing = len(tokens_seq) >= 2 and all(tokens_seq[i] < tokens_seq[i + 1] for i in range(len(tokens_seq) - 1))
    non_decreasing_with_lift = (
        len(tokens_seq) >= 2
        and tokens_seq[-1] > tokens_seq[0]
        and all(tokens_seq[i] <= tokens_seq[i + 1] for i in range(len(tokens_seq) - 1))
    )
    strong_top_lift = (
        len(tokens_seq) >= 3
        and tokens_seq[0] > 0
        and tokens_seq[-1] >= tokens_seq[0] * 1.25
        and min(tokens_seq[1:]) >= tokens_seq[0] * 0.85
    )
    collapsed_budget = len(tokens_seq) >= 2 and tokens_seq[-1] < tokens_seq[0] * 0.9

    reasons: list[str] = []
    if audio_degraded:
        reasons.append(f"{aud.get('detail') or '音频输入未消费'}（账号级暗降实锤）")
    elif aud_status == "passed":
        reasons.append(str(aud.get("detail") or f"原生音频已消费 (Δtokens=+{aud_delta})"))
    if model_mismatch:
        reasons.append(f"请求模型 {requested_model} 被静默路由为 {echo_model_last or '未知'}")
    if effort_downgraded:
        eff_pairs = ", ".join(f"{s.get('requested_effort')}->{s.get('echo_effort') or '-'}" for s in steps)
        reasons.append(f"reasoning_effort 被服务端降档 ({eff_pairs})")
    if zero_reasoning_high:
        reasons.append("高 effort 下 reasoning_tokens=0（思考被关闭）")
    if wrong_answers > 0:
        reasons.append(f"基准推理题答错 {wrong_answers}/{len(steps)} 次")

    if model_mismatch:
        level, label, score = "degraded", "真降智(模型被替换)", 20
    elif audio_degraded:
        level, label, score = "degraded", "真降智(音频未消费)", 25
    elif effort_downgraded:
        level, label, score = "degraded", "真降智(effort降档)", 25
    elif zero_reasoning_high:
        level, label, score = "degraded", "真降智(无思考预算)", 30
    elif collapsed_budget:
        level, label, score = "degraded", "疑似降智(预算倒挂)", 40
        reasons.append(f"高档思考预算反而低于低档 ({sweep_text})")
    elif wrong_answers >= len(steps):
        level, label, score = "degraded", "疑似降智(推理异常)", 45
    elif strictly_increasing and wrong_answers == 0:
        level, label, score = "high", "高智商(真探针)", 100
        reasons.append(f"模型与 effort 一致，思考预算严格递增 ({sweep_text})")
    elif (non_decreasing_with_lift or strong_top_lift) and wrong_answers == 0:
        level, label, score = "high", "高智商(真探针)", 92
        reasons.append(f"模型与 effort 一致，高档思考预算显著提升 ({sweep_text})")
    else:
        level, label, score = "medium", "轻度压缩(梯度偏平)", 72
        reasons.append(f"模型与 effort 正常，但思考预算未明显拉开 ({sweep_text})")

    if models_count > 0:
        reasons.append(f"Codex 可用模型 {models_count} 个")

    return {
        "iq_level": level,
        "iq_label": label,
        "iq_score": score,
        "monotonic": bool(strictly_increasing or non_decreasing_with_lift or strong_top_lift),
        "strictly_increasing": strictly_increasing,
        "model_mismatch": model_mismatch,
        "effort_downgraded": effort_downgraded,
        "audio_degraded": audio_degraded,
        "echo_model": echo_model_last or requested_model,
        "sweep_text": sweep_text,
        "reason": "；".join(reasons),
    }


def probe_codex_deep_iq_for_account(
    account: MailAccount,
    session_payload: dict[str, Any] | None,
    *,
    proxy_url: str = "",
    model: str = "",
    efforts: tuple[str, ...] = DEFAULT_PROBE_EFFORTS,
    check_audio: bool = True,
    audio_only: bool = False,
    auto_relogin: bool = True,
    use_rt_refresh: bool = True,
    on_rt_rotated: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Run real Codex backend effort-sweep IQ probe (low -> high -> max)."""
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    sess = dict(session_payload or {})
    # /backend-api/codex/responses strictly requires a Codex CLI OAuth JWT (not ChatGPT web access_token).
    token = str(sess.get("oauth_access_token") or "").strip()
    if token and token_is_expired(token, leeway_seconds=60):
        token = ""
    refreshed_session: dict[str, Any] = {}
    rotated_rt = ""
    rt_attempted = False
    pkce_attempted = False
    pkce_ws_id = ""
    pkce_ws_name = ""

    def _try_rt_refresh(reason: str) -> bool:
        nonlocal token, rotated_rt, rt_attempted
        if rt_attempted or not use_rt_refresh:
            return False
        cur_rt = str(getattr(account, "openai_rt", "") or sess.get("openai_rt") or "").strip()
        if not cur_rt.startswith(("rt_", "rt.")):
            return False
        rt_attempted = True
        say(f"[深度智商探针] {reason}，正在用已保存的 RT 刷新 Codex OAuth Token…")
        try:
            rt_res = refresh_access_token_via_rt(
                cur_rt,
                email=str(getattr(account, "email", "") or ""),
                proxy_url=proxy_url,
                stop_event=stop_event,
                log=say,
            )
            new_at = str(rt_res.get("access_token") or "").strip()
            new_rt = str(rt_res.get("refresh_token") or cur_rt).strip() or cur_rt
            if new_rt and new_rt != cur_rt:
                rotated_rt = new_rt
                if callable(on_rt_rotated):
                    try:
                        on_rt_rotated(new_rt)
                    except Exception:
                        pass
            if new_at:
                token = new_at
                refreshed_session["oauth_access_token"] = new_at
                if rt_res.get("id_token"):
                    refreshed_session["id_token"] = str(rt_res["id_token"]).strip()
                if new_rt:
                    refreshed_session["openai_rt"] = new_rt
                return True
        except RtRefreshError as exc:
            say(f"[深度智商探针] RT 刷新未通过（{exc}），准备切入 Codex OAuth PKCE…")
        return False

    def _try_codex_pkce(reason: str) -> bool:
        nonlocal token, rotated_rt, pkce_attempted, pkce_ws_id, pkce_ws_name
        if pkce_attempted:
            return False
        pkce_attempted = True
        say(f"[深度智商探针] {reason}，自动执行纯 HTTP Codex OAuth 授权以获取专用 Token…")
        try:
            pkce_res = authorize_rt_via_protocol(
                account,
                sess,
                proxy_url=proxy_url,
                auto_relogin=auto_relogin,
                stop_event=stop_event,
                log=say,
            )
        except RtAuthError as exc:
            raise RuntimeError(f"获取 Codex OAuth Token 失败: {exc}") from exc
        new_oat = str(pkce_res.get("oauth_access_token") or "").strip()
        new_rt = str(pkce_res.get("refresh_token") or "").strip()
        if not new_oat:
            raise RuntimeError("Codex OAuth 授权成功但未返回 oauth_access_token")
        token = new_oat
        pkce_ws_id = str(pkce_res.get("workspace_id") or "").strip()
        pkce_ws_name = str(pkce_res.get("workspace_name") or "").strip()
        if isinstance(pkce_res.get("refreshed_session"), dict) and pkce_res["refreshed_session"]:
            refreshed_session.update(pkce_res["refreshed_session"])
        if pkce_res.get("storage_state_json"):
            refreshed_session["storage_state_json"] = pkce_res["storage_state_json"]
        refreshed_session["oauth_access_token"] = new_oat
        if pkce_res.get("id_token"):
            refreshed_session["id_token"] = str(pkce_res["id_token"]).strip()
        if new_rt:
            rotated_rt = new_rt
            refreshed_session["openai_rt"] = new_rt
            if callable(on_rt_rotated):
                try:
                    on_rt_rotated(new_rt)
                except Exception:
                    pass
        return True

    if not token:
        if not _try_rt_refresh("缺少 Codex OAuth Token"):
            _try_codex_pkce("缺少 Codex OAuth Token")
    if not token:
        raise RuntimeError("缺少有效 Codex OAuth Token，请先执行「纯 HTTP 获取 RT」或协议登录")

    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
    if pkce_ws_id and not ws_id:
        ws_id, ws_name = pkce_ws_id, pkce_ws_name
    is_team = str(getattr(account, "account_type", "") or "").strip().lower() == "team"

    http = open_win_chrome_curl_session(proxy_url=proxy_url)
    try:
        models_list: list[dict[str, Any]] = []
        for attempt in range(3):
            check_task_cancelled(stop_event)
            if is_team and not ws_id:
                ws_id, ws_name = _probe_v4_team_workspace(http, token, timeout=15.0)
                if ws_id:
                    say(f"[深度智商探针] 已切换至 Team 工作区: {ws_name or ws_id[:8]}")

            r_models = http.get(
                f"{CODEX_MODELS_URL}?client_version={CODEX_CLIENT_VERSION}",
                headers=_codex_headers(token, workspace_id=ws_id, sse=False),
                timeout=min(timeout, 25.0),
            )
            st_code = int(getattr(r_models, "status_code", 0) or 0)
            if st_code == 200:
                m_body = r_models.json()
                models_list = m_body.get("models") if isinstance(m_body, dict) and isinstance(m_body.get("models"), list) else []
                break
            raw_err = str(getattr(r_models, "text", "") or "")
            if st_code in (401, 403) and attempt < 2:
                low_err = raw_err.lower()
                if "account_deactivated" in low_err or "account has been deactivated" in low_err:
                    raise RuntimeError("账号已被 OpenAI 停用 (account_deactivated)")
                if _try_rt_refresh(f"Codex 模型目录返回 HTTP {st_code}"):
                    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
                    continue
                if _try_codex_pkce(f"Codex 模型目录返回 HTTP {st_code}"):
                    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
                    if pkce_ws_id and not ws_id:
                        ws_id, ws_name = pkce_ws_id, pkce_ws_name
                    continue
            raise RuntimeError(f"Codex 后端不可用 HTTP {st_code}: {raw_err[:200]}")

        chosen_model, sweep_efforts, top_models = _select_probe_model_and_efforts(
            models_list,
            requested_model=model,
            requested_efforts=efforts,
        )
        audio_probe: dict[str, Any] = {}
        if check_audio:
            say(f"[深度智商探针] 已拉取 Codex 目录 ({len(models_list)} 模型)，先执行 {chosen_model} 原生音频 Δtokens 验真…")
            audio_probe = _run_audio_delta_probe(
                http,
                token=token,
                workspace_id=ws_id,
                model=chosen_model,
                timeout=timeout,
            )
            if audio_probe.get("http_status") == 401:
                if _try_rt_refresh("音频探针返回 401") or _try_codex_pkce("音频探针返回 401"):
                    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
                    if pkce_ws_id and not ws_id:
                        ws_id, ws_name = pkce_ws_id, pkce_ws_name
                    audio_probe = _run_audio_delta_probe(
                        http,
                        token=token,
                        workspace_id=ws_id,
                        model=chosen_model,
                        timeout=timeout,
                    )
            say(f"[深度智商探针] 音频对照结果: {audio_probe.get('detail') or audio_probe.get('status')}")

        skip_effort_sweep = bool(audio_only) or (
            audio_probe.get("status") == "dropped"
            or (audio_probe.get("status") == "unsupported" and _is_native_audio_flagship_model(chosen_model))
        )
        steps: list[dict[str, Any]] = []
        if not skip_effort_sweep:
            say(
                f"[深度智商探针] 选用 {chosen_model} 执行 effort 梯度扫描: {' -> '.join(sweep_efforts)}"
            )
            for eff in sweep_efforts:
                check_task_cancelled(stop_event)
                payload = {
                    "model": chosen_model,
                    "instructions": "You are a precise reasoning assistant. Solve carefully and end with the final integer.",
                    "input": [{"role": "user", "content": [{"type": "input_text", "text": BENCHMARK_PROMPT}]}],
                    "reasoning": {"effort": eff, "summary": "auto"},
                    "store": False,
                    "stream": True,
                }
                r_probe = None
                elapsed_ms = 0
                p_status = 0
                for p_try in range(2):
                    t0 = time.monotonic()
                    r_probe = http.post(
                        CODEX_RESPONSES_URL,
                        headers=_codex_headers(token, workspace_id=ws_id, sse=True),
                        data=json.dumps(payload),
                        timeout=timeout,
                    )
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    p_status = int(getattr(r_probe, "status_code", 0) or 0)
                    if p_status == 200:
                        break
                    if p_status == 401 and p_try == 0:
                        if _try_rt_refresh("Codex /responses 返回 401") or _try_codex_pkce("Codex /responses 返回 401"):
                            ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
                            if pkce_ws_id and not ws_id:
                                ws_id, ws_name = pkce_ws_id, pkce_ws_name
                            continue
                    break
                if p_status != 200:
                    raise RuntimeError(
                        f"Codex 探针 (model={chosen_model}, effort={eff}) HTTP {p_status}: {str(getattr(r_probe, 'text', '') or '')[:200]}"
                    )
                completed, out_text = _parse_codex_sse_response(str(getattr(r_probe, "text", "") or ""))
                if not completed:
                    raise RuntimeError(f"Codex 探针 (effort={eff}) 未收到 response.completed 事件")

                usage = completed.get("usage") if isinstance(completed.get("usage"), dict) else {}
                out_details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
                r_obj = completed.get("reasoning") if isinstance(completed.get("reasoning"), dict) else {}
                echo_eff = str(r_obj.get("effort") or "").strip().lower()
                echo_m = str(completed.get("model") or "").strip()
                r_tokens = int(out_details.get("reasoning_tokens") or 0)
                out_tokens = int(usage.get("output_tokens") or 0)
                answer_ok = _answer_contains_expected(out_text)

                steps.append(
                    {
                        "requested_effort": eff,
                        "echo_effort": echo_eff or eff,
                        "echo_model": echo_m or chosen_model,
                        "reasoning_tokens": r_tokens,
                        "output_tokens": out_tokens,
                        "latency_ms": elapsed_ms,
                        "answer_ok": answer_ok,
                    }
                )
                say(
                    f"[深度智商探针] effort={eff}->{echo_eff or eff} model={echo_m or chosen_model} "
                    f"reasoning={r_tokens} out={out_tokens} ({elapsed_ms / 1000:.1f}s)"
                )

        graded = score_codex_deep_iq(
            requested_model=chosen_model,
            steps=steps,
            models_count=len(models_list),
            audio_probe=audio_probe,
        )
        result = {
            **graded,
            "probe_mode": "codex_deep",
            "requested_model": chosen_model,
            "effort_sweep": steps,
            "audio_probe": audio_probe,
            "audio_status": str(audio_probe.get("status") or ""),
            "audio_delta_tokens": audio_probe.get("delta_tokens"),
            "difficulty": "",
            "leading_zeros": 0,
            "expected_hashes": 0,
            "persona": f"codex:{graded['echo_model']}",
            "pow_required": False,
            "turnstile_required": False,
            "so_required": False,
            "force_login": False,
            "persona_mismatch": bool(graded["model_mismatch"] or graded["effort_downgraded"] or graded.get("audio_degraded")),
            "models_count": len(models_list),
            "top_models": top_models,
            "workspace_id": ws_id,
            "workspace_name": ws_name,
            "tested_plan_type": str(getattr(account, "account_type", "") or ""),
            "checked_at": _checked_at(),
            "rotated_rt": rotated_rt,
            "refreshed_session": refreshed_session,
        }
        aud_tag = (
            f" audio=+{audio_probe['delta_tokens']}"
            if audio_probe.get("status") == "passed"
            else (" audio=Δ0" if audio_probe.get("status") == "dropped" else "")
        )
        say(
            f"[深度智商探针] 结论: {result['iq_label']} ({result['iq_score']}分) "
            f"model={result['echo_model']}{aud_tag}"
            + (f" sweep=[{result['sweep_text']}]" if result["sweep_text"] else "")
        )
        return result
    finally:
        try:
            http.close()
        except Exception:
            pass
