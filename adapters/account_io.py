from __future__ import annotations

"""账号、手机号、支付卡与 Session 的解析、序列化和导出。"""

# ---- 导入 ----
import dataclasses
import json
import re
import requests
import secrets
import threading
import time
import uuid
from adapters.app_common import (
    ACCOUNT_DEFAULT_GROUP,
    ACCOUNT_ICLOUD_GROUP,
    ACCOUNT_OUTLOOK_GROUP,
    CurlCffiSession,
    _stable_secret_key,
    parse_expired_time,
    refresh_openai_access_token,
    resolve_organization_id,
)
from core.app_models import MailAccount, PaymentCard, PhoneEntry, current_local_iso
from core.core_utils import (
    WIN_CHROME_ACCEPT_LANGUAGE,
    WIN_CHROME_IMPERSONATE,
    WIN_CHROME_IMPERSONATE_FALLBACKS,
    WIN_CHROME_OAI_LANGUAGE,
    WIN_CHROME_SEC_CH_UA,
    WIN_CHROME_SEC_CH_UA_MOBILE,
    WIN_CHROME_SEC_CH_UA_PLATFORM,
    WIN_CHROME_USER_AGENT,
    decode_jwt_payload,
    first_non_empty,
    get_nested_record,
    normalize_mail_api_url,
)
from datetime import datetime, timezone
from core.fingerprint import COUNTRY_PHONE_PREFIX
from adapters.openai_auth import DEFAULT_CLIENT_ID, openai_browser_headers
from adapters.proxy_core import CHATGPT_BASE_URL
# ---- 导入结束 ----


TEAM_EMAIL_DOMAIN = "wishtoapp.edu.kg"


ICLOUD_EMAIL_DOMAINS = {"icloud.com", "me.com", "mac.com"}


OUTLOOK_EMAIL_DOMAIN_PREFIXES = ("outlook.", "hotmail.", "live.", "msn.")


def detect_mailbox_group(email_addr: str, mail_api_url: str = "") -> str:
    """Return the built-in provider group for a mailbox, or the default group."""
    email_lower = str(email_addr or "").strip().lower()
    domain = email_lower.rsplit("@", 1)[-1] if "@" in email_lower else ""
    if domain in ICLOUD_EMAIL_DOMAINS or str(mail_api_url or "").strip():
        return ACCOUNT_ICLOUD_GROUP
    if domain.startswith(OUTLOOK_EMAIL_DOMAIN_PREFIXES):
        return ACCOUNT_OUTLOOK_GROUP
    return ACCOUNT_DEFAULT_GROUP


def generate_team_email() -> str:
    return f"{secrets.token_hex(6)}@{TEAM_EMAIL_DOMAIN}"


MAILBOX_FETCH_LOCKS: dict[str, threading.Lock] = {}


MAILBOX_FETCH_LOCKS_GUARD = threading.Lock()


def mailbox_fetch_key(account: MailAccount) -> str:
    client_id = str(getattr(account, "client_id", "") or "").strip().lower()
    refresh_token = str(getattr(account, "refresh_token", "") or "").strip()
    if refresh_token:
        return _stable_secret_key(f"oauth:{client_id}", refresh_token)
    mail_api_url = normalize_mail_api_url(getattr(account, "mail_api_url", ""))
    if mail_api_url:
        return _stable_secret_key("mail-api-url", mail_api_url)
    sms_url = str(getattr(account, "auth_phone_sms_url", "") or "").strip()
    if sms_url:
        return _stable_secret_key("sms-url", sms_url)
    email_addr = str(getattr(account, "email", "") or "").strip().lower()
    return f"email:{email_addr}"


def email_alias_family_key(email_addr: str) -> str:
    value = str(email_addr or "").strip().lower()
    if "@" not in value:
        return ""
    local_part, domain = value.rsplit("@", 1)
    base_local = local_part.split("+", 1)[0]
    if domain in EMAIL_SPLIT_GMAIL_DOMAINS:
        base_local = base_local.replace(".", "")
    if not base_local or not domain:
        return ""
    return f"alias:{domain}:{base_local}"


def mailbox_account_family_keys(account: MailAccount) -> set[str]:
    keys = {mailbox_fetch_key(account)}
    alias_key = email_alias_family_key(getattr(account, "email", ""))
    if alias_key:
        keys.add(alias_key)
    return {key for key in keys if key}


def mailbox_account_matches_family_keys(account: MailAccount, keys: set[str]) -> bool:
    return bool(mailbox_account_family_keys(account) & set(keys or set()))


def mailbox_lock_key(account: MailAccount) -> str:
    refresh_token = str(getattr(account, "refresh_token", "") or "").strip()
    if refresh_token:
        client_id = str(getattr(account, "client_id", "") or "").strip().lower()
        return _stable_secret_key(f"oauth:{client_id}", refresh_token)
    mail_api_url = normalize_mail_api_url(getattr(account, "mail_api_url", ""))
    if mail_api_url:
        return _stable_secret_key("mail-api-url", mail_api_url)
    sms_url = str(getattr(account, "auth_phone_sms_url", "") or "").strip()
    if sms_url:
        return _stable_secret_key("sms-url", sms_url)
    alias_key = email_alias_family_key(getattr(account, "email", ""))
    if alias_key:
        return alias_key
    return mailbox_fetch_key(account)


def mailbox_fetch_lock(account: MailAccount) -> threading.Lock:
    key = mailbox_lock_key(account)
    with MAILBOX_FETCH_LOCKS_GUARD:
        lock = MAILBOX_FETCH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            MAILBOX_FETCH_LOCKS[key] = lock
        return lock


EMAIL_SPLIT_GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}


EMAIL_SPLIT_MICROSOFT_DOMAINS = {"outlook.com", "hotmail.com", "live.com", "msn.com"}


EMAIL_SPLIT_AUTO_GENERATE_LINE_LIMIT = 200


EMAIL_SPLIT_PREVIEW_LINE_LIMIT = 5000


def _compact_account_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _replace_account_line_email(line: str, email_addr: str) -> str:
    raw_line = str(line or "").strip()
    if not raw_line:
        return email_addr
    if raw_line.startswith("{") and raw_line.endswith("}"):
        try:
            data = json.loads(raw_line)
            if isinstance(data, dict):
                data["email"] = email_addr
                return _compact_account_json(data)
        except Exception:
            pass
    if "----" in raw_line:
        parts = raw_line.split("----")
        parts[0] = email_addr
        return "----".join(parts)
    return email_addr


def _json_item_to_account_line(item) -> str:
    if isinstance(item, dict):
        return _compact_account_json(item)
    if isinstance(item, str):
        return item.strip()
    return ""


