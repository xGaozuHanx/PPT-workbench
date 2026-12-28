from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.app_models import MailAccount
from workbench.api import WorkbenchRuntime, create_app
from workbench.protocol.iq_check import check_iq_for_account, classify_pow_difficulty


class _FakeResp:
    def __init__(self, status_code: int, payload: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or ("" if payload is None else str(payload))

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeHttpSession:
    def __init__(self, post_responses: list[_FakeResp], get_responses: list[_FakeResp] | None = None) -> None:
        self._post_responses = list(post_responses)
        self._get_responses = list(get_responses or [])
        self.post_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []
        self.closed = False

    def post(self, url: str, headers: dict[str, str] | None = None, data: Any = None, timeout: int = 20) -> _FakeResp:
        self.post_calls.append({"url": url, "headers": dict(headers or {}), "data": data, "timeout": timeout})
        return self._post_responses.pop(0)

    def get(self, url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> _FakeResp:
        self.get_calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
        if self._get_responses:
            return self._get_responses.pop(0)
        return _FakeResp(200, {"models": []})

    def close(self) -> None:
        self.closed = True


class _FakeCookieJar:
    def __init__(self) -> None:
        self.items: dict[str, tuple[str, str]] = {}

    def set(self, name: str, value: str, domain: str = "") -> None:
        self.items[name] = (value, domain)


def _make_fake_jwt(plan_type: str, account_id: str = "acct-1") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode("ascii").rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "exp": 4102444800,
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": plan_type,
                    "chatgpt_account_id": account_id,
                },
            }
        ).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{header}.{payload}.sig"


def _make_acct(email: str, *, account_type: str = "free", openai_rt: str = "") -> MailAccount:
    return MailAccount(
        email=email,
        password="",
        client_id="",
        refresh_token="",
        raw=email,
        account_type=account_type,
        openai_rt=openai_rt,
    )


