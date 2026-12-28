from __future__ import annotations

"""Local HTTP/HTTPS/SOCKS5 chained proxy relay server (split from proxy_core.py)."""

import base64
import re
import select
import socket
import ssl
import threading
import time
from urllib.parse import quote, unquote, urlparse, urlsplit, urlunsplit

from core.proxy_url_utils import format_proxy_chain_label, normalize_proxy_url


class ProxyChainStageError(RuntimeError):
    """Carries a credential-free stage label while preserving the root cause."""

    def __init__(self, stage: str, cause: Exception, candidate: str = ""):
        self.stage = str(stage or "proxy_chain")
        self.cause = cause
        self.candidate = str(candidate or "")
        super().__init__(str(cause))


class ProxyChainServer:
    def __init__(self, local_proxy: str, dynamic_proxy: str, log):
        self.local_proxy = normalize_proxy_url(local_proxy)
        self.dynamic_proxy = normalize_proxy_url(dynamic_proxy)
        self.log = log
        self.lock = threading.Lock()
        self.active_sockets: set[socket.socket] = set()
        self.server: socket.socket | None = None
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self._chain_context = threading.local()
        self.url = ""
        self._preferred_dynamic_proxy = ""
        self._direct_dynamic_proxy = False
        self._resolve_lock = threading.Lock()
        self.last_error = ""

    def __enter__(self):
        if not self.local_proxy and not self.dynamic_proxy:
            return self
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(64)
        port = self.server.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, _exc_type, _exc, _tb):
        self.close()

    def effective_dynamic_proxy(self) -> str:
        with self.lock:
            return str(self._preferred_dynamic_proxy or self.dynamic_proxy or "").strip()

    def close(self) -> None:
        self.stop_event.set()
        if self.server:
            try:
                self.server.close()
            except Exception:
                pass
        self.server = None
        with self.lock:
            sockets = list(self.active_sockets)
            self.active_sockets.clear()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def set_dynamic_proxy(self, dynamic_proxy: str) -> None:
        sockets: list[socket.socket]
        with self.lock:
            self.dynamic_proxy = normalize_proxy_url(dynamic_proxy)
            self._preferred_dynamic_proxy = ""
            self._direct_dynamic_proxy = False
            sockets = list(self.active_sockets)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _track_socket(self, sock: socket.socket) -> None:
        with self.lock:
            self.active_sockets.add(sock)

    def _untrack_socket(self, sock: socket.socket) -> None:
        with self.lock:
            self.active_sockets.discard(sock)

    def _serve(self) -> None:
        assert self.server is not None
        while not self.stop_event.is_set():
            try:
                client, _addr = self.server.accept()
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()

    def _handle_client(self, client: socket.socket) -> None:
        upstream = None
        stage = "read_client_request"
        request_target = ""
        self._track_socket(client)
        try:
            client.settimeout(30)
            head = self._read_http_head(client)
            if not head:
                return
            stage = "parse_client_request"
            first_line = head.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
            parts = first_line.split()
            if len(parts) < 3:
                return
            method, target, version = parts[0].upper(), parts[1], parts[2]
            if method == "CONNECT":
                request_target = target
                stage = "open_proxy_chain"
                upstream = self._open_chain_to_target(target)
                self._track_socket(upstream)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                stage = "relay"
                self._relay(client, upstream)
                return
            rewritten = self._rewrite_plain_request(head, method, target, version)
            request_target = self._target_from_plain_request(method, target, head)
            stage = "open_proxy_chain"
            upstream = self._open_chain_to_target(request_target)
            self._track_socket(upstream)
            upstream.sendall(rewritten)
            stage = "relay"
            self._relay(client, upstream)
        except Exception as exc:
            if not self.stop_event.is_set():
                self._log_chain_failure(exc, stage, request_target)
            try:
                reason = self._failure_http_reason(exc)
                client.sendall(
                    f"HTTP/1.1 502 {reason}\r\nContent-Length: 0\r\n\r\n".encode("ascii")
                )
            except Exception:
                pass
        finally:
            self._untrack_socket(client)
            if upstream:
                self._untrack_socket(upstream)
                try:
                    upstream.close()
                except Exception:
                    pass
            try:
                client.close()
            except Exception:
                pass

    def _log_chain_failure(self, exc: Exception, fallback_stage: str, target: str) -> None:
        cause = exc
        stage = fallback_stage
        if isinstance(exc, ProxyChainStageError):
            stage = exc.stage
            cause = exc.cause
        error_text = self._sanitize_chain_error(cause)
        errno_value = getattr(cause, "errno", None)
        errno_text = f" errno={errno_value}" if isinstance(errno_value, int) else ""
        target_text = self._sanitize_chain_target(target)
        target_field = f" target={target_text}" if target_text else ""
        try:
            self.log(
                "代理链底层失败: "
                f"stage={stage} error={type(cause).__name__}{errno_text}: {error_text}"
                f"{target_field} {format_proxy_chain_label(self.local_proxy, self.dynamic_proxy)}"
            )
        except Exception:
            pass

    @staticmethod
    def _failure_http_reason(exc: Exception) -> str:
        """Return a credential-free reason visible to CONNECT clients."""
        cause = exc.cause if isinstance(exc, ProxyChainStageError) else exc
        text = str(cause or "")
        lowered = text.lower()
        if "SOCKS5" in text and "未接受认证方式" in text:
            return "SOCKS5_AUTH_METHOD_REJECTED"
        if "SOCKS5" in text and "认证失败" in text:
            return "SOCKS5_AUTH_FAILED"
        if "SOCKS5" in text and "提前关闭连接" in text:
            return "SOCKS5_EARLY_CLOSE"
        if "SOCKS5 CONNECT" in text:
            return "SOCKS5_CONNECT_FAILED"
        if "10061" in text or "connection refused" in lowered:
            return "UPSTREAM_CONNECTION_REFUSED"
        if "10013" in text or isinstance(cause, PermissionError):
            return "NETWORK_PERMISSION_DENIED"
        if "timeout" in lowered or "timed out" in lowered:
            return "UPSTREAM_TIMEOUT"
        return "PROXY_CHAIN_FAILED"

    @staticmethod
    def _sanitize_chain_error(exc: Exception) -> str:
        text = str(exc or "").replace("\r", " ").replace("\n", " ")

        def replace_proxy_url(match: re.Match[str]) -> str:
            parsed = urlparse(match.group(0))
            scheme = parsed.scheme or "http"
            host = parsed.hostname or "HOST"
            default_port = 1080 if scheme.startswith("socks5") else 443 if scheme == "https" else 80
            port = parsed.port or default_port
            auth = "***:***@" if parsed.username or parsed.password else ""
            return f"{scheme}://{auth}{host}:{port}"

        text = re.sub(
            r"(?i)\b(https?|socks5h?)://[^\s'\"]+",
            replace_proxy_url,
            text,
        )
        return text[:300] or "no detail"

    @staticmethod
    def _sanitize_chain_target(target: str) -> str:
        value = str(target or "").strip()
        if not value:
            return ""
        if value.startswith(("http://", "https://")):
            parsed = urlparse(value)
            if not parsed.hostname:
                return ""
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            return f"{parsed.hostname}:{port}"
        return value.split("/", 1)[0][:255]

    def _read_http_head(self, client: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 65536:
            chunk = client.recv(4096)
            if not chunk:
                break
            data += chunk
        return data

    def _target_from_plain_request(self, method: str, target: str, head: bytes) -> str:
        if target.startswith("http://") or target.startswith("https://"):
            parsed = urlparse(target)
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            return f"{parsed.hostname}:{port}"
        host = ""
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"host:"):
                host = line.split(b":", 1)[1].strip().decode("latin1")
                break
        return host

    def _rewrite_plain_request(self, head: bytes, method: str, target: str, version: str) -> bytes:
        if not (target.startswith("http://") or target.startswith("https://")):
            return head
        parsed = urlparse(target)
        path = parsed.path or "/"
        if parsed.query:
            path += f"?{parsed.query}"
        lines = head.split(b"\r\n")
        lines[0] = f"{method} {path} {version}".encode("latin1")
        return b"\r\n".join(lines)

    def _open_chain_to_target(self, target: str) -> socket.socket:
        with self.lock:
            local_proxy = self.local_proxy
            dynamic_proxy = self.dynamic_proxy
        if dynamic_proxy:
            with self._resolve_lock:
                candidates = self._ordered_dynamic_proxy_candidates(dynamic_proxy)
                if local_proxy and self._direct_dynamic_proxy:
                    sock, failures = self._try_dynamic_candidates(target, candidates, "")
                    if sock is not None:
                        return sock
                    raise self._dynamic_candidate_error("direct dynamic proxy negotiation failed", failures)

                sock, failures = self._try_dynamic_candidates(target, candidates, local_proxy)
                if sock is not None:
                    return sock
                failure_text = " | ".join(self._dynamic_candidate_failure_text(item) for item in failures)
                if local_proxy and self._should_try_direct_fallback(failure_text):
                    self.log("本机第一跳被地区代理拒绝，正在尝试地区代理直连回退")
                    direct_sock, direct_failures = self._try_dynamic_candidates(target, candidates, "")
                    if direct_sock is not None:
                        self._direct_dynamic_proxy = True
                        self.log("地区代理直连回退成功，当前任务后续请求将绕过本机第一跳")
                        return direct_sock
                    failures.extend(direct_failures)
                if len(candidates) == 1 and failures:
                    raise failures[-1]
                raise self._dynamic_candidate_error("dynamic proxy negotiation failed", failures)
        if local_proxy:
            try:
                sock = self._connect_proxy(local_proxy)
                self._track_socket(sock)
            except Exception as exc:
                raise ProxyChainStageError("local_proxy_tcp_connect", exc) from exc
            try:
                self._tunnel_via_proxy(sock, local_proxy, target)
            except Exception as exc:
                self._close_failed_chain_socket(sock)
                detail = str(getattr(self._chain_context, "stage", "") or "")
                stage = f"local_proxy_{detail}" if detail else "local_proxy_connect_target"
                raise ProxyChainStageError(stage, exc) from exc
            return sock
        host, port = self._split_host_port(target, 80)
        try:
            return socket.create_connection((host, port), timeout=30)
        except Exception as exc:
            raise ProxyChainStageError("direct_target_tcp_connect", exc) from exc

    def _try_dynamic_candidates(
        self,
        target: str,
        candidates: list[str],
        local_proxy: str,
    ) -> tuple[socket.socket | None, list[ProxyChainStageError]]:
        failures: list[ProxyChainStageError] = []
        for candidate in candidates:
            sock = None
            try:
                if local_proxy:
                    try:
                        sock = self._connect_proxy(local_proxy)
                        self._track_socket(sock)
                    except Exception as exc:
                        raise ProxyChainStageError("local_proxy_tcp_connect", exc, candidate) from exc
                    try:
                        self._tunnel_via_proxy(sock, local_proxy, self._proxy_connect_target(candidate))
                    except Exception as exc:
                        detail = str(getattr(self._chain_context, "stage", "") or "")
                        stage = f"local_proxy_{detail}" if detail else "local_proxy_connect_dynamic"
                        raise ProxyChainStageError(stage, exc, candidate) from exc
                else:
                    try:
                        sock = self._connect_proxy(candidate)
                        self._track_socket(sock)
                    except Exception as exc:
                        raise ProxyChainStageError("dynamic_proxy_tcp_connect", exc, candidate) from exc
                try:
                    self._tunnel_via_proxy(sock, candidate, target)
                except Exception as exc:
                    detail = str(getattr(self._chain_context, "stage", "") or "")
                    stage = f"dynamic_proxy_{detail}" if detail else "dynamic_proxy_connect_target"
                    raise ProxyChainStageError(stage, exc, candidate) from exc
                self._remember_dynamic_proxy_candidate(candidate)
                return sock, failures
            except ProxyChainStageError as exc:
                if sock is not None:
                    self._close_failed_chain_socket(sock)
                failures.append(exc)
                if exc.stage == "local_proxy_tcp_connect":
                    break
        return None, failures

    def _remember_dynamic_proxy_candidate(self, candidate: str) -> None:
        with self.lock:
            previous = self._preferred_dynamic_proxy
            self._preferred_dynamic_proxy = candidate
            original = self.dynamic_proxy
        if candidate == previous:
            return
        parsed = urlparse(candidate)
        original_parsed = urlparse(original)
        changes = []
        if parsed.hostname != original_parsed.hostname:
            changes.append("已切换备用入口")
        original_auth = (unquote(original_parsed.username or ""), unquote(original_parsed.password or ""))
        candidate_auth = (unquote(parsed.username or ""), unquote(parsed.password or ""))
        if candidate_auth != original_auth:
            changes.append("已校正凭据顺序")
        suffix = f"，{'，'.join(changes)}" if changes else ""
        try:
            self.log(f"地区代理握手通过：{parsed.scheme.upper()}{suffix}")
        except Exception:
            pass

    @staticmethod
    def _should_try_direct_fallback(error: str) -> bool:
        lowered = str(error or "").lower()
        return (
            "403 forbidden" in lowered
            or "forbidden ip=" in lowered
            or "not supported" in lowered
        )

    def _dynamic_candidate_failure_text(self, failure: ProxyChainStageError) -> str:
        candidate = urlparse(str(getattr(failure, "candidate", "") or ""))
        candidate_label = ""
        if candidate.hostname:
            default_port = 1080 if candidate.scheme.startswith("socks5") else 443 if candidate.scheme == "https" else 80
            candidate_label = f"candidate={candidate.hostname}:{candidate.port or default_port},"
        return (
            f"{candidate_label}stage={failure.stage},"
            f"error={type(failure.cause).__name__}:{self._sanitize_chain_error(failure.cause)}"
        )

    def _dynamic_candidate_error(
        self,
        label: str,
        failures: list[ProxyChainStageError],
    ) -> ProxyChainStageError:
        details = " | ".join(self._dynamic_candidate_failure_text(item) for item in failures)
        cause = RuntimeError(f"{label}: {details or 'no candidates'}")
        return ProxyChainStageError("dynamic_proxy_negotiation", cause)

    def _ordered_dynamic_proxy_candidates(self, proxy_url: str) -> list[str]:
        candidates = self._dynamic_proxy_candidates(proxy_url)
        with self.lock:
            preferred = self._preferred_dynamic_proxy
        if preferred in candidates:
            candidates.remove(preferred)
            candidates.insert(0, preferred)
        return candidates

    @staticmethod
    def _dynamic_proxy_candidates(proxy_url: str) -> list[str]:
        """Build ClipProxy Traffic SOCKS5 candidates without mutating credentials."""
        parsed = urlparse(proxy_url)
        hostname = str(parsed.hostname or "").lower()
        if not hostname.endswith(".cliproxy.io"):
            return [proxy_url]

        if hostname == "sg.cliproxy.io":
            hosts = ["sg.cliproxy.io", "us.cliproxy.io"]
        elif hostname in {"us.cliproxy.io", "us2.cliproxy.io"}:
            hosts = ["us.cliproxy.io", "sg.cliproxy.io"]
        else:
            return [proxy_url]
        username = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        candidates = []
        for host in hosts:
            auth = ""
            if parsed.username is not None or parsed.password is not None:
                auth = f"{quote(username, safe='')}:{quote(password, safe='')}@"
            candidate = f"socks5h://{auth}{host}:{parsed.port or 3010}"
            if candidate not in candidates:
                candidates.append(candidate)
        return candidates

    def _close_failed_chain_socket(self, sock: socket.socket) -> None:
        self._untrack_socket(sock)
        try:
            sock.close()
        except Exception:
            pass

    def _connect_proxy(self, proxy_url: str) -> socket.socket:
        parsed = urlparse(proxy_url)
        if parsed.scheme not in ("http", "https", "socks5", "socks5h"):
            raise RuntimeError(f"链式代理协议不受支持: {parsed.scheme or 'missing'}")
        host = parsed.hostname
        if not host:
            raise RuntimeError("代理地址缺少 host")
        port = parsed.port or (443 if parsed.scheme == "https" else 1080 if parsed.scheme.startswith("socks5") else 80)
        raw = socket.create_connection((host, port), timeout=30)
        if parsed.scheme == "https":
            try:
                return ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            except BaseException:
                try:
                    raw.close()
                except Exception:
                    pass
                raise
        return raw

    def _tunnel_via_proxy(self, sock: socket.socket, proxy_url: str, target: str) -> None:
        self._chain_context.stage = ""
        scheme = urlparse(proxy_url).scheme.lower()
        if scheme in ("http", "https"):
            self._send_connect(sock, target, proxy_url=proxy_url)
            return
        if scheme in ("socks5", "socks5h"):
            self._chain_context.stage = "socks5_start"
            self._send_socks5_connect(sock, target, proxy_url)
            return
        raise RuntimeError(f"链式代理协议不受支持: {scheme or 'missing'}")

    @staticmethod
    def _recv_exact(sock: socket.socket, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise RuntimeError("SOCKS5 代理提前关闭连接")
            data += chunk
        return data

    def _send_socks5_connect(self, sock: socket.socket, target: str, proxy_url: str) -> None:
        parsed = urlparse(proxy_url)
        username = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        methods = b"\x00\x02" if username else b"\x00"
        self._chain_context.stage = "socks5_greeting"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        greeting = self._recv_exact(sock, 2)
        if greeting[0] != 5 or greeting[1] == 0xFF:
            raise RuntimeError("SOCKS5 代理未接受认证方式")
        if greeting[1] == 0x02:
            user_bytes = username.encode("utf-8")
            pass_bytes = password.encode("utf-8")
            if not user_bytes or len(user_bytes) > 255 or len(pass_bytes) > 255:
                raise RuntimeError("SOCKS5 账号或密码长度无效")
            auth_request = (
                b"\x01"
                + bytes([len(user_bytes)])
                + user_bytes
                + bytes([len(pass_bytes)])
                + pass_bytes
            )
            self._chain_context.stage = "socks5_auth"
            sock.sendall(auth_request)
            auth_reply = self._recv_exact(sock, 2)
            if auth_reply != b"\x01\x00":
                raise RuntimeError("SOCKS5 账号认证失败")
        elif greeting[1] != 0x00:
            raise RuntimeError(f"SOCKS5 代理返回未知认证方式: {greeting[1]}")

        host, port = self._split_host_port(target, 443)
        try:
            packed_host = socket.inet_pton(socket.AF_INET, host)
            address = b"\x01" + packed_host
        except OSError:
            try:
                packed_host = socket.inet_pton(socket.AF_INET6, host)
                address = b"\x04" + packed_host
            except OSError:
                domain = host.encode("idna")
                if not domain or len(domain) > 255:
                    raise RuntimeError("SOCKS5 目标域名长度无效")
                address = b"\x03" + bytes([len(domain)]) + domain
        self._chain_context.stage = "socks5_connect_reply"
        sock.sendall(b"\x05\x01\x00" + address + int(port).to_bytes(2, "big"))
        reply = self._recv_exact(sock, 4)
        if reply[0] != 5 or reply[1] != 0:
            error_names = {
                1: "general failure",
                2: "connection not allowed",
                3: "network unreachable",
                4: "host unreachable",
                5: "connection refused",
                6: "TTL expired",
                7: "command not supported",
                8: "address type not supported",
            }
            raise RuntimeError(f"SOCKS5 CONNECT 失败: {error_names.get(reply[1], f'code {reply[1]}')}")
        self._chain_context.stage = "socks5_connect_reply_body"
        address_type = reply[3]
        if address_type == 1:
            self._recv_exact(sock, 4)
        elif address_type == 3:
            domain_size = self._recv_exact(sock, 1)[0]
            self._recv_exact(sock, domain_size)
        elif address_type == 4:
            self._recv_exact(sock, 16)
        else:
            raise RuntimeError(f"SOCKS5 返回未知地址类型: {address_type}")
        self._recv_exact(sock, 2)
        self._chain_context.stage = ""

    def _proxy_connect_target(self, proxy_url: str) -> str:
        parsed = urlparse(proxy_url)
        if not parsed.hostname:
            raise RuntimeError(f"动态代理地址缺少 host: {proxy_url}")
        default_port = 1080 if parsed.scheme.startswith("socks5") else 443 if parsed.scheme == "https" else 80
        return f"{parsed.hostname}:{parsed.port or default_port}"

    def _send_connect(self, sock: socket.socket, target: str, proxy_url: str = "") -> None:
        headers = [f"CONNECT {target} HTTP/1.1", f"Host: {target}", "Proxy-Connection: keep-alive"]
        auth = self._proxy_auth(proxy_url)
        if auth:
            headers.append(f"Proxy-Authorization: Basic {auth}")
        request = ("\r\n".join(headers) + "\r\n\r\n").encode("latin1")
        sock.sendall(request)
        response = self._read_http_head(sock)
        status = response.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
        if " 200 " not in f" {status} ":
            raise RuntimeError(f"代理 CONNECT 失败: {status}")

    def _proxy_auth(self, proxy_url: str) -> str:
        parsed = urlparse(proxy_url)
        if not parsed.username:
            return ""
        username = unquote(parsed.username)
        password = unquote(parsed.password or "")
        return base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")

    def _split_host_port(self, target: str, default_port: int) -> tuple[str, int]:
        if target.startswith("["):
            host, rest = target[1:].split("]", 1)
            port = int(rest[1:]) if rest.startswith(":") else default_port
            return host, port
        if ":" in target:
            host, port = target.rsplit(":", 1)
            return host, int(port)
        return target, default_port

    def _relay(self, left: socket.socket, right: socket.socket) -> None:
        sockets = [left, right]
        for sock in sockets:
            sock.settimeout(60.0)
        try:
            while True:
                pending_srcs = [s for s in sockets if getattr(s, "pending", lambda: 0)() > 0]
                if pending_srcs:
                    readable = pending_srcs
                else:
                    readable, _, _ = select.select(sockets, [], [], 60)
                    if not readable:
                        return
                for src in readable:
                    dst = right if src is left else left
                    data = src.recv(65536)
                    if not data:
                        return
                    dst.sendall(data)
        finally:
            try:
                right.close()
            except Exception:
                pass
