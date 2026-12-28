from __future__ import annotations

"""Local TOTP support for saved ``account-password-2fa`` records."""

import base64
import hashlib
import hmac
import re
import struct
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit


@dataclass(frozen=True)
class TotpAccount:
    account: str
    password: str
    secret: str

    def saved_line(self) -> str:
        return f"{self.account}-{self.password}-{self.secret}"


def normalize_totp_secret(value: str) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("otpauth://"):
        values = parse_qs(urlsplit(text).query).get("secret") or []
        text = unquote(values[0]) if values else ""
    compact = re.sub(r"[\s_-]+", "", text).upper().rstrip("=")
    if len(compact) < 8 or not re.fullmatch(r"[A-Z2-7]+", compact):
        raise ValueError("2FA 密钥必须是 Base32 或包含 secret 的 otpauth:// 地址")
    return compact


def parse_totp_account_line(value: str) -> TotpAccount:
    line = str(value or "").strip()
    if not line:
        raise ValueError("2FA 账号行不能为空")

    if "----" in line:
        parts = line.split("----", 2)
    elif "|" in line:
        parts = line.split("|", 3)[:3]
    else:
        account, separator, remainder = line.partition("-")
        password, secret_separator, secret = remainder.rpartition("-")
        if not separator or not secret_separator:
            raise ValueError("格式应为 账号-密码-2fa")
        parts = [account, password, secret]

    if len(parts) != 3:
        raise ValueError("格式应为 账号-密码-2fa")
    account, password, secret = (str(part or "").strip() for part in parts)
    if not account or not password:
        raise ValueError("账号和密码不能为空")
    return TotpAccount(account, password, normalize_totp_secret(secret))


def normalize_totp_account_lines(value: str) -> list[TotpAccount]:
    records = []
    for line_number, raw_line in enumerate(str(value or "").splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            records.append(parse_totp_account_line(raw_line))
        except ValueError as exc:
            raise ValueError(f"第 {line_number} 行: {exc}") from exc
    if not records:
        raise ValueError("请填写至少一行 账号-密码-2fa")
    return records


def build_account_password_2fa_link_lines(
    records: list[TotpAccount],
    mail_links: dict[str, str],
) -> tuple[list[str], list[str], list[str]]:
    """按账号关联邮件链接，生成“账号----密码----2FA密钥----邮件链接”。"""
    normalized_links = {
        str(account or "").strip().casefold(): str(link or "").strip()
        for account, link in (mail_links or {}).items()
        if str(account or "").strip() and str(link or "").strip()
    }
    lines: list[str] = []
    missing_links: list[str] = []
    duplicate_accounts: list[str] = []
    seen: set[str] = set()
    for record in records:
        account_key = record.account.strip().casefold()
        if account_key in seen:
            duplicate_accounts.append(record.account)
            continue
        seen.add(account_key)
        link = normalized_links.get(account_key, "")
        if not link:
            missing_links.append(record.account)
            continue
        lines.append("----".join([record.account, record.password, record.secret, link]))
    return lines, missing_links, duplicate_accounts


def generate_totp(secret: str, timestamp: float | None = None, digits: int = 6, period: int = 30) -> tuple[str, int]:
    normalized = normalize_totp_secret(secret)
    moment = time.time() if timestamp is None else float(timestamp)
    counter = int(moment // period)
    padding = "=" * ((8 - len(normalized) % 8) % 8)
    key = base64.b32decode(normalized + padding, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    remaining = period - (int(moment) % period)
    return str(number).zfill(digits), remaining


def current_codes(records: list[TotpAccount], timestamp: float | None = None) -> list[tuple[str, str, int]]:
    return [
        (record.account, *generate_totp(record.secret, timestamp=timestamp))
        for record in records
    ]
