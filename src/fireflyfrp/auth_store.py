from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import paths


def _parse_utc(value: str) -> datetime | None:
    if not value:
        return None
    try:
        text = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


@dataclass
class AppSettings:
    last_server_url: str = ""
    last_username: str = ""
    theme: str = "system"  # system | light | dark

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppSettings":
        theme = str(data.get("Theme") or data.get("theme") or "system").lower()
        if theme not in ("system", "light", "dark"):
            theme = "system"
        return cls(
            last_server_url=str(data.get("LastServerUrl") or data.get("lastServerUrl") or ""),
            last_username=str(data.get("LastUsername") or data.get("lastUsername") or ""),
            theme=theme,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "LastServerUrl": self.last_server_url,
            "LastUsername": self.last_username,
            "Theme": self.theme,
        }


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = path or paths.settings_file()
        self.settings = AppSettings()

    def load(self) -> AppSettings:
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.settings = AppSettings.from_dict(data)
                    return self.settings
        except (OSError, json.JSONDecodeError):
            pass
        self.settings = AppSettings()
        return self.settings

    def save(self) -> None:
        try:
            paths.write_private_file(
                self.path,
                json.dumps(self.settings.to_dict(), ensure_ascii=False, indent=2),
            )
        except OSError:
            pass


@dataclass
class AuthSession:
    server_url: str
    username: str
    token: str
    expires_at: datetime

    def is_expired(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        return self.expires_at <= now

    def to_dict(self) -> dict[str, str]:
        return {
            "serverUrl": self.server_url,
            "username": self.username,
            "token": self.token,
            "expiresAt": _format_utc(self.expires_at),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuthSession | None":
        expires = _parse_utc(str(data.get("expiresAt") or ""))
        server = str(data.get("serverUrl") or "").strip().rstrip("/")
        username = str(data.get("username") or "").strip()
        token = str(data.get("token") or "")
        if not (server and username and token and expires):
            return None
        return cls(server_url=server, username=username, token=token, expires_at=expires)


class AuthStore:
    """Stores the platform token in a 0600 per-account JSON file."""

    def __init__(self, server_url: str, username: str, path: Path | None = None):
        self.server_url = server_url.strip().rstrip("/")
        self.username = username.strip()
        self.path = path or paths.auth_file(self.server_url, self.username)

    def save(self, session: AuthSession) -> None:
        paths.write_private_file(
            self.path,
            json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
        )

    def load(self) -> AuthSession | None:
        try:
            if not self.path.is_file():
                return None
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        session = AuthSession.from_dict(data)
        if session is None:
            return None
        if (
            session.server_url.lower() != self.server_url.lower()
            or session.username.lower() != self.username.lower()
        ):
            return None
        return session

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass
