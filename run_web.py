"""One-click launcher for Workbench v2 Web UI + FastAPI backend."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from workbench.api import create_app
from workbench.config import DEFAULT_HOST, DEFAULT_PORT


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _probe_existing_workbench(host: str, port: int) -> bool:
    """Return True if an existing OpenAI Workbench v2 backend is already healthy on host:port."""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{probe_host}:{port}/api/health"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=1.5) as resp:
            if getattr(resp, "status", 0) != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return bool(isinstance(data, dict) and data.get("ok") and "db_path" in data)
    except Exception:
        return False


def _find_pids_listening_on_port_posix(port: int) -> set[int]:
    """Locate local PIDs listening on TCP ``port`` on Linux/macOS."""
    my_pid = os.getpid()
    pids: set[int] = set()

    # 1. Prefer lsof (available on macOS and most Linux distributions)
    try:
        out = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        for token in out.split():
            if token.isdigit():
                pid = int(token)
                if pid > 0 and pid != my_pid:
                    pids.add(pid)
        if pids:
            return pids
    except Exception:
        pass

    # 2. Fallback to ss on minimal Linux hosts without lsof
    try:
        out = subprocess.check_output(
            ["ss", "-lptn", f"sport = :{port}"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        for match in re.finditer(r"pid=(\d+)", out):
            pid = int(match.group(1))
            if pid > 0 and pid != my_pid:
                pids.add(pid)
        if pids:
            return pids
    except Exception:
        pass

    # 3. Fallback to fuser
    try:
        out = subprocess.check_output(
            ["fuser", f"{port}/tcp"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        for token in out.split():
            token = token.strip()
            if token.isdigit():
                pid = int(token)
                if pid > 0 and pid != my_pid:
                    pids.add(pid)
    except Exception:
        pass

    return pids


def _stop_pid_listening_on_port(port: int) -> bool:
    """Gracefully stop an existing local Workbench process bound to ``port``."""
    if sys.platform != "win32":
        pids = _find_pids_listening_on_port_posix(port)
        if not pids:
            return False
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if _is_port_free("127.0.0.1", port):
                return True
            time.sleep(0.15)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if _is_port_free("127.0.0.1", port):
                return True
            time.sleep(0.15)
        return _is_port_free("127.0.0.1", port)

    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
        )
    except Exception:
        return False
    my_pid = os.getpid()
    pids: set[int] = set()
    suffix = f":{port}"
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
            if parts[1].endswith(suffix):
                try:
                    pid = int(parts[4])
                    if pid > 0 and pid != my_pid:
                        pids.add(pid)
                except ValueError:
                    pass
    if not pids:
        return False
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except Exception:
            pass
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if _is_port_free("127.0.0.1", port):
            return True
        time.sleep(0.15)
    return _is_port_free("127.0.0.1", port)


def _pick_available_port(host: str, preferred_port: int, *, max_tries: int = 50) -> int:
    for offset in range(max_tries):
        candidate = preferred_port + offset
        if _is_port_free(host, candidate):
            return candidate
    raise RuntimeError(f"端口 {preferred_port}..{preferred_port + max_tries - 1} 均被占用，请用 --port 指定其他端口")


def main() -> None:
    parser = argparse.ArgumentParser(description="启动 OpenAI 注册与提链工作台 Web v2")
    parser.add_argument("--host", default=DEFAULT_HOST, help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"监听端口（默认 {DEFAULT_PORT}，被占用时自动顺延）")
    parser.add_argument("--strict-port", action="store_true", help="端口被占用时不自动顺延，直接报错退出")
    parser.add_argument("--restart", action="store_true", help="若端口已有旧工作台进程，先自动关闭旧进程再在同端口重启")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    port = args.port
    if not _is_port_free(args.host, port) and _probe_existing_workbench(args.host, port):
        if args.restart:
            print(f"[Workbench v2] 检测到旧工作台运行在端口 {port}，正在自动重启…", flush=True)
            if _stop_pid_listening_on_port(port):
                print(f"[Workbench v2] 旧工作台已关闭，正在端口 {port} 重新启动", flush=True)
            else:
                print(f"[Workbench v2] 未能关闭端口 {port} 的旧进程，将自动寻找可用端口", flush=True)
        else:
            existing_url = f"http://{args.host}:{port}"
            print(f"[Workbench v2] 工作台已在运行中: {existing_url}", flush=True)
            print("[Workbench v2] 提示：如需重启以加载最新更新，请运行「启动Web工作台.cmd --restart」或「./deploy.sh restart」（也可直接加 --restart 参数）", flush=True)
            if not args.no_browser:
                try:
                    webbrowser.open(existing_url)
                except Exception:
                    pass
            return

    if not args.strict_port:
        port = _pick_available_port(args.host, port)
        if port != args.port:
            print(f"[Workbench v2] 端口 {args.port} 已被其他程序占用，已自动切换至可用端口 {port}", flush=True)

    url = f"http://{args.host}:{port}"
    if not args.no_browser:
        def _open() -> None:
            time.sleep(1.0)
            try:
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    print(f"[Workbench v2] Web 工作台启动中: {url}  (API 文档: {url}/docs)", flush=True)
    app = create_app()
    uvicorn.run(app, host=args.host, port=port, log_level="info")


if __name__ == "__main__":
    main()
