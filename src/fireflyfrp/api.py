from __future__ import annotations

import http.client
import json
import os
import re
import ssl
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .config import ClientConfig
from .tls import (
    CertificateTrustRequest,
    CertificateTrustStore,
    certificate_info_from_der,
    fingerprint_from_der,
)

_EXACT_MESSAGES = {
    "invalid username or password": "用户名或密码错误",
    "user is disabled": "账号已被禁用，请联系管理员",
    "username already exists": "用户名已存在",
    "old password is incorrect": "原密码不正确",
    "invalid session": "登录已失效，请重新登录",
    "session expired": "登录已失效，请重新登录",
    "missing bearer token": "登录已失效，请重新登录",
    "tunnel not found": "隧道不存在",
    "user not found": "用户不存在",
    "not found": "请求的资源不存在",
    "http tunnels are disabled on this node": "当前节点已禁用 HTTP 隧道",
    "https tunnels are disabled on this node": "当前节点已禁用 HTTPS 隧道",
    "invalid tunnel type": "无效的隧道类型",
    "no free remote port in configured range": "没有可用的远程端口，请稍后重试",
    "source ip is not trusted": "来源地址不受信任",
    "invalid json": "请求格式错误",
    "invalid admin token": "管理员令牌无效",
    "server url is not configured": "服务端地址未配置",
    "access token is not configured": "登录状态未配置，请重新登录",
}

_AT_MOST_TUNNELS = re.compile(r"^at most (\d+) tunnels per user$", re.IGNORECASE)
_AT_LEAST_CHARS = re.compile(r"String should have at least (\d+) characters", re.IGNORECASE)
_AT_MOST_CHARS = re.compile(r"String should have at most (\d+) characters", re.IGNORECASE)
_HAS_CJK = re.compile(r"[一-鿿]")


def fallback_message(status_code: int) -> str:
    return {
        400: "请求参数有误，请检查输入",
        401: "登录已失效，请重新登录",
        403: "没有权限执行此操作",
        404: "请求的资源不存在",
        409: "操作冲突，请检查当前状态",
        422: "请求参数有误，请检查输入",
        429: "请求过于频繁，请稍后重试",
        500: "服务器内部错误，请稍后重试或联系管理员",
        502: "网关错误，请稍后重试",
        503: "服务暂时不可用，请稍后重试",
    }.get(status_code, f"请求失败（{status_code}）")


def localize_error(message: str | None, status_code: int) -> str:
    text = (message or "").strip()
    if not text:
        return fallback_message(status_code)
    if _HAS_CJK.search(text):
        return text
    exact = _EXACT_MESSAGES.get(text.lower())
    if exact:
        return exact
    match = _AT_MOST_TUNNELS.match(text)
    if match:
        return f"每个用户最多创建 {match.group(1)} 条隧道"
    match = _AT_LEAST_CHARS.search(text)
    if match:
        return f"长度不能少于 {match.group(1)} 个字符"
    match = _AT_MOST_CHARS.search(text)
    if match:
        return f"长度不能超过 {match.group(1)} 个字符"
    if text.lower().startswith("could not allocate tunnel resource"):
        return "无法分配隧道资源，请稍后重试"
    if text.lower().startswith("frps admin api unavailable"):
        return "frps 管理接口不可用，请稍后重试"
    if "String should match pattern" in text:
        return "用户名格式不正确，需为 3-32 位字母、数字、下划线或短横线"
    if "Input should be a valid integer" in text:
        return "请输入有效的整数"
    if "Field required" in text:
        return "请填写必填项"
    if "Input should be 'tcp'" in text:
        return "无效的隧道类型"
    return fallback_message(status_code)


