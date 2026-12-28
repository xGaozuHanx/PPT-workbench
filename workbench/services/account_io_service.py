"""Application service for account/session import, export bundles, and Codex auth ZIP packaging."""
from __future__ import annotations

import io
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import TYPE_CHECKING, Any

from workbench.infra import (
    EXPORT_FORMATS,
    build_export_bundle,
    import_accounts_from_text,
    import_sessions_from_text,
    split_emails_preview,
)
from workbench.protocol import (
    generate_codex_auth_for_account,
    generate_codex_oauth_auth_for_account,
)

if TYPE_CHECKING:
    from workbench.api.context import WorkbenchRuntime


class AccountIOError(Exception):
    """Domain/application error raised by AccountIOService and translated to HTTP by the route layer."""

    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


_ORIG_HOOKS: dict[str, Any] = {
    "generate_codex_auth_for_account": generate_codex_auth_for_account,
    "generate_codex_oauth_auth_for_account": generate_codex_oauth_auth_for_account,
}


def _ra_hook(name: str, default: Any) -> Any:
    """Resolve test monkeypatches injected on ``routes_accounts`` or ``routes_accounts_io``."""
    orig = _ORIG_HOOKS.get(name)
    for mod_name in ("workbench.api.routes_accounts", "workbench.api.routes_accounts_io"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            attr = getattr(mod, name, None)
            if attr is not None and attr is not orig:
                return attr
    return default


def _persist_codex_oauth_artifacts(rt: WorkbenchRuntime, email: str, result: dict[str, Any]) -> None:
    """Persist rotated RT and fresh session tokens immediately so RT rotation is never lost."""
    persist = result.pop("_persist", None)
    if not isinstance(persist, dict):
        return
    refreshed_session = persist.get("refreshed_session")
    if isinstance(refreshed_session, dict) and refreshed_session:
        rt.accounts.upsert_session(email, refreshed_session, merge=True)
    sess_patch: dict[str, Any] = {}
    if persist.get("storage_state_json"):
        sess_patch["storage_state_json"] = persist["storage_state_json"]
    if persist.get("access_token"):
        sess_patch["oauth_access_token"] = persist["access_token"]
    if persist.get("id_token"):
        sess_patch["id_token"] = persist["id_token"]
    if persist.get("refresh_token"):
        sess_patch["openai_rt"] = persist["refresh_token"]
    if sess_patch:
        rt.accounts.upsert_session(email, sess_patch, merge=True)
    new_rt = str(persist.get("refresh_token") or "").strip()
    if new_rt:
        rt.accounts.update_account_fields(email, openai_rt=new_rt)


class AccountIOService:
    """Orchestrates account/session import, export bundles, and Codex auth export."""

    def __init__(self, rt: WorkbenchRuntime) -> None:
        self.rt = rt

    def import_accounts(
        self,
        text: str,
        *,
        default_group: str = "",
        protect_existing_secrets: bool = True,
    ) -> dict[str, Any]:
        res = import_accounts_from_text(
            self.rt.accounts,
            text,
            default_group=default_group,
            protect_existing_secrets=protect_existing_secrets,
        )
        protected = int(res.get("protected_secrets_count") or 0)
        extra = f"，已保护 {protected} 个账号的已有密钥不被覆盖" if protected > 0 else ""
        self.rt.bus.emit_log(
            f"导入账号完成：新增/更新 {res['imported_accounts']} 个，Session {res['imported_sessions']} 条{extra}"
        )
        self.rt.bus.publish("accounts_changed", res)
        return res

    def import_sessions(self, text: str) -> dict[str, Any]:
        res = import_sessions_from_text(self.rt.accounts, text)
        self.rt.bus.emit_log(f"导入 Session 完成：{res['imported_sessions']} 条")
        self.rt.bus.publish("accounts_changed", res)
        return res

    @staticmethod
    def split_preview(
        text: str,
        *,
        mode: str = "dot",
        limit: int = 50,
        suffix: str = "",
    ) -> dict[str, Any]:
        lines = split_emails_preview(text, mode=mode, limit=limit, suffix=suffix)
        return {"count": len(lines), "lines": lines}

    @staticmethod
    def get_export_formats() -> dict[str, Any]:
        return {"formats": EXPORT_FORMATS}

    def export_accounts(
        self,
        *,
        fmt: str,
        emails: list[str] | None = None,
        name_prefix: str = "",
        promo_campaign: str = "",
    ) -> dict[str, Any]:
        try:
            return build_export_bundle(
                self.rt.db,
                fmt,
                emails=emails,
                name_prefix=name_prefix,
                promo_campaign=promo_campaign,
            )
        except ValueError as exc:
            raise AccountIOError(str(exc), status_code=400) from exc

    def export_codex_auth_zip(
        self,
        *,
        emails: list[str],
        mode: str = "oauth",
        concurrency: int = 4,
        local_proxy: str = "",
        use_proxy_pool: bool = False,
        verify_task: bool = True,
        auto_relogin: bool = True,
    ) -> dict[str, Any]:
        rt = self.rt
        cleaned: list[str] = []
        seen: set[str] = set()
        for em in emails:
            e = str(em or "").strip()
            if e and e.lower() not in seen:
                seen.add(e.lower())
                cleaned.append(e)
        if not cleaned:
            raise AccountIOError("请至少选择一个账号", status_code=400)

        export_mode = str(mode or "oauth").strip().lower()
        if export_mode not in ("oauth", "agent_identity"):
            raise AccountIOError(f"不支持的导出模式: {mode}", status_code=400)

        def _one(email: str) -> tuple[str, dict | None, str]:
            try:
                acct = rt.accounts.get_account(email)
                if acct is None:
                    return email, None, "账号不存在"
                sess = rt.accounts.get_session(email) or {}
                at = str(sess.get("access_token") or "").strip()
                if export_mode == "agent_identity" and not at:
                    return email, None, "缺少 Access Token（请先协议登录）"
                active_dynamic = ""
                try:
                    with rt.proxies.open_chain(
                        local_proxy=local_proxy,
                        use_pool=use_proxy_pool,
                        pool_key="dynamic_proxies",
                        log=lambda m: rt.bus.emit_log(f"[Codex批量] {m}", email=email),
                    ) as pcfg:
                        active_dynamic = str(pcfg.dynamic_proxy or "")
                        proxy_url = pcfg.chain_url or pcfg.dynamic_proxy or pcfg.local_proxy
                        if export_mode == "oauth":
                            res = _ra_hook("generate_codex_oauth_auth_for_account", generate_codex_oauth_auth_for_account)(
                                acct,
                                sess,
                                proxy_url=proxy_url,
                                auto_relogin=auto_relogin,
                                log=lambda m: rt.bus.emit_log(f"[Codex批量] {m}", email=email),
                            )
                            _persist_codex_oauth_artifacts(rt, email, res)
                        else:
                            res = _ra_hook("generate_codex_auth_for_account", generate_codex_auth_for_account)(
                                email,
                                at,
                                proxy_url=proxy_url,
                                verify_task=verify_task,
                                log=lambda m: rt.bus.emit_log(f"[Codex批量] {m}", email=email),
                            )
                    if active_dynamic:
                        rt.proxies.record_success(active_dynamic)
                    rt.accounts.update_account_fields(email, last_activity="已批量导出 Codex auth.json")
                    return email, res, ""
                except Exception as exc:
                    if active_dynamic:
                        rt.proxies.record_failure(active_dynamic, str(exc)[:180])
                    rt.bus.emit_log(f"[Codex批量] 失败: {exc}", level="error", email=email)
                    return email, None, str(exc)
            finally:
                closer = getattr(rt.db, "close_current_thread", None)
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        pass

        workers = max(1, min(concurrency, len(cleaned), 8))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="codex-zip") as pool:
            results = list(pool.map(_one, cleaned))

        succeeded = [(em, res) for em, res, err in results if res is not None and not err]
        failed = [(em, err) for em, res, err in results if res is None or err]
        if not succeeded:
            sample = "; ".join(f"{em}: {err}" for em, err in failed[:3])
            raise AccountIOError(f"全部账号导出失败（{sample}）", status_code=400)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for _em, res in succeeded:
                zf.writestr(res["filename"], res["content"].encode("utf-8"))
            summary_lines = [
                f"Codex Auth Batch Export ({datetime.now().isoformat(timespec='seconds')})",
                f"Mode: {export_mode}",
                f"Succeeded: {len(succeeded)} / Total: {len(cleaned)}",
                "",
                "[Succeeded]",
                *[
                    f"  - {em} -> {res['filename']} (mode={res.get('auth_mode') or export_mode}, account_id={res.get('account_id') or '-'}, plan={res.get('plan_type') or '-'})"
                    for em, res in succeeded
                ],
            ]
            if failed:
                summary_lines.extend(["", "[Failed / Skipped]", *[f"  - {em}: {err}" for em, err in failed]])
            zf.writestr("_summary.txt", ("\n".join(summary_lines) + "\n").encode("utf-8"))

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"codex_auth_batch_{len(succeeded)}_{stamp}.zip"
        rt.bus.emit_log(f"批量导出 Codex ZIP 完成：成功 {len(succeeded)} / 失败 {len(failed)}")
        return {
            "content": buf.getvalue(),
            "filename": fname,
            "succeeded": len(succeeded),
            "failed": len(failed),
        }

    def export_codex_auth(
        self,
        email: str,
        *,
        mode: str = "oauth",
        local_proxy: str = "",
        dynamic_proxy: str = "",
        use_proxy_pool: bool = False,
        verify_task: bool = True,
        auto_relogin: bool = True,
    ) -> dict[str, Any]:
        rt = self.rt
        account = rt.accounts.get_account(email)
        if account is None:
            raise AccountIOError("账号不存在", status_code=404)
        export_mode = str(mode or "oauth").strip().lower()
        if export_mode not in ("oauth", "agent_identity"):
            raise AccountIOError(f"不支持的导出模式: {mode}", status_code=400)
        session = rt.accounts.get_session(email) or {}
        access_token = str(session.get("access_token") or "").strip()
        if export_mode == "agent_identity" and not access_token:
            raise AccountIOError("该账号缺少 Access Token，请先执行纯 HTTP 协议登录刷新 Session", status_code=400)

        def _log(msg: str) -> None:
            rt.bus.emit_log(f"[Codex] {msg}", email=email)

        try:
            with rt.proxies.open_chain(
                local_proxy=local_proxy,
                dynamic_proxy=dynamic_proxy,
                use_pool=use_proxy_pool,
                pool_key="dynamic_proxies",
                log=_log,
            ) as pcfg:
                proxy_url = pcfg.chain_url or pcfg.dynamic_proxy or pcfg.local_proxy
                if export_mode == "oauth":
                    result = _ra_hook("generate_codex_oauth_auth_for_account", generate_codex_oauth_auth_for_account)(
                        account,
                        session,
                        proxy_url=proxy_url,
                        auto_relogin=auto_relogin,
                        log=_log,
                    )
                    _persist_codex_oauth_artifacts(rt, email, result)
                else:
                    result = _ra_hook("generate_codex_auth_for_account", generate_codex_auth_for_account)(
                        email,
                        access_token,
                        proxy_url=proxy_url,
                        verify_task=verify_task,
                        log=_log,
                    )
        except ValueError as exc:
            raise AccountIOError(str(exc), status_code=400) from exc
        except Exception as exc:
            raise AccountIOError(f"生成 Codex auth.json 失败: {exc}", status_code=502) from exc

        rt.accounts.update_account_fields(email, last_activity="已导出 Codex auth.json")
        rt.bus.emit_log(
            f"已生成 Codex auth.json (mode={result.get('auth_mode') or export_mode}, account_id={result.get('account_id') or '-'})",
            email=email,
        )
        return result
