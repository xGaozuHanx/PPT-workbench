import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters import codex_agent


def _jwt(payload: dict) -> str:
    def enc(value: dict) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return f"{enc({'alg': 'none', 'typ': 'JWT'})}.{enc(payload)}."


class CodexAgentIdentityTests(unittest.TestCase):
    def test_create_identity_forwards_proxy_and_writes_auth_json(self):
        token = _jwt({
            "https://api.openai.com/auth": {
                "chatgpt_account_id": "acc_123",
                "chatgpt_user_id": "user_456",
                "chatgpt_plan_type": "plus",
            },
            "https://api.openai.com/profile": {
                "email": "a@example.com",
            },
        })
        captured = {}

        def fake_register_agent(access_token, public_key_ssh, proxy_url=""):
            captured["agent"] = (access_token, public_key_ssh, proxy_url)
            return "agent_runtime_123"

        def fake_register_task(access_token, agent_runtime_id, private_key_pkcs8_b64, proxy_url=""):
            captured["task"] = (access_token, agent_runtime_id, bool(private_key_pkcs8_b64), proxy_url)
            return "encrypted_task_123"

        logs = []
        with tempfile.TemporaryDirectory() as tmpdir:
            output = Path(tmpdir) / "auth.json"
            with patch("adapters.codex_agent.generate_ed25519_keypair", return_value=("private-key", "ssh-ed25519 public-key")):
                with patch("adapters.codex_agent.register_agent", fake_register_agent):
                    with patch("adapters.codex_agent.register_task", fake_register_task):
                        auth_json = codex_agent.create_codex_agent_identity(
                            token,
                            str(output),
                            proxy_url="http://127.0.0.1:7890",
                            log=logs.append,
                        )

            saved = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(auth_json["agent_identity"]["agent_runtime_id"], "agent_runtime_123")
        self.assertEqual(saved["agent_identity"]["email"], "a@example.com")
        self.assertEqual(captured["agent"][2], "http://127.0.0.1:7890")
        self.assertEqual(captured["task"][3], "http://127.0.0.1:7890")
        self.assertFalse(any("private_key=" in line and "已生成" not in line for line in logs))


if __name__ == "__main__":
    unittest.main()