class ApiError(Exception):
    def __init__(self, status_code: int, message: str, detail: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.detail = detail

    def __str__(self) -> str:
        return self.message


@dataclass
class CertificateUntrustedError(Exception):
    request: CertificateTrustRequest
    der: bytes

    def __str__(self) -> str:
        return f"服务器证书不受信任（{self.request.host}）"


class ApiClient:
    def __init__(
        self,
        config: ClientConfig,
        trust_store: CertificateTrustStore,
        server_url: str | None = None,
        token: str | None = None,
    ):
        self.config = config
        self.trust_store = trust_store
        self.server_url = (server_url or "").strip().rstrip("/")
        self.token = token

    def set_session(self, server_url: str, token: str) -> None:
        self.server_url = server_url.strip().rstrip("/")
        self.token = token

    def clear_session(self) -> None:
        self.token = None

    # ---- API methods ----

    def login(self, server_url: str, username: str, password: str) -> dict[str, Any]:
        return self._send(
            "POST",
            "/api/v1/auth/login",
            {"username": username, "password": password},
            require_auth=False,
            base_url=server_url,
        )

    def register(self, server_url: str, username: str, password: str) -> dict[str, Any]:
        return self._send(
            "POST",
            "/api/v1/auth/register",
            {"username": username, "password": password},
            require_auth=False,
            base_url=server_url,
        )

    def get_user(self) -> dict[str, Any]:
        return self._send("GET", "/api/v1/user", require_auth=True)

    def change_password(self, old_password: str, new_password: str) -> None:
        self._send(
            "POST",
            "/api/v1/auth/password",
            {"old_password": old_password, "new_password": new_password},
            require_auth=True,
        )

    def logout(self) -> None:
        try:
            self._send("POST", "/api/v1/auth/logout", require_auth=True)
        except Exception:  # noqa: BLE001 - logout is best effort
            pass

    def create_tunnel(
        self, tunnel_type: str, name: str, local_ip: str, local_port: int
    ) -> dict[str, Any]:
        return self._send(
            "POST",
            "/api/v1/tunnels",
            {
                "type": tunnel_type,
                "name": name,
                "local_ip": local_ip,
                "local_port": local_port,
            },
            require_auth=True,
        )

    def update_tunnel(
        self,
        tunnel_id: str,
        name: str | None = None,
        local_ip: str | None = None,
        local_port: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if local_ip is not None:
            body["local_ip"] = local_ip
        if local_port is not None:
            body["local_port"] = local_port
        return self._send(
            "PATCH",
            f"/api/v1/tunnels/{tunnel_id}",
            body,
            require_auth=True,
        )

    def delete_tunnel(self, tunnel_id: str) -> None:
        self._send("DELETE", f"/api/v1/tunnels/{tunnel_id}", require_auth=True)

    def rotate_tunnel_token(self, tunnel_id: str) -> dict[str, Any]:
        return self._send(
            "POST",
            f"/api/v1/tunnels/{tunnel_id}/token",
            require_auth=True,
        )

    # ---- transport ----

    def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        require_auth: bool = True,
        base_url: str | None = None,
    ) -> Any:
        server = (base_url or self.server_url).strip().rstrip("/")
        if not server:
            raise ApiError(0, "服务端地址未配置")
        if require_auth and not self.token:
            raise ApiError(0, "登录状态未配置，请重新登录")
        headers = {"Accept": "application/json"}
        payload: bytes | None = None
        if require_auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, content = self._request(server, method, path, headers, payload)
        try:
            data = json.loads(content.decode("utf-8")) if content else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
        if status >= 400:
            detail = None
            message = None
            if isinstance(data, dict):
                detail = data.get("detail")
                message = self._detail_to_text(detail)
            raise ApiError(status, localize_error(message, status), detail)
        return data

    @staticmethod
    def _detail_to_text(detail: Any) -> str | None:
        if isinstance(detail, str):
            return detail
        if isinstance(detail, list):
            parts: list[str] = []
            for item in detail:
                if isinstance(item, dict) and isinstance(item.get("msg"), str):
                    parts.append(item["msg"])
                elif isinstance(item, str):
                    parts.append(item)
            if parts:
                return "；".join(dict.fromkeys(parts))
        return None

    def _request(
        self,
        server: str,
        method: str,
        path: str,
        headers: dict[str, str],
        payload: bytes | None,
    ) -> tuple[int, bytes]:
        parsed = urlparse(server)
        scheme = parsed.scheme
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        base_path = parsed.path.rstrip("/")
        full_path = f"{base_path}{path}"
        timeout = float(self.config.request_timeout_seconds)

        if scheme == "https":
            return self._https_request(
                host, port, method, full_path, headers, payload, timeout
            )
        return self._http_request(
            "http", host, port, method, full_path, headers, payload, timeout, None
        )

    def _https_request(
        self,
        host: str,
        port: int,
        method: str,
        path: str,
        headers: dict[str, str],
        payload: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        context = ssl.create_default_context()
        try:
            return self._http_request(
                "https", host, port, method, path, headers, payload, timeout, context
            )
        except ssl.SSLCertVerificationError as exc:
            der = self._fetch_peer_certificate(host, port, timeout)
            if der is None:
                raise ApiError(0, "无法获取服务器证书") from exc
            fingerprint = fingerprint_from_der(der)
            trusted = self.trust_store.is_trusted(fingerprint)
            if not trusted:
                trusted = self.trust_store.validate(host, der, _ssl_error_text(exc))
            if not trusted:
                info = certificate_info_from_der(der)
                request = CertificateTrustRequest(
                    host=host,
                    subject=info["subject"],
                    issuer=info["issuer"],
                    sha256=fingerprint,
                    not_before=info["not_before"],
                    not_after=info["not_after"],
                    error=_ssl_error_text(exc),
                )
                raise CertificateUntrustedError(request, der) from exc
            return self._http_request(
                "https",
                host,
                port,
                method,
                path,
                headers,
                payload,
                timeout,
                ssl._create_unverified_context(),  # noqa: SLF001
                pinned_fingerprint=fingerprint,
            )

    def _fetch_peer_certificate(self, host: str, port: int, timeout: float) -> bytes | None:
        try:
            conn = http.client.HTTPSConnection(
                host,
                port,
                timeout=timeout,
                context=ssl._create_unverified_context(),  # noqa: SLF001
            )
            conn.connect()
            try:
                sock = conn.sock
                if sock is None:
                    return None
                return sock.getpeercert(binary_form=True)
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            return None

    def _http_request(
        self,
        scheme: str,
        host: str,
        port: int,
        method: str,
        path: str,
        headers: dict[str, str],
        payload: bytes | None,
        timeout: float,
        context: ssl.SSLContext | None,
        pinned_fingerprint: str | None = None,
    ) -> tuple[int, bytes]:
        proxy = self._proxy_for(scheme)
        if scheme == "https":
            if proxy:
                conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                    proxy[0], proxy[1], timeout=timeout, context=context
                )
                conn.set_tunnel(host, port)
            else:
                conn = http.client.HTTPSConnection(
                    host, port, timeout=timeout, context=context
                )
        elif proxy:
            conn = http.client.HTTPConnection(proxy[0], proxy[1], timeout=timeout)
            path = f"http://{host}:{port}{path}"
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.connect()
            if scheme == "https" and pinned_fingerprint:
                sock = conn.sock
                der = sock.getpeercert(binary_form=True) if sock is not None else None
                if der is None or fingerprint_from_der(der) != pinned_fingerprint:
                    raise ApiError(0, "服务器证书与已信任的证书不一致")
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            data = response.read()
            return response.status, data
        except ssl.SSLCertVerificationError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(0, "无法连接服务器，请检查网络或服务端地址。") from exc
        finally:
            conn.close()

    def _proxy_for(self, scheme: str) -> tuple[str, int] | None:
        if not self.config.use_system_proxy:
            return None
        for key in (f"{scheme}_proxy", f"{scheme.upper()}_PROXY"):
            value = os.environ.get(key)
            if value:
                parsed = urlparse(value if "://" in value else f"http://{value}")
                if parsed.hostname:
                    default_port = 443 if parsed.scheme == "https" else 80
                    return parsed.hostname, parsed.port or default_port
        return None


def _ssl_error_text(exc: BaseException) -> str:
    reason = getattr(exc, "verify_message", None) or str(exc)
    return str(reason)

