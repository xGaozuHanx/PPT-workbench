"""Unit tests for modular TaskEngine handlers, shared helpers, and monkeypatch compatibility."""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.app_models import MailAccount
from workbench.infra import ProxyService
from workbench.jobs import EventBus, TASK_KINDS, TaskEngine
from workbench.jobs.handlers import (
    AUTH_HANDLERS,
    CHECK_HANDLERS,
    HANDLER_REGISTRY,
    PIPELINE_HANDLERS,
    SECURITY_HANDLERS,
    TEAM_PULL_HANDLERS,
    ExecutionContext,
    _PoolLease,
    _run_mfa_flow,
    apply_v4_result,
    make_rt_rotated_callback,
    persist_rotated_rt,
)
from workbench.storage import SettingsRepo, WorkbenchDB


def _make_jwt(plan_type: str = "free", account_id: str = "acct-1", exp: int = 4102444800) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "exp": exp,
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": plan_type,
                    "chatgpt_account_id": account_id,
                },
            }
        ).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def _make_account(email: str, **kwargs: object) -> MailAccount:
    defaults: dict[str, object] = {
        "email": email,
        "password": "",
        "client_id": "",
        "refresh_token": "",
        "raw": email,
    }
    defaults.update(kwargs)
    return MailAccount(**defaults)  # type: ignore[arg-type]


class EngineHandlersHelperTests(unittest.TestCase):
    def test_handler_registry_covers_all_task_kinds_without_overlap(self) -> None:
        groups = [AUTH_HANDLERS, SECURITY_HANDLERS, CHECK_HANDLERS, PIPELINE_HANDLERS, TEAM_PULL_HANDLERS]
        seen: set[str] = set()
        for grp in groups:
            overlap = seen.intersection(grp.keys())
            self.assertEqual(overlap, set(), f"Duplicate handler keys across modules: {overlap}")
            seen.update(grp.keys())
        self.assertEqual(seen, set(HANDLER_REGISTRY.keys()))
        self.assertEqual(set(HANDLER_REGISTRY.keys()), set(TASK_KINDS.keys()))

    def test_apply_v4_result_raw_and_flattened_modes(self) -> None:
        acct = _make_account("v4@example.test", account_type="free")
        patch_dict: dict[str, object] = {}

        # Non-ok status is ignored when require_ok_status=True
        ignored = apply_v4_result(
            acct,
            patch_dict,
            {"status": "error", "detected_account_type": "team", "plan_types": ["team"]},
            require_ok_status=True,
        )
        self.assertEqual(ignored, "")
        self.assertEqual(acct.account_type, "free")
        self.assertEqual(patch_dict, {})

        # Raw check_v4_campaigns payload with status='ok'
        detected = apply_v4_result(
            acct,
            patch_dict,
            {
                "status": "ok",
                "detected_account_type": "TEAM",
                "plan_types": ["team", "free"],
                "workspaces": [{"id": "ws-1", "name": "Alpha"}],
                "has_team_workspace": True,
                "team_workspaces": [{"id": "ws-1", "name": "Alpha"}],
            },
            require_ok_status=True,
        )
        self.assertEqual(detected, "team")
        self.assertEqual(acct.account_type, "team")
        self.assertEqual(patch_dict["v4_plan_types"], ["team", "free"])
        self.assertEqual(patch_dict["v4_workspaces"], [{"id": "ws-1", "name": "Alpha"}])
        self.assertTrue(patch_dict["has_team_workspace"])
        self.assertEqual(len(patch_dict["team_workspaces"]), 1)

        # Liveness mode: do not overwrite team flags when no plan/workspace data returned
        acct2 = _make_account("live@example.test", account_type="plus")
        live_patch: dict[str, object] = {}
        apply_v4_result(
            acct2,
            live_patch,
            {"has_team_workspace": False, "v4_plan_types": [], "v4_workspaces": []},
            require_ok_status=False,
            only_write_team_when_plans_present=True,
        )
        self.assertNotIn("has_team_workspace", live_patch)
        self.assertNotIn("team_workspaces", live_patch)

        # When plan_types are present in liveness mode, write team flags
        apply_v4_result(
            acct2,
            live_patch,
            {
                "detected_account_type": "pro",
                "v4_plan_types": ["pro"],
                "has_team_workspace": False,
                "team_workspaces": [],
            },
            require_ok_status=False,
            only_write_team_when_plans_present=True,
        )
        self.assertEqual(acct2.account_type, "pro")
        self.assertEqual(live_patch["v4_plan_types"], ["pro"])
        self.assertIs(live_patch["has_team_workspace"], False)
        self.assertEqual(live_patch["team_workspaces"], [])

    def test_persist_rotated_rt_and_callback(self) -> None:
        calls: list[tuple[str, dict[str, object]]] = []

        class _FakeAccounts:
            def update_account_fields(self, email: str, **kwargs: object) -> None:
                calls.append((email, kwargs))

        acct = _make_account("rt@example.test", openai_rt="rt_old")
        fake_accounts = _FakeAccounts()

        # Blank input is a no-op
        self.assertEqual(persist_rotated_rt(fake_accounts, acct.email, "   ", account=acct), "")
        self.assertEqual(calls, [])
        self.assertEqual(acct.openai_rt, "rt_old")

        # Valid RT persists and updates in-memory account
        self.assertEqual(persist_rotated_rt(fake_accounts, acct.email, " rt_new_1 ", account=acct), "rt_new_1")
        self.assertEqual(acct.openai_rt, "rt_new_1")
        self.assertEqual(calls, [("rt@example.test", {"openai_rt": "rt_new_1"})])

        # Callback bound to ExecutionContext
        ctx = ExecutionContext(
            engine=SimpleNamespace(accounts=fake_accounts),
            task_id="t1",
            kind="liveness",
            email=acct.email,
            account=acct,
            session={},
            cfg={},
            all_settings={},
            stop_event=threading.Event(),
            log=lambda _m: None,
            pool_lease=None,
            local_proxy="",
            dynamic_proxy="",
            use_pool=False,
            pool_key="dynamic_proxies",
            proxy_retries=0,
            mb_sem=None,
            deps=SimpleNamespace(),
        )
        cb = make_rt_rotated_callback(ctx)
        cb("rt_new_2")
        self.assertEqual(acct.openai_rt, "rt_new_2")
        self.assertEqual(calls[-1], ("rt@example.test", {"openai_rt": "rt_new_2"}))


class EngineHandlersIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = WorkbenchDB(os.path.join(self._tmp.name, "test_handlers.db"))
        self.bus = EventBus()
        self.proxies = ProxyService(SettingsRepo(self.db).get_all)
        self.engine = TaskEngine(self.db, self.bus, self.proxies, protocol_limit=2, browser_limit=1)

    def tearDown(self) -> None:
        self.engine.shutdown(timeout=3.0)
        self.db.close_all()
        self._tmp.cleanup()

    def _add_account(
        self,
        email: str,
        *,
        group: str = "测试分组",
        totp: str = "",
        rt: str = "",
        access_token: str = "",
        storage_state_json: str = "",
    ) -> None:
        acct = _make_account(
            email,
            group=group,
            openai_password="OldPassword123!",
            openai_totp_secret=totp,
            openai_mfa_enabled=bool(totp),
            openai_rt=rt,
        )
        self.engine.accounts.upsert_account(acct)
        if access_token or storage_state_json:
            self.engine.accounts.upsert_session(
                email,
                {
                    **({"access_token": access_token} if access_token else {}),
                    **({"storage_state_json": storage_state_json} if storage_state_json else {}),
                },
                merge=True,
            )

    def _run_task(self, kind: str, emails: list[str], config: dict[str, object] | None = None) -> dict[str, object]:
        task = self.engine.submit_task(kind, emails, config=config or {"concurrency": 1})
        self.assertTrue(self.engine.wait_for_task_completion(task["task_id"], timeout=5.0))
        detail = self.engine.tasks.get_task_detail(task["task_id"])
        assert detail is not None
        return detail

    def test_mfa_flow_skip_enable_and_rotate(self) -> None:
        self._add_account("skip@example.test", totp="EXISTINGSECRET123")
        self._add_account("fresh@example.test")
        self._add_account("rot@example.test", totp="OLDSECRET123")

        seen_calls: list[dict[str, object]] = []

        def fake_mfa(**kwargs: object) -> dict[str, object]:
            seen_calls.append(kwargs)
            is_rot = bool(kwargs.get("force_rotate"))
            return {
                "mfa_status": "rotated" if is_rot else "enabled",
                "mfa_enabled": True,
                "mfa_method": "authenticator",
                "totp_secret": "NEWROTATEDSECRET" if is_rot else "NEWFRESHSECRET",
                "session_refreshed_after_mfa": True,
                "access_token": _make_jwt("plus", "acct-mfa"),
                "storage_state_json": '{"cookies":[]}',
            }

        with patch("workbench.jobs.engine.enable_totp_mfa_via_protocol", side_effect=fake_mfa):
            # 1. Existing TOTP without force -> skipped without calling protocol
            d_skip = self._run_task("protocol_mfa", ["skip@example.test"])
            self.assertEqual(d_skip["succeeded"], 1)
            self.assertEqual(seen_calls, [])
            self.assertEqual(d_skip["items"][0]["result"]["mfa_status"], "already_enabled")

            # 2. Fresh account -> enabled, no force_rotate kwarg passed
            d_fresh = self._run_task("protocol_mfa", ["fresh@example.test"])
            self.assertEqual(d_fresh["succeeded"], 1)
            self.assertEqual(len(seen_calls), 1)
            self.assertNotIn("force_rotate", seen_calls[0])
            acct_fresh = self.engine.accounts.get_account("fresh@example.test")
            assert acct_fresh is not None
            self.assertEqual(acct_fresh.openai_totp_secret, "NEWFRESHSECRET")
            self.assertEqual(acct_fresh.status, "MFA已开通")
            self.assertEqual(acct_fresh.account_type, "plus")

            # 3. rotate_mfa -> passes force_rotate=True and replaces old secret
            d_rot = self._run_task("rotate_mfa", ["rot@example.test"])
            self.assertEqual(d_rot["succeeded"], 1)
            self.assertEqual(len(seen_calls), 2)
            self.assertIs(seen_calls[1].get("force_rotate"), True)
            acct_rot = self.engine.accounts.get_account("rot@example.test")
            assert acct_rot is not None
            self.assertEqual(acct_rot.openai_totp_secret, "NEWROTATEDSECRET")
            self.assertEqual(acct_rot.status, "已重绑2FA")
            self.assertIn("2FA 换绑成功", d_rot["items"][0]["message"])

        # Direct call verification for _run_mfa_flow export
        self.assertTrue(callable(_run_mfa_flow))

    def test_rt_rotated_callback_persists_during_promo_liveness_and_iq(self) -> None:
        self._add_account("cb@example.test", rt="rt_initial", access_token=_make_jwt("free"))

        def fake_promo(_acct, _sess, **kwargs):
            kwargs["on_rt_rotated"]("rt_after_promo")
            return {"me": {"status": "available"}, "eligible_coupons": [], "promo_status": "not_eligible"}

        def fake_live(_acct, _sess, **kwargs):
            kwargs["on_rt_rotated"]("rt_after_live")
            return {"status": "available"}

        def fake_iq(_acct, _sess, **kwargs):
            kwargs["on_rt_rotated"]("rt_after_iq")
            return {"iq_level": "high", "iq_label": "高智商", "difficulty": "0780c8"}

        with patch("workbench.jobs.engine.check_promo_for_account", side_effect=fake_promo):
            self._run_task("promo_check", ["cb@example.test"], {"concurrency": 1, "auto_relogin": False})
        self.assertEqual(self.engine.accounts.get_account("cb@example.test").openai_rt, "rt_after_promo")

        with patch("workbench.jobs.engine.check_liveness_for_account", side_effect=fake_live):
            self._run_task("liveness", ["cb@example.test"], {"concurrency": 1})
        self.assertEqual(self.engine.accounts.get_account("cb@example.test").openai_rt, "rt_after_live")

        with patch("workbench.jobs.engine.check_iq_for_account", side_effect=fake_iq):
            self._run_task("iq_check", ["cb@example.test"], {"mode": "fast", "concurrency": 1, "auto_relogin": False})
        self.assertEqual(self.engine.accounts.get_account("cb@example.test").openai_rt, "rt_after_iq")

    def test_phone_verify_password_update_and_set_group(self) -> None:
        jwt_plus = _make_jwt("plus", "acct-pay")
        self._add_account("ops@example.test", access_token=jwt_plus, storage_state_json='{"cookies":[]}')

        # phone_verify
        with (
            patch("workbench.jobs.engine.build_hero_sms_provider_from_settings", return_value="fake-sms"),
            patch(
                "workbench.jobs.engine.verify_phone_via_protocol",
                return_value={"phone_number": "+15550001234", "message": "接码通过"},
            ),
        ):
            d_phone = self._run_task("phone_verify", ["ops@example.test"], {"country": "12", "concurrency": 1})
            self.assertEqual(d_phone["succeeded"], 1)
            self.assertEqual(self.engine.accounts.get_account("ops@example.test").auth_phone_number, "+15550001234")

        # password_update validation + success
        d_pw_bad = self._run_task("password_update", ["ops@example.test"], {"new_password": "short", "concurrency": 1})
        self.assertEqual(d_pw_bad["failed"], 1)
        self.assertIn("至少 12 位", d_pw_bad["items"][0]["message"])

        with patch(
            "workbench.jobs.engine.run_browser_password_update",
            return_value={"password_status": "updated", "storage_state_json": '{"cookies":[{"name":"k"}]}'},
        ):
            d_pw_ok = self._run_task(
                "password_update", ["ops@example.test"], {"new_password": "StrongPassword999!", "concurrency": 1}
            )
            self.assertEqual(d_pw_ok["succeeded"], 1)
            acct = self.engine.accounts.get_account("ops@example.test")
            self.assertEqual(acct.openai_password, "StrongPassword999!")
            self.assertEqual(acct.status, "GPT密码已设置")

        # set_group validation + success
        d_grp_bad = self._run_task("set_group", ["ops@example.test"], {"group": "   ", "concurrency": 1})
        self.assertEqual(d_grp_bad["failed"], 1)
        d_grp_ok = self._run_task("set_group", ["ops@example.test"], {"group": "已养号", "concurrency": 1})
        self.assertEqual(d_grp_ok["succeeded"], 1)
        self.assertEqual(self.engine.accounts.get_account("ops@example.test").group, "已养号")

    def test_pipeline_duplicate_step_keys_and_disabled_steps(self) -> None:
        self._add_account("pipe@example.test", group="初始组")
        d = self._run_task(
            "pipeline",
            ["pipe@example.test"],
            {
                "concurrency": 1,
                "steps": [
                    {"id": "set_group", "enabled": True, "config": {"group": "阶段1"}},
                    {"id": "protocol_login", "enabled": False},
                    {"id": "set_group", "enabled": True, "config": {"group": "阶段2"}},
                ],
            },
        )
        self.assertEqual(d["succeeded"], 1)
        res = d["items"][0]["result"]
        self.assertEqual(res["steps"], ["set_group", "set_group"])
        self.assertIn("set_group", res["results"])
        self.assertIn("set_group#2", res["results"])
        self.assertEqual(self.engine.accounts.get_account("pipe@example.test").group, "阶段2")

        # Empty valid steps fails cleanly
        d_empty = self._run_task("pipeline", ["pipe@example.test"], {"concurrency": 1, "steps": ["unknown_step"]})
        self.assertEqual(d_empty["failed"], 1)
        self.assertIn("有效执行步骤", d_empty["items"][0]["message"])

    def test_launch_interactive_cookie_and_web_login(self) -> None:
        self._add_account("cookie@example.test", storage_state_json='{"cookies":[{"name":"old"}]}')

        cookie_saved = threading.Event()
        web_closed = threading.Event()
        sub = self.bus.subscribe()

        def _watch_bus() -> None:
            while not (cookie_saved.is_set() and web_closed.is_set()):
                try:
                    ev = sub.get(timeout=0.05)
                except Exception:
                    continue
                if ev.get("type") == "log":
                    msg = str((ev.get("data") or {}).get("message") or "")
                    if "最新 Session 已保存" in msg:
                        cookie_saved.set()
                    if "网页登录窗口已关闭" in msg:
                        web_closed.set()

        watcher = threading.Thread(target=_watch_bus, daemon=True)
        watcher.start()

        def fake_cookie_login(account, storage_state, **_kwargs):
            self.assertEqual(account.email, "cookie@example.test")
            self.assertIn("old", storage_state)
            return {"storage_state_json": '{"cookies":[{"name":"new"}]}'}

        def fake_web_login(account, **_kwargs):
            self.assertEqual(account.email, "cookie@example.test")

        try:
            with patch("workbench.jobs.engine.launch_cookie_login", side_effect=fake_cookie_login):
                out = self.engine.launch_interactive("cookie_login", "cookie@example.test")
                self.assertTrue(out["ok"])
                self.assertTrue(cookie_saved.wait(timeout=3.0))
            self.assertEqual(
                self.engine.accounts.get_session("cookie@example.test")["storage_state_json"],
                '{"cookies":[{"name":"new"}]}',
            )

            with patch("workbench.jobs.engine.launch_interactive_web_login", side_effect=fake_web_login):
                out2 = self.engine.launch_interactive("web_login", "cookie@example.test")
                self.assertTrue(out2["ok"])
                self.assertTrue(web_closed.wait(timeout=3.0))
        finally:
            cookie_saved.set()
            web_closed.set()
            self.bus.unsubscribe(sub)
            watcher.join(timeout=1.0)

        with self.assertRaises(ValueError):
            self.engine.launch_interactive("cookie_login", "missing@example.test")

    def test_pool_lease_switch_releases_protocol_before_browser(self) -> None:
        stop_ev = threading.Event()
        with _PoolLease(self.engine, stop_ev) as lease:
            lease.acquire("protocol")
            self.assertEqual(lease.pool, "protocol")
            self.assertEqual(self.engine._protocol_sem._value, 1)
            self.assertEqual(self.engine._browser_sem._value, 1)

            lease.switch_to("browser")
            self.assertEqual(lease.pool, "browser")
            self.assertEqual(self.engine._protocol_sem._value, 2)
            self.assertEqual(self.engine._browser_sem._value, 0)

        self.assertEqual(self.engine._protocol_sem._value, 2)
        self.assertEqual(self.engine._browser_sem._value, 1)

    def test_execute_item_rejects_unimplemented_kind(self) -> None:
        self._add_account("unk@example.test")
        with self.assertRaisesRegex(ValueError, "未实现的任务类型"):
            self.engine._execute_item("t-unk", "not_a_real_kind", "unk@example.test", {}, threading.Event())


if __name__ == "__main__":
    unittest.main()
