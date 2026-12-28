"""浏览器指纹元数据（UA / SecChUA / Locale / Timezone）。

每个注册任务生成一份 Profile，并在整条 OAuth/Sentinel 链路上保持一致。
优先按代理 region（或出口 IP 国家）对齐语言与时区，降低 IP-指纹错配风险。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .register_profile_data import (
    _CHROME_BRANCH_BASES,
    _EXTRA_VALID_IANA_BY_REGION,
    _HARDWARE_PERSONAS,
    _HISTORY_LENGTHS,
    _IANA_BY_REGION,
    _LANG_PREFIX_TO_REGION,
    _LOCALES_BY_REGION,
    _LOCALES_GENERIC,
    _MAC_UA_PLATFORMS,
    _NAMES_BY_REGION,
    _NAMES_EN,
    _REALISTIC_MAJORS,
    _TIMEZONES_BY_REGION,
    _TIMEZONES_DEFAULT,
    _TLS_CHROME_AVAILABLE,
    _TLS_CHROME_SPECIAL,
    _TLS_CLIENT_CHROME_AVAILABLE,
    _TLS_CLIENT_FIREFOX_AVAILABLE,
    _TLS_FIREFOX_AVAILABLE,
    _WINDOWS_UA_PLATFORM,
)


@dataclass(slots=True)
class Profile:
    user_agent: str
    sec_ch_ua: str
    sec_ch_ua_platform: str
    locale: str
    language: str = "en-US"
    resolution: str = "1920x1080"
    cores: int = 8
    history_len: int = 4
    timezone_offset_min: int = 540
    timezone_label: str = "日本标准时间"
    # extra fingerprint fields (safe defaults keep old callers working)
    platform_os: str = "Windows"
    browser: str = "chrome"
    chrome_major: int = 146
    chrome_full_version: str = "146.0.7680.0"
    device_memory: float = 8.0
    max_touch_points: int = 0
    region: str = ""
    timezone_id: str = "Asia/Tokyo"
    tls_impersonate: str = "chrome146"
    tls_client_identifier: str = "chrome_146"
    # High-entropy UA-CH/runtime fields.  Firefox deliberately leaves UA-CH
    # brand fields empty because native Firefox does not emit Chromium hints.
    platform_version: str = "15.0.0"
    architecture: str = "x86"
    bitness: str = "64"
    mobile: bool = False
    hardware_profile: str = "win_mainstream"
    webgl_vendor: str = ""
    webgl_renderer: str = ""
    webrtc_mode: str = "disabled"
    geolocation_mode: str = "ask"
    canvas_mode: str = "real"
    webgl_mode: str = "real"
    audio_mode: str = "real"
    audio_seed: str = ""
    media_devices_mode: str = "real"
    media_devices_seed: str = ""
    client_rects_mode: str = "real"
    client_rects_seed: str = ""
    speech_voices_mode: str = "real"
    speech_voices_seed: str = ""
    webgpu_mode: str = "native"
    interface_language_mode: str = "language"
    do_not_track_mode: str = "default"
    port_scan_protection: bool = False
    tls_features_disabled: bool = False
    device_name: str = ""
    mac_address: str = ""
    hardware_acceleration: str = "default"

    @property
    def browser_major(self) -> int:
        """Browser-neutral alias; ``chrome_major`` remains for compatibility."""
        return self.chrome_major

    @property
    def browser_full_version(self) -> str:
        """Browser-neutral alias; ``chrome_full_version`` remains compatible."""
        return self.chrome_full_version

    def request_headers(self, *, high_entropy: bool = False) -> dict[str, str]:
        """Return internally consistent UA/locale headers for this profile."""
        return profile_headers(self, high_entropy=high_entropy)


def _rand_choice(seq):
    return seq[secrets.randbelow(len(seq))]


def _rand_int(a: int, b: int) -> int:
    return a + secrets.randbelow(b - a + 1)


def _derived_seed(seed: str, label: str) -> str:
    source = f"{str(seed or '0').upper()}:{label}".encode("utf-8")
    return hashlib.blake2s(source, digest_size=4).hexdigest().upper()


def _device_identity(platform_os: str, seed: str) -> tuple[str, str]:
    digest = hashlib.blake2s(
        f"{platform_os}:{seed}".encode("utf-8"), digest_size=8
    ).digest()
    suffix = "".join("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"[b % 36] for b in digest[:7])
    if platform_os == "macOS":
        device_name = f"iMac-{suffix[:5]}"
    else:
        prefix = ("DESKTOP", "LAPTOP", "USER-PC")[digest[7] % 3]
        device_name = f"{prefix}-{suffix}"
    mac = bytearray(digest[:6])
    mac[0] = (mac[0] | 0x02) & 0xFE  # locally administered, unicast
    separator = ":" if platform_os == "macOS" else "-"
    return device_name, separator.join(f"{part:02X}" for part in mac)


def _pick_hardware(platform_os: str, name: str | None = None) -> tuple[str, dict[str, object]]:
    requested = str(name or "").strip().lower()
    if requested:
        persona = _HARDWARE_PERSONAS.get(requested)
        if persona is None:
            raise ValueError(f"unknown hardware profile: {name}")
        if persona["platform"] != platform_os:
            raise ValueError(
                f"hardware profile {requested!r} is {persona['platform']}, not {platform_os}"
            )
        return requested, persona
    names = [
        key
        for key, value in _HARDWARE_PERSONAS.items()
        if value["platform"] == platform_os
    ]
    total = sum(max(1, int(_HARDWARE_PERSONAS[key].get("weight", 1))) for key in names)
    ticket = secrets.randbelow(total)
    selected = names[-1]
    for key in names:
        ticket -= max(1, int(_HARDWARE_PERSONAS[key].get("weight", 1)))
        if ticket < 0:
            selected = key
            break
    return selected, _HARDWARE_PERSONAS[selected]


def hardware_profile_names(platform_os: str | None = None) -> tuple[str, ...]:
    """List stable hardware persona identifiers exposed by the library."""
    wanted = str(platform_os or "").strip()
    return tuple(
        key
        for key, value in _HARDWARE_PERSONAS.items()
        if not wanted or value["platform"] == wanted
    )


def _hardware_values(persona: dict[str, object]) -> tuple[str, int, float, int, str, str, str, str]:
    resolution = _rand_choice(persona["resolutions"])
    cores = int(_rand_choice(persona["cores"]))
    memory = float(_rand_choice(persona["memory"]))
    touch = int(_rand_choice(persona["touch"]))
    platform_version = str(_rand_choice(persona["platform_versions"]))
    architecture = str(persona["architecture"])
    vendor, renderer = _rand_choice(persona["webgl"])
    return (
        str(resolution),
        cores,
        memory,
        touch,
        platform_version,
        architecture,
        str(vendor),
        str(renderer),
    )



def _chrome_full_version(major: int) -> str:
    # Known Chromium branch bases; the reduced HTTP UA still uses x.0.0.0,
    # while UAData may expose this task-stable full version.
    build = _CHROME_BRANCH_BASES.get(major, 7680)
    patch = _rand_int(60, 220)
    return f"{major}.0.{build}.{patch}"


def _build_ua_and_ch(major: int, browser: str, platform_os: str) -> tuple[str, str, str, str, str]:
    full = _chrome_full_version(major)
    if platform_os == "macOS":
        ua_plat = _rand_choice(_MAC_UA_PLATFORMS)
        ch_platform = '"macOS"'
        base = (
            f"Mozilla/5.0 ({ua_plat}) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        )
    else:
        ch_platform = '"Windows"'
        base = (
            f"Mozilla/5.0 ({_WINDOWS_UA_PLATFORM}) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        )

    if browser == "edge":
        # Edge mainly Windows; if mac selected, still emit Edge UA form
        user_agent = f"{base} Edg/{major}.0.0.0"
        sec_ch_ua = (
            f'"Not;A=Brand";v="8", "Chromium";v="{major}", '
            f'"Microsoft Edge";v="{major}"'
        )
        browser_name = "edge"
    else:
        user_agent = base
        sec_ch_ua = (
            f'"Not;A=Brand";v="8", "Chromium";v="{major}", '
            f'"Google Chrome";v="{major}"'
        )
        browser_name = "chrome"
    return user_agent, sec_ch_ua, ch_platform, full, browser_name


def proxy_region_code(proxy: str | None) -> str:
    """Extract provider region code from URLs like ...-region-JP-sid-..."""
    if not proxy:
        return ""
    text = str(proxy)
    patterns = (
        r"(?:^|[-_./?&])region[-_=/]?([A-Za-z]{2})(?:[-_./?&]|$)",
        r"(?:^|[-_./?&])(?:country|cc|loc)[-_=/]?([A-Za-z]{2})(?:[-_./?&]|$)",
    )
    for pat in patterns:
        m = re.search(pat, text, flags=re.I)
        if m:
            return m.group(1).upper()
    return ""


def _pick_locale(region: str) -> tuple[str, str]:
    region = (region or "").upper()
    pool = _LOCALES_BY_REGION.get(region) or _LOCALES_GENERIC
    return _rand_choice(pool)



_UTC_OFFSET_RE = re.compile(r"^(?:UTC|GMT)\s*([+-])\s*(\d{1,2})(?::(\d{2}))?$", re.IGNORECASE)


def _parse_utc_offset_string(timezone_id: str) -> int | None:
    m = _UTC_OFFSET_RE.match(str(timezone_id or "").strip())
    if not m:
        return None
    sign = 1 if m.group(1) == "+" else -1
    hours = int(m.group(2))
    mins = int(m.group(3) or 0)
    if hours > 14 or mins >= 60:
        return None
    return sign * (hours * 60 + mins)


def _timezone_parts(timezone_id: str, region: str = "") -> tuple[int, str, str]:
    timezone_id = str(timezone_id or "UTC").strip() or "UTC"
    if timezone_id.upper() in {"UTC", "ETC/UTC", "GMT", "ETC/GMT"}:
        return 0, "UTC", "UTC"
    region_code = (region or "").upper()
    parsed_off = _parse_utc_offset_string(timezone_id)
    if parsed_off is not None:
        # Non-IANA offset label (e.g. "UTC-8" from display metadata): map to a matching
        # regional IANA zone when available so timezone_id and offset stay consistent.
        candidates = (
            _IANA_BY_REGION.get(region_code, ())
            + _EXTRA_VALID_IANA_BY_REGION.get(region_code, ())
        )
        for cand_tz in candidates:
            try:
                now_c = datetime.now(ZoneInfo(cand_tz))
                off_c = now_c.utcoffset()
                if off_c is not None and int(off_c.total_seconds() // 60) == parsed_off:
                    return parsed_off, str(now_c.tzname() or cand_tz), cand_tz
            except (ZoneInfoNotFoundError, OSError, ValueError):
                continue
        if candidates:
            # Fallback to deterministic first zone in region only if offset wasn't matched via tzdata;
            # keep exact requested offset instead of picking a contradictory random zone.
            return parsed_off, timezone_id.upper(), timezone_id.upper()
        return parsed_off, timezone_id.upper(), timezone_id.upper()
    try:
        now = datetime.now(ZoneInfo(timezone_id))
        raw_offset = now.utcoffset()
        if raw_offset is None:
            raw_offset = now.astimezone().utcoffset()
        offset = int(raw_offset.total_seconds() // 60) if raw_offset is not None else 0
        # Locale-neutral and DST-correct.  The same label is injected into the
        # Sentinel JS context, so requirements p and enforcement t agree.
        label = str(now.tzname() or timezone_id)
        return offset, label, timezone_id
    except (ZoneInfoNotFoundError, OSError, ValueError):
        # Minimal compatibility fallback for environments missing tzdata.
        # Production requirements install tzdata, so this branch is mainly for
        # old embedded runtimes.
        tz_pool = _TIMEZONES_BY_REGION.get(region_code) or _TIMEZONES_DEFAULT
        offset, label = _rand_choice(tz_pool)
        return offset, label, timezone_id


def _pick_timezone(region: str) -> tuple[int, str, str]:
    region = (region or "").upper()
    iana_pool = _IANA_BY_REGION.get(region) or ("UTC",)
    return _timezone_parts(_rand_choice(iana_pool), region)



def choose_tls_impersonate(
    *,
    browser: str,
    chrome_major: int,
    platform_os: str = "Windows",
) -> str:
    """Map UA browser/version to a real curl_cffi impersonate target.

    Prefer nearest lower-or-equal Chrome major so JA3 stays consistent with
    advertised Chromium version. Edge sometimes uses edge101 for diversity.
    Always return a target known-supported by curl_cffi 0.15.
    """
    browser = (browser or "chrome").lower()
    major = int(chrome_major or 146)

    if browser == "firefox":
        lower = [m for m in _TLS_FIREFOX_AVAILABLE if m <= major]
        pick = lower[-1] if lower else _TLS_FIREFOX_AVAILABLE[0]
        return f"firefox{pick}"
    if browser == "edge":
        # edge impersonate set is sparse; mix edge101 with chrome TLS
        if platform_os == "Windows" and (major % 5 == 0):
            return "edge101"
    if browser == "safari":
        return "safari18_0" if major >= 140 else "safari17_0"

    if major in _TLS_CHROME_SPECIAL:
        return _TLS_CHROME_SPECIAL[major]

    lower = [m for m in _TLS_CHROME_AVAILABLE if m <= major]
    if lower:
        pick = lower[-1]
    else:
        pick = min(_TLS_CHROME_AVAILABLE, key=lambda m: abs(m - major))
    return f"chrome{pick}"


def choose_tls_client_identifier(*, browser: str, browser_major: int) -> str:
    """Map a browser UA to an installed tls-client-python identifier."""
    browser = str(browser or "chrome").lower()
    major = int(browser_major or 146)
    if browser == "firefox":
        lower = [m for m in _TLS_CLIENT_FIREFOX_AVAILABLE if m <= major]
        pick = lower[-1] if lower else _TLS_CLIENT_FIREFOX_AVAILABLE[0]
        # The installed transport exposes Firefox 146 as a PSK preset.
        return f"firefox_{pick}_PSK"
    lower = [m for m in _TLS_CLIENT_CHROME_AVAILABLE if m <= major]
    pick = lower[-1] if lower else _TLS_CLIENT_CHROME_AVAILABLE[0]
    return f"chrome_{pick}"



def random_person_name(region: str | None = None, language: str | None = None) -> tuple[str, str]:
    """Return (first_name, last_name) localized by region/language."""
    region_code = (region or "").strip().upper()
    lang = (language or "").strip()

    pool = _NAMES_BY_REGION.get(region_code)
    if not pool:
        low = lang.lower()
        for prefix, mapped_region in _LANG_PREFIX_TO_REGION:
            if low.startswith(prefix):
                pool = _NAMES_BY_REGION[mapped_region]
                break
        else:
            pool = _NAMES_EN

    first_pool, last_pool = pool
    return _rand_choice(first_pool), _rand_choice(last_pool)


def _build_profile(
    *,
    user_agent: str,
    sec_ch_ua: str,
    sec_ch_ua_platform: str,
    locale: str,
    language: str,
    tz_offset: int,
    tz_label: str,
    tz_id: str,
    platform_os: str,
    browser: str,
    chrome_major: int,
    chrome_full_version: str,
    region: str,
    hardware_name: str,
    hardware: dict[str, object],
    **extra: object,
) -> Profile:
    """Assemble a validated-shape Profile with hardware persona and TLS presets."""
    (
        resolution, cores, device_memory, max_touch_points,
        platform_version, architecture, webgl_vendor, webgl_renderer,
    ) = _hardware_values(hardware)
    return Profile(
        user_agent=user_agent,
        sec_ch_ua=sec_ch_ua,
        sec_ch_ua_platform=sec_ch_ua_platform,
        locale=locale,
        language=language,
        resolution=resolution,
        cores=cores,
        history_len=_rand_choice(_HISTORY_LENGTHS),
        timezone_offset_min=tz_offset,
        timezone_label=tz_label,
        platform_os=platform_os,
        browser=browser,
        chrome_major=chrome_major,
        chrome_full_version=chrome_full_version,
        device_memory=device_memory,
        max_touch_points=max_touch_points,
        region=region,
        timezone_id=tz_id,
        tls_impersonate=choose_tls_impersonate(
            browser=browser, chrome_major=chrome_major, platform_os=platform_os,
        ),
        tls_client_identifier=choose_tls_client_identifier(
            browser=browser, browser_major=chrome_major,
        ),
        platform_version=platform_version,
        architecture=architecture,
        hardware_profile=hardware_name,
        webgl_vendor=webgl_vendor,
        webgl_renderer=webgl_renderer,
        **extra,
    )


def random_profile(
    *,
    region: str | None = None,
    browser: str | None = None,
    platform_os: str | None = None,
    chrome_major: int | None = None,
    hardware_profile: str | None = None,
) -> Profile:
    """Generate a randomized browser fingerprint.

    Args:
        region: ISO country/region code (JP/US/TR...). Affects locale + timezone.
        browser: "chrome" | "edge" | None(default Chrome)
        platform_os: "Windows" | "macOS" | None(default Windows)
    """
    region_code = (region or "").strip().upper()
    requested_major = int(chrome_major or 0)
    major = (
        requested_major
        if 100 <= requested_major <= 999
        else _rand_choice(_REALISTIC_MAJORS)
    )

    # The bundled transport preset is desktop Chrome/Windows.  Explicit
    # overrides remain available for non-registration callers, but automatic
    # generation never mixes a macOS/Edge JS profile into Chrome TLS.
    os_name = platform_os if platform_os in {"Windows", "macOS"} else "Windows"
    browser_name = browser if browser in {"chrome", "edge"} else "chrome"

    user_agent, sec_ch_ua, ch_platform, full_ver, browser_name = _build_ua_and_ch(
        major, browser_name, os_name
    )
    locale, language = _pick_locale(region_code)
    tz_offset, tz_label, tz_id = _pick_timezone(region_code)
    hardware_name, hardware = _pick_hardware(os_name, hardware_profile)
    return _build_profile(
        user_agent=user_agent,
        sec_ch_ua=sec_ch_ua,
        sec_ch_ua_platform=ch_platform,
        locale=locale,
        language=language,
        tz_offset=tz_offset,
        tz_label=tz_label,
        tz_id=tz_id,
        platform_os=os_name,
        browser=browser_name,
        chrome_major=major,
        chrome_full_version=full_ver,
        region=region_code,
        hardware_name=hardware_name,
        hardware=hardware,
    )


def apply_region_fingerprint(profile: Profile, region: str | None) -> Profile:
    """Align locale/timezone to region while keeping UA/device stable within task."""
    region_code = (region or "").strip().upper()
    if not region_code:
        return profile
    # Idempotence matters: pipeline retries may call this helper several times
    # for the same provider region.  Re-rolling locale/timezone under the same
    # device id is a fingerprint drift.
    if profile.region == region_code and profile.locale and profile.timezone_id:
        return profile
    locale, language = _pick_locale(region_code)
    tz_offset, tz_label, tz_id = _pick_timezone(region_code)
    profile.locale = locale
    profile.language = language
    profile.timezone_offset_min = tz_offset
    profile.timezone_label = tz_label
    profile.timezone_id = tz_id
    profile.region = region_code
    return profile


def apply_proxy_timezone(
    profile: Profile,
    proxy: str | None,
    *,
    geo_country: str | None = None,
    geo_timezone: str | None = None,
) -> Profile:
    """Mutate profile locale/timezone from proxy region or geo country.

    Priority:
      1) observed exit-IP country/timezone
      2) provider region in proxy URL (region-JP / country-US)
    """
    region = (geo_country or "").strip().upper() or proxy_region_code(proxy)
    if not region:
        return profile
    apply_region_fingerprint(profile, region)
    timezone_id = str(geo_timezone or "").strip()
    if timezone_id and profile.timezone_id != timezone_id:
        offset, label, timezone_id = _timezone_parts(timezone_id, region)
        profile.timezone_offset_min = offset
        profile.timezone_label = label
        profile.timezone_id = timezone_id
    return profile


def edge_windows_profile(major: int = 146, *, region: str | None = None) -> Profile:
    """Profile matching local successful Edge/Windows packet capture style."""
    region_code = (region or "").strip().upper()
    eff_region = region_code or "US"
    locale, language = _pick_locale(eff_region)
    tz_offset, tz_label, tz_id = _pick_timezone(eff_region)
    hardware_name, hardware = _pick_hardware("Windows")
    return _build_profile(
        user_agent=(
            f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            f"AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{major}.0.0.0 Safari/537.36 Edg/{major}.0.0.0"
        ),
        sec_ch_ua=(
            f'"Not;A=Brand";v="8", "Chromium";v="{major}", '
            f'"Microsoft Edge";v="{major}"'
        ),
        sec_ch_ua_platform='"Windows"',
        locale=locale,
        language=language,
        tz_offset=tz_offset,
        tz_label=tz_label,
        tz_id=tz_id,
        platform_os="Windows",
        browser="edge",
        chrome_major=major,
        chrome_full_version=_chrome_full_version(major),
        region=region_code,
        hardware_name=hardware_name,
        hardware=hardware,
    )


def chrome_windows_profile(major: int | None = None, *, region: str | None = None) -> Profile:
    """Chrome/Windows profile using one exact bundled TLS preset per account."""
    return random_profile(
        region=region,
        browser="chrome",
        platform_os="Windows",
        chrome_major=major,
    )


def profile_from_user_agent(
    user_agent: str,
    *,
    region: str | None = None,
    hardware_profile: str | None = None,
    audio_seed: str | None = None,
) -> Profile:
    """Create a complete runtime profile from an observed browser UA."""
    ua = str(user_agent or "").strip()
    # Chromium's headless launcher may expose this token even when every other
    # runtime field is browser-shaped.  A context UA must use the regular token.
    ua = re.sub(r"\bHeadlessChrome/", "Chrome/", ua, flags=re.I)
    firefox = re.search(r"Firefox/(\d+)(?:\.([\d.]+))?", ua, flags=re.I)
    if firefox:
        profile = firefox_windows_profile(
            int(firefox.group(1)),
            region=region,
            hardware_profile=hardware_profile,
            audio_seed=audio_seed,
        )
        profile.user_agent = ua
        full_match = re.search(r"Firefox/([\d.]+)", ua, flags=re.I)
        if full_match:
            profile.chrome_full_version = full_match.group(1)
        seed = profile.audio_seed or secrets.token_hex(4).upper()
        profile.device_name, profile.mac_address = _device_identity(
            profile.platform_os, seed
        )
        return profile

    chrome = re.search(r"(?:Chrome|Chromium)/(\d+)(?:\.([\d.]+))?", ua, flags=re.I)
    edge = re.search(r"Edg/(\d+)(?:\.([\d.]+))?", ua, flags=re.I)
    if chrome:
        major = int(chrome.group(1))
        platform_os = "macOS" if "Macintosh" in ua else "Windows"
        browser = "edge" if edge else "chrome"
        profile = random_profile(
            region=region,
            browser=browser,
            platform_os=platform_os,
            chrome_major=major,
            hardware_profile=hardware_profile,
        )
        profile.user_agent = ua
        full_match = re.search(r"(?:Chrome|Chromium)/([\d.]+)", ua, flags=re.I)
        if full_match:
            profile.chrome_full_version = full_match.group(1)
        seed = (
            str(audio_seed or "").strip().upper() or secrets.token_hex(4).upper()
        )
        profile.audio_seed = seed
        profile.audio_mode = "noise"
        profile.media_devices_mode = "noise"
        profile.media_devices_seed = _derived_seed(seed, "media")
        profile.client_rects_mode = "noise"
        profile.client_rects_seed = _derived_seed(seed, "rects")
        profile.speech_voices_mode = "noise"
        profile.speech_voices_seed = _derived_seed(seed, "voices")
        profile.webgpu_mode = "webgl"
        profile.port_scan_protection = True
        profile.device_name, profile.mac_address = _device_identity(
            profile.platform_os, seed
        )
        return profile
    raise ValueError("unsupported browser user agent")


def firefox_windows_profile(
    major: int = 150,
    *,
    region: str | None = None,
    hardware_profile: str | None = None,
    audio_seed: str | None = None,
) -> Profile:
    """Build a Firefox/Windows profile without Chromium-only Client Hints.

    The default ``win_gtx1660`` persona mirrors the supplied 20-core/8-GB/GTX
    1660-style browser profile.  Device name and MAC address are intentionally
    absent: ordinary web content cannot read either value.
    """
    major = max(100, int(major or 150))
    region_code = (region or "").strip().upper()
    locale, language = _pick_locale(region_code)
    tz_offset, tz_label, tz_id = _pick_timezone(region_code)
    hardware_name, hardware = _pick_hardware(
        "Windows", hardware_profile or "win_gtx1660"
    )
    seed = str(audio_seed or "").strip().upper() or secrets.token_hex(4).upper()
    device_name, mac_address = _device_identity("Windows", seed)
    full = f"{major}.0"
    return _build_profile(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; "
            f"rv:{full}) Gecko/20100101 Firefox/{full}"
        ),
        sec_ch_ua="",
        sec_ch_ua_platform="",
        locale=locale,
        language=language,
        tz_offset=tz_offset,
        tz_label=tz_label,
        tz_id=tz_id,
        platform_os="Windows",
        browser="firefox",
        chrome_major=major,
        chrome_full_version=full,
        region=region_code,
        hardware_name=hardware_name,
        hardware=hardware,
        webrtc_mode="disabled",
        geolocation_mode="ask",
        canvas_mode="real",
        webgl_mode="real",
        audio_mode="noise",
        audio_seed=seed,
        device_name=device_name,
        mac_address=mac_address,
        hardware_acceleration="default",
    )


def _full_version_list(profile: Profile) -> str:
    major = str(profile.browser_major)
    full = profile.browser_full_version
    return re.sub(
        rf'v="{re.escape(major)}"',
        f'v="{full}"',
        profile.sec_ch_ua,
    )


def profile_headers(profile: Profile, *, high_entropy: bool = False) -> dict[str, str]:
    """Build UA headers while omitting browser-incompatible fields."""
    headers = {
        "user-agent": profile.user_agent,
        "accept-language": profile.locale,
    }
    if profile.sec_ch_ua:
        headers.update(
            {
                "sec-ch-ua": profile.sec_ch_ua,
                "sec-ch-ua-mobile": "?1" if profile.mobile else "?0",
                "sec-ch-ua-platform": profile.sec_ch_ua_platform,
            }
        )
        if high_entropy:
            headers.update(
                {
                    "sec-ch-ua-arch": f'"{profile.architecture}"',
                    "sec-ch-ua-bitness": f'"{profile.bitness}"',
                    "sec-ch-ua-model": '""',
                    "sec-ch-ua-full-version": f'"{profile.browser_full_version}"',
                    "sec-ch-ua-full-version-list": _full_version_list(profile),
                    "sec-ch-ua-platform-version": f'"{profile.platform_version}"',
                }
            )
    return headers


@dataclass(frozen=True, slots=True)
class ProfileValidation:
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.errors


def validate_profile(profile: Profile) -> ProfileValidation:
    """Detect UA/Client-Hint/TLS/hardware contradictions before launch."""
    errors: list[str] = []
    warnings: list[str] = []
    browser = profile.browser.lower()
    major = profile.browser_major

    if browser == "firefox":
        if f"Firefox/{major}." not in profile.user_agent:
            errors.append("Firefox UA major does not match browser_major")
        if profile.sec_ch_ua or profile.sec_ch_ua_platform:
            errors.append("Firefox profile must not emit Chromium sec-ch-ua headers")
        if not profile.tls_impersonate.startswith("firefox"):
            errors.append("Firefox UA is paired with a non-Firefox curl TLS preset")
        if not profile.tls_client_identifier.startswith("firefox_"):
            errors.append("Firefox UA is paired with a non-Firefox tls-client preset")
    elif browser in {"chrome", "edge"}:
        if f"Chrome/{major}." not in profile.user_agent:
            errors.append("Chromium UA major does not match browser_major")
        if f'"Chromium";v="{major}"' not in profile.sec_ch_ua:
            errors.append("Chromium sec-ch-ua major does not match browser_major")
        expected_platform = f'"{profile.platform_os}"'
        if profile.sec_ch_ua_platform != expected_platform:
            errors.append("sec-ch-ua-platform does not match platform_os")
        if not profile.browser_full_version.startswith(f"{major}."):
            errors.append("Chromium full version does not match browser_major")

    if not re.fullmatch(r"[1-9]\d{2,4}x[1-9]\d{2,4}", profile.resolution):
        errors.append("resolution must be WIDTHxHEIGHT")
    if profile.cores <= 0 or profile.device_memory <= 0:
        errors.append("hardware concurrency and memory must be positive")
    persona = _HARDWARE_PERSONAS.get(profile.hardware_profile)
    if persona is None:
        errors.append("unknown hardware persona")
    elif persona["platform"] != profile.platform_os:
        errors.append("hardware persona platform does not match UA platform")
    if persona:
        if profile.resolution not in persona["resolutions"]:
            errors.append("resolution does not belong to hardware persona")
        if profile.cores not in persona["cores"]:
            errors.append("core count does not belong to hardware persona")
        if profile.device_memory not in persona["memory"]:
            errors.append("memory does not belong to hardware persona")
        if profile.max_touch_points not in persona["touch"]:
            errors.append("touch points do not belong to hardware persona")
        if profile.platform_version not in persona["platform_versions"]:
            errors.append("platform version does not belong to hardware persona")
        if profile.architecture != persona["architecture"]:
            errors.append("architecture does not belong to hardware persona")
        if (profile.webgl_vendor, profile.webgl_renderer) not in persona["webgl"]:
            errors.append("WebGL renderer does not belong to hardware persona")

    region = profile.region.upper()
    allowed_locales = _LOCALES_BY_REGION.get(region)
    if allowed_locales and (profile.locale, profile.language) not in allowed_locales:
        errors.append("locale/language pair does not match region")
    allowed_timezones = _IANA_BY_REGION.get(region)
    if allowed_timezones:
        extra_timezones = _EXTRA_VALID_IANA_BY_REGION.get(region, ())
        if profile.timezone_id not in allowed_timezones and profile.timezone_id not in extra_timezones:
            errors.append("timezone does not match region")
    expected_tls = choose_tls_impersonate(
        browser=profile.browser,
        chrome_major=profile.browser_major,
        platform_os=profile.platform_os,
    )
    if profile.tls_impersonate != expected_tls:
        errors.append("curl TLS preset does not match the supported browser mapping")

    tls_match = re.search(r"(\d+)", profile.tls_impersonate)
    if tls_match and abs(int(tls_match.group(1)) - major) > 0:
        warnings.append(
            f"curl TLS preset {profile.tls_impersonate} is a nearest-version fallback "
            f"for {browser}/{major}"
        )
    return ProfileValidation(tuple(errors), tuple(warnings))


FINGERPRINT_PROFILE_SCHEMA_VERSION = 2


def profile_to_json(profile: Profile) -> str:
    """Serialize a complete, versioned account fingerprint snapshot."""
    payload = {
        "version": FINGERPRINT_PROFILE_SCHEMA_VERSION,
        "profile": asdict(profile),
    }
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def profile_from_json(value: object) -> Profile | None:
    """Restore and validate a stored fingerprint snapshot.

    Unknown future fields are ignored so additive schema changes remain
    backward compatible. Invalid or truncated snapshots raise ``ValueError``
    and callers can generate a new legacy-account companion profile.
    """
    if value in (None, "", b""):
        return None
    try:
        payload = json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid fingerprint profile JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("fingerprint profile snapshot must be an object")
    raw = payload.get("profile", payload)
    if not isinstance(raw, dict):
        raise ValueError("fingerprint profile payload must be an object")
    allowed = {item.name for item in fields(Profile)}
    kwargs = {key: raw[key] for key in allowed if key in raw}
    try:
        profile = Profile(**kwargs)
    except (TypeError, ValueError) as exc:
        raise ValueError("fingerprint profile fields are incomplete") from exc
    validation = validate_profile(profile)
    if not validation.valid:
        raise ValueError(
            "stored fingerprint profile mismatch: " + "; ".join(validation.errors)
        )
    return profile


def profile_supports_protocol_transport(profile: Profile) -> bool:
    """Return whether the stored UA has an exact installed TLS persona."""
    identifier = str(profile.tls_client_identifier or "").lower()
    browser = str(profile.browser or "").lower()
    if browser == "chrome":
        expected = "chrome_"
    elif browser == "firefox":
        expected = "firefox_"
    else:
        return False
    match = re.search(r"(\d+)", identifier)
    return bool(
        identifier.startswith(expected)
        and match
        and int(match.group(1)) == int(profile.browser_major)
    )


def profile_summary(profile: Profile) -> str:
    """Short one-line fingerprint for logs."""
    tls = (
        getattr(profile, "tls_client_identifier", "")
        or getattr(profile, "tls_impersonate", "")
        or ""
    )
    return (
        f"{profile.browser}/{profile.chrome_full_version} {profile.platform_os} · "
        f"{profile.language} · tz={profile.timezone_offset_min}({profile.timezone_label}) · "
        f"{profile.resolution} · {profile.cores}C/{profile.device_memory:g}GB · "
        f"hist={profile.history_len} · touch={profile.max_touch_points} · "
        f"hw={profile.hardware_profile}"
        + (f" · tls={tls}" if tls else "")
        + (f" · region={profile.region}" if profile.region else "")
    )
