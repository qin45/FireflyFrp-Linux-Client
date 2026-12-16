from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import paths


class ConfigError(Exception):
    pass


@dataclass
class ClientConfig:
    server_url: str = ""
    lock_server_url: bool = False
    frpc_path: str = ""
    poll_interval_seconds: int = 3
    request_timeout_seconds: int = 10
    use_system_proxy: bool = True
    trusted_certificates: list[str] = field(default_factory=list)
    # Where the config was loaded from (for diagnostics).
    source: str = ""
    load_error: str = ""

    @property
    def is_server_url_visible(self) -> bool:
        return not (self.lock_server_url and self.server_url)

    def effective_server_url(self, entered_url: str = "") -> str:
        if self.lock_server_url and self.server_url:
            return self.server_url
        return entered_url.strip().rstrip("/")


def is_valid_server_url(value: str) -> bool:
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _parse(data: object, source: str) -> ClientConfig:
    if not isinstance(data, dict):
        raise ConfigError("配置文件必须是 JSON 对象")
    config = ClientConfig(source=source)
    config.server_url = str(data.get("serverUrl") or "").strip().rstrip("/")
    config.lock_server_url = bool(data.get("lockServerUrl", False))
    config.frpc_path = str(data.get("frpcPath") or "").strip()
    try:
        config.poll_interval_seconds = int(data.get("pollIntervalSeconds", 3))
    except (TypeError, ValueError):
        config.poll_interval_seconds = 3
    try:
        config.request_timeout_seconds = int(data.get("requestTimeoutSeconds", 10))
    except (TypeError, ValueError):
        config.request_timeout_seconds = 10
    config.use_system_proxy = bool(data.get("useSystemProxy", True))
    trusted = data.get("trustedCertificates") or []
    if isinstance(trusted, list):
        config.trusted_certificates = [
            str(item).strip() for item in trusted if str(item).strip()
        ]
    if config.poll_interval_seconds < 1:
        config.poll_interval_seconds = 3
    if config.request_timeout_seconds < 1:
        config.request_timeout_seconds = 10
    if config.lock_server_url:
        if not config.server_url:
            raise ConfigError("配置了 lockServerUrl，但 serverUrl 为空。")
        if not is_valid_server_url(config.server_url):
            raise ConfigError("serverUrl 必须是 http:// 或 https:// 地址。")
    return config


def load_config(path: str | Path | None = None) -> ClientConfig:
    """Load the client config; fall back to /etc template when user file missing."""
    explicit = Path(path).expanduser() if path else None
    candidate = explicit or paths.config_file()
    if not candidate.is_file() and explicit is None and paths.SYSTEM_CONFIG_FILE.is_file():
        candidate = paths.SYSTEM_CONFIG_FILE
    if not candidate.is_file():
        return ClientConfig(source=str(candidate))
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        config = ClientConfig(source=str(candidate))
        config.load_error = f"读取 {candidate.name} 失败：{exc}"
        return config
    try:
        return _parse(data, str(candidate))
    except ConfigError as exc:
        config = ClientConfig(source=str(candidate))
        config.load_error = str(exc)
        return config
