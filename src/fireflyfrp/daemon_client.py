from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import paths

_SOCKET_TIMEOUT = 20.0


class DaemonClientError(Exception):
    def __init__(self, code: str, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def __str__(self) -> str:
        return self.message


class DaemonClient:
    def __init__(self, socket_path: Path | None = None):
        self.socket_path = socket_path or paths.socket_path()
        self._counter = 0
        self._compatible = False

    def is_daemon_running(self) -> bool:
        try:
            return self._send({"id": 0, "method": "ping", "params": {}}) is not None
        except Exception:  # noqa: BLE001
            return False

    def ensure_daemon(self, timeout: float = 6.0) -> None:
        if not self._compatible:
            self._check_or_restart_stale_daemon()
        if self._can_connect():
            return
        self._spawn_daemon()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._can_connect():
                return
            time.sleep(0.1)
        raise DaemonClientError("daemon_unavailable", "无法启动 FireflyFrp 守护进程。")

    def _check_or_restart_stale_daemon(self) -> None:
        """Restart a daemon started by an older client build (same package version)."""
        from .daemon import DAEMON_PROTOCOL

        if not self._can_connect():
            self._compatible = True
            return
        try:
            pong = self._send({"method": "ping", "params": {}})
        except (ConnectionError, OSError, DaemonClientError):
            self._compatible = True
            return
        if isinstance(pong, dict) and pong.get("protocol") == DAEMON_PROTOCOL:
            self._compatible = True
            return
        # Old daemon: ask it to shut down and wait for the socket to disappear.
        try:
            self._send({"method": "shutdown", "params": {}})
        except Exception:  # noqa: BLE001
            pass
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if not self._can_connect():
                break
            time.sleep(0.1)
        self._compatible = True
        self._spawn_daemon()
        deadline = time.time() + 6.0
        while time.time() < deadline:
            if self._can_connect():
                return
            time.sleep(0.1)
        raise DaemonClientError("daemon_unavailable", "无法重启 FireflyFrp 守护进程。")

    def _can_connect(self) -> bool:
        try:
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.settimeout(2.0)
            try:
                conn.connect(str(self.socket_path))
                return True
            finally:
                conn.close()
        except OSError:
            return False

    def _spawn_daemon(self) -> None:
        paths.ensure_directories()
        package_root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            f"{package_root}{os.pathsep}{existing}" if existing else str(package_root)
        )
        env.setdefault("PYTHONIOENCODING", "utf-8")
        with open(os.devnull, "wb") as devnull:
            subprocess.Popen(
                [sys.executable, "-m", "fireflyfrp.cli", "daemon", "--foreground"],
                stdin=devnull,
                stdout=devnull,
                stderr=devnull,
                env=env,
                start_new_session=True,
                close_fds=True,
            )

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.ensure_daemon()
        try:
            return self._send({"method": method, "params": params or {}})
        except DaemonClientError:
            raise
        except (ConnectionError, OSError):
            # Daemon may have restarted; retry once.
            self.ensure_daemon()
            return self._send({"method": method, "params": params or {}})

    def _send(self, message: dict[str, Any]) -> Any:
        self._counter += 1
        payload = {
            "id": self._counter,
            "method": message["method"],
            "params": message.get("params") or {},
        }
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(_SOCKET_TIMEOUT)
        try:
            conn.connect(str(self.socket_path))
            conn.sendall(
                (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            )
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            if not data:
                raise ConnectionError("守护进程没有响应")
            response = json.loads(data.decode("utf-8"))
        finally:
            conn.close()
        if not response.get("ok"):
            error = response.get("error") or {}
            raise DaemonClientError(
                str(error.get("code") or "error"),
                str(error.get("message") or "操作失败"),
                error.get("data"),
            )
        return response.get("result")
