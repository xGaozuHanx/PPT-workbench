"""Zero-dependency OpenAI device code constants, parsers, and error formatters."""
from __future__ import annotations

import re
from typing import Any

AUTH_BASE_URL = "https://auth.openai.com"
CODEX_DEVICE_URL = f"{AUTH_BASE_URL}/codex/device"
OFFICE_DEVICE_URL = f"{AUTH_BASE_URL}/basispoints/device"
DEVICE_AUTHORIZE_CODE_URL = f"{AUTH_BASE_URL}/api/accounts/deviceauth/authorize_code"
OFFICE_CLIENT_ID = "app_S7Hw7Ho32sUXFITkeQqIYvb5"

# Match explicit hyphenated 4-5 (9-char Codex/Office) or 4-4 (8-char legacy) codes not embedded in longer hyphenated words
_HYPHEN_CODE_RE = re.compile(r"(?<![A-Za-z0-9-])([A-Za-z0-9]{4})-([A-Za-z0-9]{4,5})(?![A-Za-z0-9-])")
_COMPACT_CODE_RE = re.compile(r"(?<![A-Za-z0-9-])([A-Za-z0-9]{8,9})(?![A-Za-z0-9-])")

_DEVICEAUTH_ERROR_MAP: dict[str, str] = {
    "deviceauth_user_code_expired": "设备码已过期，请在目标设备重新生成后重试",
    "deviceauth_user_code_mismatch": "设备码错误或不匹配，请核对 9 位设备码后重试",
    "deviceauth_not_found": "设备码无效或不存在，请确认目标设备仍在等待授权",
    "deviceauth_invalid_browser_state": "设备授权会话状态失效（oai-device-auth 状态不匹配），请重试",
    "deviceauth_authorization_unknown": "设备授权状态异常，请重新发起设备码登录",
}


def detect_device_client(raw_input: str = "", client: str = "") -> str:
    """Resolve target client: ``codex`` (default) or ``basispoints`` (ChatGPT for Office)."""
    explicit = str(client or "").strip().lower()
    if explicit in ("basispoints", "office"):
        return "basispoints"
    if explicit == "codex":
        return "codex"
    if "basispoints" in str(raw_input or "").lower():
        return "basispoints"
    return "codex"


def normalize_device_user_code(raw: str) -> tuple[str, str]:
    """Extract and normalize a device code into ``(dashed, compact)``.

    Accepts:
      - ``ABCD-EFGH9`` / ``abcd-efgh9`` / ``ABCD EFGH9``
      - ``ABCDEFGH9`` (9 chars -> ``ABCD-EFGH9``)
      - ``ABCD-EFGH`` / ``ABCDEFGH`` (8 chars -> ``ABCD-EFGH``)
      - Pasted CLI prompt text containing the URL and one-time code.
    """
    text = str(raw or "").strip()
    if not text:
        raise ValueError("请输入设备码（例如 ABCD-EFGH9）")

    # 1) Direct standalone code input (only alphanumerics + optional single dash/space)
    if re.fullmatch(r"[A-Za-z0-9]{4}[-\s]?[A-Za-z0-9]{4,5}", text):
        compact = re.sub(r"[^A-Za-z0-9]", "", text).upper()
        return f"{compact[:4]}-{compact[4:]}", compact

    # 2) Multi-line / pasted CLI output: strip URLs first, then prefer explicit XXXX-XXXXX tokens
    cleaned_for_scan = re.sub(r"https?://\S+", " ", text)

    compact = ""
    hyphen_matches = [
        (m.group(1) + m.group(2))
        for m in _HYPHEN_CODE_RE.finditer(cleaned_for_scan)
        if not (m.group(1) + m.group(2)).islower() or any(ch.isdigit() for ch in (m.group(1) + m.group(2)))
    ]
    if hyphen_matches:
        hyphen_matches.sort(key=lambda c: (len(c) != 9, not any(ch.isdigit() for ch in c)))
        compact = hyphen_matches[0].upper()
    else:
        candidates = [m.group(1) for m in _COMPACT_CODE_RE.finditer(cleaned_for_scan)]
        scored = [
            c.upper()
            for c in candidates
            if any(ch.isdigit() for ch in c) or (c.isupper() and len(c) == 9)
        ]
        if scored:
            scored.sort(key=lambda c: (len(c) != 9,))
            compact = scored[0]

    if len(compact) in (8, 9):
        return f"{compact[:4]}-{compact[4:]}", compact
    raise ValueError("设备码格式无效：请输入完整的 9 位设备码（例如 ABCD-EFGH9）")


def format_deviceauth_error(status: int, body: Any, raw_text: str = "") -> tuple[str, bool]:
    """Map an OpenAI deviceauth HTTP error to ``(human_message, needs_browser)``."""
    err_code = ""
    err_msg = ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            err_code = str(err.get("code") or err.get("type") or "").strip().lower()
            err_msg = str(err.get("message") or "").strip()
        elif isinstance(err, str):
            err_msg = err.strip()
        if not err_code:
            err_code = str(body.get("code") or "").strip().lower()
        if not err_msg:
            err_msg = str(body.get("detail") or body.get("message") or "").strip()

    if err_code in _DEVICEAUTH_ERROR_MAP:
        return f"{_DEVICEAUTH_ERROR_MAP[err_code]} ({err_code})", False

    combined_low = f"{err_code} {err_msg} {raw_text[:400]}".lower()
    if (
        status == 403
        or "sentinel" in combined_low
        or "just a moment" in combined_low
        or "cf-mitigated" in combined_low
        or "turnstile" in combined_low
        or "arkose" in combined_low
        or "bot" in combined_low
    ):
        detail = err_code or err_msg[:120] or f"HTTP {status}"
        return f"纯 HTTP 设备码授权遇到安全校验 ({detail})，需切浏览器完成", True

    if "expired" in combined_low:
        return "设备码已过期，请在目标设备重新生成后重试", False
    if "mismatch" in combined_low or "not found" in combined_low or "invalid" in combined_low and "code" in combined_low:
        return f"设备码无效或已失效: {err_msg or err_code or f'HTTP {status}'}", False

    summary = err_msg or err_code or raw_text.strip()[:160] or f"HTTP {status}"
    return f"设备码授权失败 (HTTP {status}): {summary}", False


__all__ = [
    "AUTH_BASE_URL",
    "CODEX_DEVICE_URL",
    "DEVICE_AUTHORIZE_CODE_URL",
    "OFFICE_CLIENT_ID",
    "OFFICE_DEVICE_URL",
    "detect_device_client",
    "format_deviceauth_error",
    "normalize_device_user_code",
]
