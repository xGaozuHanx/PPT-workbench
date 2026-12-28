from __future__ import annotations

import unittest
from unittest.mock import patch

from adapters.proxy_core import ProxyChainServer, ProxyChainStageError


class ScriptedSocket:
    def __init__(self, replies: bytes = b""):
        self.replies = bytearray(replies)
        self.sent: list[bytes] = []
        self.closed = False
        self.timeout = None

    def sendall(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    def recv(self, size: int) -> bytes:
        if not self.replies:
            return b""
        result = bytes(self.replies[:size])
        del self.replies[:size]
        return result

    def settimeout(self, value) -> None:
        self.timeout = value

    def close(self) -> None:
        self.closed = True


class ProxyChainSocks5Tests(unittest.TestCase):
    def test_socks5_username_auth_and_remote_domain_connect(self):
        replies = (
            b"\x05\x02"
            b"\x01\x00"
            b"\x05\x00\x00\x01"
            b"\x7f\x00\x00\x01"
            b"\x1f\x90"
        )
        sock = ScriptedSocket(replies)
        chain = ProxyChainServer("", "", lambda _message: None)

        chain._send_socks5_connect(
            sock,
            "chatgpt.com:443",
            "socks5h://user-region-VN:password@proxy.example:3010",
        )

        self.assertEqual(sock.sent[0], b"\x05\x02\x00\x02")
        self.assertIn(b"user-region-VN", sock.sent[1])
        self.assertIn(b"password", sock.sent[1])
        self.assertTrue(sock.sent[2].startswith(b"\x05\x01\x00\x03\x0bchatgpt.com"))
        self.assertTrue(sock.sent[2].endswith((443).to_bytes(2, "big")))

    def test_http_first_hop_then_socks5_dynamic_hop(self):
        chain = ProxyChainServer(
            "http://127.0.0.1:7890",
            "socks5h://user-region-VN:password@proxy.example:3010",
            lambda _message: None,
        )
        sock = ScriptedSocket()

        with (
            patch.object(chain, "_connect_proxy", return_value=sock) as connect_proxy,
            patch.object(chain, "_tunnel_via_proxy") as tunnel,
        ):
            result = chain._open_chain_to_target("chatgpt.com:443")

        self.assertIs(result, sock)
        connect_proxy.assert_called_once_with("http://127.0.0.1:7890")
        self.assertEqual(tunnel.call_count, 2)
        self.assertEqual(tunnel.call_args_list[0].args[2], "proxy.example:3010")
        self.assertEqual(tunnel.call_args_list[1].args[2], "chatgpt.com:443")

    def test_cliproxy_candidates_use_only_official_socks_gateways(self):
        candidates = ProxyChainServer._dynamic_proxy_candidates(
            "socks5h://user-region-BR:password@us.cliproxy.io:3010"
        )

        self.assertEqual(candidates, [
            "socks5h://user-region-BR:password@us.cliproxy.io:3010",
            "socks5h://user-region-BR:password@sg.cliproxy.io:3010",
        ])
        self.assertTrue(all("password:user-region-BR" not in item for item in candidates))

    def test_legacy_us2_gateway_is_replaced_by_official_gateways(self):
        candidates = ProxyChainServer._dynamic_proxy_candidates(
            "http://user-region-PH:password@us2.cliproxy.io:3010"
        )

        self.assertEqual(candidates, [
            "socks5h://user-region-PH:password@us.cliproxy.io:3010",
            "socks5h://user-region-PH:password@sg.cliproxy.io:3010",
        ])

    def test_cliproxy_socks_rejection_falls_back_to_sg_gateway(self):
        chain = ProxyChainServer(
            "http://127.0.0.1:7890",
            "socks5h://user-region-BR:password@us.cliproxy.io:3010",
            lambda _message: None,
        )
        sockets = [ScriptedSocket() for _ in range(2)]
        tunnel_calls = []

        def tunnel(sock, proxy_url, target):
            tunnel_calls.append((sock, proxy_url, target))
            if target == "chatgpt.com:443" and "@us.cliproxy.io:3010" in proxy_url:
                raise RuntimeError("SOCKS5 代理未接受认证方式")

        with (
            patch.object(chain, "_connect_proxy", side_effect=sockets),
            patch.object(chain, "_tunnel_via_proxy", side_effect=tunnel),
        ):
            result = chain._open_chain_to_target("chatgpt.com:443")

        self.assertIs(result, sockets[-1])
        self.assertTrue(all(sock.closed for sock in sockets[:-1]))
        self.assertEqual(len(tunnel_calls), 4)
        self.assertIn("@sg.cliproxy.io:3010", tunnel_calls[-1][1])
        self.assertEqual(tunnel_calls[-1][2], "chatgpt.com:443")

    def test_candidate_error_keeps_each_gateway_and_socks_stage(self):
        chain = ProxyChainServer("", "", lambda _message: None)
        failures = [
            ProxyChainStageError(
                "dynamic_proxy_socks5_greeting",
                ConnectionResetError(10054, "reset"),
                "socks5h://secret:password@us.cliproxy.io:3010",
            ),
            ProxyChainStageError(
                "dynamic_proxy_socks5_auth",
                RuntimeError("auth failed"),
                "socks5h://secret:password@sg.cliproxy.io:3010",
            ),
        ]

        error = chain._dynamic_candidate_error("dynamic proxy negotiation failed", failures)
        detail = str(error)
        self.assertIn("candidate=us.cliproxy.io:3010,stage=dynamic_proxy_socks5_greeting", detail)
        self.assertIn("candidate=sg.cliproxy.io:3010,stage=dynamic_proxy_socks5_auth", detail)
        self.assertNotIn("secret", detail)
        self.assertNotIn("password", detail)

    def test_cliproxy_local_first_hop_rejection_falls_back_to_direct(self):
        logs = []
        dynamic = "socks5h://user-region-BR:password@us.cliproxy.io:3010"
        chain = ProxyChainServer("http://127.0.0.1:7890", dynamic, logs.append)
        local_socket = ScriptedSocket()
        direct_socket = ScriptedSocket()

        with (
            patch.object(chain, "_ordered_dynamic_proxy_candidates", return_value=[dynamic]),
            patch.object(chain, "_connect_proxy", side_effect=[local_socket, direct_socket]),
            patch.object(
                chain,
                "_tunnel_via_proxy",
                side_effect=[RuntimeError("403 Forbidden ip=fixture"), None],
            ),
        ):
            result = chain._open_chain_to_target("chatgpt.com:443")

        self.assertIs(result, direct_socket)
        self.assertTrue(local_socket.closed)
        self.assertTrue(chain._direct_dynamic_proxy)
        self.assertTrue(any("直连回退成功" in message for message in logs))

    def test_socks5_auth_failure_is_reported(self):
        sock = ScriptedSocket(b"\x05\x02\x01\x01")
        chain = ProxyChainServer("", "", lambda _message: None)

        with self.assertRaisesRegex(RuntimeError, "账号认证失败"):
            chain._send_socks5_connect(
                sock,
                "chatgpt.com:443",
                "socks5h://user:bad@proxy.example:3010",
            )

    def test_socks5_proxy_connect_target_uses_standard_default_port(self):
        chain = ProxyChainServer("", "", lambda _message: None)

        self.assertEqual(
            chain._proxy_connect_target("socks5h://user:password@proxy.example"),
            "proxy.example:1080",
        )

    def test_second_hop_failure_has_stage_and_closes_partial_socket(self):
        chain = ProxyChainServer(
            "http://127.0.0.1:7890",
            "socks5h://user:password@proxy.example:3010",
            lambda _message: None,
        )
        sock = ScriptedSocket()

        with (
            patch.object(chain, "_connect_proxy", return_value=sock),
            patch.object(chain, "_tunnel_via_proxy", side_effect=[None, RuntimeError("SOCKS5 CONNECT refused")]),
            self.assertRaises(ProxyChainStageError) as raised,
        ):
            chain._open_chain_to_target("chatgpt.com:443")

        self.assertEqual(raised.exception.stage, "dynamic_proxy_connect_target")
        self.assertTrue(sock.closed)

    def test_failure_log_reports_stage_without_proxy_credentials(self):
        logs = []
        chain = ProxyChainServer(
            "http://local-user:local-pass@127.0.0.1:7890",
            "socks5h://secret-user:secret-pass@proxy.example:3010",
            logs.append,
        )
        cause = RuntimeError(
            "gateway socks5h://secret-user:secret-pass@proxy.example:3010 refused"
        )

        chain._log_chain_failure(
            ProxyChainStageError("dynamic_proxy_connect_target", cause),
            "open_proxy_chain",
            "chatgpt.com:443",
        )

        self.assertEqual(len(logs), 1)
        self.assertIn("stage=dynamic_proxy_connect_target", logs[0])
        self.assertIn("target=chatgpt.com:443", logs[0])
        self.assertIn("proxy.example:3010", logs[0])
        for secret in ("local-user", "local-pass", "secret-user", "secret-pass"):
            self.assertNotIn(secret, logs[0])

    def test_connect_failure_reason_preserves_socks5_auth_classification(self):
        self.assertEqual(
            ProxyChainServer._failure_http_reason(RuntimeError("SOCKS5 代理未接受认证方式")),
            "SOCKS5_AUTH_METHOD_REJECTED",
        )
        self.assertEqual(
            ProxyChainServer._failure_http_reason(RuntimeError("SOCKS5 账号认证失败")),
            "SOCKS5_AUTH_FAILED",
        )

    def test_connect_failure_reason_does_not_include_exception_secrets(self):
        reason = ProxyChainServer._failure_http_reason(
            ProxyChainStageError(
                "dynamic_proxy_connect_target",
                RuntimeError("gateway socks5h://secret:password@proxy.example:3010 failed"),
            )
        )

        self.assertEqual(reason, "PROXY_CHAIN_FAILED")
        self.assertNotIn("secret", reason)
        self.assertNotIn("password", reason)


if __name__ == "__main__":
    unittest.main()
