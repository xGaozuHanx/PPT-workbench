from __future__ import annotations

"""Sanitized network-metadata capture for the iCloud registration flow."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import uuid
from urllib.parse import urlparse

try:
    from core.paths import APP_DIR
except Exception:  # pragma: no cover
    APP_DIR = Path(__file__).resolve().parent.parent

DEFAULT_MAX_CAPTURE_FILES = 50
DEFAULT_CAPTURE_DIR = Path(APP_DIR) / "artifacts" / "icloud_auth_capture"


def is_icloud_auth_capture_enabled(enabled: bool | None = None) -> bool:
    """默认关闭 iCloud 认证抓包，仅当显式 enabled=True 或 ICLOUD_AUTH_CAPTURE=1 时开启。"""
    if enabled is not None:
        return bool(enabled)
    raw = str(os.environ.get("ICLOUD_AUTH_CAPTURE", "") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _is_empty_shell_capture_file(path: Path) -> bool:
    """判断是否为 0 字节或仅包含单条 capture_started 的空壳抓包文件。"""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size == 0:
        return True
    if size > 512:
        return False
    try:
        lines = [
            ln.strip()
            for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()
        ]
    except OSError:
        return False
    if not lines:
        return True
    if len(lines) == 1:
        try:
            rec = json.loads(lines[0])
            if isinstance(rec, dict) and rec.get("event") == "capture_started":
                return True
        except Exception:
            pass
    return False


def prune_capture_files(
    capture_dir: Path | str | None = None,
    *,
    keep: int = DEFAULT_MAX_CAPTURE_FILES,
    artifact_root: Path | str | None = None,
) -> dict[str, int]:
    """清理空壳抓包文件（0B 或仅含 capture_started），并按 mtime 保留最近 keep 份有效抓包。"""
    if capture_dir is not None:
        target_dir = Path(capture_dir)
    elif artifact_root is not None:
        target_dir = Path(artifact_root) / "artifacts" / "icloud_auth_capture"
    else:
        target_dir = Path(DEFAULT_CAPTURE_DIR)

    if not target_dir.is_dir():
        return {
            "empty_removed": 0,
            "rotated_removed": 0,
            "total_removed": 0,
            "bytes_freed": 0,
            "remaining": 0,
        }

    keep_n = max(0, int(keep))
    empty_removed = 0
    rotated_removed = 0
    bytes_freed = 0
    valid_files: list[tuple[int, str, Path, int]] = []

    for entry in target_dir.iterdir():
        if not entry.is_file() or entry.suffix.lower() != ".jsonl":
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        size = int(st.st_size)
        if _is_empty_shell_capture_file(entry):
            try:
                entry.unlink(missing_ok=True)
                empty_removed += 1
                bytes_freed += size
            except OSError:
                pass
            continue
        valid_files.append((int(st.st_mtime_ns), entry.name, entry, size))

    valid_files.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept = valid_files[:keep_n]
    for _mtime_ns, _name, path, size in valid_files[keep_n:]:
        try:
            path.unlink(missing_ok=True)
            rotated_removed += 1
            bytes_freed += size
        except OSError:
            pass

    return {
        "empty_removed": empty_removed,
        "rotated_removed": rotated_removed,
        "total_removed": empty_removed + rotated_removed,
        "bytes_freed": bytes_freed,
        "remaining": len(kept),
    }


@dataclass
class ICloudAuthCapture:
    path: str
    append_record: object
    evidence: dict


def _redact_body_text(value: str) -> str:
    """保留接口载荷结构用于逆向，同时脱敏邮箱、密码与令牌。"""
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "<email>", str(value or ""))
    text = re.sub(r'("password"\s*:\s*")[^"]*(")', r"\1<password>\2", text, flags=re.I)
    text = re.sub(r'("new_password"\s*:\s*")[^"]*(")', r"\1<password>\2", text, flags=re.I)
    text = re.sub(r"\b[A-Za-z0-9_-]{28,}\b", "<token>", text)
    return text[:700]


def install_icloud_auth_capture(
    context,
    *,
    email_addr: str,
    artifact_root: Path,
    chatgpt_base_url: str,
    chatgpt_paths: set[str],
    log,
    enabled: bool | None = None,
    max_files: int | None = None,
) -> ICloudAuthCapture | None:
    if not is_icloud_auth_capture_enabled(enabled):
        return None
    email_lower = str(email_addr or "").strip().lower()
    if not email_lower.endswith(("@icloud.com", "@me.com", "@mac.com")):
        return None

    capture_dir = Path(artifact_root) / "artifacts" / "icloud_auth_capture"
    capture_path = capture_dir / f"auth_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.jsonl"
    capture_lock = threading.Lock()
    file_created = False
    if max_files is not None:
        keep_limit = max(1, int(max_files))
    else:
        raw_keep = str(os.environ.get("ICLOUD_AUTH_CAPTURE_MAX_FILES", "") or "").strip()
        try:
            keep_limit = max(1, int(raw_keep)) if raw_keep else DEFAULT_MAX_CAPTURE_FILES
        except ValueError:
            keep_limit = DEFAULT_MAX_CAPTURE_FILES

    def append_record(record: dict) -> None:
        nonlocal file_created
        if not isinstance(record, dict) or not record:
            return
        try:
            payload = {"timestamp": datetime.now(timezone.utc).isoformat(), **record}
            first_write = False
            with capture_lock:
                if not file_created:
                    capture_dir.mkdir(parents=True, exist_ok=True)
                    first_write = True
                with capture_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
                file_created = True
            if first_write:
                prune_capture_files(capture_dir, keep=keep_limit)
        except Exception:
            pass

    chatgpt_host = str(urlparse(chatgpt_base_url).hostname or "chatgpt.com").casefold()
    capture_hosts = {"auth.openai.com", "sentinel.openai.com", "challenges.cloudflare.com", chatgpt_host}
    evidence = {
        "callback_observed": False,
        "session_observed": False,
        "sentinel_prepare_observed": False,
        "sentinel_finalize_observed": False,
        "account_probe_paths": [],
    }

    def is_callback_path(path: str) -> bool:
        return "callback" in str(path or "").casefold()

    def note_successful_path(host: str, path: str, status: int) -> None:
        if status >= 400:
            return
        if is_callback_path(path):
            evidence["callback_observed"] = True
        if host != chatgpt_host:
            return
        if path == "/api/auth/session":
            evidence["session_observed"] = True
        elif path == "/backend-api/sentinel/chat-requirements/prepare":
            evidence["sentinel_prepare_observed"] = True
        elif path == "/backend-api/sentinel/chat-requirements/finalize":
            evidence["sentinel_finalize_observed"] = True
        elif path in {
            "/backend-api/accounts/optimized/check",
            "/backend-api/accounts/check/v4-2023-04-27",
        }:
            paths = evidence.setdefault("account_probe_paths", [])
            if path not in paths:
                paths.append(path)

    def request_metadata(request) -> dict | None:
        try:
            parsed = urlparse(str(request.url or ""))
            host = str(parsed.hostname or "").casefold()
            if host not in capture_hosts:
                return None
            resource_type = str(request.resource_type or "")
            if resource_type not in {"document", "xhr", "fetch"}:
                return None
            path = str(parsed.path or "/")
            if path.startswith("/awe/api/v2/rum"):
                return None
            if host == chatgpt_host and path not in chatgpt_paths and not is_callback_path(path):
                return None
            metadata = {
                "method": str(request.method or ""),
                "host": host,
                "path": path,
                "resource_type": resource_type,
            }
            if str(request.method or "").upper() == "POST" and host == "auth.openai.com" and path.startswith("/api/accounts/"):
                # 记录注册链路关键 POST 的载荷结构（脱敏），用于 API 化注册
                try:
                    metadata["body"] = _redact_body_text(request.post_data or "")
                except Exception:
                    pass
            return metadata
        except Exception:
            return None

    def on_request(request) -> None:
        metadata = request_metadata(request)
        if metadata:
            append_record({"event": "request", **metadata})

    def on_response(response) -> None:
        metadata = request_metadata(response.request)
        if not metadata:
            return
        status = int(response.status)
        redirect_metadata = {}
        try:
            location = str((getattr(response, "headers", {}) or {}).get("location") or "")
            if location:
                redirect = urlparse(location)
                redirect_metadata = {
                    "redirect_host": str(redirect.hostname or "").casefold(),
                    "redirect_path": str(redirect.path or "/"),
                }
                if is_callback_path(redirect_metadata["redirect_path"]) and status < 400:
                    evidence["callback_observed"] = True
        except Exception:
            redirect_metadata = {}
        note_successful_path(str(metadata.get("host") or ""), str(metadata.get("path") or ""), status)
        append_record({"event": "response", "status": status, **metadata, **redirect_metadata})

    def on_request_failed(request) -> None:
        metadata = request_metadata(request)
        if metadata:
            failure = str(getattr(request, "failure", "") or "")[:240]
            append_record({"event": "request_failed", "failure": failure, **metadata})

    def redact_console_text(value: str) -> str:
        text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "<email>", str(value or ""))
        text = re.sub(r"\b[A-Za-z0-9_-]{32,}\b", "<token>", text)
        return text[:500]

    def attach_page(page) -> None:
        try:
            page.on(
                "console",
                lambda message: append_record({
                    "event": "console",
                    "level": str(message.type or ""),
                    "text": redact_console_text(message.text),
                }) if str(message.type or "") in {"error", "warning"} else None,
            )
            page.on(
                "pageerror",
                lambda error: append_record({
                    "event": "page_error",
                    "text": redact_console_text(str(error or "")),
                }),
            )
        except Exception:
            pass

    try:
        context.on("request", on_request)
        context.on("response", on_response)
        context.on("requestfailed", on_request_failed)
        context.on("page", attach_page)
        for existing_page in list(getattr(context, "pages", []) or []):
            attach_page(existing_page)
        log(f"[抓包] iCloud 认证请求元数据捕获已启用（延迟落盘）: {capture_path}")
        return ICloudAuthCapture(str(capture_path), append_record, evidence)
    except Exception:
        return None
