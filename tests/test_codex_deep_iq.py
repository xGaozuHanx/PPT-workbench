"""Unit & TaskEngine tests for Codex deep IQ probe (effort sweep, routing & degradation scoring)."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.app_models import MailAccount
from workbench.api.context import WorkbenchRuntime
from workbench.protocol.codex_iq_probe import (
    _parse_codex_sse_response,
    probe_codex_deep_iq_for_account,
    score_codex_deep_iq,
)
from workbench.protocol.iq_check import classify_pow_difficulty


def _jwt(claims: dict) -> str:
    h = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    p = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{h}.{p}.sig"


def _sse_completed(model: str, effort: str, reasoning_tokens: int, text: str = "23", input_tokens: int = 40) -> str:
    ev1 = {"type": "response.output_text.delta", "delta": text}
    ev2 = {
        "type": "response.completed",
        "response": {
            "status": "completed",
            "model": model,
            "reasoning": {"effort": effort, "summary": "detailed"},
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": reasoning_tokens + 10,
                "output_tokens_details": {"reasoning_tokens": reasoning_tokens},
            },
        },
    }
    return f"data: {json.dumps(ev1)}\n\ndata: {json.dumps(ev2)}\n\ndata: [DONE]\n"


class CodexDeepIqScoringTests(unittest.TestCase):
    def test_strictly_increasing_effort_sweep_scores_100(self) -> None:
        res = score_codex_deep_iq(
            requested_model="gpt-reserve",
            models_count=5,
            steps=[
                {"requested_effort": "low", "echo_effort": "low", "echo_model": "gpt-reserve", "reasoning_tokens": 60, "answer_ok": True},
                {"requested_effort": "high", "echo_effort": "high", "echo_model": "gpt-reserve", "reasoning_tokens": 140, "answer_ok": True},
                {"requested_effort": "max", "echo_effort": "max", "echo_model": "gpt-reserve", "reasoning_tokens": 230, "answer_ok": True},
            ],
        )
        self.assertEqual(res["iq_level"], "high")
        self.assertEqual(res["iq_score"], 100)
        self.assertTrue(res["monotonic"])
        self.assertEqual(res["sweep_text"], "low 60 -> high 140 -> max 230")

    def test_detects_silent_model_swap_as_degraded(self) -> None:
        res = score_codex_deep_iq(
            requested_model="gpt-reserve",
            models_count=5,
            steps=[
                {"requested_effort": "low", "echo_effort": "low", "echo_model": "gpt-4o-mini", "reasoning_tokens": 10, "answer_ok": True},
                {"requested_effort": "high", "echo_effort": "high", "echo_model": "gpt-4o-mini", "reasoning_tokens": 20, "answer_ok": True},
            ],
        )
        self.assertEqual(res["iq_level"], "degraded")
        self.assertTrue(res["model_mismatch"])
        self.assertLessEqual(res["iq_score"], 25)

    def test_detects_effort_downgrade_as_degraded(self) -> None:
        res = score_codex_deep_iq(
            requested_model="gpt-reserve",
            models_count=5,
            steps=[
                {"requested_effort": "low", "echo_effort": "low", "echo_model": "gpt-reserve", "reasoning_tokens": 50, "answer_ok": True},
                {"requested_effort": "high", "echo_effort": "low", "echo_model": "gpt-reserve", "reasoning_tokens": 52, "answer_ok": True},
            ],
        )
        self.assertEqual(res["iq_level"], "degraded")
        self.assertTrue(res["effort_downgraded"])

    def test_detects_collapsed_reasoning_budget_as_degraded(self) -> None:
        res = score_codex_deep_iq(
            requested_model="gpt-reserve",
            models_count=5,
            steps=[
                {"requested_effort": "low", "echo_effort": "low", "echo_model": "gpt-reserve", "reasoning_tokens": 180, "answer_ok": True},
                {"requested_effort": "high", "echo_effort": "high", "echo_model": "gpt-reserve", "reasoning_tokens": 0, "answer_ok": True},
            ],
        )
        self.assertEqual(res["iq_level"], "degraded")
        self.assertLessEqual(res["iq_score"], 30)

    def test_detects_dropped_audio_delta_zero_as_degraded_even_with_increasing_sweep(self) -> None:
        res = score_codex_deep_iq(
            requested_model="gpt-6.3-astra",
            models_count=13,
            audio_probe={
                "status": "dropped",
                "text_input_tokens": 18,
                "audio_input_tokens": 18,
                "delta_tokens": 0,
                "detail": "音频输入被静默丢弃 (Δtokens=0, 18 vs 18)",
            },
            steps=[
                {"requested_effort": "low", "echo_effort": "low", "echo_model": "gpt-6.3-astra", "reasoning_tokens": 146, "answer_ok": True},
                {"requested_effort": "high", "echo_effort": "high", "echo_model": "gpt-6.3-astra", "reasoning_tokens": 162, "answer_ok": True},
                {"requested_effort": "max", "echo_effort": "max", "echo_model": "gpt-6.3-astra", "reasoning_tokens": 278, "answer_ok": True},
            ],
        )
        self.assertEqual(res["iq_level"], "degraded")
        self.assertTrue(res["audio_degraded"])
        self.assertEqual(res["iq_score"], 25)


class CodexDeepIqProbeIntegrationTests(unittest.TestCase):
    def test_probe_end_to_end_and_task_engine_projection(self) -> None:
        at = _jwt(
            {
                "exp": 1999999999,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "ws-team-77",
                    "chatgpt_plan_type": "team",
                },
            }
        )
        acct = MailAccount("deep@icloud.com", "", "", "", "", account_type="team")

        class _FakeHttp:
            def get(self, url, headers=None, timeout=20):
                return SimpleNamespace(
                    status_code=200,
                    text="{}",
                    json=lambda: {
                        "models": [
                            {
                                "slug": "gpt-reserve",
                                "priority": 1,
                                "visibility": "hide",
                                "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "max"}],
                            },
                            {
                                "slug": "gpt-6.3-astra",
                                "priority": 1,
                                "visibility": "list",
                                "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "max"}],
                            },
                        ]
                    },
                )

            def post(self, url, headers=None, data=None, timeout=60):
                body = json.loads(data)
                content = (body.get("input") or [{}])[0].get("content") or []
                has_audio = any(isinstance(c, dict) and c.get("type") == "input_audio" for c in content)
                eff = body["reasoning"]["effort"]
                tok_map = {"low": 55, "high": 120, "max": 210}
                in_tok = 49 if has_audio else 18
                return SimpleNamespace(
                    status_code=200,
                    text=_sse_completed(body["model"], eff, tok_map[eff], "The answer is 23", input_tokens=in_tok),
                )

            def close(self) -> None:
                pass

        with patch("workbench.protocol.codex_iq_probe.open_win_chrome_curl_session", return_value=_FakeHttp()):
            probe_res = probe_codex_deep_iq_for_account(acct, {"oauth_access_token": at})

        self.assertEqual(probe_res["probe_mode"], "codex_deep")
        self.assertEqual(probe_res["iq_level"], "high")
        self.assertEqual(probe_res["iq_score"], 100)
        self.assertEqual(probe_res["audio_status"], "passed")
        self.assertEqual(probe_res["audio_delta_tokens"], 31)
        self.assertEqual(len(probe_res["effort_sweep"]), 3)

        # Also verify missing oauth_access_token automatically triggers Codex OAuth PKCE
        with (
            patch("workbench.protocol.codex_iq_probe.open_win_chrome_curl_session", return_value=_FakeHttp()),
            patch(
                "workbench.protocol.codex_iq_probe.authorize_rt_via_protocol",
                return_value={
                    "oauth_access_token": at,
                    "refresh_token": "rt.1_auto_pkce",
                    "id_token": "idt_auto",
                    "workspace_id": "ws-team-77",
                    "workspace_name": "MyTeam",
                },
            ) as mock_pkce,
        ):
            pkce_probe = probe_codex_deep_iq_for_account(acct, {"access_token": "web_only_token"})
        mock_pkce.assert_called_once()
        self.assertEqual(pkce_probe["rotated_rt"], "rt.1_auto_pkce")
        self.assertEqual(pkce_probe["iq_score"], 100)

        # Verify TaskEngine stores and projects deep probe fields cleanly
        with tempfile.TemporaryDirectory(prefix="deep_iq_") as tmp:
            rt = WorkbenchRuntime(db_path=Path(tmp) / "workbench.db")
            try:
                rt.accounts.upsert_account(acct)
                rt.accounts.upsert_session("deep@icloud.com", {"oauth_access_token": at})
                with patch("workbench.jobs.engine.probe_codex_deep_iq_for_account", return_value=probe_res):
                    t = rt.engine.submit_task("iq_check", ["deep@icloud.com"], config={"mode": "deep", "concurrency": 1})
                    self.assertTrue(rt.engine.wait_for_task_completion(t["task_id"], timeout=5.0))

                detail = rt.accounts.get_account_detail("deep@icloud.com")
                self.assertEqual(detail["iq_mode"], "codex_deep")
                self.assertEqual(detail["iq_model"], "gpt-6.3-astra")
                self.assertEqual(detail["iq_sweep_text"], "low 55 -> high 120 -> max 210")
                self.assertEqual(len(detail["iq"]["effort_sweep"]), 3)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
