"""Static device, browser, locale, timezone, TLS, and regional name tables for register_profile."""

from __future__ import annotations

# Pick one exact bundled TLS/HTTP2 preset per account and keep it sticky for
# that account's complete registration/OAuth transaction.
# Protocol registration must advertise the exact browser major implemented by
# both installed TLS stacks.  Hardware/locale/persona diversity stays broad;
# inventing Chrome 148/150 above a chrome_146 handshake is not diversity, it is
# a cross-layer contradiction.
_REALISTIC_MAJORS: tuple[int, ...] = (145, 146)
_WINDOWS_UA_PLATFORM = "Windows NT 10.0; Win64; x64"
_MAC_UA_PLATFORMS: tuple[str, ...] = (
    "Macintosh; Intel Mac OS X 10_15_7",
    "Macintosh; Intel Mac OS X 13_6_7",
    "Macintosh; Intel Mac OS X 14_5",
)

# Accept-Language, navigator.language
_LOCALES_GENERIC: tuple[tuple[str, str], ...] = (
    ("en-US,en;q=0.9", "en-US"),
    ("en-GB,en;q=0.9", "en-GB"),
    ("en-US,en;q=0.9,zh-CN;q=0.8", "en-US"),
)

_LOCALES_BY_REGION: dict[str, tuple[tuple[str, str], ...]] = {
    "US": (("en-US,en;q=0.9", "en-US"), ("en-US,en;q=0.9,es;q=0.7", "en-US")),
    "CA": (("en-CA,en;q=0.9", "en-CA"), ("en-US,en;q=0.9", "en-US")),
    "GB": (("en-GB,en;q=0.9", "en-GB"), ("en-GB,en;q=0.9,en-US;q=0.8", "en-GB")),
    "UK": (("en-GB,en;q=0.9", "en-GB"),),
    "IE": (("en-IE,en;q=0.9", "en-IE"), ("en-GB,en;q=0.9", "en-GB")),
    "AU": (("en-AU,en;q=0.9", "en-AU"), ("en-US,en;q=0.9", "en-US")),
    "NZ": (("en-NZ,en;q=0.9", "en-NZ"), ("en-AU,en;q=0.9", "en-AU")),
    "DE": (("de-DE,de;q=0.9,en;q=0.8", "de-DE"), ("en-US,en;q=0.9", "en-US")),
    "FR": (("fr-FR,fr;q=0.9,en;q=0.8", "fr-FR"), ("en-US,en;q=0.9", "en-US")),
    "NL": (("nl-NL,nl;q=0.9,en;q=0.8", "nl-NL"), ("en-US,en;q=0.9", "en-US")),
    "IT": (("it-IT,it;q=0.9,en;q=0.8", "it-IT"), ("en-US,en;q=0.9", "en-US")),
    "ES": (("es-ES,es;q=0.9,en;q=0.8", "es-ES"), ("en-US,en;q=0.9", "en-US")),
    "PT": (("pt-PT,pt;q=0.9,en;q=0.8", "pt-PT"), ("en-US,en;q=0.9", "en-US")),
    "BR": (("pt-BR,pt;q=0.9,en;q=0.8", "pt-BR"), ("en-US,en;q=0.9", "en-US")),
    "JP": (("ja-JP,ja;q=0.9,en-US;q=0.8,en;q=0.7", "ja-JP"),),
    "KR": (("ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7", "ko-KR"),),
    "SG": (("en-SG,en;q=0.9", "en-SG"), ("en-US,en;q=0.9,zh-CN;q=0.7", "en-US")),
    "HK": (("zh-HK,zh;q=0.9,en;q=0.8", "zh-HK"), ("en-HK,en;q=0.9", "en-HK")),
    "TW": (("zh-TW,zh;q=0.9,en;q=0.8", "zh-TW"), ("en-US,en;q=0.9", "en-US")),
    "MY": (("en-MY,en;q=0.9", "en-MY"), ("ms-MY,ms;q=0.9,en;q=0.8", "ms-MY")),
    "PH": (("en-PH,en;q=0.9", "en-PH"), ("en-US,en;q=0.9", "en-US")),
    "TH": (("th-TH,th;q=0.9,en;q=0.8", "th-TH"), ("en-US,en;q=0.9", "en-US")),
    "VN": (("vi-VN,vi;q=0.9,en;q=0.8", "vi-VN"), ("en-US,en;q=0.9", "en-US")),
    "ID": (("id-ID,id;q=0.9,en;q=0.8", "id-ID"), ("en-US,en;q=0.9", "en-US")),
    "IN": (("en-IN,en;q=0.9", "en-IN"), ("hi-IN,hi;q=0.9,en;q=0.8", "hi-IN")),
    "TR": (("tr-TR,tr;q=0.9,en;q=0.8", "tr-TR"), ("en-US,en;q=0.9", "en-US")),
    "AE": (("ar-AE,ar;q=0.9,en;q=0.8", "ar-AE"), ("en-US,en;q=0.9", "en-US")),
    "SA": (("ar-SA,ar;q=0.9,en;q=0.8", "ar-SA"), ("en-US,en;q=0.9", "en-US")),
    "MX": (("es-MX,es;q=0.9,en;q=0.8", "es-MX"), ("en-US,en;q=0.9", "en-US")),
    "AR": (("es-AR,es;q=0.9,en;q=0.8", "es-AR"), ("en-US,en;q=0.9", "en-US")),
    "CL": (("es-CL,es;q=0.9,en;q=0.8", "es-CL"), ("en-US,en;q=0.9", "en-US")),
    "CO": (("es-CO,es;q=0.9,en;q=0.8", "es-CO"), ("en-US,en;q=0.9", "en-US")),
}

_HISTORY_LENGTHS: tuple[int, ...] = (2, 3, 4, 5, 6, 7, 8, 10)

# Hardware values are sampled as a persona instead of independently.  This
# avoids impossible/rare joins such as a 1366x768 desktop, 32 GB RAM, 4 cores
# and ten touch points.  Consumers may pin a persona for a sticky account.
_HARDWARE_PERSONAS: dict[str, dict[str, object]] = {
    "win_mainstream": {
        "weight": 14,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1536x864", "1600x900", "1366x768"),
        "cores": (8, 12, 16),
        "memory": (8.0, 16.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0", "15.0.0", "19.0.0"),
        "webgl": (
            (
                "Google Inc. (Intel)",
                "ANGLE (Intel, Intel(R) UHD Graphics 630, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
            (
                "Google Inc. (NVIDIA)",
                "ANGLE (NVIDIA, NVIDIA GeForce GTX 1650, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
        ),
    },
    "win_gaming": {
        "weight": 8,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440", "3440x1440"),
        "cores": (12, 16, 20, 24),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": (
            (
                "Google Inc. (NVIDIA)",
                "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
            (
                "Google Inc. (NVIDIA)",
                "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
            (
                "Google Inc. (AMD)",
                "ANGLE (AMD, AMD Radeon RX 6600 XT, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
        ),
    },
    "win_gtx1660": {
        "weight": 1,
        "platform": "Windows",
        "resolutions": ("1920x1080",),
        "cores": (20,),
        "memory": (8.0,),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0",),
        "webgl": (
            (
                "Google Inc. (NVIDIA)",
                "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
        ),
    },
    "win_touch_laptop": {
        "weight": 3,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1536x864", "1280x800"),
        "cores": (8, 12, 16),
        "memory": (8.0, 16.0),
        "touch": (10,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": (
            (
                "Google Inc. (Intel)",
                "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics, Direct3D11 vs_5_0 ps_5_0, D3D11)",
            ),
        ),
    },
    "mac_intel": {
        "weight": 5,
        "platform": "macOS",
        "resolutions": ("1440x900", "1680x1050", "2560x1600"),
        "cores": (8, 12),
        "memory": (8.0, 16.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("13.6.0", "14.5.0"),
        "webgl": (
            (
                "Google Inc. (Intel Inc.)",
                "ANGLE (Intel Inc., Intel(R) Iris(TM) Plus Graphics, OpenGL 4.1)",
            ),
        ),
    },
    "win_office_uhd630": {
        "weight": 10,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1600x900", "1366x768"),
        "cores": (4, 8),
        "memory": (8.0, 16.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) UHD Graphics 630, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_office_vega8": {
        "weight": 7,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1600x900", "1366x768"),
        "cores": (8, 12),
        "memory": (8.0, 16.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon(TM) Vega 8 Graphics, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_laptop_iris_xe": {
        "weight": 12,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1920x1200", "1536x864", "1366x768"),
        "cores": (8, 12, 16),
        "memory": (8.0, 16.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_laptop_amd_780m": {
        "weight": 6,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1920x1200", "2560x1600"),
        "cores": (12, 16),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon 780M Graphics, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rtx2060": {
        "weight": 4,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440"),
        "cores": (12, 16),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce RTX 2060, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rtx3060": {
        "weight": 8,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440"),
        "cores": (12, 16, 20),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rtx3070": {
        "weight": 4,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440", "3440x1440"),
        "cores": (16, 20, 24),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce RTX 3070, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rtx4060": {
        "weight": 7,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440"),
        "cores": (16, 20, 24),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce RTX 4060, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rtx4070": {
        "weight": 3,
        "platform": "Windows",
        "resolutions": ("2560x1440", "3440x1440", "3840x2160"),
        "cores": (20, 24, 32),
        "memory": (32.0, 64.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("19.0.0",),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce RTX 4070, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rx6600": {
        "weight": 5,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440"),
        "cores": (12, 16),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon RX 6600 XT, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_gaming_rx6700xt": {
        "weight": 3,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440", "3440x1440"),
        "cores": (16, 20, 24),
        "memory": (16.0, 32.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon RX 6700 XT, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_workstation_a2000": {
        "weight": 1,
        "platform": "Windows",
        "resolutions": ("1920x1080", "2560x1440", "3840x2160"),
        "cores": (16, 24, 32),
        "memory": (32.0, 64.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA RTX A2000, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_workstation_a4000": {
        "weight": 1,
        "platform": "Windows",
        "resolutions": ("2560x1440", "3840x2160"),
        "cores": (24, 32, 64),
        "memory": (32.0, 64.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("19.0.0",),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA RTX A4000, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_low_power_uhd620": {
        "weight": 7,
        "platform": "Windows",
        "resolutions": ("1366x768", "1536x864", "1920x1080"),
        "cores": (4, 8),
        "memory": (4.0, 8.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) UHD Graphics 620, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_ultrawide_rtx3080": {
        "weight": 1,
        "platform": "Windows",
        "resolutions": ("3440x1440", "3840x1600"),
        "cores": (20, 24, 32),
        "memory": (32.0, 64.0),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce RTX 3080, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "win_touch_iris_xe": {
        "weight": 4,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1920x1200", "2256x1504"),
        "cores": (8, 12, 16),
        "memory": (8.0, 16.0),
        "touch": (10,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics, Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
    "mac_m1": {
        "weight": 8,
        "platform": "macOS",
        "resolutions": ("1440x900", "1680x1050", "2560x1600"),
        "cores": (8,),
        "memory": (8.0, 16.0),
        "touch": (0,),
        "architecture": "arm",
        "platform_versions": ("13.6.0", "14.5.0"),
        "webgl": ((
            "Google Inc. (Apple)",
            "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)",
        ),),
    },
    "mac_m2": {
        "weight": 7,
        "platform": "macOS",
        "resolutions": ("1470x956", "1710x1112", "2560x1664", "3024x1964"),
        "cores": (8, 10, 12),
        "memory": (8.0, 16.0, 24.0),
        "touch": (0,),
        "architecture": "arm",
        "platform_versions": ("13.6.0", "14.5.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (Apple)",
            "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)",
        ),),
    },
    "mac_m3": {
        "weight": 5,
        "platform": "macOS",
        "resolutions": ("1470x956", "1710x1112", "2560x1664", "3024x1964"),
        "cores": (8, 10, 12),
        "memory": (8.0, 16.0, 24.0, 36.0),
        "touch": (0,),
        "architecture": "arm",
        "platform_versions": ("14.5.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (Apple)",
            "ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)",
        ),),
    },
    "mac_m4": {
        "weight": 3,
        "platform": "macOS",
        "resolutions": ("1470x956", "1710x1112", "2560x1664", "3024x1964"),
        "cores": (10, 12, 14),
        "memory": (16.0, 24.0, 32.0),
        "touch": (0,),
        "architecture": "arm",
        "platform_versions": ("15.0.0",),
        "webgl": ((
            "Google Inc. (Apple)",
            "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)",
        ),),
    },
    "mac_intel_iris_pro": {
        "weight": 2,
        "platform": "macOS",
        "resolutions": ("1920x1080", "2560x1440", "2560x1600"),
        "cores": (16,),
        "memory": (8.0,),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("13.6.0", "14.5.0"),
        "webgl": ((
            "Google Inc. (Intel Inc.)",
            "ANGLE (Intel, ANGLE Metal Renderer: Intel Iris Pro OpenGL Engine, Unspecified Version)",
        ),),
    },
    "win_amd_radeon_164e": {
        "weight": 2,
        "platform": "Windows",
        "resolutions": ("1920x1080", "1920x1200", "2560x1440"),
        "cores": (20,),
        "memory": (8.0,),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("15.0.0", "19.0.0"),
        "webgl": ((
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon(TM) Graphics (0x0000164E) Direct3D11 vs_5_0 ps_5_0, D3D11-27.20.11028.10001)",
        ),),
    },
    "win_amd_760g": {
        "weight": 1,
        "platform": "Windows",
        "resolutions": ("1366x768", "1600x900", "1920x1080"),
        "cores": (20,),
        "memory": (8.0,),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0",),
        "webgl": ((
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD 760G (Microsoft Corporation WDDM 1.1) (0x00001636) Direct3D9Ex vs_3_0 ps_3_0, D3D9Ex)",
        ),),
    },
    "win_intel_uhd600": {
        "weight": 2,
        "platform": "Windows",
        "resolutions": ("1366x768", "1600x900", "1920x1080"),
        "cores": (20,),
        "memory": (8.0,),
        "touch": (0,),
        "architecture": "x86",
        "platform_versions": ("10.0.0", "15.0.0"),
        "webgl": ((
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) UHD Graphics 600 (0x00003185) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),),
    },
}

# (offset_min, label) — multiple options per region to avoid fixed fingerprint
_TIMEZONES_BY_REGION: dict[str, tuple[tuple[int, str], ...]] = {
    "JP": ((540, "日本标准时间"),),
    "KR": ((540, "韩国标准时间"),),
    "SG": ((480, "新加坡标准时间"),),
    "HK": ((480, "香港标准时间"),),
    "TW": ((480, "台北标准时间"),),
    "MY": ((480, "马来西亚时间"),),
    "PH": ((480, "菲律宾标准时间"),),
    "CN": ((480, "中国标准时间"),),
    "TH": ((420, "印度支那时间"),),
    "VN": ((420, "印度支那时间"),),
    "ID": ((420, "印度尼西亚西部时间"), (480, "印度尼西亚中部时间"), (540, "印度尼西亚东部时间")),
    "IN": ((330, "印度标准时间"),),
    "AE": ((240, "海湾标准时间"),),
    "SA": ((180, "阿拉伯标准时间"),),
    "TR": ((180, "土耳其时间"),),
    "US": (
        (-480, "太平洋标准时间"),
        (-420, "太平洋夏令时间"),
        (-420, "山地标准时间"),
        (-360, "山地夏令时间"),
        (-360, "中部标准时间"),
        (-300, "中部夏令时间"),
        (-300, "东部标准时间"),
        (-240, "东部夏令时间"),
    ),
    "CA": (
        (-480, "太平洋标准时间"),
        (-420, "太平洋夏令时间"),
        (-300, "东部标准时间"),
        (-240, "东部夏令时间"),
    ),
    "GB": ((0, "格林尼治标准时间"), (60, "英国夏令时间")),
    "UK": ((0, "格林尼治标准时间"), (60, "英国夏令时间")),
    "IE": ((0, "格林尼治标准时间"), (60, "爱尔兰夏令时间")),
    "DE": ((60, "中欧标准时间"), (120, "中欧夏令时间")),
    "FR": ((60, "中欧标准时间"), (120, "中欧夏令时间")),
    "NL": ((60, "中欧标准时间"), (120, "中欧夏令时间")),
    "IT": ((60, "中欧标准时间"), (120, "中欧夏令时间")),
    "ES": ((60, "中欧标准时间"), (120, "中欧夏令时间")),
    "PT": ((0, "西欧标准时间"), (60, "西欧夏令时间")),
    "AU": ((600, "澳大利亚东部标准时间"), (660, "澳大利亚东部夏令时间"), (570, "澳大利亚中部标准时间")),
    "NZ": ((720, "新西兰标准时间"), (780, "新西兰夏令时间")),
    "BR": ((-180, "巴西利亚时间"), (-120, "亚马逊时间")),
    "MX": ((-360, "中部标准时间"), (-300, "中部夏令时间"), (-420, "太平洋标准时间")),
    "AR": ((-180, "阿根廷时间"),),
    "CL": ((-240, "智利标准时间"), (-180, "智利夏令时间")),
    "CO": ((-300, "哥伦比亚时间"),),
}

# default fallback pool
_TIMEZONES_DEFAULT: tuple[tuple[int, str], ...] = (
    (540, "日本标准时间"),
    (480, "中国标准时间"),
    (-300, "东部标准时间"),
    (60, "中欧夏令时间"),
    (0, "格林尼治标准时间"),
)

# IANA names for logging / optional consumers
_IANA_BY_REGION: dict[str, tuple[str, ...]] = {
    "JP": ("Asia/Tokyo",),
    "KR": ("Asia/Seoul",),
    "SG": ("Asia/Singapore",),
    "HK": ("Asia/Hong_Kong",),
    "TW": ("Asia/Taipei",),
    "MY": ("Asia/Kuala_Lumpur",),
    "PH": ("Asia/Manila",),
    "CN": ("Asia/Shanghai",),
    "TH": ("Asia/Bangkok",),
    "VN": ("Asia/Ho_Chi_Minh",),
    "ID": ("Asia/Jakarta", "Asia/Makassar", "Asia/Jayapura"),
    "IN": ("Asia/Kolkata",),
    "AE": ("Asia/Dubai",),
    "SA": ("Asia/Riyadh",),
    "TR": ("Europe/Istanbul",),
    "US": ("America/Los_Angeles", "America/Denver", "America/Chicago", "America/New_York"),
    "CA": ("America/Vancouver", "America/Toronto"),
    "GB": ("Europe/London",),
    "UK": ("Europe/London",),
    "IE": ("Europe/Dublin",),
    "DE": ("Europe/Berlin",),
    "FR": ("Europe/Paris",),
    "NL": ("Europe/Amsterdam",),
    "IT": ("Europe/Rome",),
    "ES": ("Europe/Madrid",),
    "PT": ("Europe/Lisbon",),
    "AU": ("Australia/Sydney", "Australia/Melbourne", "Australia/Adelaide"),
    "NZ": ("Pacific/Auckland",),
    "BR": ("America/Sao_Paulo",),
    "MX": ("America/Mexico_City", "America/Tijuana"),
    "AR": ("America/Argentina/Buenos_Aires",),
    "CL": ("America/Santiago",),
    "CO": ("America/Bogota",),
}


# Additional valid regional IANA zones accepted by validate_profile (e.g. from US state GeoIP)
# without altering random_profile()'s primary _IANA_BY_REGION sampling distribution.
_EXTRA_VALID_IANA_BY_REGION: dict[str, tuple[str, ...]] = {
    "US": (
        "America/Phoenix",
        "America/Anchorage",
        "Pacific/Honolulu",
        "America/Detroit",
        "America/Indiana/Indianapolis",
        "America/Boise",
        "America/Juneau",
        "America/Nome",
        "America/Kentucky/Louisville",
        "America/North_Dakota/Center",
        "America/Menominee",
    ),
    "CA": (
        "America/Edmonton",
        "America/Winnipeg",
        "America/Halifax",
        "America/St_Johns",
        "America/Regina",
        "America/Montreal",
    ),
    "AU": (
        "Australia/Brisbane",
        "Australia/Perth",
        "Australia/Darwin",
        "Australia/Hobart",
    ),
    "MX": (
        "America/Monterrey",
        "America/Cancun",
        "America/Hermosillo",
    ),
}


_CHROME_BRANCH_BASES: dict[int, int] = {
    144: 7559,
    145: 7632,
    146: 7680,
    148: 7778,
    149: 7827,
    150: 7871,
}

# curl_cffi 0.15 request-time-supported desktop Chrome targets.
# Session construction is lazy, so unsupported values can appear valid until
# the first request. chrome144 is deliberately absent: the bundled transport
# raises "Impersonating chrome144 is not supported" at request time.
_TLS_CHROME_AVAILABLE: tuple[int, ...] = (120, 123, 124, 131, 136, 142, 145, 146)
_TLS_CHROME_SPECIAL: dict[int, str] = {
    # package uses chrome133a, not chrome133
    133: "chrome133a",
}
_TLS_FIREFOX_AVAILABLE: tuple[int, ...] = (133, 135, 144, 147)
_TLS_CLIENT_CHROME_AVAILABLE: tuple[int, ...] = (144, 146)
_TLS_CLIENT_FIREFOX_AVAILABLE: tuple[int, ...] = (146,)


# Region-localized given/family names for create_account payloads.
_NAMES_EN: tuple[tuple[str, ...], tuple[str, ...]] = (
    (
        "James", "John", "Robert", "Michael", "William", "David", "Richard", "Joseph",
        "Thomas", "Charles", "Daniel", "Matthew", "Anthony", "Mark", "Steven", "Paul",
        "Andrew", "Joshua", "Kevin", "Brian", "Emily", "Jessica", "Ashley", "Sarah",
        "Amanda", "Melissa", "Nicole", "Michelle", "Kimberly", "Amy", "Angela", "Stephanie",
        "Rebecca", "Laura", "Samantha", "Rachel", "Lauren", "Hannah", "Olivia", "Emma",
    ),
    (
        "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis",
        "Rodriguez", "Martinez", "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson",
        "Thomas", "Taylor", "Moore", "Jackson", "Martin", "Lee", "Perez", "Thompson",
        "White", "Harris", "Sanchez", "Clark", "Ramirez", "Lewis", "Robinson", "Walker",
        "Young", "Allen", "King", "Wright", "Scott", "Torres", "Nguyen", "Hill", "Flores",
    ),
)

_NAMES_BY_REGION: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "US": _NAMES_EN,
    "CA": _NAMES_EN,
    "GB": (
        (
            "Oliver", "George", "Harry", "Jack", "Jacob", "Noah", "Charlie", "Thomas",
            "Oscar", "William", "James", "Amelia", "Olivia", "Isla", "Ava", "Emily",
            "Sophia", "Grace", "Mia", "Poppy", "Lily", "Ella",
        ),
        (
            "Smith", "Jones", "Taylor", "Brown", "Williams", "Wilson", "Johnson", "Davies",
            "Patel", "Wright", "Evans", "Thomas", "Roberts", "Walker", "Thompson", "White",
            "Hughes", "Edwards", "Green", "Hall", "Clarke", "Harris",
        ),
    ),
    "AU": _NAMES_EN,
    "NZ": _NAMES_EN,
    "DE": (
        (
            "Lukas", "Leon", "Luca", "Felix", "Maximilian", "Paul", "Elias", "Jonas",
            "Noah", "Ben", "Mia", "Emma", "Hannah", "Sophia", "Emilia", "Lina", "Marie",
            "Anna", "Lea", "Lena", "Clara", "Laura",
        ),
        (
            "Muller", "Schmidt", "Schneider", "Fischer", "Weber", "Meyer", "Wagner",
            "Becker", "Schulz", "Hoffmann", "Schafer", "Koch", "Bauer", "Richter",
            "Klein", "Wolf", "Schroder", "Neumann", "Schwarz", "Zimmermann", "Braun",
            "Kruger", "Hofmann", "Hartmann",
        ),
    ),
    "FR": (
        (
            "Lucas", "Louis", "Gabriel", "Arthur", "Hugo", "Jules", "Leo", "Adam",
            "Raphael", "Paul", "Emma", "Jade", "Louise", "Alice", "Chloe", "Lina",
            "Mila", "Lea", "Manon", "Camille", "Ines", "Rose",
        ),
        (
            "Martin", "Bernard", "Thomas", "Petit", "Robert", "Richard", "Durand",
            "Dubois", "Moreau", "Laurent", "Simon", "Michel", "Lefebvre", "Leroy",
            "Roux", "David", "Bertrand", "Morel", "Fournier", "Girard", "Bonnet",
            "Dupont", "Lambert", "Fontaine",
        ),
    ),
    "NL": (
        (
            "Daan", "Sem", "Lucas", "Levi", "Finn", "Luuk", "Bram", "Noah", "Milan",
            "Jesse", "Emma", "Tess", "Sophie", "Julia", "Zoe", "Sara", "Anna", "Liv",
            "Nora", "Lotte", "Eva", "Fleur",
        ),
        (
            "de Jong", "Jansen", "de Vries", "van den Berg", "van Dijk", "Bakker",
            "Janssen", "Visser", "Smit", "Meijer", "de Boer", "Mulder", "de Groot",
            "Bos", "Vos", "Peters", "Hendriks", "van Leeuwen", "Dekker", "Brouwer",
        ),
    ),
    "IT": (
        (
            "Leonardo", "Francesco", "Alessandro", "Lorenzo", "Mattia", "Andrea",
            "Gabriele", "Tommaso", "Riccardo", "Edoardo", "Sofia", "Giulia", "Aurora",
            "Alice", "Ginevra", "Emma", "Giorgia", "Greta", "Beatrice", "Anna",
        ),
        (
            "Rossi", "Russo", "Ferrari", "Esposito", "Bianchi", "Romano", "Colombo",
            "Ricci", "Marino", "Greco", "Bruno", "Gallo", "Conti", "De Luca", "Mancini",
            "Costa", "Giordano", "Rizzo", "Lombardi", "Moretti",
        ),
    ),
    "ES": (
        (
            "Hugo", "Martin", "Lucas", "Mateo", "Leo", "Daniel", "Alejandro", "Pablo",
            "Manuel", "Alvaro", "Lucia", "Sofia", "Martina", "Maria", "Julia", "Paula",
            "Valeria", "Emma", "Daniela", "Carla",
        ),
        (
            "Garcia", "Rodriguez", "Gonzalez", "Fernandez", "Lopez", "Martinez",
            "Sanchez", "Perez", "Gomez", "Martin", "Jimenez", "Ruiz", "Hernandez",
            "Diaz", "Moreno", "Alvarez", "Munoz", "Romero", "Alonso", "Gutierrez",
        ),
    ),
    "PT": (
        (
            "Joao", "Francisco", "Santiago", "Afonso", "Duarte", "Tomas", "Martim",
            "Miguel", "Rodrigo", "Gabriel", "Maria", "Leonor", "Matilde", "Beatriz",
            "Carolina", "Alice", "Benedita", "Ines", "Lara", "Mariana",
        ),
        (
            "Silva", "Santos", "Ferreira", "Pereira", "Oliveira", "Costa", "Rodrigues",
            "Martins", "Jesus", "Sousa", "Fernandes", "Goncalves", "Gomes", "Lopes",
            "Marques", "Alves", "Almeida", "Ribeiro", "Pinto", "Carvalho",
        ),
    ),
    "BR": (
        (
            "Miguel", "Arthur", "Gael", "Heitor", "Theo", "Davi", "Gabriel", "Bernardo",
            "Samuel", "Joao", "Helena", "Alice", "Laura", "Maria", "Sophia", "Valentina",
            "Heloisa", "Julia", "Lorena", "Livia",
        ),
        (
            "Silva", "Santos", "Oliveira", "Souza", "Rodrigues", "Ferreira", "Alves",
            "Pereira", "Lima", "Gomes", "Costa", "Ribeiro", "Martins", "Carvalho",
            "Almeida", "Lopes", "Soares", "Fernandes", "Vieira", "Barbosa",
        ),
    ),
    "JP": (
        (
            "Haruto", "Yuto", "Sota", "Ren", "Hinata", "Asahi", "Minato", "Yamato",
            "Aoi", "Itsuki", "Yui", "Hina", "Yuna", "Sakura", "Mio", "Riko",
            "Mei", "Koharu", "Saki", "Nanami", "Ichika",
        ),
        (
            "Sato", "Suzuki", "Takahashi", "Tanaka", "Watanabe", "Ito", "Yamamoto",
            "Nakamura", "Kobayashi", "Kato", "Yoshida", "Yamada", "Sasaki", "Yamaguchi",
            "Matsumoto", "Inoue", "Kimura", "Hayashi", "Shimizu", "Yamazaki", "Mori",
            "Abe", "Ikeda", "Hashimoto",
        ),
    ),
    "KR": (
        (
            "Minjun", "Seojoon", "Dojun", "Siwoo", "Jihun", "Yejun", "Hajun", "Juwon",
            "Geonwoo", "Hyunwoo", "Seoah", "Jiwoo", "Haun", "Yuna", "Sua", "Jiyu",
            "Seoyeon", "Hayoon", "Chaeon", "Yeeun",
        ),
        (
            "Kim", "Lee", "Park", "Choi", "Jung", "Kang", "Cho", "Yoon", "Jang", "Lim",
            "Han", "Oh", "Shin", "Seo", "Kwon", "Hwang", "Ahn", "Song", "Hong", "Yoo",
        ),
    ),
    "CN": (
        (
            "Wei", "Fang", "Na", "Xiuying", "Min", "Jing", "Li", "Yang", "Yong", "Yan",
            "Lei", "Jun", "Qiang", "Jie", "Juan", "Tao", "Ming", "Chao", "Ping", "Hui",
        ),
        (
            "Wang", "Li", "Zhang", "Liu", "Chen", "Yang", "Huang", "Zhao", "Wu", "Zhou",
            "Xu", "Sun", "Ma", "Zhu", "Hu", "Guo", "He", "Gao", "Lin", "Luo",
        ),
    ),
    "TW": (
        (
            "Wei", "Ting", "Yu", "Jia", "An", "Cheng", "Hsuan", "Yi", "Chun", "Kai",
            "Yun", "Han", "Ming", "Chen", "Hao", "En", "Zih", "Rui", "Xin", "Pei",
        ),
        (
            "Chen", "Lin", "Huang", "Chang", "Lee", "Wang", "Wu", "Liu", "Tsai", "Yang",
            "Hsu", "Cheng", "Kuo", "Chiu", "Tseng", "Liao", "Hsieh", "Sung", "Tang",
        ),
    ),
    "HK": (
        (
            "Ka Ming", "Wai", "Chi", "Wing", "Ho", "Kin", "Yiu", "Man", "Siu", "Tsz",
            "Hiu", "Chun", "Lok", "Yin", "Shing", "Long", "Kei", "Yan", "Pui", "Mei",
        ),
        (
            "Chan", "Wong", "Cheung", "Lau", "Lee", "Ng", "Cheng", "Leung", "Ho", "Lam",
            "Yeung", "Tang", "Chow", "Choi", "Yuen", "Mak", "Kwok", "Fung", "Tsang", "Siu",
        ),
    ),
    "SG": _NAMES_EN,
    "MY": (
        (
            "Ahmad", "Muhammad", "Adam", "Daniel", "Ryan", "Aiman", "Hafiz", "Irfan",
            "Amir", "Azlan", "Siti", "Nur", "Aisha", "Aina", "Farah", "Hana", "Maya",
            "Sofia", "Izzati", "Putri",
        ),
        (
            "Abdullah", "Ahmad", "Ismail", "Hassan", "Ibrahim", "Yusof", "Rahman",
            "Chong", "Tan", "Lim", "Ng", "Lee", "Wong", "Goh", "Chan", "Ong", "Teo",
            "Kumar", "Singh", "Rajan",
        ),
    ),
    "PH": (
        (
            "Juan", "Jose", "Miguel", "Carlo", "Mark", "John", "Gabriel", "Angelo",
            "Paolo", "Rafael", "Maria", "Ana", "Sofia", "Andrea", "Angela", "Bianca",
            "Camille", "Denise", "Isabel", "Patricia",
        ),
        (
            "Santos", "Reyes", "Cruz", "Bautista", "Garcia", "Mendoza", "Torres",
            "Flores", "Gonzales", "Ramos", "Lopez", "Aquino", "Diaz", "Rivera",
            "Villanueva", "Castro", "Fernandez", "Navarro", "Domingo", "Santiago",
        ),
    ),
    "TH": (
        (
            "Nattapong", "Somchai", "Anan", "Somsak", "Wichai", "Pichai", "Kittisak",
            "Arthit", "Thanakorn", "Pattarapol", "Nattaya", "Siriporn", "Malee",
            "Kanokwan", "Supaporn", "Pornthip", "Apinya", "Chutima", "Wanida", "Rattana",
        ),
        (
            "Srisawat", "Chaiyaporn", "Saetang", "Wongchai", "Phanich", "Rattanakul",
            "Suksamran", "Boonsri", "Jaidee", "Thongchai", "Kittipong", "Prasert",
            "Siriwan", "Chanthara", "Phetchabun", "Wongsawat", "Anurak", "Kaewmanee",
        ),
    ),
    "VN": (
        (
            "Minh", "Anh", "Hung", "Dung", "Khoa", "Long", "Nam", "Phong", "Quang",
            "Tuan", "Linh", "Huong", "Trang", "Nga", "Thao", "Mai", "Lan", "Hoa",
            "Yen", "My",
        ),
        (
            "Nguyen", "Tran", "Le", "Pham", "Hoang", "Huynh", "Phan", "Vu", "Vo",
            "Dang", "Bui", "Do", "Ho", "Ngo", "Duong", "Ly", "Dinh", "Truong", "Doan",
            "Cao",
        ),
    ),
    "ID": (
        (
            "Budi", "Agus", "Andi", "Ahmad", "Rizky", "Dimas", "Fajar", "Hendra",
            "Yusuf", "Rian", "Siti", "Dewi", "Putri", "Ayu", "Rina", "Fitri", "Lestari",
            "Anisa", "Maya", "Intan",
        ),
        (
            "Santoso", "Wijaya", "Saputra", "Pratama", "Putra", "Hidayat", "Nugroho",
            "Setiawan", "Kurniawan", "Wibowo", "Siregar", "Nasution", "Halim", "Gunawan",
            "Tan", "Lim", "Suharto", "Rahman", "Maulana", "Firmansyah",
        ),
    ),
    "IN": (
        (
            "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Ayaan",
            "Krishna", "Ishaan", "Aadhya", "Ananya", "Aaradhya", "Pari", "Anika",
            "Navya", "Diya", "Myra", "Sara", "Ira",
        ),
        (
            "Sharma", "Verma", "Patel", "Singh", "Kumar", "Gupta", "Reddy", "Nair",
            "Iyer", "Chopra", "Mehta", "Joshi", "Malhotra", "Kapoor", "Rao", "Das",
            "Banerjee", "Choudhury", "Pandey", "Yadav",
        ),
    ),
    "TR": (
        (
            "Yusuf", "Eymen", "Mirac", "Omer", "Mustafa", "Kerem", "Emir", "Ahmet",
            "Ali", "Huseyin", "Zeynep", "Elif", "Asel", "Defne", "Azra", "Ecrin",
            "Miray", "Nehir", "Eylul", "Masal",
        ),
        (
            "Yilmaz", "Kaya", "Demir", "Celik", "Sahin", "Yildiz", "Yildirim", "Ozturk",
            "Aydin", "Ozdemir", "Arslan", "Dogan", "Kilic", "Aslan", "Cetin", "Kara",
            "Koc", "Kurt", "Ozkan", "Simsek",
        ),
    ),
    "AE": (
        (
            "Omar", "Youssef", "Khalid", "Hassan", "Ahmed", "Ali", "Mohammed", "Faisal",
            "Sultan", "Rashid", "Fatima", "Aisha", "Mariam", "Noor", "Layla", "Sara",
            "Huda", "Amira", "Salma", "Reem",
        ),
        (
            "Al Hashimi", "Al Maktoum", "Al Nahyan", "Al Qasimi", "Al Nuaimi", "Hassan",
            "Ahmed", "Ibrahim", "Ali", "Khan", "Rahman", "Hussein", "Abbas", "Farouk",
            "Salem", "Mansour", "Nasser", "Hamid", "Jaber", "Saeed",
        ),
    ),
    "SA": (
        (
            "Omar", "Youssef", "Khalid", "Hassan", "Ahmed", "Ali", "Mohammed", "Faisal",
            "Sultan", "Abdullah", "Fatima", "Aisha", "Mariam", "Noor", "Layla", "Sara",
            "Huda", "Noura", "Salma", "Reem",
        ),
        (
            "Al Saud", "Al Rashid", "Al Harbi", "Al Ghamdi", "Al Qahtani", "Al Otaibi",
            "Al Zahrani", "Al Shehri", "Al Dosari", "Al Mutairi", "Hassan", "Ahmed",
            "Ibrahim", "Ali", "Khan", "Rahman", "Hussein", "Abbas", "Salem", "Nasser",
        ),
    ),
    "MX": (
        (
            "Santiago", "Mateo", "Sebastian", "Leonardo", "Matias", "Emiliano", "Diego",
            "Daniel", "Miguel", "Angel", "Sofia", "Valentina", "Regina", "Camila",
            "Maria", "Ximena", "Victoria", "Renata", "Daniela", "Fernanda",
        ),
        (
            "Hernandez", "Garcia", "Martinez", "Lopez", "Gonzalez", "Perez", "Rodriguez",
            "Sanchez", "Ramirez", "Cruz", "Flores", "Gomez", "Morales", "Vazquez",
            "Jimenez", "Reyes", "Torres", "Diaz", "Gutierrez", "Ruiz",
        ),
    ),
    "AR": (
        (
            "Santiago", "Mateo", "Juan", "Benjamin", "Felipe", "Tomas", "Lucas", "Bruno",
            "Thiago", "Joaquin", "Sofia", "Valentina", "Emma", "Martina", "Catalina",
            "Olivia", "Isabella", "Mia", "Julieta",
        ),
        (
            "Gonzalez", "Rodriguez", "Gomez", "Fernandez", "Lopez", "Diaz", "Martinez",
            "Perez", "Garcia", "Sanchez", "Romero", "Sosa", "Alvarez", "Torres",
            "Ruiz", "Ramirez", "Flores", "Acosta", "Benitez", "Aguirre",
        ),
    ),
}

_NAMES_BY_REGION["UK"] = _NAMES_BY_REGION["GB"]
_NAMES_BY_REGION["IE"] = _NAMES_BY_REGION["GB"]
_NAMES_BY_REGION["CL"] = _NAMES_BY_REGION["AR"]
_NAMES_BY_REGION["CO"] = _NAMES_BY_REGION["MX"]


_LANG_PREFIX_TO_REGION: tuple[tuple[str, str], ...] = (
    ("ja", "JP"),
    ("ko", "KR"),
    ("zh-tw", "TW"),
    ("zh-hk", "HK"),
    ("zh", "CN"),
    ("de", "DE"),
    ("fr", "FR"),
    ("tr", "TR"),
    ("es", "ES"),
    ("pt", "BR"),
    ("vi", "VN"),
    ("th", "TH"),
    ("id", "ID"),
    ("ar", "AE"),
)

__all__ = [
    "_CHROME_BRANCH_BASES",
    "_EXTRA_VALID_IANA_BY_REGION",
    "_HARDWARE_PERSONAS",
    "_HISTORY_LENGTHS",
    "_IANA_BY_REGION",
    "_LANG_PREFIX_TO_REGION",
    "_LOCALES_BY_REGION",
    "_LOCALES_GENERIC",
    "_MAC_UA_PLATFORMS",
    "_NAMES_BY_REGION",
    "_NAMES_EN",
    "_REALISTIC_MAJORS",
    "_TIMEZONES_BY_REGION",
    "_TIMEZONES_DEFAULT",
    "_TLS_CHROME_AVAILABLE",
    "_TLS_CHROME_SPECIAL",
    "_TLS_CLIENT_CHROME_AVAILABLE",
    "_TLS_CLIENT_FIREFOX_AVAILABLE",
    "_TLS_FIREFOX_AVAILABLE",
    "_WINDOWS_UA_PLATFORM",
]
