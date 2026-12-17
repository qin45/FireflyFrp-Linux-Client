from __future__ import annotations

import json
import os
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import paths
from .api import ApiClient, ApiError, CertificateUntrustedError, localize_error
from .auth_store import AuthSession, AuthStore, SettingsStore, _parse_utc
from .config import ClientConfig, is_valid_server_url, load_config
from .frpc import FrpcExitInfo, FrpcProcessManager
from .tls import CertificateTrustStore
from .tunnel_store import TunnelConfigStore

# Bumped whenever daemon IPC/behavior changes so clients restart stale daemons.
DAEMON_PROTOCOL = 3
TUNNEL_TYPES = ("tcp", "udp", "http", "https")
_USERNAME_RE = __import__("re").compile(r"^[A-Za-z0-9_-]{3,32}$")


class DaemonError(Exception):
    def __init__(self, message: str, code: str = "error", data: Any = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.data = data


def friendly_exit_notice(log_text: str) -> str | None:
    """把 frpc 的登录拒绝日志转换为中文提示。

    返回 None 表示不是登录拒绝；返回空字符串表示隧道令牌失效（通常已被
    其他客户端接管），调用方应按正常断开处理。
    """
    if not log_text:
        return None
    marker = "login to the server failed:"
    index = log_text.lower().rfind(marker)
    if index < 0:
        return None
    reason = log_text[index + len(marker) :].splitlines()[0].strip()
    suffix_index = reason.lower().find(". with loginfailexit enabled")
    if suffix_index >= 0:
        reason = reason[:suffix_index].strip()
    lower = reason.lower()
    if "invalid tunnel token" in lower or "unknown tunnel" in lower:
        return ""
    if "traffic exhausted" in lower:
        return "流量已耗尽，隧道已自动关闭，请联系管理员充值。"
    if "user is disabled" in lower:
        return "账号已被禁用，请联系管理员。"
    if lower.startswith("at most "):
        return "同时开启的隧道数量已达上限。"
    return f"隧道登录被服务器拒绝：{reason}" if reason else "隧道登录被服务器拒绝。"


def format_bytes(value: int) -> str:
    if value <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    amount = float(value)
    unit = 0
    while amount >= 1024 and unit < len(units) - 1:
        amount /= 1024
        unit += 1
    return f"{value} B" if unit == 0 else f"{amount:.2f} {units[unit]}"


class Daemon:
    """Owns the session, polls the backend, and manages local frpc processes."""

    def __init__(self, config_path: str | Path | None = None, start_poll: bool = True):
        self.config: ClientConfig = load_config(config_path)
        if self.config.load_error:
            raise DaemonError(self.config.load_error, code="config_error")
        self.settings_store = SettingsStore()
        self.settings_store.load()
        self.trust_store = CertificateTrustStore(self.config)
        self.api = ApiClient(self.config, self.trust_store)
        self.tunnel_configs = TunnelConfigStore()
        self.frpc = FrpcProcessManager(self.config)
        self._lock = threading.RLock()
        self._cmd_lock = threading.RLock()
        self.session: AuthSession | None = None
        self.user: dict[str, Any] | None = None
        self.local: dict[str, dict[str, Any]] = {}
        self.connection_error = ""
        self.last_event: dict[str, str] | None = None
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._start_poll = start_poll
        self._server_socket: socket.socket | None = None
        self._server_ready = threading.Event()

    # ---- lifecycle ----

    def run(self) -> None:
        paths.ensure_directories()
        self._restore_session()
        if self._start_poll:
            self._poll_thread = threading.Thread(
                target=self._poll_loop, daemon=True, name="fireflyfrp-poll"
            )
            self._poll_thread.start()
        self._serve()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            interval = max(1, self.config.poll_interval_seconds)
            if self._stop_event.wait(interval):
                break
            with self._lock:
                has_session = self.session is not None
            if not has_session:
                continue
            try:
                self.refresh_user()
            except Exception:  # noqa: BLE001
                pass

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            self.frpc.stop_all()
            self.session = None
            self.user = None
        if self._server_socket is not None:
            try:
                self._server_socket.close()
            except OSError:
                pass

    def _restore_session(self) -> None:
        settings = self.settings_store.settings
        server = settings.last_server_url.strip().rstrip("/")
        username = settings.last_username.strip()
        if self.config.lock_server_url and self.config.server_url:
            server = self.config.server_url
        if not server or not username:
            return
        store = AuthStore(server, username)
        auth = store.load()
        if auth is None:
            return
        if auth.is_expired():
            store.clear()
            return
        self.api.set_session(auth.server_url, auth.token)
        with self._lock:
            self.session = auth
        try:
            self.refresh_user()
        except CertificateUntrustedError:
            self.api.clear_session()
            with self._lock:
                self.session = None
        except ApiError:
            pass
        except Exception:
            pass

    # ---- session handling ----

    def _effective_server(self, server_url: str | None) -> str:
        if self.config.lock_server_url and self.config.server_url:
            return self.config.server_url
        value = (server_url or "").strip().rstrip("/")
        if not value:
            settings = self.settings_store.settings
            value = settings.last_server_url.strip().rstrip("/")
        if not value:
            raise DaemonError("请输入服务端地址（http:// 或 https://）。", code="validation")
        if not is_valid_server_url(value):
            raise DaemonError("请输入有效的服务端地址（http:// 或 https://）。", code="validation")
        parsed = urlparse(value)
        if parsed.scheme == "https" or parsed.scheme == "http":
            return value
        raise DaemonError("请输入有效的服务端地址（http:// 或 https://）。", code="validation")

    def register(
        self,
        server_url: str | None,
        username: str,
        password: str,
        remember: bool = True,
    ) -> dict[str, Any]:
        server = self._effective_server(server_url)
        username = username.strip()
        if not _USERNAME_RE.match(username):
            raise DaemonError(
                "用户名需为 3-32 位字母、数字、下划线或短横线。", code="validation"
            )
        if not (8 <= len(password) <= 72):
            raise DaemonError("密码长度需为 8-72 位。", code="validation")
        self.api.register(server, username, password)
        return self.login(server, username, password, remember)

    def login(
        self,
        server_url: str | None,
        username: str,
        password: str,
        remember: bool = True,
    ) -> dict[str, Any]:
        server = self._effective_server(server_url)
        username = username.strip()
        if not username:
            raise DaemonError("请输入用户名。", code="validation")
        if not password:
            raise DaemonError("请输入密码。", code="validation")
        with self._cmd_lock:
            if self.session is not None:
                self._end_session(clear_auth=False)
            response = self.api.login(server, username, password)
            token = str(response.get("access_token") or "")
            expires = _parse_utc(str(response.get("expires_at") or ""))
            if not token or expires is None:
                raise DaemonError("服务器返回了无效的登录响应。", code="api_error")
            auth = AuthSession(
                server_url=server, username=username, token=token, expires_at=expires
            )
            store = AuthStore(server, username)
            if remember:
                store.save(auth)
            else:
                store.clear()
            self.settings_store.settings.last_server_url = server
            self.settings_store.settings.last_username = username
            self.settings_store.save()
            self.api.set_session(server, token)
            with self._lock:
                self.session = auth
                self.user = None
                self.local = {}
                self.connection_error = ""
                self.last_event = None
            try:
                self.refresh_user()
            except CertificateUntrustedError:
                raise
            return self.status()

    def logout(self) -> dict[str, Any]:
        with self._cmd_lock:
            self._end_session(clear_auth=True)
            return self.status()

    def _end_session(self, clear_auth: bool) -> None:
        self.frpc.stop_all()
        auth = self.session
        if auth is not None:
            try:
                self.api.logout()
            except Exception:  # noqa: BLE001
                pass
            if clear_auth:
                AuthStore(auth.server_url, auth.username).clear()
        self.api.clear_session()
        with self._lock:
            self.session = None
            self.user = None
            self.local = {}
            self.connection_error = ""

    def _handle_session_expired(self) -> None:
        self.frpc.stop_all()
        auth = self.session
        if auth is not None:
            AuthStore(auth.server_url, auth.username).clear()
        self.api.clear_session()
        with self._lock:
            self.session = None
            self.user = None
            self.local = {}
            self.last_event = {
                "type": "session_expired",
                "message": "登录已失效，请重新登录。",
            }

    def _handle_account_disabled(self) -> None:
        self.frpc.stop_all()
        auth = self.session
        if auth is not None:
            AuthStore(auth.server_url, auth.username).clear()
        self.api.clear_session()
        with self._lock:
            self.session = None
            self.user = None
            self.local = {}
            self.last_event = {
                "type": "account_disabled",
                "message": "账号已被禁用，请联系管理员。",
            }

    def refresh_user(self) -> dict[str, Any] | None:
        with self._lock:
            session = self.session
        if session is None:
            return None
        try:
            user = self.api.get_user()
        except ApiError as exc:
            if exc.status_code == 401:
                self._handle_session_expired()
            elif exc.status_code == 403:
                self._handle_account_disabled()
            else:
                with self._lock:
                    self.connection_error = exc.message or "连接中断，正在重试…"
            raise
        with self._lock:
            self.user = user
            self.connection_error = ""
        self._apply_quota(user)
        return user

    def _apply_quota(self, user: dict[str, Any]) -> None:
        exhausted = int(user.get("traffic_remaining_bytes") or 0) <= 0 or str(
            user.get("status") or ""
        ).lower() == "exhausted"
        stopped_any = False
        with self._lock:
            tunnels = user.get("tunnels") or []
            for tunnel in tunnels:
                tid = tunnel.get("id")
                if not tid:
                    continue
                state = self.local.setdefault(tid, {})
                if exhausted:
                    if self.frpc.is_running(tid):
                        self.frpc.stop(tid)
                        stopped_any = True
                    state["exhausted"] = True
                    state["error"] = ""
                    state["log_running"] = False
                else:
                    if state.get("exhausted"):
                        state["exhausted"] = False
            if exhausted:
                for tid in list(self.local.keys()):
                    if self.frpc.is_running(tid):
                        self.frpc.stop(tid)
                        stopped_any = True
                    self.local[tid]["exhausted"] = True
                self.last_event = {
                    "type": "traffic_exhausted",
                    "message": "流量已耗尽，隧道已自动关闭，请联系管理员充值。",
                }
        if stopped_any:
            self.frpc.stop_all()

    # ---- tunnel operations ----

    def _require_user(self) -> dict[str, Any]:
        if self.session is None:
            raise DaemonError("请先登录。", code="unauthorized")
        if self.user is None:
            try:
                self.refresh_user()
            except ApiError as exc:
                raise DaemonError(exc.message, code="api_error") from exc
        return self.user or {}

    def _resolve_tunnel(self, ref: str) -> dict[str, Any]:
        user = self._require_user()
        tunnels = user.get("tunnels") or []
        ref = (ref or "").strip()
        if not ref:
            raise DaemonError("请指定隧道名称或 ID。", code="validation")
        for tunnel in tunnels:
            if tunnel.get("id") == ref:
                return tunnel
        matches = [t for t in tunnels if str(t.get("name") or "").strip() == ref]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise DaemonError(
                f"存在多个名为 {ref} 的隧道，请使用隧道 ID。", code="validation"
            )
        raise DaemonError(f"找不到隧道：{ref}", code="not_found")

    def _rotate_and_save(self, tunnel_id: str) -> str:
        response = self.api.rotate_tunnel_token(tunnel_id)
        config = str(response.get("frpc_config") or "")
        if not config:
            raise DaemonError("服务端没有返回 frpc 配置", code="api_error")
        self.tunnel_configs.save(tunnel_id, config)
        return config

    def start(self, ref: str, force: bool = False) -> dict[str, Any]:
        with self._cmd_lock:
            tunnel = self._resolve_tunnel(ref)
            tid = tunnel["id"]
            user = self.user or {}
            if int(user.get("traffic_remaining_bytes") or 0) <= 0:
                raise DaemonError("流量不足，请联系管理员充值。", code="traffic")
            enabled = [str(t).lower() for t in (user.get("enabled_tunnel_types") or [])]
            if str(tunnel.get("type") or "").lower() not in enabled:
                raise DaemonError(
                    f"该节点已禁用 {str(tunnel.get('type') or '').upper()} 隧道。",
                    code="disabled_type",
                )
            if self.frpc.is_running(tid):
                return self.status()
            stored = self.tunnel_configs.load(tid)
            active_elsewhere = bool(tunnel.get("active"))
            needs_rotate = force or active_elsewhere or not stored
            if needs_rotate and not force:
                message = (
                    "该隧道正在其他客户端运行。继续将重置令牌并断开其他客户端，是否继续？"
                    if active_elsewhere
                    else "本机没有该隧道的启动配置，将重置令牌并获取新配置，旧令牌会立即失效。是否继续？"
                )
                raise DaemonError(
                    message, code="confirmation_required", data={"message": message}
                )
            config = stored
            if needs_rotate or not config:
                config = self._rotate_and_save(tid)
            attempt = 0
            while True:
                with self._lock:
                    self.local[tid] = {"exhausted": False, "error": "", "starting": True}
                captured: dict[str, Any] = {"info": None}
                capturing = {"enabled": True}
                exit_event = threading.Event()

                def on_exit(
                    info: FrpcExitInfo,
                    _captured: dict[str, Any] = captured,
                    _capturing: dict[str, bool] = capturing,
                    _event: threading.Event = exit_event,
                ) -> None:
                    # 启动等待期间先暂存退出信息，由 start() 统一处理（必要时换取新令牌重试）
                    if _capturing["enabled"]:
                        _captured["info"] = info
                        _event.set()
                        return
                    self._on_frpc_exit(info)

                try:
                    self.frpc.start(tid, config, on_exit)
                except Exception as exc:
                    capturing["enabled"] = False
                    with self._lock:
                        self.local[tid] = {
                            "exhausted": False,
                            "error": str(exc),
                            "starting": False,
                        }
                    raise DaemonError(str(exc), code="frpc_error") from exc

                active = self._wait_for_active(tid)
                exit_info = captured["info"]
                if not active and exit_info is None and not self.frpc.is_running(tid):
                    # 进程退出线程有约 150ms 延迟，稍等退出信息写入
                    exit_event.wait(0.8)
                    exit_info = captured["info"]

                with self._lock:
                    state = self.local.setdefault(tid, {})
                    state["starting"] = False
                    exhausted = bool(state.get("exhausted"))

                if exhausted:
                    capturing["enabled"] = False
                    self.frpc.stop(tid)
                    try:
                        self.refresh_user()
                    except ApiError:
                        pass
                    return self.status()

                if active:
                    capturing["enabled"] = False
                    with self._lock:
                        self.local.setdefault(tid, {})["error"] = ""
                    try:
                        self.refresh_user()
                    except ApiError:
                        pass
                    return self.status()

                if (
                    attempt == 0
                    and exit_info is not None
                    and friendly_exit_notice(exit_info.log_tail) == ""
                ):
                    # 令牌无效/隧道不存在：刷新服务端状态，判断是本机配置过期还是已被其他客户端接管
                    capturing["enabled"] = False
                    self.frpc.stop(tid)
                    fresh_user: dict[str, Any] | None = None
                    session_ended = False
                    try:
                        fresh_user = self.api.get_user()
                        with self._lock:
                            self.user = fresh_user
                    except ApiError as exc:
                        if exc.status_code == 401:
                            self._handle_session_expired()
                            session_ended = True
                        elif exc.status_code == 403:
                            self._handle_account_disabled()
                            session_ended = True
                    if session_ended:
                        return self.status()
                    if fresh_user is not None:
                        fresh_tunnel = next(
                            (
                                t
                                for t in (fresh_user.get("tunnels") or [])
                                if t.get("id") == tid
                            ),
                            None,
                        )
                        if fresh_tunnel is None:
                            with self._lock:
                                self.local.setdefault(tid, {})["error"] = "找不到隧道。"
                            raise DaemonError("找不到隧道。", code="not_found")
                        if fresh_tunnel.get("active"):
                            message = (
                                "该隧道正在其他客户端运行。继续将重置令牌并断开其他客户端，是否继续？"
                            )
                            with self._lock:
                                self.local.setdefault(tid, {})["error"] = ""
                            raise DaemonError(
                                message,
                                code="confirmation_required",
                                data={"message": message},
                            )
                        self.tunnel_configs.delete(tid)
                        config = self._rotate_and_save(tid)
                        attempt += 1
                        continue

                # 启动失败：保留退出原因
                capturing["enabled"] = False
                if self.frpc.is_running(tid):
                    self.frpc.stop(tid)
                notice = (
                    friendly_exit_notice(exit_info.log_tail)
                    if exit_info is not None
                    else None
                )
                with self._lock:
                    state = self.local.setdefault(tid, {})
                    if notice:
                        state["error"] = notice
                    elif not state.get("error"):
                        state["error"] = "隧道未上线，请查看 frpc 日志。"
                try:
                    self.refresh_user()
                except ApiError:
                    pass
                return self.status()

    def _wait_for_active(self, tunnel_id: str) -> bool:
        for _ in range(20):
            if not self.frpc.is_running(tunnel_id):
                return False
            with self._lock:
                if self.local.get(tunnel_id, {}).get("exhausted"):
                    return False
            try:
                user = self.api.get_user()
                with self._lock:
                    self.user = user
                tunnel = next(
                    (t for t in (user.get("tunnels") or []) if t.get("id") == tunnel_id),
                    None,
                )
                if tunnel and tunnel.get("active"):
                    return True
            except ApiError as exc:
                if exc.status_code == 401:
                    self._handle_session_expired()
                    return False
                if exc.status_code == 403:
                    self._handle_account_disabled()
                    return False
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
        return False

    def _on_frpc_exit(self, info: FrpcExitInfo) -> None:
        tail = ""
        for line in reversed(info.log_tail.splitlines()):
            if line.strip():
                tail = line.strip()
                break
        notice = friendly_exit_notice(info.log_tail)
        looks_error = info.exit_code != 0 or any(
            key in tail.lower() for key in ("error", "fail", "panic", "fatal")
        )
        with self._lock:
            state = self.local.setdefault(info.tunnel_id, {})
            if state.get("exhausted"):
                return
            state["starting"] = False
            if notice is not None:
                # 登录被服务器拒绝：空字符串表示令牌失效（已被接管），按正常断开处理。
                state["error"] = notice
            else:
                state["error"] = (
                    f"frpc 异常退出：{tail}" if tail and looks_error else ""
                )
                if looks_error and not tail:
                    state["error"] = f"frpc 异常退出（代码 {info.exit_code}）"
            has_session = self.session is not None
        # Refresh immediately so the tunnel is shown as disconnected (and not as
        # "other client") without waiting for the next poll interval.
        if has_session:
            threading.Thread(
                target=self._refresh_after_exit, daemon=True, name="fireflyfrp-exit-refresh"
            ).start()

    def _refresh_after_exit(self) -> None:
        try:
            self.refresh_user()
        except Exception:  # noqa: BLE001
            pass

    def stop(self, ref: str) -> dict[str, Any]:
        with self._cmd_lock:
            tunnel = self._resolve_tunnel(ref)
            tid = tunnel["id"]
            self.frpc.stop(tid)
            with self._lock:
                state = self.local.setdefault(tid, {})
                state["starting"] = False
                state["error"] = ""
            try:
                self.refresh_user()
            except ApiError:
                pass
            return self.status()

    def takeover(self, ref: str) -> dict[str, Any]:
        return self.start(ref, force=True)

    def create(
        self, tunnel_type: str, name: str, local_ip: str, local_port: int
    ) -> dict[str, Any]:
        with self._cmd_lock:
            self._require_user()
            tunnel_type = (tunnel_type or "").lower()
            if tunnel_type not in TUNNEL_TYPES:
                raise DaemonError("无效的隧道类型。", code="validation")
            name = (name or "").strip()
            if not name or len(name) > 64:
                raise DaemonError("请输入隧道名称（1-64 个字符）。", code="validation")
            local_ip = (local_ip or "127.0.0.1").strip() or "127.0.0.1"
            if not (1 <= int(local_port) <= 65535):
                raise DaemonError("请输入有效的本地端口（1-65535）。", code="validation")
            try:
                response = self.api.create_tunnel(
                    tunnel_type, name, local_ip, int(local_port)
                )
            except ApiError as exc:
                raise DaemonError(exc.message, code="api_error") from exc
            tunnel = response.get("tunnel") or {}
            config = str(response.get("frpc_config") or "")
            if tunnel.get("id") and config:
                self.tunnel_configs.save(tunnel["id"], config)
            try:
                self.refresh_user()
            except ApiError:
                pass
            return self.status()

    def edit(
        self,
        ref: str,
        name: str | None = None,
        local_ip: str | None = None,
        local_port: int | None = None,
    ) -> dict[str, Any]:
        with self._cmd_lock:
            tunnel = self._resolve_tunnel(ref)
            tid = tunnel["id"]
            if name is None and local_ip is None and local_port is None:
                raise DaemonError("没有需要修改的字段。", code="validation")
            if name is not None:
                name = name.strip()
                if not name or len(name) > 64:
                    raise DaemonError("请输入隧道名称（1-64 个字符）。", code="validation")
            if local_ip is not None:
                local_ip = local_ip.strip() or "127.0.0.1"
            if local_port is not None and not (1 <= int(local_port) <= 65535):
                raise DaemonError("请输入有效的本地端口（1-65535）。", code="validation")
            endpoint_changed = (
                (local_ip is not None and local_ip != tunnel.get("local_ip"))
                or (
                    local_port is not None
                    and int(local_port) != int(tunnel.get("local_port") or 0)
                )
            )
            was_running = self.frpc.is_running(tid)
            if was_running:
                self.frpc.stop(tid)
            try:
                response = self.api.update_tunnel(
                    tid,
                    name=name,
                    local_ip=local_ip,
                    local_port=int(local_port) if local_port is not None else None,
                )
            except ApiError as exc:
                raise DaemonError(exc.message, code="api_error") from exc
            config = response.get("frpc_config") or ""
            if config:
                self.tunnel_configs.save(tid, config)
            try:
                self.refresh_user()
            except ApiError:
                pass
            if was_running and endpoint_changed and self.session is not None:
                user = self.user or {}
                exhausted = int(user.get("traffic_remaining_bytes") or 0) <= 0 or str(
                    user.get("status") or ""
                ).lower() == "exhausted"
                if not exhausted:
                    try:
                        self.start(tid)
                    except DaemonError as exc:
                        with self._lock:
                            self.local.setdefault(tid, {})["error"] = exc.message
            return self.status()

    def delete(self, ref: str) -> dict[str, Any]:
        with self._cmd_lock:
            tunnel = self._resolve_tunnel(ref)
            tid = tunnel["id"]
            self.frpc.stop(tid)
            try:
                self.api.delete_tunnel(tid)
            except ApiError as exc:
                raise DaemonError(exc.message, code="api_error") from exc
            self.tunnel_configs.delete(tid)
            with self._lock:
                self.local.pop(tid, None)
            try:
                self.refresh_user()
            except ApiError:
                pass
            return self.status()

    def change_password(self, old_password: str, new_password: str) -> dict[str, Any]:
        with self._cmd_lock:
            if self.session is None:
                raise DaemonError("请先登录。", code="unauthorized")
            if not old_password:
                raise DaemonError("请输入原密码。", code="validation")
            if not (8 <= len(new_password) <= 72):
                raise DaemonError("新密码长度需为 8-72 位。", code="validation")
            if new_password == old_password:
                raise DaemonError("新密码不能与原密码相同。", code="validation")
            try:
                self.api.change_password(old_password, new_password)
            except ApiError as exc:
                raise DaemonError(exc.message, code="api_error") from exc
            self.frpc.stop_all()
            auth = self.session
            if auth is not None:
                AuthStore(auth.server_url, auth.username).clear()
            self.api.clear_session()
            with self._lock:
                self.session = None
                self.user = None
                self.local = {}
                self.last_event = {
                    "type": "password_changed",
                    "message": "密码已修改，请重新登录。",
                }
            return self.status()

    def trust_cert(
        self, fingerprint: str | None = None, path: str | None = None
    ) -> dict[str, Any]:
        try:
            if path:
                value = self.trust_store.trust_file(Path(path).expanduser())
            elif fingerprint:
                value = self.trust_store.trust_fingerprint(fingerprint)
            else:
                raise ValueError("缺少证书文件或指纹")
        except (OSError, ValueError) as exc:
            raise DaemonError(f"无法信任证书：{exc}", code="validation") from exc
        return {"sha256": value}

    def clear_event(self) -> None:
        with self._lock:
            self.last_event = None

    # ---- status ----

    def status(self) -> dict[str, Any]:
        with self._lock:
            session = self.session
            user = self.user
            local = {k: dict(v) for k, v in self.local.items()}
            event = self.last_event
            connection_error = self.connection_error
        tunnels: list[dict[str, Any]] = []
        if user:
            for tunnel in user.get("tunnels") or []:
                tid = tunnel.get("id", "")
                state = local.get(tid, {})
                running = self.frpc.is_running(tid)
                active = bool(tunnel.get("active"))
                if state.get("exhausted"):
                    kind, label = "exhausted", "流量已耗尽"
                    error = "流量已耗尽，隧道已自动关闭，请联系管理员充值。"
                elif running and active:
                    kind, label, error = "online", "在线", ""
                elif running:
                    kind, label, error = "starting", "连接中", ""
                elif state.get("error"):
                    kind, label = "error", "连接断开"
                    error = str(state.get("error") or "")
                elif active:
                    kind, label, error = "other", "其他客户端", ""
                else:
                    kind, label, error = "closed", "隧道已关闭", ""
                item = dict(tunnel)
                item.update(
                    {
                        "local_running": running,
                        "status_kind": kind,
                        "status_label": label,
                        "error": error,
                        "log_tail": self.frpc.get_log_tail(tid) if state.get("error") else "",
                        "local_target": f"{tunnel.get('local_ip', '')}:{tunnel.get('local_port', '')}",
                    }
                )
                tunnels.append(item)
        settings = self.settings_store.settings
        return {
            "authenticated": session is not None,
            "server_url": session.server_url if session else "",
            "username": session.username if session else "",
            "user": user,
            "tunnels": tunnels,
            "enabled_tunnel_types": (user or {}).get("enabled_tunnel_types") or [],
            "connection_error": connection_error,
            "event": event,
            "config": {
                "server_url": self.config.server_url,
                "lock_server_url": self.config.lock_server_url,
                "server_url_visible": self.config.is_server_url_visible,
                "load_error": self.config.load_error,
                "poll_interval_seconds": self.config.poll_interval_seconds,
            },
            "settings": {
                "last_server_url": settings.last_server_url,
                "last_username": settings.last_username,
                "theme": settings.theme,
            },
            "version": __import__("fireflyfrp").__version__,
            "protocol": DAEMON_PROTOCOL,
        }

    def set_theme(self, theme: str) -> dict[str, Any]:
        if theme not in ("system", "light", "dark"):
            theme = "system"
        self.settings_store.settings.theme = theme
        self.settings_store.save()
        return self.status()

    # ---- socket server ----

    def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        params = params or {}
        if method == "ping":
            return {"pong": True, "protocol": DAEMON_PROTOCOL}
        if method == "status":
            return self.status()
        if method == "list":
            return self.status()
        if method == "login":
            result = self.login(
                params.get("server_url"),
                str(params.get("username") or ""),
                str(params.get("password") or ""),
                bool(params.get("remember", True)),
            )
            self.clear_event_after_success()
            return result
        if method == "register":
            return self.register(
                params.get("server_url"),
                str(params.get("username") or ""),
                str(params.get("password") or ""),
                bool(params.get("remember", True)),
            )
        if method == "logout":
            return self.logout()
        if method == "start":
            return self.start(str(params.get("ref") or ""), bool(params.get("force", False)))
        if method == "stop":
            return self.stop(str(params.get("ref") or ""))
        if method == "takeover":
            return self.takeover(str(params.get("ref") or ""))
        if method == "create":
            return self.create(
                str(params.get("type") or ""),
                str(params.get("name") or ""),
                str(params.get("local_ip") or "127.0.0.1"),
                int(params.get("local_port") or 0),
            )
        if method == "edit":
            return self.edit(
                str(params.get("ref") or ""),
                name=params.get("name"),
                local_ip=params.get("local_ip"),
                local_port=params.get("local_port"),
            )
        if method == "delete":
            return self.delete(str(params.get("ref") or ""))
        if method == "password":
            return self.change_password(
                str(params.get("old_password") or ""),
                str(params.get("new_password") or ""),
            )
        if method == "trust_cert":
            return self.trust_cert(
                fingerprint=params.get("fingerprint"), path=params.get("path")
            )
        if method == "set_theme":
            return self.set_theme(str(params.get("theme") or "system"))
        if method == "clear_event":
            self.clear_event()
            return {"ok": True}
        if method == "refresh":
            try:
                self.refresh_user()
            except ApiError as exc:
                raise DaemonError(exc.message, code="api_error") from exc
            return self.status()
        if method == "shutdown":
            threading.Thread(target=self.shutdown, daemon=True).start()
            return {"ok": True}
        raise DaemonError(f"未知方法：{method}", code="unknown_method")

    def clear_event_after_success(self) -> None:
        with self._lock:
            self.last_event = None

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any]:
        request_id = request.get("id")
        method = str(request.get("method") or "")
        params = request.get("params") or {}
        try:
            result = self._dispatch(method, params if isinstance(params, dict) else {})
            return {"id": request_id, "ok": True, "result": result}
        except CertificateUntrustedError as exc:
            return {
                "id": request_id,
                "ok": False,
                "error": {
                    "code": "certificate_untrusted",
                    "message": str(exc),
                    "data": exc.request.to_dict(),
                },
            }
        except DaemonError as exc:
            return {
                "id": request_id,
                "ok": False,
                "error": {"code": exc.code, "message": exc.message, "data": exc.data},
            }
        except ApiError as exc:
            return {
                "id": request_id,
                "ok": False,
                "error": {
                    "code": f"http_{exc.status_code}" if exc.status_code else "api_error",
                    "message": exc.message,
                    "data": {"status": exc.status_code},
                },
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "id": request_id,
                "ok": False,
                "error": {"code": "internal_error", "message": str(exc)},
            }

    def _serve(self) -> None:
        sock_path = paths.socket_path()
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(sock_path.parent, 0o700)
        except OSError:
            pass
        try:
            sock_path.unlink()
        except OSError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(sock_path))
        try:
            os.chmod(sock_path, 0o600)
        except OSError:
            pass
        server.listen(16)
        server.settimeout(0.5)
        self._server_socket = server
        try:
            paths.write_private_file(paths.pid_file(), str(os.getpid()))
        except OSError:
            pass
        self._server_ready.set()
        try:
            while not self._stop_event.is_set():
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(
                    target=self._handle_connection, args=(conn,), daemon=True
                ).start()
        finally:
            try:
                server.close()
            except OSError:
                pass
            try:
                sock_path.unlink()
            except OSError:
                pass
            try:
                paths.pid_file().unlink()
            except OSError:
                pass

    def _handle_connection(self, conn: socket.socket) -> None:
        try:
            with conn:
                reader = conn.makefile("r", encoding="utf-8")
                for line in reader:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        request = json.loads(line)
                    except json.JSONDecodeError:
                        response = {
                            "id": None,
                            "ok": False,
                            "error": {"code": "bad_request", "message": "无效的 JSON 请求"},
                        }
                    else:
                        response = self.handle_request(request)
                    conn.sendall(
                        (json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8")
                    )
        except OSError:
            pass


def serve_daemon(config_path: str | Path | None = None) -> None:
    daemon = Daemon(config_path)
    daemon.run()


def parse_expires(value: str) -> datetime | None:
    return _parse_utc(value)


__all__ = [
    "Daemon",
    "DaemonError",
    "format_bytes",
    "serve_daemon",
    "localize_error",
    "TUNNEL_TYPES",
]
