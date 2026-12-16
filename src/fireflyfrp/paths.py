from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

APP_NAME = "fireflyfrp"
INSTALL_LIB_DIR = Path("/usr/lib/fireflyfrp")
SYSTEM_CONFIG_FILE = Path("/etc/fireflyfrp/client.config.json")


def home() -> Path:
    return Path.home()


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(home() / ".config")
    return Path(base) / APP_NAME


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(home() / ".local" / "share")
    return Path(base) / APP_NAME


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / APP_NAME
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"{APP_NAME}-{uid}"


def config_file() -> Path:
    return config_dir() / "client.config.json"


def settings_file() -> Path:
    return data_dir() / "settings.json"


def trusted_certs_file() -> Path:
    return data_dir() / "trusted-certs.json"


def tunnels_dir() -> Path:
    return data_dir() / "tunnels"


def run_dir() -> Path:
    return runtime_dir() / "run"


def logs_dir() -> Path:
    return data_dir() / "logs"


def socket_path() -> Path:
    return runtime_dir() / "daemon.sock"


def pid_file() -> Path:
    return runtime_dir() / "daemon.pid"


def account_key(server_url: str, username: str) -> str:
    normalized = f"{server_url.strip().rstrip('/')}\n{username.strip().lower()}"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


def auth_file(server_url: str, username: str) -> Path:
    return data_dir() / "accounts" / account_key(server_url, username) / "auth.json"


def ensure_directories() -> None:
    for directory in (config_dir(), data_dir(), tunnels_dir(), run_dir(), logs_dir()):
        directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
    try:
        os.chmod(runtime_dir(), 0o700)
    except OSError:
        pass


def write_private_file(path: Path, content: str) -> None:
    """Atomically write a file with 0600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except Exception:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
