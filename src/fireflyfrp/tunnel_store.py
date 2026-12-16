from __future__ import annotations

from pathlib import Path

from . import paths


class TunnelConfigStore:
    """Stores per-tunnel frpc configs in the user data directory (0600)."""

    def __init__(self, directory: Path | None = None):
        self.directory = directory or paths.tunnels_dir()

    def _path(self, tunnel_id: str) -> Path:
        safe = "".join(ch for ch in tunnel_id if ch.isalnum() or ch in "-_")
        if not safe:
            raise ValueError("无效的隧道 ID")
        return self.directory / f"{safe}.toml"

    def save(self, tunnel_id: str, config: str) -> None:
        paths.write_private_file(self._path(tunnel_id), config)

    def load(self, tunnel_id: str) -> str | None:
        try:
            path = self._path(tunnel_id)
            if not path.is_file():
                return None
            return path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return None

    def delete(self, tunnel_id: str) -> None:
        try:
            self._path(tunnel_id).unlink()
        except (OSError, ValueError):
            pass