def expand_account_import_text(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = None
    else:
        if isinstance(data, dict):
            return [_compact_account_json(data)]
        if isinstance(data, list):
            return [line for line in (_json_item_to_account_line(item) for item in data) if line]

    decoder = json.JSONDecoder()
    pos = 0
    parsed_lines: list[str] = []
    while pos < len(raw):
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if pos >= len(raw):
            break
        try:
            item, pos = decoder.raw_decode(raw, pos)
        except json.JSONDecodeError:
            parsed_lines = []
            break
        line = _json_item_to_account_line(item)
        if not line:
            parsed_lines = []
            break
        parsed_lines.append(line)
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if pos < len(raw) and raw[pos] == ",":
            pos += 1
    if parsed_lines:
        return parsed_lines

    return [line.strip() for line in raw.splitlines() if line.strip()]


def is_session_import_json(data: dict) -> bool:
    if not isinstance(data, dict):
        return False
    session_keys = {
        "access_token",
        "accessToken",
        "token",
        "session_json",
        "storage_state_json",
        "storageState",
        "storage_state",
        "chatgpt_session",
        "imported_session",
    }
    if any(key in data and data.get(key) for key in session_keys):
        return True
    nested_payload = data.get("payload")
    return isinstance(nested_payload, dict) and is_session_import_json(nested_payload)


def _dot_split_local_part(local_part: str, limit: int) -> list[str]:
    base = str(local_part or "").split("+", 1)[0].replace(".", "")
    if len(base) <= 1:
        return [base] if base else []
    max_items = max(1, int(limit or 1))
    aliases = [base]
    slots = len(base) - 1
    for mask in range(1, 1 << slots):
        pieces = []
        for index, char in enumerate(base):
            pieces.append(char)
            if index < slots and (mask & (1 << index)):
                pieces.append(".")
        aliases.append("".join(pieces))
        if len(aliases) >= max_items:
            break
    return aliases


def split_email_account_lines(
    lines: list[str],
    *,
    dot_aliases: bool = True,
    plus_aliases: bool = True,
    plus_prefix: str = "oa",
    plus_count: int = 0,
    max_variants_per_source: int = 128,
) -> tuple[list[str], list[str]]:
    result: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()
    max_variants = max(1, int(max_variants_per_source or 1))
    plus_total = max(0, int(plus_count or 0))
    clean_prefix = re.sub(r"[^A-Za-z0-9._-]+", "", str(plus_prefix or "oa").strip()) or "oa"

    for index, line in enumerate(lines, start=1):
        raw_line = str(line or "").strip()
        if not raw_line:
            continue
        try:
            account = parse_account_line(raw_line)
            source_email = account.email
        except Exception:
            match = re.search(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[A-Za-z]{2,}", raw_line)
            if not match:
                errors.append(f"第 {index} 行未找到邮箱")
                continue
            source_email = match.group(0)
        if "@" not in source_email:
            errors.append(f"第 {index} 行邮箱格式无效: {source_email}")
            continue
        local_part, domain = source_email.rsplit("@", 1)
        domain = domain.lower()
        alias_emails: list[str] = []

        if dot_aliases and domain in EMAIL_SPLIT_GMAIL_DOMAINS:
            alias_emails.extend(f"{alias}@{domain}" for alias in _dot_split_local_part(local_part, max_variants))
        else:
            base_local = local_part.split("+", 1)[0]
            alias_emails.append(f"{base_local}@{domain}")

        if plus_aliases and plus_total > 0:
            base_local = local_part.split("+", 1)[0]
            remaining = max(0, max_variants - len(alias_emails))
            for offset in range(1, min(plus_total, remaining) + 1):
                alias_emails.append(f"{base_local}+{clean_prefix}{offset}@{domain}")

        for email_addr in alias_emails[:max_variants]:
            key = email_addr.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(_replace_account_line_email(raw_line, email_addr))

    return result, errors


def parse_account_line(line: str) -> MailAccount:
    line = str(line or "").strip()

    # JSON account import: mailbox OAuth JSON or ChatGPT session JSON
    if line.startswith("{") and line.endswith("}"):
        try:
            data = json.loads(line)
            if not isinstance(data, dict):
                raise ValueError("JSON account must be an object")
            token_info = parse_access_token_account_info(find_access_token(data)) if is_session_import_json(data) else {}
            email_addr = str(data.get("email", "") or token_info.get("email") or "").strip()
            if not email_addr:
                raise ValueError("JSON account missing email field，且 AT 中未解析到邮箱")

            client_id = str(data.get("client_id", "") or "")
            refresh_token = str(data.get("refresh_token", "") or "")
            imported_session = data if is_session_import_json(data) else {}
            auth_phone_sms_url = str(data.get("auth_phone_sms_url", "") or "")
            mail_api_url = normalize_mail_api_url(data.get("mail_api_url", data.get("mailbox_url", "")))
            if not mail_api_url and _looks_like_icloud_mail_api_url(email_addr, auth_phone_sms_url):
                mail_api_url, auth_phone_sms_url = normalize_mail_api_url(auth_phone_sms_url), ""
            raw_account = _compact_account_json(data)
            if imported_session:
                identity = {
                    key: data.get(key)
                    for key in (
                        "email", "password", "client_id", "refresh_token", "openai_rt",
                        "auth_phone_number", "auth_phone_sms_url", "mail_api_url", "group",
                        "openai_password", "openai_mfa_enabled", "openai_mfa_method",
                        "openai_totp_secret", "created_at", "updated_at", "last_activity",
                    )
                    if data.get(key) not in (None, "", False)
                }
                identity["email"] = email_addr
                raw_account = _compact_account_json(identity)
            return MailAccount(
                email=email_addr,
                password=str(data.get("password", "") or ""),
                client_id=client_id,
                refresh_token=refresh_token,
                raw=raw_account,
                account_type=str(token_info.get("account_type") or data.get("account_type", "free") or "free"),
                openai_rt=str(data.get("openai_rt", "") or ""),
                auth_phone_number=str(data.get("auth_phone_number", "") or ""),
                auth_phone_sms_url=auth_phone_sms_url,
                imported_session=imported_session,
                mail_api_url=mail_api_url,
                group=str(data.get("group") or detect_mailbox_group(email_addr, mail_api_url)),
                openai_password=str(data.get("openai_password", "") or ""),
                openai_mfa_enabled=bool(data.get("openai_mfa_enabled", False)),
                openai_mfa_method=str(data.get("openai_mfa_method", "") or ""),
                openai_totp_secret=str(data.get("openai_totp_secret", "") or ""),
                created_at=str(data.get("created_at", "") or current_local_iso()),
                updated_at=str(data.get("updated_at", "") or data.get("created_at", "") or current_local_iso()),
                last_activity=str(data.get("last_activity", "") or "加入账号列表"),
            )
        except json.JSONDecodeError as e:
            raise ValueError(f"JSON format error: {e}")

    parts = [part.strip() for part in line.split("----")]

    # 通用邮件链接导入格式：邮箱----收件链接(http/https)----GPT登录密码----TOTP(可选)
    if len(parts) in (3, 4) and "@" in parts[0]:
        candidate_url_2 = normalize_mail_api_url(parts[1])
        if re.match(r"^https?://\S+$", candidate_url_2 or "", flags=re.I):
            email_addr = parts[0]
            gpt_password = parts[2]
            raw_totp = parts[3] if len(parts) == 4 else ""
            normalized_secret = ""
            if raw_totp:
                try:
                    from core.totp_2fa import normalize_totp_secret
                    normalized_secret = normalize_totp_secret(raw_totp)
                except Exception:
                    normalized_secret = ""
            return MailAccount(
                email=email_addr,
                password="",
                client_id="",
                refresh_token="",
                raw=line,
                account_type="free",
                status="",
                openai_password=gpt_password,
                openai_mfa_enabled=bool(normalized_secret),
                openai_mfa_method="authenticator" if normalized_secret else "",
                openai_totp_secret=normalized_secret,
                mail_api_url=candidate_url_2,
                group=detect_mailbox_group(email_addr, candidate_url_2),
            )

    # 账号-密码-MFA（"账号----GPT 登录密码----TOTP 密钥"）格式：3 段、含 @、第三段是 Base32
    # 已有的"账号-密码-2fa"导出格式（4 段含邮件链接，允许第 3 段 TOTP 为空）也走这里，邮件链接转 mail_api_url。
    if len(parts) in (3, 4) and "@" in parts[0]:
        email_addr, gpt_password, totp_secret = parts[0], parts[1], parts[2]
        # 已避免误吞标准 4 段（client_id/refresh_token）：第 3 段必须是合法 Base32 TOTP secret
        # （otpauth:// 或纯 Base32 字符）；client_id 永远是 UUID 字符 + 至少一个 '-'，不可能命中。
        try:
            from core.totp_2fa import normalize_totp_secret
            normalized_secret = normalize_totp_secret(totp_secret)
        except Exception:
            normalized_secret = ""
        fourth_mail_url = ""
        if len(parts) == 4:
            candidate = normalize_mail_api_url(parts[3])
            if re.match(r"^https?://\S+$", candidate or "", flags=re.I):
                fourth_mail_url = candidate
        if normalized_secret or (len(parts) == 4 and not totp_secret and fourth_mail_url):
            return MailAccount(
                email=email_addr,
                password="",
                client_id="",
                refresh_token="",
                raw=line,
                account_type="free",
                status="",
                openai_password=gpt_password,
                openai_mfa_enabled=bool(normalized_secret),
                openai_mfa_method="authenticator" if normalized_secret else "",
                openai_totp_secret=normalized_secret,
                mail_api_url=fourth_mail_url,
                group=detect_mailbox_group(email_addr, fourth_mail_url),
            )

    # iCloud/网页邮箱格式：邮箱----邮件查询 URL
    if len(parts) == 2:
        email_addr, mail_api_url = parts
        mail_api_url = normalize_mail_api_url(mail_api_url)
        if email_addr and mail_api_url and re.match(r"^https?://\S+$", mail_api_url, flags=re.I):
            if "@" not in email_addr:
                raise ValueError(f"无效的邮箱地址: {email_addr}")
            return MailAccount(
                email=email_addr,
                password="",
                client_id="",
                refresh_token="",
                raw=f"{email_addr}----{mail_api_url}",
                account_type="free",
                status="",
                mail_api_url=mail_api_url,
                group=detect_mailbox_group(email_addr, mail_api_url),
            )

    if len(parts) == 1 and "@" in parts[0]:
        email_addr = parts[0]
        return MailAccount(
            email=email_addr,
            password="",
            client_id="",
            refresh_token="",
            raw=email_addr,
            account_type="free",
            status="",
            group=detect_mailbox_group(email_addr),
        )

    # 标准格式：邮箱----密码----client_id----refresh_token
    if len(parts) < 4:
        raise ValueError("Format error, expected:\n1. email----password----client_id----refresh_token\n2. iCloud email----mail-api-url\n3. email\n4. mailbox JSON: {\"email\":\"xxx\", \"password\":\"xxx\", \"client_id\":\"xxx\", \"refresh_token\":\"xxx\"}\n5. session JSON: {\"email\":\"xxx\", \"access_token\":\"xxx\", ...}\n6. 账号----GPT密码----MFA密钥（TOTP secret 或 otpauth://）\n7. 账号----GPT密码----MFA密钥----邮件链接")
    email_addr, password, client_id, refresh_token = parts[:4]
    if not email_addr or not client_id or not refresh_token:
        raise ValueError("email / client_id / refresh_token 不能为空")
    extras = extract_account_extras(parts[4:])
    if not extras["mail_api_url"] and _looks_like_icloud_mail_api_url(email_addr, extras["auth_phone_sms_url"]):
        extras["mail_api_url"], extras["auth_phone_sms_url"] = normalize_mail_api_url(extras["auth_phone_sms_url"]), ""
    openai_rt = extras["openai_rt"]
    extras["mail_api_url"] = normalize_mail_api_url(extras["mail_api_url"])
    return MailAccount(
        email=email_addr,
        password=password,
        client_id=client_id,
        refresh_token=refresh_token,
        raw="----".join([email_addr, password, client_id, refresh_token]),
        account_type=str(extras.get("account_type") or ("plus" if openai_rt else "free")),
        status="已绑定手机号" if openai_rt else "待获取RT" if extras["auth_phone_number"] and extras["auth_phone_sms_url"] else "",
        openai_rt=openai_rt,
        auth_phone_number=extras["auth_phone_number"],
        auth_phone_sms_url=extras["auth_phone_sms_url"],
        mail_api_url=extras["mail_api_url"],
        group=detect_mailbox_group(email_addr, extras["mail_api_url"]),
    )


def _looks_like_icloud_mail_api_url(email_addr: str, value: str) -> bool:
    email_lower = str(email_addr or "").strip().lower()
    url_lower = str(value or "").strip().lower()
    domain = email_lower.rsplit("@", 1)[-1] if "@" in email_lower else ""
    known_mail_route = "/messages/" in url_lower or "icloud-api.top/" in url_lower
    return domain in ICLOUD_EMAIL_DOMAINS and known_mail_route


def extract_account_extras(extra_parts: list[str]) -> dict:
    result = {"openai_rt": "", "auth_phone_number": "", "auth_phone_sms_url": "", "mail_api_url": "", "account_type": ""}
    for raw_part in extra_parts:
        part = str(raw_part or "").strip()
        if not part:
            continue
        lower = part.lower()
        if lower.startswith(("rt_token=", "openai_rt=")):
            result["openai_rt"] = part.split("=", 1)[1].strip()
            continue
        if lower.startswith(("auth_phone=", "auth_phone_number=", "phone=")):
            result["auth_phone_number"] = part.split("=", 1)[1].strip()
            continue
        if lower.startswith(("auth_phone_sms_url=", "auth_sms_url=", "phone_sms_url=", "sms_url=")):
            result["auth_phone_sms_url"] = part.split("=", 1)[1].strip()
            continue
        if lower.startswith(("mail_api_url=", "mailbox_url=", "email_api_url=", "mail_url=")):
            result["mail_api_url"] = part.split("=", 1)[1].strip()
            continue
        if lower.startswith(("account_type=", "type=")):
            account_type = part.split("=", 1)[1].strip().lower()
            if account_type in {"free", "plus", "team"}:
                result["account_type"] = account_type
            continue
        inline_phone = re.match(r"^([+\d][\d\s().-]*)(https?://\S+)$", part)
        if inline_phone:
            result["auth_phone_number"] = result["auth_phone_number"] or inline_phone.group(1).strip()
            result["auth_phone_sms_url"] = result["auth_phone_sms_url"] or inline_phone.group(2).strip()
            continue
        if not result["auth_phone_number"] and re.fullmatch(r"[+\d][\d\s().-]{5,}", part):
            result["auth_phone_number"] = part
            continue
        if not result["auth_phone_sms_url"] and re.match(r"https?://\S+$", part):
            result["auth_phone_sms_url"] = part
            continue
    return result


def extract_rt_token(extra_parts: list[str]) -> str:
    return str(extract_account_extras(extra_parts).get("openai_rt") or "")


def account_to_dict(account: MailAccount) -> dict:
    raw = account.raw
    if not raw and account.client_id and account.refresh_token:
        raw = "----".join([account.email, account.password, account.client_id, account.refresh_token])
    result = {
        "email": account.email,
        "password": account.password,
        "client_id": account.client_id,
        "refresh_token": account.refresh_token,
        "raw": raw,
        "account_type": account.account_type,
        "status": account.status,
        "openai_rt": account.openai_rt,
        "auth_phone_number": account.auth_phone_number,
        "auth_phone_sms_url": account.auth_phone_sms_url,
        "mail_api_url": normalize_mail_api_url(getattr(account, "mail_api_url", "")),
        "group": account.group or ACCOUNT_DEFAULT_GROUP,
        "openai_password": getattr(account, "openai_password", ""),
        "openai_mfa_enabled": bool(getattr(account, "openai_mfa_enabled", False)),
        "openai_mfa_method": getattr(account, "openai_mfa_method", ""),
        "openai_totp_secret": getattr(account, "openai_totp_secret", ""),
        "created_at": getattr(account, "created_at", ""),
        "updated_at": getattr(account, "updated_at", ""),
        "last_activity": getattr(account, "last_activity", ""),
    }
    # 保存导入的 Session 数据
    if account.imported_session:
        result["imported_session"] = account.imported_session
    return result


def account_from_dict(value: dict) -> MailAccount:
    raw_value = str(value.get("raw") or "")
    if raw_value:
        try:
            account = parse_account_line(raw_value)
            account.account_type = str(value.get("account_type", account.account_type) or "free")
            account.status = str(value.get("status", account.status) or "")
            account.openai_rt = str(value.get("openai_rt", account.openai_rt) or account.openai_rt)
            account.auth_phone_number = str(value.get("auth_phone_number", account.auth_phone_number) or account.auth_phone_number)
            account.auth_phone_sms_url = str(value.get("auth_phone_sms_url", account.auth_phone_sms_url) or account.auth_phone_sms_url)
            account.mail_api_url = normalize_mail_api_url(
                value.get("mail_api_url", getattr(account, "mail_api_url", ""))
                or getattr(account, "mail_api_url", "")
            )
            if not account.mail_api_url and _looks_like_icloud_mail_api_url(account.email, account.auth_phone_sms_url):
                account.mail_api_url, account.auth_phone_sms_url = normalize_mail_api_url(account.auth_phone_sms_url), ""
            saved_group = str(value.get("group") or ACCOUNT_DEFAULT_GROUP).strip() or ACCOUNT_DEFAULT_GROUP
            detected_group = detect_mailbox_group(account.email, account.mail_api_url)
            account.group = detected_group if saved_group == ACCOUNT_DEFAULT_GROUP and detected_group != ACCOUNT_DEFAULT_GROUP else saved_group
            account.imported_session = value.get("imported_session", {})
            account.openai_password = str(value.get("openai_password", getattr(account, "openai_password", "")) or getattr(account, "openai_password", ""))
            account.openai_mfa_enabled = bool(value.get("openai_mfa_enabled", getattr(account, "openai_mfa_enabled", False)))
            account.openai_mfa_method = str(value.get("openai_mfa_method", getattr(account, "openai_mfa_method", "")) or getattr(account, "openai_mfa_method", ""))
            account.openai_totp_secret = str(value.get("openai_totp_secret", getattr(account, "openai_totp_secret", "")) or getattr(account, "openai_totp_secret", ""))
            account.created_at = str(value.get("created_at", "") or "")
            account.updated_at = str(value.get("updated_at", "") or "")
            account.last_activity = str(value.get("last_activity", "") or "历史账号")
            return account
        except Exception:
            pass
    email_addr = str(value.get("email", "")).strip()
    password = str(value.get("password", ""))
    client_id = str(value.get("client_id", "")).strip()
    refresh_token = str(value.get("refresh_token", "")).strip()
    raw = raw_value if client_id and refresh_token else ""
    if not raw and email_addr and client_id and refresh_token:
        raw = "----".join([email_addr, password, client_id, refresh_token])
    account = MailAccount(
        email=email_addr,
        password=password,
        client_id=client_id,
        refresh_token=refresh_token,
        raw=raw,
        account_type=str(value.get("account_type", "free") or "free"),
        status=str(value.get("status", "") or ""),
        openai_rt=str(value.get("openai_rt", "") or ""),
        auth_phone_number=str(value.get("auth_phone_number", "") or ""),
        auth_phone_sms_url=str(value.get("auth_phone_sms_url", "") or ""),
        mail_api_url=normalize_mail_api_url(value.get("mail_api_url", value.get("mailbox_url", ""))),
        group=str(value.get("group") or ACCOUNT_DEFAULT_GROUP),
        imported_session=value.get("imported_session", {}),
        openai_password=str(value.get("openai_password", "") or ""),
        openai_mfa_enabled=bool(value.get("openai_mfa_enabled", False)),
        openai_mfa_method=str(value.get("openai_mfa_method", "") or ""),
        openai_totp_secret=str(value.get("openai_totp_secret", "") or ""),
        created_at=str(value.get("created_at", "") or ""),
        updated_at=str(value.get("updated_at", "") or ""),
        last_activity=str(value.get("last_activity", "") or "历史账号"),
    )
    if not account.mail_api_url and _looks_like_icloud_mail_api_url(account.email, account.auth_phone_sms_url):
        account.mail_api_url, account.auth_phone_sms_url = normalize_mail_api_url(account.auth_phone_sms_url), ""
    if account.group == ACCOUNT_DEFAULT_GROUP:
        account.group = detect_mailbox_group(account.email, account.mail_api_url)
    return account


def account_export_line(account: MailAccount, name_prefix: str = "") -> str:
    line = account.raw or "----".join([account.email, account.password, account.client_id, account.refresh_token]).rstrip("-")
    if not line:
        line = account.email
    prefix = str(name_prefix or "").strip()
    if prefix:
        parts = line.split("----", 1)
        if parts:
            parts[0] = f"({prefix}){parts[0]}"
            line = "----".join(parts)
    if account.openai_rt and "----rt_token=" not in line:
        line = f"{line}----rt_token={account.openai_rt}"
    if account.auth_phone_number and "----auth_phone=" not in line:
        line = f"{line}----auth_phone={account.auth_phone_number}"
    if account.auth_phone_sms_url and "----auth_phone_sms_url=" not in line:
        line = f"{line}----auth_phone_sms_url={account.auth_phone_sms_url}"
    mail_api_url = normalize_mail_api_url(getattr(account, "mail_api_url", ""))
    if mail_api_url and mail_api_url not in line:
        line = f"{line}----mail_api_url={mail_api_url}"
    return line


def phone_to_dict(phone: PhoneEntry) -> dict:
    return dataclasses.asdict(phone)


def phone_from_dict(value: dict) -> PhoneEntry:
    return PhoneEntry(
        number=str(value.get("number", "")).strip(),
        sms_url=str(value.get("sms_url", "")).strip(),
        status=str(value.get("status", "可用") or "可用"),
        last_code=str(value.get("last_code", "") or ""),
        last_error=str(value.get("last_error", "") or ""),
        receive_count=max(0, int(value.get("receive_count", 0) or 0)),
    )


def parse_phone_line(line: str) -> PhoneEntry:
    text = str(line or "").strip()
    if "----" in text:
        parts = [part.strip() for part in text.split("----")]
        if len(parts) >= 2 and re.fullmatch(r"\+\d+", parts[0]) and re.match(r"https?://\S+$", parts[1]):
            return PhoneEntry(number=parts[0], sms_url=parts[1])
    match = re.match(r"^(\+\d+)\s*(https?://\S+)\s*$", text)
    if not match:
        raise ValueError("格式错误，应为 +手机号https://短信链接 或 +手机号----https://短信链接")
    return PhoneEntry(number=match.group(1), sms_url=match.group(2))


def parse_paypal_phone_line(line: str) -> PhoneEntry:
    text = str(line or "").strip()
    if "----" in text:
        number, sms_url = [part.strip() for part in text.split("----", 1)]
        if number and re.match(r"https?://\S+$", sms_url):
            return PhoneEntry(number=number, sms_url=sms_url)
    match = re.match(r"^([+\d][\d\s().-]*)\s*(https?://\S+)\s*$", text)
    if not match:
        raise ValueError("格式错误，应为 手机号----https://接码链接")
    return PhoneEntry(number=match.group(1).strip(), sms_url=match.group(2).strip())


def split_international_phone_for_form(phone_number: str) -> tuple[str, str]:
    digits = re.sub(r"\D+", "", str(phone_number or ""))
    prefixes = sorted(set(COUNTRY_PHONE_PREFIX.values()), key=lambda value: len(re.sub(r"\D+", "", value)), reverse=True)
    for prefix in prefixes:
        prefix_digits = re.sub(r"\D+", "", prefix)
        if digits.startswith(prefix_digits) and len(digits) > len(prefix_digits):
            return prefix, digits[len(prefix_digits):]
    return "", digits


def payment_card_to_dict(card: PaymentCard) -> dict:
    return dataclasses.asdict(card)


def payment_card_from_dict(value: dict) -> PaymentCard:
    return PaymentCard(
        card=str(value.get("card", "")).strip(),
        month=str(value.get("month", "")).strip(),
        year=str(value.get("year", "")).strip(),
        cvv=str(value.get("cvv", "")).strip(),
        status=str(value.get("status", "未用") or "未用"),
    )


def parse_payment_card_line(line: str) -> PaymentCard:
    parts = [part.strip() for part in str(line or "").strip().split("|")]
    if len(parts) != 4:
        raise ValueError("格式错误，应为 卡号|月|年|CVV")
    card, month, year, cvv = parts
    if not re.fullmatch(r"\d{12,19}", card) or not re.fullmatch(r"\d{1,2}", month) or not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"\d{3,4}", cvv):
        raise ValueError("卡号/月/年/CVV 格式不正确")
    return PaymentCard(card=card, month=str(int(month)), year=year, cvv=cvv)


def replace_paypal_card_head(paypal_card: str, payment_card: PaymentCard) -> str:
    parts = str(paypal_card or "").split("----")
    if len(parts) < 7:
        raise ValueError("PayPal 卡信息格式错误，需要至少 7 段 ---- 分隔")
    parts[0] = payment_card.card
    parts[1] = f"{payment_card.year}/{payment_card.month}"
    parts[2] = payment_card.cvv
    return "----".join(parts)


def find_access_token(value) -> str:
    if isinstance(value, dict):
        for key in ("accessToken", "access_token", "token"):
            token = str(value.get(key) or "").strip()
            if token:
                return token
        for item in value.values():
            token = find_access_token(item)
            if token:
                return token
    if isinstance(value, list):
        for item in value:
            token = find_access_token(item)
            if token:
                return token
    return ""


def extract_access_token_from_session_text(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    if raw.startswith("Bearer "):
        return raw.split(None, 1)[1].strip()
    try:
        return find_access_token(json.loads(raw))
    except Exception:
        pass
    match = re.search(r'"(?:accessToken|access_token|token)"\s*:\s*"([^"]+)"', raw)
    if match:
        return match.group(1).strip()
    return raw if raw.count(".") >= 2 and len(raw) > 80 else ""


def normalize_session_import_record(item) -> dict:
    if isinstance(item, str):
        session_text = item.strip()
        access_token = extract_access_token_from_session_text(session_text)
        if not access_token:
            return {}
        account_info = parse_access_token_account_info(access_token)
        return {
            "email": str(account_info.get("email") or ""),
            "account_type": str(account_info.get("account_type") or "free"),
            "access_token": access_token,
            "session_json": session_text,
            "account_info": account_info,
        }
    if not isinstance(item, dict):
        return {}
    nested_payload = item.get("payload")
    if isinstance(nested_payload, dict) and is_session_import_json(nested_payload):
        wrapper = item
        item = dict(nested_payload)
        for key in (
            "email", "password", "client_id", "refresh_token", "openai_rt",
            "created_at", "updated_at", "last_activity",
        ):
            if not item.get(key) and wrapper.get(key):
                item[key] = wrapper[key]
    email_addr = str(item.get("email") or item.get("account_email") or "").strip()
    if not email_addr:
        for nested_key in ("user", "account", "profile", "session"):
            nested = item.get(nested_key)
            if isinstance(nested, dict):
                nested_email = str(nested.get("email") or nested.get("account_email") or "").strip()
                if nested_email:
                    email_addr = nested_email
                    break
    session_json = str(item.get("session_json") or item.get("sessionJson") or "")
    if not session_json and isinstance(item.get("session"), (dict, list)):
        session_json = json.dumps(item.get("session"), ensure_ascii=False, separators=(",", ":"))
    storage_state_json = str(item.get("storage_state_json") or item.get("storageStateJson") or "")
    access_token = str(item.get("access_token") or item.get("accessToken") or item.get("token") or "").strip()
    if not access_token:
        access_token = find_access_token(item)
    if not access_token and session_json:
        access_token = extract_access_token_from_session_text(session_json)
    if not access_token:
        return {}
    account_info = parse_access_token_account_info(access_token)
    email_addr = email_addr or str(account_info.get("email") or "")
    record = {
        "email": email_addr,
        "password": str(item.get("password") or ""),
        "client_id": str(item.get("client_id") or item.get("clientId") or ""),
        "refresh_token": str(item.get("refresh_token") or item.get("refreshToken") or ""),
        "raw": str(item.get("raw") or ""),
        "account_type": str(account_info.get("account_type") or item.get("account_type") or item.get("accountType") or "free"),
        "openai_rt": str(item.get("openai_rt") or item.get("openaiRt") or ""),
        "auth_phone_number": str(item.get("auth_phone_number") or ""),
        "auth_phone_sms_url": str(item.get("auth_phone_sms_url") or ""),
        "access_token": access_token,
        "session_json": session_json,
        "storage_state_json": storage_state_json,
        "imported_session": item,
        "account_info": account_info,
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
        "last_activity": str(item.get("last_activity") or ""),
    }
    return record


def expand_session_import_text(text: str) -> list[dict]:
    raw = str(text or "").strip()
    if not raw:
        return []
    def collect(value) -> list[dict]:
        values = value if isinstance(value, list) else [value]
        records: list[dict] = []
        for item in values:
            if isinstance(item, dict):
                nested = None
                for key in ("sessions", "accounts", "rows", "items"):
                    if isinstance(item.get(key), list):
                        nested = item.get(key)
                        break
                if nested is not None and not find_access_token(item):
                    records.extend(collect(nested))
                    continue
            record = normalize_session_import_record(item)
            if record:
                records.append(record)
        return records
    try:
        return collect(json.loads(raw))
    except Exception:
        pass
    decoder = json.JSONDecoder()
    pos = 0
    records: list[dict] = []
    while pos < len(raw):
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if pos >= len(raw):
            break
        try:
            item, pos = decoder.raw_decode(raw, pos)
        except json.JSONDecodeError:
            records = []
            break
        records.extend(collect(item))
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if pos < len(raw) and raw[pos] == ",":
            pos += 1
    if records:
        return records
    records = []
    for line in raw.splitlines():
        record = normalize_session_import_record(line.strip())
        if record:
            records.append(record)
    return records


def build_sub2api_json(record: dict) -> dict:
    access_claims = decode_jwt_payload(str(record.get("access_token") or ""))
    id_claims = decode_jwt_payload(str(record.get("id_token") or ""))
    access_auth = get_nested_record(access_claims, "https://api.openai.com/auth")
    access_profile = get_nested_record(access_claims, "https://api.openai.com/profile")
    expires_at = parse_expired_time(str(record.get("expired") or "")) or int(access_claims.get("exp") or 0)
    issued_at = int(access_claims.get("iat") or 0)
    expires_in = max(expires_at - issued_at, 0) if expires_at and issued_at else 864000
    email_addr = first_non_empty(record.get("email"), access_profile.get("email"), id_claims.get("email"), access_claims.get("email"))
    sub = first_non_empty(access_claims.get("sub"), id_claims.get("sub"))
    return {
        "data": {
            "type": "sub2api-data",
            "version": 1,
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "proxies": [],
            "accounts": [{
                "name": email_addr or f"openai-{int(time.time())}",
                "platform": "openai",
                "type": "oauth",
                "credentials": {
                    "access_token": str(record.get("access_token") or ""),
                    "chatgpt_account_id": first_non_empty(record.get("account_id"), access_auth.get("chatgpt_account_id")),
                    "chatgpt_user_id": first_non_empty(access_auth.get("chatgpt_user_id"), access_auth.get("user_id"), access_claims.get("sub")),
                    "expires_at": expires_at,
                    "expires_in": expires_in,
                    "organization_id": resolve_organization_id(id_claims, access_claims),
                    "refresh_token": str(record.get("refresh_token") or ""),
                },
                "extra": {"email": email_addr, "sub": sub},
                "concurrency": 10,
                "priority": 1,
                "rate_multiplier": 1,
                "auto_pause_on_expired": True,
            }],
        },
        "skip_default_group_bind": True,
    }


def build_sub2api_account(record: dict) -> dict:
    access_claims = decode_jwt_payload(str(record.get("access_token") or ""))
    id_claims = decode_jwt_payload(str(record.get("id_token") or ""))
    access_auth = get_nested_record(access_claims, "https://api.openai.com/auth")
    id_auth = get_nested_record(id_claims, "https://api.openai.com/auth")
    access_profile = get_nested_record(access_claims, "https://api.openai.com/profile")
    expires_at = parse_expired_time(str(record.get("expired") or "")) or int(access_claims.get("exp") or 0)
    issued_at = int(access_claims.get("iat") or 0)
    expires_in = max(expires_at - issued_at, 0) if expires_at and issued_at else 864000
    email_addr = first_non_empty(record.get("email"), access_profile.get("email"), id_claims.get("email"), access_claims.get("email"))
    plan_type = first_non_empty(record.get("plan_type"), access_auth.get("chatgpt_plan_type"), id_auth.get("chatgpt_plan_type"))
    return {
        "name": email_addr or f"openai-{int(time.time())}",
        "platform": "openai",
        "type": "oauth",
        "credentials": {
            "access_token": str(record.get("access_token") or ""),
            "chatgpt_account_id": first_non_empty(record.get("account_id"), access_auth.get("chatgpt_account_id"), id_auth.get("chatgpt_account_id")),
            "chatgpt_user_id": first_non_empty(access_auth.get("chatgpt_user_id"), id_auth.get("chatgpt_user_id"), access_auth.get("user_id"), access_claims.get("sub")),
            "client_id": DEFAULT_CLIENT_ID,
            "email": email_addr,
            "expires_at": expires_at,
            "expires_in": expires_in,
            "id_token": str(record.get("id_token") or ""),
            "organization_id": resolve_organization_id(id_claims, access_claims),
            "plan_type": plan_type,
            "refresh_token": str(record.get("refresh_token") or ""),
        },
        "extra": {"email": email_addr},
        "concurrency": 10,
        "priority": 1,
        "rate_multiplier": 1,
        "auto_pause_on_expired": True,
    }


def build_sub2api_export(records: list[dict]) -> dict:
    accounts = [build_sub2api_account(record) for record in records]
    return {
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "proxies": [],
        "accounts": accounts,
    }


def _normalized_account_field(key: object) -> str:
    """Normalize API keys such as ``planType`` and ``isPlusUser``."""
    text = re.sub(r"(?<!^)(?=[A-Z])", "_", str(key or ""))
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def infer_account_type_from_payload(payload) -> tuple[str, str]:
    """Infer the strongest plan evidence from an arbitrary account response."""
    found_free = ""
    found_paid = ""
    found_team = ""
    stack = [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            normalized = {
                _normalized_account_field(key): (key, value)
                for key, value in item.items()
            }
            for key in (
                "is_paid_subscription_active",
                "has_active_subscription",
                "is_plus_user",
                "is_subscribed",
                "is_plus",
                "has_plus",
            ):
                entry = normalized.get(key)
                if not entry:
                    continue
                original_key, value = entry
                if value is True:
                    found_paid = found_paid or f"{original_key}=true"
                elif value is False:
                    found_free = found_free or f"{original_key}=false"
            for key in ("is_team", "is_enterprise", "is_business", "has_workspace"):
                entry = normalized.get(key)
                if entry and entry[1] is True:
                    found_team = found_team or f"{entry[0]}=true"
            for key in (
                "subscription_plan",
                "plan_type",
                "plan",
                "account_type",
                "account_plan",
                "account_tier",
                "subscription_tier",
                "current_plan",
                "product_name",
                "sku",
                "subscription",
                "product",
                "name",
            ):
                entry = normalized.get(key)
                if not entry:
                    continue
                original_key, value = entry
                if not isinstance(value, str):
                    continue
                text = value.lower()
                normalized_text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
                if key == "name" and normalized_text not in {
                    "free", "guest", "none", "no_plan", "basic", "plus", "pro", "team",
                    "enterprise", "business", "workspace", "edu", "chatgptplusplan",
                }:
                    continue
                evidence = f"{original_key}={value}"
                if any(word in text for word in ("team", "enterprise", "business", "workspace", "edu")):
                    found_team = found_team or evidence
                elif any(word in text for word in ("plus", "pro", "chatgptplusplan", "paid")):
                    found_paid = found_paid or evidence
                elif any(word in text for word in ("free", "guest", "none", "no_plan", "basic")):
                    found_free = found_free or evidence
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    if found_team:
        return "team", found_team
    if found_paid:
        return "plus", found_paid
    return ("free", found_free) if found_free else ("", "未发现明确套餐字段")


def detect_account_type_from_access_token(access_token: str) -> tuple[str, str]:
    """从 OpenAI Access Token（JWT）声明直接判断账号类型（Plus/Free/Team）。

    OpenAI 的 access token 在 https://api.openai.com/auth 声明里带有
    chatgpt_plan_type 字段（当前实测取值：free / plus；team / pro 等按关键字兼容），
    无需联网、秒级返回。老版本 token 若没有该字段，回退检查
    profile.gpt_plus_subscriber / chatgpt.is_paid_subscription_active / subscription_plan。
    返回 (account_type, detail)；判断不出时 account_type 为空字符串。
    """
    claims = decode_jwt_payload(access_token)
    auth = get_nested_record(claims, "https://api.openai.com/auth")
    plan_type = str(auth.get("chatgpt_plan_type") or "").strip().lower()
    if not plan_type:
        profile = get_nested_record(claims, "https://api.openai.com/profile")
        chatgpt = get_nested_record(claims, "https://api.openai.com/chatgpt")
        paid_evidence = ""
        free_evidence = ""
        for source in (profile, chatgpt):
            for key in ("gpt_plus_subscriber", "is_paid_subscription_active", "is_plus_user", "is_subscribed"):
                if source.get(key) is True:
                    paid_evidence = paid_evidence or f"{key}=true"
                elif source.get(key) is False:
                    free_evidence = free_evidence or f"{key}=false"
            candidate = str(source.get("subscription_plan") or "").strip().lower()
            if candidate and not plan_type:
                plan_type = candidate
        if paid_evidence:
            return "plus", paid_evidence
        if free_evidence:
            return "free", free_evidence
    if any(word in plan_type for word in ("plus", "pro")):
        return "plus", f"chatgpt_plan_type={plan_type}"
    if any(word in plan_type for word in ("team", "enterprise", "business", "biz", "edu")):
        return "team", f"chatgpt_plan_type={plan_type}"
    if any(word in plan_type for word in ("free", "guest", "none", "no_plan")):
        return "free", f"chatgpt_plan_type={plan_type}"
    if plan_type:
        return "", f"未识别的 chatgpt_plan_type={plan_type}"
    return "", "AT 声明中未找到 chatgpt_plan_type"


_PROXY_TRANSPORT_ERROR_MARKERS = (
    "failed to connect",
    "connection refused",
    "connection reset",
    "recv failure",
    "proxy",
    "407",
    "timeout",
    "timed out",
    "10054",
    "connectionreseterror",
    "tls connect error",
    "openssl_internal",
    "curl: (35)",
    "curl: (56)",
    "connect tunnel failed",
    "502 bad gateway",
)


def _is_proxy_transport_failure(exc: Exception | str) -> bool:
    text = str(exc or "").lower()
    return any(marker in text for marker in _PROXY_TRANSPORT_ERROR_MARKERS)


def _new_chatgpt_probe_http_session():
    if CurlCffiSession is not None:
        session = None
        candidates: list[str] = []
        for item in (WIN_CHROME_IMPERSONATE, *WIN_CHROME_IMPERSONATE_FALLBACKS):
            key = str(item or "").strip()
            if key and key not in candidates:
                candidates.append(key)
        for target in candidates:
            try:
                session = CurlCffiSession(impersonate=target)
                break
            except Exception:
                continue
        if session is None:
            session = CurlCffiSession()
    else:
        session = requests.Session()
    if hasattr(session, "trust_env"):
        session.trust_env = False
    return session


def _safe_session_mapping(value) -> dict:
    if isinstance(value, dict):
        return dict(value)
    items = getattr(value, "items", None)
    if callable(items):
        try:
            pairs = items()
            if isinstance(pairs, (list, tuple, set)) or hasattr(pairs, "__iter__"):
                return {str(k): v for k, v in pairs}
        except Exception:
            return {}
    return {}


def _build_chatgpt_probe_session(access_token: str, proxy_url: str = "", storage_state_json: str | dict = ""):
    token = extract_access_token_from_session_text(access_token) or str(access_token or "").strip()
    if not token:
        raise RuntimeError("当前账号没有 Access Token，请先注册并获取 Session 信息")
    storage_state = storage_state_json if isinstance(storage_state_json, dict) else {}
    if not storage_state and str(storage_state_json or "").strip():
        try:
            parsed_storage = json.loads(str(storage_state_json))
            storage_state = parsed_storage if isinstance(parsed_storage, dict) else {}
        except Exception:
            storage_state = {}
    stored_cookies = storage_state.get("cookies") if isinstance(storage_state, dict) else []
    if not isinstance(stored_cookies, list):
        stored_cookies = []
    device_id = next(
        (
            str(cookie.get("value") or "")
            for cookie in stored_cookies
            if isinstance(cookie, dict)
            and str(cookie.get("name") or "") == "oai-did"
            and "chatgpt.com" in str(cookie.get("domain") or "")
            and str(cookie.get("value") or "")
        ),
        str(uuid.uuid4()),
    )
    session = _new_chatgpt_probe_http_session()
    session.headers.update({
        "User-Agent": WIN_CHROME_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": WIN_CHROME_ACCEPT_LANGUAGE,
        "Authorization": f"Bearer {token}",
        "Origin": CHATGPT_BASE_URL,
        "Referer": f"{CHATGPT_BASE_URL}/",
        "Content-Type": "application/json",
        "oai-device-id": device_id,
        "oai-language": WIN_CHROME_OAI_LANGUAGE,
        "sec-ch-ua": WIN_CHROME_SEC_CH_UA,
        "sec-ch-ua-mobile": WIN_CHROME_SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": WIN_CHROME_SEC_CH_UA_PLATFORM,
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    })
    now = time.time()
    for cookie in stored_cookies:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        value = str(cookie.get("value") or "")
        domain = str(cookie.get("domain") or "")
        path = str(cookie.get("path") or "/") or "/"
        expires = cookie.get("expires")
        if not name or not value or not domain or "chatgpt.com" not in domain.lower():
            continue
        try:
            if expires not in (None, "", -1) and float(expires) > 0 and float(expires) <= now:
                continue
        except Exception:
            pass
        try:
            session.cookies.set(name, value, domain=domain, path=path)
        except Exception:
            continue
    if not any(
        isinstance(cookie, dict)
        and str(cookie.get("name") or "") == "oai-did"
        and "chatgpt.com" in str(cookie.get("domain") or "")
        for cookie in stored_cookies
    ):
        session.cookies.set("oai-did", device_id, domain=".chatgpt.com", path="/")
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    return session


def _probe_session_get_with_transport_fallback(session, url: str, **kwargs):
    try:
        return session.get(url, **kwargs)
    except Exception as exc:
        if not _is_proxy_transport_failure(exc):
            raise
        retry = _new_chatgpt_probe_http_session()
        src_headers = _safe_session_mapping(getattr(session, "headers", None))
        if src_headers:
            retry.headers.update(src_headers)
        src_proxies = _safe_session_mapping(getattr(session, "proxies", None))
        if src_proxies:
            retry.proxies.update(src_proxies)
        src_cookies = _safe_session_mapping(getattr(session, "cookies", None))
        if src_cookies:
            retry.cookies.update(src_cookies)
        if hasattr(retry, "trust_env"):
            retry.trust_env = bool(getattr(session, "trust_env", False))
        try:
            return retry.get(url, **kwargs)
        finally:
            close = getattr(retry, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass


def detect_openai_account_type_from_access_token(
    access_token: str,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    *,
    session_factory=None,
    session_get=None,
) -> tuple[str, str]:
    """Resolve an account type from a saved Session token.

    Imported Session records commonly contain an Access Token but no RT. The
    JWT claims are used first; opaque/claim-light tokens fall back to the same
    authenticated account endpoints used by the rest of the application.
    """
    token = str(access_token or "").strip()
    if not token:
        return "", "missing_access_token"
    token_type, detail = detect_account_type_from_access_token(token)
    if token_type:
        return token_type, f"access_token -> {detail}"

    try:
        build_session = session_factory or _build_chatgpt_probe_session
        do_get = session_get or _probe_session_get_with_transport_fallback

        session = build_session(token, proxy_url, storage_state_json)
        auth_claim = get_nested_record(decode_jwt_payload(token), "https://api.openai.com/auth")
        account_id = first_non_empty(auth_claim.get("chatgpt_account_id"), auth_claim.get("account_id"))
        headers = openai_browser_headers({
            "accept": "application/json",
            "authorization": f"Bearer {token}",
            "origin": CHATGPT_BASE_URL,
            "referer": f"{CHATGPT_BASE_URL}/",
        })
        if account_id:
            headers["chatgpt-account-id"] = account_id
        endpoints = [
            f"{CHATGPT_BASE_URL}/backend-api/me",
            f"{CHATGPT_BASE_URL}/backend-api/accounts/check/v4-2023-04-27",
        ]
        if account_id:
            endpoints.append(f"{CHATGPT_BASE_URL}/backend-api/accounts/{account_id}/subscription")
        errors: list[str] = []
        try:
            for endpoint in endpoints:
                try:
                    response = do_get(
                        session,
                        endpoint,
                        headers=headers,
                        timeout=30,
                    )
                    if not response.ok:
                        errors.append(f"{endpoint}: HTTP {response.status_code}")
                        continue
                    detected, detected_detail = infer_account_type_from_payload(response.json())
                    if detected:
                        return detected, f"{endpoint} -> {detected_detail}"
                except Exception as exc:
                    errors.append(f"{endpoint}: {type(exc).__name__}")
        finally:
            close = getattr(session, "close", None)
            if callable(close):
                close()
        suffix = f" ({' | '.join(errors[-2:])})" if errors else ""
        return "", f"未找到可确认的套餐字段{suffix}"
    except Exception as exc:
        return "", f"access_token_probe_{type(exc).__name__}"


def _jwt_timestamp_text(value) -> str:
    try:
        timestamp = int(value or 0)
    except (TypeError, ValueError):
        return ""
    if timestamp <= 0:
        return ""
    try:
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return ""


def parse_access_token_account_info(access_token: str) -> dict:
    """离线解析 AT 中可用的账号身份与套餐信息。"""
    claims = decode_jwt_payload(access_token)
    if not claims:
        return {}
    auth = get_nested_record(claims, "https://api.openai.com/auth")
    profile = get_nested_record(claims, "https://api.openai.com/profile")
    chatgpt = get_nested_record(claims, "https://api.openai.com/chatgpt")
    account_type, detail = detect_account_type_from_access_token(access_token)
    return {
        "email": first_non_empty(profile.get("email"), auth.get("email"), claims.get("email")),
        "name": first_non_empty(profile.get("name"), claims.get("name")),
        "account_id": first_non_empty(auth.get("chatgpt_account_id"), auth.get("account_id")),
        "user_id": first_non_empty(auth.get("chatgpt_user_id"), auth.get("user_id"), claims.get("sub")),
        "organization_id": resolve_organization_id({}, claims),
        "plan_type": first_non_empty(auth.get("chatgpt_plan_type"), profile.get("subscription_plan"), chatgpt.get("subscription_plan")),
        "account_type": account_type,
        "issued_at": _jwt_timestamp_text(claims.get("iat")),
        "expires_at": _jwt_timestamp_text(claims.get("exp")),
        "detail": detail,
    }


def apply_access_token_account_info(account: MailAccount | None, session_payload: dict) -> tuple[dict, bool]:
    """解析 Session 的 AT，写回账号信息并自动同步账号类型。"""
    if not isinstance(session_payload, dict):
        return {}, False
    access_token = str(session_payload.get("access_token") or "").strip()
    if not access_token:
        access_token = find_access_token(session_payload)
    info = parse_access_token_account_info(access_token)
    if not info:
        return {}, False
    changed = session_payload.get("account_info") != info
    session_payload["account_info"] = info
    account_type = str(info.get("account_type") or "")
    if account is not None and account_type and account.account_type != account_type:
        # Multi-workspace Team accounts often hold a personal-space JWT whose plan_type is "free";
        # do not downgrade an already-verified "team" account back to "free" on token refresh.
        if not (str(account.account_type or "").lower() == "team" and account_type.lower() == "free"):
            account.account_type = account_type
            changed = True
    return info, changed


def detect_openai_account_type(openai_rt: str, proxy_url: str = "") -> tuple[str, str, str]:
    token_payload = refresh_openai_access_token(openai_rt, proxy_url)
    access_token = str(token_payload.get("access_token") or "")
    new_rt = str(token_payload.get("refresh_token") or openai_rt)
    account_type, detail = detect_openai_account_type_from_access_token(access_token, proxy_url)
    if account_type:
        return account_type, detail, new_rt
    raise RuntimeError("无法判断 Free/Plus: " + detail)