class IqCheckUnitTests(unittest.TestCase):
    def test_classify_pow_difficulty_tiers(self):
        high_0 = classify_pow_difficulty("f50000", persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(high_0["iq_level"], "high")
        self.assertEqual(high_0["leading_zeros"], 0)
        self.assertEqual(high_0["iq_score"], 98)

        high_1 = classify_pow_difficulty("0780c8", persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(high_1["iq_level"], "high")
        self.assertEqual(high_1["iq_label"], "高智商")
        self.assertEqual(high_1["leading_zeros"], 1)
        self.assertFalse(high_1["persona_mismatch"])

        med_2 = classify_pow_difficulty("004500", persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(med_2["iq_level"], "medium")
        self.assertEqual(med_2["iq_label"], "轻度风控")
        self.assertEqual(med_2["leading_zeros"], 2)

        med_3 = classify_pow_difficulty("000800", persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(med_3["iq_level"], "medium")
        self.assertEqual(med_3["iq_label"], "中度风控")
        self.assertEqual(med_3["leading_zeros"], 3)

        deg_4 = classify_pow_difficulty("000032", persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(deg_4["iq_level"], "degraded")
        self.assertEqual(deg_4["iq_label"], "疑似降智")
        self.assertEqual(deg_4["leading_zeros"], 4)

        deg_5 = classify_pow_difficulty("000001", persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(deg_5["iq_level"], "degraded")
        self.assertEqual(deg_5["iq_score"], 20)

        no_pow = classify_pow_difficulty("", pow_required=False, persona="chatgpt-paid", expected_paid=True)
        self.assertEqual(no_pow["iq_level"], "high")
        self.assertEqual(no_pow["iq_label"], "高智商(免PoW)")
        self.assertEqual(no_pow["iq_score"], 100)

        forced = classify_pow_difficulty("0780c8", force_login=True)
        self.assertEqual(forced["iq_level"], "degraded")
        self.assertEqual(forced["iq_score"], 10)

        mismatch = classify_pow_difficulty("0780c8", persona="chatgpt-freeaccount", expected_paid=True)
        self.assertEqual(mismatch["iq_level"], "degraded")
        self.assertTrue(mismatch["persona_mismatch"])
        self.assertIn("身份降档", mismatch["iq_label"])

    def test_check_iq_for_account_success_and_models(self):
        acct = _make_acct("plus@icloud.com", account_type="plus")
        fake_http = _FakeHttpSession(
            post_responses=[
                _FakeResp(
                    200,
                    {
                        "persona": "chatgpt-paid",
                        "token": "huge-sentinel-token-should-not-leak",
                        "proofofwork": {"required": True, "seed": "0.1234", "difficulty": "0780c8"},
                        "turnstile": {"required": True, "dx": "huge-dx-blob"},
                        "so": {"required": True, "collector_dx": "huge-collector-blob"},
                    },
                )
            ],
            get_responses=[
                _FakeResp(
                    200,
                    {
                        "models": [
                            {"slug": "gpt-5"},
                            {"slug": "o3"},
                            {"slug": "gpt-4o"},
                        ]
                    },
                )
            ],
        )

        res = check_iq_for_account(
            acct,
            {"access_token": "tok-valid"},
            auto_relogin=False,
            check_models=True,
            session_factory=lambda at, proxy, ss: fake_http,
        )
        self.assertTrue(fake_http.closed)
        self.assertEqual(res["iq_level"], "high")
        self.assertEqual(res["difficulty"], "0780c8")
        self.assertEqual(res["persona"], "chatgpt-paid")
        self.assertTrue(res["pow_required"])
        self.assertTrue(res["turnstile_required"])
        self.assertTrue(res["so_required"])
        self.assertEqual(res["models_count"], 3)
        self.assertEqual(res["top_models"], ["gpt-5", "o3", "gpt-4o"])
        self.assertNotIn("dx", res)
        self.assertNotIn("collector_dx", res)
        self.assertNotIn("token", res)

    def test_check_iq_401_retries_via_rt_refresh_and_rotates_rt(self):
        acct = _make_acct("rt@icloud.com", account_type="plus", openai_rt="rt_old_token")
        sessions: list[_FakeHttpSession] = [
            _FakeHttpSession(post_responses=[_FakeResp(401, {"detail": "Unauthorized"})]),
            _FakeHttpSession(
                post_responses=[
                    _FakeResp(
                        200,
                        {
                            "persona": "chatgpt-paid",
                            "proofofwork": {"required": True, "difficulty": "06e56d"},
                        },
                    )
                ],
                get_responses=[_FakeResp(200, {"models": [{"slug": "gpt-5"}]})],
            ),
        ]
        rotated: list[str] = []

        def _factory(at: str, proxy: str, ss: str) -> _FakeHttpSession:
            return sessions.pop(0)

        with patch(
            "workbench.protocol.iq_check.refresh_access_token_via_rt",
            return_value={"access_token": "tok-new", "refresh_token": "rt_rotated_token"},
        ):
            res = check_iq_for_account(
                acct,
                {"access_token": "tok-expired"},
                auto_relogin=False,
                use_rt_refresh=True,
                on_rt_rotated=lambda r: rotated.append(r),
                check_models=True,
                session_factory=_factory,
            )

        self.assertEqual(rotated, ["rt_rotated_token"])
        self.assertEqual(acct.openai_rt, "rt_rotated_token")
        self.assertEqual(res["rotated_rt"], "rt_rotated_token")
        self.assertEqual(res["refreshed_session"].get("access_token"), "tok-new")
        self.assertEqual(res["iq_level"], "high")
        self.assertEqual(res["difficulty"], "06e56d")

    def test_check_iq_deactivated_account_raises(self):
        acct = _make_acct("dead@icloud.com", account_type="free")
        fake_http = _FakeHttpSession(
            post_responses=[
                _FakeResp(401, {"detail": {"code": "account_deactivated", "message": "Account deactivated"}})
            ]
        )
        with self.assertRaises(RuntimeError) as ctx:
            check_iq_for_account(
                acct,
                {"access_token": "tok-dead"},
                auto_relogin=False,
                session_factory=lambda at, proxy, ss: fake_http,
            )
        self.assertIn("account_deactivated", str(ctx.exception))

    def test_check_iq_team_switches_workspace_via_account_cookie(self):
        acct = _make_acct("team-owner@icloud.com", account_type="team")
        personal_jwt = _make_fake_jwt("free", "personal-ws")
        team_jwt = _make_fake_jwt("team", "team-ws-123")
        fake_http = _FakeHttpSession(
            post_responses=[
                _FakeResp(
                    200,
                    {
                        "persona": "chatgpt-paid",
                        "proofofwork": {"required": True, "difficulty": "073da8"},
                    },
                )
            ],
            get_responses=[
                _FakeResp(200, {"accessToken": team_jwt, "account": {"id": "team-ws-123", "planType": "team"}}),
                _FakeResp(200, {"models": [{"slug": "gpt-6"}, {"slug": "research"}]}),
            ],
        )
        fake_http.cookies = _FakeCookieJar()

        res = check_iq_for_account(
            acct,
            {
                "access_token": personal_jwt,
                "team_workspaces": [{"account_id": "team-ws-123", "plan_type": "team", "name": "MyTeam", "active": True}],
            },
            auto_relogin=False,
            check_models=True,
            session_factory=lambda at, proxy, ss: fake_http,
        )
        self.assertEqual(fake_http.cookies.items.get("_account"), ("team-ws-123", "chatgpt.com"))
        self.assertEqual(fake_http.post_calls[0]["headers"].get("ChatGPT-Account-Id"), "team-ws-123")
        self.assertEqual(fake_http.post_calls[0]["headers"].get("Authorization"), f"Bearer {team_jwt}")
        self.assertEqual(fake_http.get_calls[1]["headers"].get("ChatGPT-Account-Id"), "team-ws-123")
        self.assertEqual(res["iq_level"], "high")
        self.assertFalse(res["persona_mismatch"])
        self.assertEqual(res["persona"], "chatgpt-paid")
        self.assertEqual(res["workspace_id"], "team-ws-123")
        self.assertEqual(res["tested_plan_type"], "team")
        self.assertEqual(res["models_count"], 2)

    def test_check_iq_team_with_personal_jwt_without_cookie_switch_does_not_false_degrade(self):
        acct = _make_acct("team-nocookie@icloud.com", account_type="team")
        personal_jwt = _make_fake_jwt("free", "personal-ws")
        fake_http = _FakeHttpSession(
            post_responses=[
                _FakeResp(
                    200,
                    {
                        "persona": "chatgpt-freeaccount",
                        "proofofwork": {"required": True, "difficulty": "07a120"},
                    },
                )
            ],
            get_responses=[_FakeResp(200, {"models": [{"slug": "gpt-5"}]})],
        )
        res = check_iq_for_account(
            acct,
            {
                "access_token": personal_jwt,
                "team_workspaces": [{"account_id": "team-ws-123", "plan_type": "team", "name": "MyTeam", "active": True}],
            },
            auto_relogin=False,
            check_models=True,
            session_factory=lambda at, proxy, ss: fake_http,
        )
        self.assertEqual(res["iq_level"], "high")
        self.assertFalse(res["persona_mismatch"])
        self.assertIn("个人空间", res["reason"])


class IqCheckApiIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.runtime = WorkbenchRuntime(
            db_path=self.root / "iq_api_test.db",
            auto_migrate_legacy=False,
        )
        self.app = create_app(self.runtime, web_dist_dir=self.root / "no_dist")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.runtime.close()
        self._tmp.cleanup()

    def test_iq_check_task_persists_filters_and_preserves_notes_status(self):
        self.client.post(
            "/api/accounts/import",
            json={"text": "high@icloud.com\ndeg@icloud.com\nunchecked@icloud.com\n"},
        )
        self.client.patch(
            "/api/accounts/high@icloud.com",
            json={"status": "Plus活跃", "notes": "巴西主力号", "account_type": "plus"},
        )
        self.runtime.accounts.upsert_session("high@icloud.com", {"access_token": "tok-high"})
        self.runtime.accounts.upsert_session("deg@icloud.com", {"access_token": "tok-deg"})

        def _fake_iq(account: MailAccount, session: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            if account.email == "high@icloud.com":
                return {
                    "iq_level": "high",
                    "iq_label": "高智商",
                    "iq_score": 95,
                    "difficulty": "0780c8",
                    "leading_zeros": 1,
                    "expected_hashes": 34,
                    "persona": "chatgpt-paid",
                    "pow_required": True,
                    "turnstile_required": True,
                    "so_required": True,
                    "force_login": False,
                    "persona_mismatch": False,
                    "models_count": 12,
                    "top_models": ["gpt-5", "o3"],
                    "reason": "PoW 难度极低 (0780c8，约 34 次哈希)",
                    "checked_at": "2026-12-22T12:00:00+09:00",
                    "rotated_rt": "",
                    "refreshed_session": {},
                }
            return {
                "iq_level": "degraded",
                "iq_label": "疑似降智",
                "iq_score": 30,
                "difficulty": "000032",
                "leading_zeros": 4,
                "expected_hashes": 335544,
                "persona": "chatgpt-freeaccount",
                "pow_required": True,
                "turnstile_required": True,
                "so_required": True,
                "force_login": False,
                "persona_mismatch": False,
                "models_count": 4,
                "top_models": ["gpt-4o-mini"],
                "reason": "PoW 难度极高 (000032，约 335,544 次哈希)",
                "checked_at": "2026-12-22T12:00:01+09:00",
                "rotated_rt": "",
                "refreshed_session": {},
            }

        with patch("workbench.jobs.engine.check_iq_for_account", side_effect=_fake_iq):
            r_task = self.client.post(
                "/api/tasks/iq_check",
                json={
                    "emails": ["high@icloud.com", "deg@icloud.com"],
                    "config": {"mode": "fast", "concurrency": 2, "auto_relogin": False, "check_models": True},
                },
            )
            self.assertEqual(r_task.status_code, 200)
            tid = r_task.json()["task_id"]
            self.assertTrue(self.runtime.engine.wait_for_task_completion(tid, timeout=5.0))
            t_detail = self.runtime.tasks.get_task_detail(tid)
            self.assertEqual((t_detail or {}).get("failed"), 0, t_detail)

        # Stats & filters
        r_high = self.client.get("/api/accounts", params={"iq": "high"})
        self.assertEqual(r_high.status_code, 200)
        d_high = r_high.json()
        self.assertEqual(d_high["total"], 1)
        self.assertEqual(d_high["items"][0]["email"], "high@icloud.com")
        self.assertEqual(d_high["items"][0]["iq_status"], "high")
        self.assertEqual(d_high["items"][0]["iq_difficulty"], "0780c8")
        self.assertEqual(d_high["items"][0]["iq_persona"], "chatgpt-paid")
        self.assertEqual(d_high["items"][0]["iq_models_count"], 12)
        self.assertEqual(d_high["stats"]["iq_high"], 1)
        self.assertEqual(d_high["stats"]["iq_degraded"], 1)

        r_deg = self.client.get("/api/accounts/emails", params={"iq": "degraded"})
        self.assertEqual(r_deg.status_code, 200)
        self.assertEqual(r_deg.json()["emails"], ["deg@icloud.com"])

        r_unc = self.client.get("/api/accounts/emails", params={"iq": "unchecked"})
        self.assertEqual(r_unc.status_code, 200)
        self.assertEqual(r_unc.json()["emails"], ["unchecked@icloud.com"])

        # Account detail returns IQ fields and preserves status & notes
        r_det = self.client.get("/api/accounts/high@icloud.com")
        self.assertEqual(r_det.status_code, 200)
        det = r_det.json()
        self.assertEqual(det["status"], "Plus活跃")
        self.assertEqual(det["notes"], "巴西主力号")
        self.assertEqual(det["iq_status"], "high")
        self.assertEqual(det["iq_difficulty"], "0780c8")
        self.assertEqual(det["iq"]["models_count"], 12)

        # Pipeline catalog & task kinds include iq_check
        r_cat = self.client.get("/api/pipeline/catalog")
        self.assertEqual(r_cat.status_code, 200)
        node_ids = [n["id"] for n in r_cat.json().get("nodes", [])]
        self.assertIn("iq_check", node_ids)

        r_kinds = self.client.get("/api/task-kinds")
        self.assertEqual(r_kinds.status_code, 200)
        self.assertIn("iq_check", [k["kind"] for k in r_kinds.json().get("kinds", [])])

    def test_protocol_login_detects_team_workspace_via_v4(self):
        self.client.post("/api/accounts/import", json={"text": "newteam@icloud.com\n"})
        personal_jwt = _make_fake_jwt("free", "personal-ws")
        v4_payload = {
            "status": "ok",
            "plan_types": ["team", "free"],
            "workspaces": [
                {"account_id": "ws-team-9", "plan_type": "team", "structure": "workspace", "name": "MyTeam", "active": True}
            ],
            "team_workspaces": [
                {"account_id": "ws-team-9", "plan_type": "team", "structure": "workspace", "name": "MyTeam", "active": True}
            ],
            "has_team_workspace": True,
            "detected_account_type": "team",
        }
        with (
            patch(
                "workbench.jobs.engine.login_account_via_protocol",
                return_value={"access_token": personal_jwt, "storage_state_json": "{}"},
            ),
            patch("workbench.jobs.engine.check_v4_campaigns", return_value=v4_payload),
        ):
            r = self.client.post(
                "/api/tasks/protocol_login",
                json={"emails": ["newteam@icloud.com"], "config": {"concurrency": 1}},
            )
            self.assertEqual(r.status_code, 200)
            tid = r.json()["task_id"]
            self.assertTrue(self.runtime.engine.wait_for_task_completion(tid, timeout=5.0))
            detail = self.runtime.tasks.get_task_detail(tid)
            self.assertEqual((detail or {}).get("failed"), 0, detail)

        r_acct = self.client.get("/api/accounts/newteam@icloud.com")
        self.assertEqual(r_acct.status_code, 200)
        body = r_acct.json()
        self.assertEqual(body["account_type"], "team")
        self.assertTrue(body["has_team_workspace"])
        self.assertEqual(len(body["team_workspaces"]), 1)


if __name__ == "__main__":
    unittest.main()
