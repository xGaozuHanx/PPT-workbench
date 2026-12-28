"""Application service for settings masking, HeroSMS checks, backups, maintenance, and TOTP tools."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import dataclasses
import ipaddress
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from adapters import hero_sms
from adapters.hero_sms import HERO_SMS_OPENAI_SERVICE, HeroSmsClient, HeroSmsConfig
from core.totp_2fa import generate_totp, normalize_totp_secret, parse_totp_account_line
from workbench import __version__
from workbench.storage import migrate_legacy_state

if TYPE_CHECKING:
    from workbench.api.context import WorkbenchRuntime


class SettingsServiceError(Exception):
    """Domain/application error raised by SettingsService and translated to HTTP by the route layer."""

    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


_MASK_PREFIX = "••••"
_SECRET_SETTING_KEYS: tuple[str, ...] = (
    "hero_sms_api_key",
)
_SYNTHETIC_SET_KEYS: frozenset[str] = frozenset(f"{k}_set" for k in _SECRET_SETTING_KEYS)
_HERO_SMS_COUNTRIES_TTL = 600.0
_HERO_SMS_QUOTES_TTL = 30.0
_HERO_SMS_CACHE_LOCK = threading.Lock()

_ORIG_HOOKS: dict[str, Any] = {
    "hero_sms": hero_sms,
    "HeroSmsClient": HeroSmsClient,
    "migrate_legacy_state": migrate_legacy_state,
}


def _rs_hook(name: str, default: Any) -> Any:
    """Resolve optional test monkeypatches applied on ``workbench.api.routes_settings``."""
    orig = _ORIG_HOOKS.get(name)
    mod = sys.modules.get("workbench.api.routes_settings")
    if mod is not None:
        attr = getattr(mod, name, None)
        if attr is not None and attr is not orig:
            return attr
    return default


def _mask_secret_value(raw: Any) -> tuple[str, bool]:
    val = str(raw or "").strip()
    if not val:
        return "", False
    if len(val) > 4:
        return f"{_MASK_PREFIX}{val[-4:]}", True
    return _MASK_PREFIX, True


def _mask_settings_values(values: dict[str, Any]) -> dict[str, Any]:
    out = dict(values or {})
    for key in _SECRET_SETTING_KEYS:
        masked, is_set = _mask_secret_value(out.get(key))
        if key in out or key == "hero_sms_api_key":
            out[key] = masked
            out[f"{key}_set"] = is_set
    return out


def _prepare_settings_update(incoming: dict[str, Any]) -> dict[str, Any]:
    filtered: dict[str, Any] = {}
    for k, v in (incoming or {}).items():
        if k in _SYNTHETIC_SET_KEYS:
            continue
        if k in _SECRET_SETTING_KEYS and isinstance(v, str) and v.strip().startswith(_MASK_PREFIX):
            # Preserve existing secret stored in SQLite when masked placeholder is echoed back
            continue
        filtered[k] = v
    return filtered


def _is_trusted_hero_sms_host(host: str) -> bool:
    h = str(host or "").strip().lower().rstrip(".")
    if not h:
        return False
    return (
        h == "hero-sms.com"
        or h.endswith(".hero-sms.com")
        or h == "api.sms-activate.org"
        or h == "sms-activate.io"
        or h.endswith(".sms-activate.io")
        or h == "sms-activate.org"
        or h.endswith(".sms-activate.org")
    )


def _validate_hero_sms_base_url(base_url: str, *, using_saved_key: bool) -> str:
    parsed = urlsplit(str(base_url or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise SettingsServiceError("HeroSMS 接口地址必须使用 https:// 协议", status_code=400)
    if parsed.username or parsed.password:
        raise SettingsServiceError("HeroSMS 接口地址不允许包含内嵌认证信息", status_code=400)
    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal", ".localhost")):
        raise SettingsServiceError("HeroSMS 接口地址不允许指向本机或内网主机", status_code=400)
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    ):
        raise SettingsServiceError("HeroSMS 接口地址不允许指向内网或回环 IP", status_code=400)
    if not _is_trusted_hero_sms_host(host) and using_saved_key:
        raise SettingsServiceError(
            "非官方白名单 HeroSMS 地址禁止自动携带已保存的 API Key，请显式传入 API Key 或使用官方域名",
            status_code=400,
        )
    return str(base_url).strip()


def _resolve_hero_sms_client(
    *,
    api_key: str,
    base_url: str,
    default_country: int,
    max_price: float,
) -> HeroSmsClient:
    client_cls = _rs_hook("HeroSmsClient", HeroSmsClient)
    hero_mod = _rs_hook("hero_sms", hero_sms)
    factory = getattr(hero_mod, "get_hero_sms_client", None) if client_cls is HeroSmsClient else None
    if callable(factory):
        try:
            client = factory(api_key=api_key, base_url=base_url)
            if getattr(client, "config", None) is not None:
                client.config.default_country = default_country
                client.config.max_price = max_price
            return client
        except TypeError:
            try:
                return factory(
                    HeroSmsConfig(
                        api_key=api_key,
                        base_url=base_url,
                        default_country=default_country,
                        max_price=max_price,
                    )
                )
            except Exception:
                pass
    return client_cls(
        HeroSmsConfig(
            api_key=api_key,
            base_url=base_url,
            default_country=default_country,
            max_price=max_price,
        ),
        log_func=lambda _msg: None,
    )


def compute_totp_batch(text: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(str(text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        account = ""
        password = ""
        secret = ""
        try:
            rec = parse_totp_account_line(line)
            account, password, secret = rec.account, rec.password, rec.secret
        except ValueError:
            try:
                secret = normalize_totp_secret(line)
                account = f"密钥 #{idx}"
            except ValueError as exc:
                invalid.append({"line": idx, "text": line[:40], "error": str(exc)})
                continue
        try:
            code, remaining = generate_totp(secret)
            items.append(
                {
                    "account": account,
                    "password": password,
                    "code": code,
                    "remaining": remaining,
                    "ok": True,
                }
            )
        except Exception as exc:
            items.append({"account": account, "code": "", "remaining": 0, "ok": False, "error": str(exc)})
    return {"items": items, "invalid_lines": invalid}


class SettingsService:
    """Orchestrates settings, health, provider balance/status checks, backups, maintenance, and legacy migration."""

    def __init__(self, rt: WorkbenchRuntime) -> None:
        self.rt = rt

    def _get_hero_sms_cache(
        self,
        cache: dict[tuple[Any, ...], tuple[float, Any]] | None = None,
    ) -> dict[tuple[Any, ...], tuple[float, Any]]:
        if cache is not None:
            return cache
        rt_cache = getattr(self.rt, "_hero_sms_status_cache", None)
        if rt_cache is None:
            rt_cache = {}
            setattr(self.rt, "_hero_sms_status_cache", rt_cache)
        return rt_cache

    def get_health(self) -> dict[str, Any]:
        stats = self.rt.accounts.get_stats()
        get_metrics = getattr(self.rt.engine, "get_runtime_metrics", None)
        get_subs = getattr(self.rt.bus, "subscriber_count", None)
        return {
            "ok": True,
            "version": __version__,
            "db_path": str(self.rt.db.db_path),
            "active_tasks": len(self.rt.engine.active_task_ids()),
            "runtime": get_metrics() if callable(get_metrics) else {},
            "sse_subscribers": get_subs() if callable(get_subs) else 0,
            "stats": stats,
            "rt_keeper": self.rt.rt_keeper.get_status(),
        }

    def get_settings(self) -> dict[str, Any]:
        return {
            "values": _mask_settings_values(self.rt.settings.get_all()),
            "rebind_count": len(self.rt.settings.list_rebind_requests()),
            "db_path": str(self.rt.db.db_path),
            "legacy_migrated_at": self.rt.db.get_meta("legacy_migrated_at"),
        }

    def update_settings(self, values: dict[str, Any] | None) -> dict[str, Any]:
        if values:
            to_save = _prepare_settings_update(values)
            if to_save:
                self.rt.settings.set_many(to_save)
                self.rt.bus.emit_log(f"已保存 {len(to_save)} 项系统设置")
                notify_keeper = getattr(self.rt.rt_keeper, "notify_config_changed", None)
                if callable(notify_keeper):
                    notify_keeper()
                else:
                    inv = getattr(self.rt.rt_keeper, "invalidate_cache", None)
                    if callable(inv):
                        inv()
                mon = getattr(self.rt, "business_monitor", None)
                notify_mon = getattr(mon, "notify_config_changed", None)
                if callable(notify_mon):
                    notify_mon()
        return {"ok": True, "values": _mask_settings_values(self.rt.settings.get_all())}

    def precheck_proxies(
        self,
        *,
        proxies: list[str],
        local_proxy: str = "",
        check_stripe: bool = False,
        concurrency: int = 10,
    ) -> dict[str, Any]:
        cleaned = [str(p or "").strip() for p in (proxies or []) if str(p or "").strip()]
        if not cleaned:
            return {"items": [], "healthy": 0, "total": 0}
        lp = self.rt.proxies.local_proxy(local_proxy)

        def _probe(raw: str) -> dict[str, Any]:
            try:
                with self.rt.proxies.open_chain(local_proxy=lp, dynamic_proxy=raw) as cfg:
                    info = self.rt.proxies.check_proxy_health(cfg.chain_url, check_stripe=check_stripe)
                return {"proxy": raw, **info}
            except Exception as exc:
                return {"proxy": raw, "success": False, "error": str(exc)[:240]}
            finally:
                close_fn = getattr(self.rt.db, "close_current_thread", None)
                if callable(close_fn):
                    close_fn()

        workers = max(1, min(int(concurrency or 10), len(cleaned), 50))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            items = list(ex.map(_probe, cleaned))
        healthy = sum(1 for item in items if item.get("success"))
        return {"items": items, "healthy": healthy, "total": len(items)}

    def get_hero_sms_status(
        self,
        *,
        api_key: str = "",
        base_url: str = "",
        max_price: float | None = None,
        cache: dict[tuple[Any, ...], tuple[float, Any]] | None = None,
    ) -> dict[str, Any]:
        saved = self.rt.settings.get_all()

        raw_req_key = str(api_key or "").strip()
        explicit_api_key = "" if raw_req_key.startswith(_MASK_PREFIX) else raw_req_key
        using_saved_key = not bool(explicit_api_key)
        resolved_api_key = explicit_api_key or str(saved.get("hero_sms_api_key") or "").strip()
        if not resolved_api_key:
            raise SettingsServiceError("请先填写 HeroSMS API Key", status_code=400)

        resolved_base_url = (
            str(base_url or saved.get("hero_sms_base_url") or "").strip()
            or "https://hero-sms.com/stubs/handler_api.php"
        )
        resolved_base_url = _validate_hero_sms_base_url(resolved_base_url, using_saved_key=using_saved_key)

        if max_price is not None:
            resolved_max_price = max(0.0, float(max_price))
        else:
            try:
                resolved_max_price = max(0.0, float(saved.get("hero_sms_max_price") or 0.0))
            except (TypeError, ValueError):
                resolved_max_price = 0.0
        try:
            default_country = max(0, int(saved.get("hero_sms_default_country") or 0))
        except (TypeError, ValueError):
            default_country = 0

        def _mask(text: str) -> str:
            return str(text or "").replace(resolved_api_key, "***")

        client = _resolve_hero_sms_client(
            api_key=resolved_api_key,
            base_url=resolved_base_url,
            default_country=default_country,
            max_price=resolved_max_price,
        )

        warnings: list[str] = []
        # Serial calls with short TTL caching for countries/quotes to avoid triggering HeroSMS 429 bursts
        try:
            balance = float(client.get_balance())
        except Exception as exc:
            detail = _mask(str(exc))
            status_code = 400 if any(tok in detail for tok in ("BAD_KEY", "无效", "BANNED")) else 502
            raise SettingsServiceError(detail or "HeroSMS 获取余额失败", status_code=status_code) from exc

        status_cache = self._get_hero_sms_cache(cache)
        now_mono = time.monotonic()

        countries_key = ("countries", resolved_base_url)
        countries_map = None
        with _HERO_SMS_CACHE_LOCK:
            cached = status_cache.get(countries_key)
            if cached is not None and (now_mono - cached[0]) < _HERO_SMS_COUNTRIES_TTL:
                countries_map = cached[1]
        if countries_map is None:
            try:
                countries_map = client.get_countries()
                if countries_map:
                    with _HERO_SMS_CACHE_LOCK:
                        status_cache[countries_key] = (time.monotonic(), countries_map)
            except Exception as exc:
                countries_map = {}
                warnings.append(f"国家名称拉取失败（{_mask(str(exc))}）")

        quotes_key = ("quotes", resolved_base_url, HERO_SMS_OPENAI_SERVICE)
        quotes = None
        with _HERO_SMS_CACHE_LOCK:
            cached_q = status_cache.get(quotes_key)
            if cached_q is not None and (now_mono - cached_q[0]) < _HERO_SMS_QUOTES_TTL:
                quotes = cached_q[1]
        if quotes is None:
            try:
                quotes = client.get_price_quotes(HERO_SMS_OPENAI_SERVICE, 0)
                if quotes:
                    with _HERO_SMS_CACHE_LOCK:
                        status_cache[quotes_key] = (time.monotonic(), quotes)
            except Exception as exc:
                quotes = []
                warnings.append(f"实时报价拉取失败（{_mask(str(exc))}）")

        countries_summary = client.build_country_quotes_summary(
            quotes,
            countries_map,
            max_price=resolved_max_price,
            include_out_of_stock=True,
        )
        in_stock_count = sum(1 for item in countries_summary if item.get("in_stock"))
        return {
            "ok": True,
            "balance": round(balance, 4),
            "currency": "USD",
            "service": HERO_SMS_OPENAI_SERVICE,
            "default_country": default_country,
            "max_price": resolved_max_price,
            "total_countries": len(countries_summary),
            "in_stock_countries": in_stock_count,
            "countries": countries_summary,
            "warning": "；".join(warnings),
        }

    def get_rt_keeper_status(self) -> dict[str, Any]:
        return self.rt.rt_keeper.get_status()

    def trigger_rt_keeper_now(self) -> dict[str, Any]:
        res = self.rt.rt_keeper.run_once(force=True)
        try:
            status = self.rt.rt_keeper.get_status(force_refresh=True)
        except TypeError:
            status = self.rt.rt_keeper.get_status()
        return {**res, "status": status}

    def force_migrate_legacy(self) -> dict[str, Any]:
        migrate_fn = _rs_hook("migrate_legacy_state", migrate_legacy_state)
        report = migrate_fn(self.rt.db)
        self.rt.bus.emit_log(
            f"手动同步 state.json 完成：{report.accounts_count} 账号 / {report.sessions_count} Session"
        )
        self.rt.bus.publish("accounts_changed", {"migrated": True})
        return dataclasses.asdict(report)

    def list_backups(self) -> dict[str, Any]:
        return self.rt.backups.get_status()

    def create_backup(
        self,
        *,
        label: str = "manual",
        compress: bool = True,
        max_keep: int | None = None,
    ) -> dict[str, Any]:
        try:
            info = self.rt.backups.create_backup(
                label=label,
                compress=compress,
                verify=True,
                max_keep=max_keep,
            )
        except Exception as exc:
            raise SettingsServiceError(f"创建热备失败: {exc}", status_code=500) from exc
        size_mb = info.size_bytes / (1024 * 1024)
        self.rt.bus.emit_log(f"SQLite 热备已创建：{info.filename}（{size_mb:.2f} MB）")
        return {
            "ok": True,
            "backup": info.to_dict(),
            "status": self.rt.backups.get_status(),
        }

    def resolve_backup_download(self, filename: str) -> tuple[Path, str]:
        try:
            target = self.rt.backups.resolve_backup_path(filename)
        except ValueError as exc:
            raise SettingsServiceError(str(exc), status_code=400) from exc
        except FileNotFoundError as exc:
            raise SettingsServiceError(str(exc), status_code=404) from exc
        media_type = "application/gzip" if target.name.endswith(".gz") else "application/x-sqlite3"
        return target, media_type

    def verify_backup(self, filename: str) -> dict[str, Any]:
        try:
            return self.rt.backups.verify_backup(filename)
        except ValueError as exc:
            raise SettingsServiceError(str(exc), status_code=400) from exc
        except FileNotFoundError as exc:
            raise SettingsServiceError(str(exc), status_code=404) from exc
        except Exception as exc:
            raise SettingsServiceError(f"校验热备失败: {exc}", status_code=500) from exc

    def restore_backup(self, filename: str) -> dict[str, Any]:
        if self.rt.engine.active_task_ids():
            raise SettingsServiceError(
                "当前有任务正在运行，请先停止任务后再恢复数据库备份",
                status_code=409,
            )
        try:
            result = self.rt.backups.restore_backup(filename, create_safety_backup=True)
        except ValueError as exc:
            raise SettingsServiceError(str(exc), status_code=400) from exc
        except FileNotFoundError as exc:
            raise SettingsServiceError(str(exc), status_code=404) from exc
        except Exception as exc:
            raise SettingsServiceError(f"恢复热备失败: {exc}", status_code=500) from exc
        self.rt.bus.emit_log(
            f"已从 SQLite 热备恢复：{filename}（恢复前保护备份：{result.get('safety_backup') or '-'}）",
            level="warn",
        )
        self.rt.bus.publish("accounts_changed", {"restored": True, "filename": filename})
        return {**result, "status": self.rt.backups.get_status()}

    def delete_backup(self, filename: str) -> dict[str, Any]:
        try:
            self.rt.backups.delete_backup(filename)
        except ValueError as exc:
            raise SettingsServiceError(str(exc), status_code=400) from exc
        except FileNotFoundError as exc:
            raise SettingsServiceError(str(exc), status_code=404) from exc
        self.rt.bus.emit_log(f"已删除 SQLite 热备：{filename}")
        return {"ok": True, "deleted": filename, "status": self.rt.backups.get_status()}

    def run_database_maintenance(
        self,
        *,
        clean_orphans: bool = True,
        sanitize_task_results: bool = True,
        max_event_logs: int = 3000,
        vacuum: bool = True,
        create_safety_backup: bool = True,
    ) -> dict[str, Any]:
        if vacuum and self.rt.engine.active_task_ids():
            raise SettingsServiceError(
                "当前有任务正在运行，请先等待任务结束后再执行数据库瘦身 VACUUM",
                status_code=409,
            )
        try:
            result = self.rt.backups.run_maintenance(
                clean_orphans=clean_orphans,
                sanitize_task_results=sanitize_task_results,
                max_event_logs=max_event_logs,
                vacuum=vacuum,
                create_safety_backup=create_safety_backup,
            )
        except Exception as exc:
            raise SettingsServiceError(f"数据库维护失败: {exc}", status_code=500) from exc
        saved_mb = result["saved_bytes"] / (1024 * 1024)
        self.rt.bus.emit_log(
            f"数据库瘦身完成：清理孤儿 Session {result['orphan_sessions_deleted']} 条、"
            f"脱敏任务记录 {result['task_items_sanitized']} 条、裁剪日志 {result['event_logs_pruned']} 条，"
            f"释放 {saved_mb:.2f} MB（保护快照：{result['safety_backup'] or '-'}）"
        )
        return {**result, "status": self.rt.backups.get_status()}

    @staticmethod
    def compute_totp_batch(text: str) -> dict[str, Any]:
        return compute_totp_batch(text)
