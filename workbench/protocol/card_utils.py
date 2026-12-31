"""In-memory payment card parsing, default billing addresses, and Stripe protocol helpers.

Strictly zero disk persistence: card data lives in memory only.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import re
from typing import Any

STRIPE_API_BASE = "https://api.stripe.com/v1"
DEFAULT_STRIPE_PK = (
    "pk_live_51HOrSwC6h1nxGoI3lTAgRjYVrz4dU3fVOabyCcKR3pbEJguCVAlqCxdxCUvoRh1XWwRacViovU3kLKvpkjh7IqkW00iXQsjo3n"
)
STRIPE_VERSION_FULL = "2025-03-31.basil; checkout_server_update_beta=v1; checkout_manual_approval_preview=v1"
DEFAULT_STRIPE_RUNTIME_VERSION = "6f8494a281"

DEFAULT_BILLING_BY_COUNTRY: dict[str, dict[str, str]] = {
    "JP": {"country": "JP", "currency": "JPY", "line1": "1-1-1 Marunouchi", "city": "Chiyoda-ku", "state": "Tokyo", "postal_code": "100-0005"},
    "US": {"country": "US", "currency": "USD", "line1": "1000 SW Broadway", "city": "Portland", "state": "OR", "postal_code": "97205"},
    "GB": {"country": "GB", "currency": "GBP", "line1": "221B Baker Street", "city": "London", "state": "", "postal_code": "NW1 6XE"},
    "DE": {"country": "DE", "currency": "EUR", "line1": "Torstrasse 118", "city": "Berlin", "state": "", "postal_code": "10119"},
    "CA": {"country": "CA", "currency": "CAD", "line1": "100 Queen St W", "city": "Toronto", "state": "ON", "postal_code": "M5H 2N2"},
    "SG": {"country": "SG", "currency": "SGD", "line1": "10 Bayfront Ave", "city": "Singapore", "state": "", "postal_code": "018956"},
    "AU": {"country": "AU", "currency": "AUD", "line1": "1 Martin Place", "city": "Sydney", "state": "NSW", "postal_code": "2000"},
    "BR": {"country": "BR", "currency": "BRL", "line1": "Av Paulista 1000", "city": "Sao Paulo", "state": "SP", "postal_code": "01310-100"},
    "KR": {"country": "KR", "currency": "KRW", "line1": "152 Teheran-ro", "city": "Gangnam-gu", "state": "Seoul", "postal_code": "06236"},
    "IN": {"country": "IN", "currency": "INR", "line1": "1 MG Road", "city": "Bengaluru", "state": "KA", "postal_code": "560001"},
    "PH": {"country": "PH", "currency": "PHP", "line1": "6789 Ayala Ave", "city": "Makati", "state": "Metro Manila", "postal_code": "1226"},
    "TH": {"country": "TH", "currency": "THB", "line1": "991 Rama I Rd", "city": "Pathum Wan", "state": "Bangkok", "postal_code": "10330"},
    "MY": {"country": "MY", "currency": "MYR", "line1": "168 Jalan Bukit Bintang", "city": "Kuala Lumpur", "state": "KL", "postal_code": "55100"},
    "ID": {"country": "ID", "currency": "IDR", "line1": "Jl Jend Sudirman Kav 52", "city": "Jakarta Selatan", "state": "DKI Jakarta", "postal_code": "12190"},
    "VN": {"country": "VN", "currency": "VND", "line1": "72 Le Thanh Ton", "city": "District 1", "state": "Ho Chi Minh", "postal_code": "700000"},
    "NL": {"country": "NL", "currency": "EUR", "line1": "Herengracht 420", "city": "Amsterdam", "state": "", "postal_code": "1017 BZ"},
    "PL": {"country": "PL", "currency": "PLN", "line1": "ul Marszalkowska 84", "city": "Warsaw", "state": "", "postal_code": "00-514"},
    "TR": {"country": "TR", "currency": "TRY", "line1": "Buyukdere Cad 185", "city": "Sisli", "state": "Istanbul", "postal_code": "34394"},
    "MX": {"country": "MX", "currency": "MXN", "line1": "Av Paseo de la Reforma 222", "city": "Cuauhtemoc", "state": "CDMX", "postal_code": "06600"},
    "CL": {"country": "CL", "currency": "CLP", "line1": "Av Apoquindo 4500", "city": "Las Condes", "state": "Santiago", "postal_code": "7580125"},
    "AR": {"country": "AR", "currency": "ARS", "line1": "Av Corrientes 1250", "city": "Buenos Aires", "state": "CABA", "postal_code": "C1043AAZ"},
    "EG": {"country": "EG", "currency": "EGP", "line1": "12 Tahrir St", "city": "Dokki", "state": "Giza", "postal_code": "12611"},
    "SA": {"country": "SA", "currency": "SAR", "line1": "Olaya St 2140", "city": "Riyadh", "state": "", "postal_code": "12214"},
    "AE": {"country": "AE", "currency": "AED", "line1": "Sheikh Zayed Rd 48", "city": "Dubai", "state": "Dubai", "postal_code": "00000"},
    "ZA": {"country": "ZA", "currency": "ZAR", "line1": "114 West St", "city": "Sandton", "state": "Gauteng", "postal_code": "2196"},
}


@dataclasses.dataclass(frozen=True)
class CardPayload:
    """In-memory payment card representation. Never serialized to disk."""

    number: str
    exp_month: str
    exp_year: str
    cvc: str
    name: str = ""

    @property
    def masked(self) -> str:
        digits = self.number
        return f"{digits[:6]}******{digits[-4:]}" if len(digits) >= 10 else "****"

    @property
    def bin6(self) -> str:
        return self.number[:6]

    @property
    def last4(self) -> str:
        return self.number[-4:]


def _is_valid_luhn(digits: str) -> bool:
    if not digits or not digits.isdigit():
        return False
    total = 0
    parity = len(digits) % 2
    for idx, ch in enumerate(digits):
        d = ord(ch) - 48
        if idx % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (total % 10) == 0


def parse_card_line(raw: str, *, check_luhn: bool = True, check_expiry: bool = True) -> CardPayload:
    """Parse ``number|MM|YYYY|CVC[|Name]`` or ``number|MM/YY|CVC[|Name]``."""
    text = str(raw or "").strip()
    if not text or text.startswith("#"):
        raise ValueError("空行或注释行")
    parts = [p.strip() for p in re.split(r"[|,\t;]+", text) if p.strip()]
    if len(parts) == 3 and "/" in parts[1]:
        mm, yy = [x.strip() for x in parts[1].split("/", 1)]
        parts = [parts[0], mm, yy, parts[2]]
    elif len(parts) >= 4 and "/" in parts[1]:
        mm, yy = [x.strip() for x in parts[1].split("/", 1)]
        parts = [parts[0], mm, yy, *parts[2:]]
    if len(parts) < 4:
        raise ValueError("卡格式无效，应为 卡号|月|年|CVV（可选 |持卡人）")

    number = re.sub(r"\D+", "", parts[0])
    month_digits = re.sub(r"\D+", "", parts[1])
    year_digits = re.sub(r"\D+", "", parts[2])
    cvc = re.sub(r"\D+", "", parts[3])
    name = parts[4].strip() if len(parts) >= 5 else ""

    if not (13 <= len(number) <= 19):
        raise ValueError("卡号位数无效（需 13-19 位）")
    if check_luhn and not _is_valid_luhn(number):
        raise ValueError("卡号校验位无效（未通过 Luhn 校验）")
    if not month_digits or not (1 <= int(month_digits) <= 12):
        raise ValueError("过期月份无效（需 01-12）")
    if len(year_digits) == 2:
        year_digits = f"20{year_digits}"
    if len(year_digits) != 4:
        raise ValueError("过期年份无效（需 YY 或 YYYY）")
    exp_m_int = int(month_digits)
    exp_y_int = int(year_digits)
    if check_expiry:
        today = dt.date.today()
        if (exp_y_int, exp_m_int) < (today.year, today.month):
            raise ValueError(f"银行卡已过期 ({exp_m_int:02d}/{year_digits[-2:]})")
    if not (3 <= len(cvc) <= 4):
        raise ValueError("CVV 位数无效（需 3-4 位）")

    return CardPayload(
        number=number,
        exp_month=f"{exp_m_int:02d}",
        exp_year=year_digits,
        cvc=cvc,
        name=name,
    )


def _extract_stripe_error(resp: Any) -> tuple[str, str]:
    try:
        body = resp.json() or {}
    except Exception:
        body = {}
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        code = str(err.get("decline_code") or err.get("code") or f"http_{getattr(resp, 'status_code', 0)}").strip()
        msg = str(err.get("message") or code).strip()
        return code, msg
    text = str(getattr(resp, "text", "") or "").strip()[:240]
    return f"http_{getattr(resp, 'status_code', 0)}", text or "Stripe 请求被拒绝"


__all__ = [
    "CardPayload",
    "DEFAULT_BILLING_BY_COUNTRY",
    "DEFAULT_STRIPE_PK",
    "DEFAULT_STRIPE_RUNTIME_VERSION",
    "STRIPE_API_BASE",
    "STRIPE_VERSION_FULL",
    "_extract_stripe_error",
    "parse_card_line",
]
