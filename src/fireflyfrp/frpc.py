from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import paths
from .config import ClientConfig

_ANSI_ESCAPE = __import__("re").compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def ensure_login_fail_exit(config: str) -> str:
    """Make frpc exit on failed login instead of retrying forever."""
    if "loginFailExit" in config:
        return config
    marker = config.find("[[proxies]]")
    if marker < 0:
        return "loginFailExit = true\n" + config
    return config[:marker] + "loginFailExit = true\n\n" + config[marker:]


def resolve_frpc_path(config: ClientConfig) -> Path:
    if config.frpc_path:
        configured = Path(config.frpc_path).expanduser()
        if not configured.is_absolute():
            base = Path(config.source).parent if config.source else paths.config_dir()
            configured = base / configured
        if configured.is_file():
            return configured
    candidates = [
        paths.INSTALL_LIB_DIR / "frpc",
        Path(__file__).resolve().parents[1] / "frpc",
        Path(__file__).resolve().parents[1] / "vendor" / "frpc-linux-amd64",
        Path(__file__).resolve().parents[2] / "vendor" / "frpc-linux-amd64",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which("frpc")
    if found:
        return Path(found)
    return candidates[0]


@dataclass
class FrpcExitInfo:
    tunnel_id: str
    exit_code: int
    log_tail: str


class _FrpcProcess:
    def __init__(self, tunnel_id: str, config_path: Path, log_path: Path | None):
        self.tunnel_id = tunnel_id
        self.config_path = config_path
        self.process: subprocess.Popen[bytes] | None = None
        self.lines: deque[str] = deque(maxlen=300)
        self.lock = threading.Lock()
        self.suppress_exit = False
        self._log_handle = None
        if log_path is not None:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log_handle = log_path.open("w", encoding="utf-8")
            except OSError:
                self._log_handle = None

    def append(self, line: str | None) -> None:
        if line is None:
            return
        line = _ANSI_ESCAPE.sub("", line).rstrip()
        if not line:
            return
        with self.lock:
            self.lines.append(line)
            if self._log_handle is not None:
                try:
                    self._log_handle.write(line + "\n")
                    self._log_handle.flush()
                except OSError:
                    pass

    def log_tail(self, count: int = 20) -> str:
        with self.lock:
            return "\n".join(list(self.lines)[-count:])

    def delete_config(self) -> None:
        try:
            self.config_path.unlink()
        except OSError:
            pass

    def close(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None


class FrpcProcessManager:
    """Runs one frpc process per tunnel."""

    def __init__(
        self,
        config: ClientConfig,
        run_dir: Path | None = None,
        logs_dir: Path | None = None,
    ):
        self.config = config
        self.run_dir = run_dir or paths.run_dir()
        self.logs_dir = logs_dir or paths.logs_dir()
        self._processes: dict[str, _FrpcProcess] = {}
        self._lock = threading.RLock()

    def is_running(self, tunnel_id: str) -> bool:
        with self._lock:
            proc = self._processes.get(tunnel_id)
            return proc is not None and proc.process is not None and proc.process.poll() is None

    def get_log_tail(self, tunnel_id: str) -> str:
        with self._lock:
            proc = self._processes.get(tunnel_id)
            return proc.log_tail() if proc else ""

    def start(
        self,
        tunnel_id: str,
        frpc_config: str,
        on_exit: Callable[[FrpcExitInfo], None] | None = None,
    ) -> None:
        with self._lock:
            if self.is_running(tunnel_id):
                raise RuntimeError("该隧道已经在本机运行")
        frpc_path = resolve_frpc_path(self.config)
        if not frpc_path.is_file():
            raise FileNotFoundError(
                f"找不到 frpc 可执行文件：{frpc_path}。请配置 frpcPath 或安装 fireflyfrp-cli。"
            )
        self.run_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.run_dir, 0o700)
        except OSError:
            pass
        config_path = self.run_dir / f"{tunnel_id}.toml"
        paths.write_private_file(config_path, ensure_login_fail_exit(frpc_config))
        instance = _FrpcProcess(
            tunnel_id, config_path, self.logs_dir / f"frpc-{tunnel_id}.log"
        )
        try:
            instance.process = subprocess.Popen(
                [str(frpc_path), "-c", str(config_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(frpc_path.parent),
                start_new_session=True,
            )
        except OSError as exc:
            instance.delete_config()
            instance.close()
            raise RuntimeError(f"无法启动 frpc：{exc}") from exc
        with self._lock:
            self._processes[tunnel_id] = instance
        threading.Thread(
            target=self._reader,
            args=(instance,),
            daemon=True,
            name=f"frpc-log-{tunnel_id[:8]}",
        ).start()
        threading.Thread(
            target=self._waiter,
            args=(instance, on_exit),
            daemon=True,
            name=f"frpc-wait-{tunnel_id[:8]}",
        ).start()

    @staticmethod
    def _reader(instance: _FrpcProcess) -> None:
        process = instance.process
        if process is None or process.stdout is None:
            return
        try:
            for raw in iter(process.stdout.readline, b""):
                instance.append(raw.decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            pass
        finally:
            try:
                process.stdout.close()
            except OSError:
                pass

    def _waiter(
        self,
        instance: _FrpcProcess,
        on_exit: Callable[[FrpcExitInfo], None] | None,
    ) -> None:
        process = instance.process
        if process is None:
            return
        code = process.wait()
        time.sleep(0.15)
        with self._lock:
            current = self._processes.get(instance.tunnel_id) is instance
            if current:
                self._processes.pop(instance.tunnel_id, None)
            suppress = instance.suppress_exit
        if not current:
            # 旧进程退出时该隧道已有新进程在运行：不要删除新进程的配置，也不要回调
            instance.close()
            return
        instance.delete_config()
        instance.close()
        if suppress or on_exit is None:
            return
        info = FrpcExitInfo(instance.tunnel_id, code, instance.log_tail())
        try:
            on_exit(info)
        except Exception:  # noqa: BLE001
            pass

    def stop(self, tunnel_id: str) -> None:
        with self._lock:
            instance = self._processes.pop(tunnel_id, None)
        if instance is None:
            return
        instance.suppress_exit = True
        process = instance.process
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    process.terminate()
                except OSError:
                    pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        process.kill()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        instance.delete_config()
        instance.close()

    def stop_all(self) -> None:
        with self._lock:
            ids = list(self._processes.keys())
        for tunnel_id in ids:
            self.stop(tunnel_id)

    def dispose(self) -> None:
        self.stop_all()
