from __future__ import annotations

import os
import shutil
import subprocess
import sys
import traceback
from datetime import datetime


def _configure_renderer() -> None:
    # WSLg often has a broken EGL/GL setup which makes GTK4 render blank
    # windows. Fall back to cairo software rendering there unless the user
    # explicitly picked a renderer.
    if os.environ.get("GSK_RENDERER"):
        return
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        os.environ["GSK_RENDERER"] = "cairo"


def _check_dependencies() -> None:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except (ImportError, ValueError) as exc:
        raise SystemExit(
            "无法加载 GTK4 / libadwaita 依赖。\n"
            "Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1\n"
            "Fedora: sudo dnf install python3-gobject gtk4 libadwaita\n"
            f"详细信息：{exc}"
        ) from exc


def _write_crash_log() -> str | None:
    try:
        from .. import paths

        paths.ensure_directories()
        log_path = paths.logs_dir() / "gui.log"
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(
                f"[{datetime.now():%Y-%m-%d %H:%M:%S}] GUI 启动失败：\n"
                f"{traceback.format_exc()}\n"
            )
        return str(log_path)
    except Exception:  # noqa: BLE001
        return None


def _show_startup_error(message: str) -> None:
    """Show a desktop dialog when launched from a menu (no terminal attached)."""
    for command in (
        ["zenity", "--error", "--title=FireflyFrp", f"--text={message}"],
        ["kdialog", "--title", "FireflyFrp", "--error", message],
    ):
        if shutil.which(command[0]):
            try:
                subprocess.run(command, timeout=60, check=False)
                return
            except Exception:  # noqa: BLE001
                pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--version" in args or "-V" in args:
        from ..version import __version__

        print(f"FireflyFrp Linux 客户端 {__version__}")
        return 0
    try:
        _configure_renderer()
        _check_dependencies()
        from .app import run_gui

        return run_gui([sys.argv[0], *args] if argv is None else argv)
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        log_path = _write_crash_log()
        detail = traceback.format_exc(limit=3).strip().splitlines()[-1]
        message = f"FireflyFrp 启动失败：{detail}"
        if log_path:
            message += f"\n日志：{log_path}"
        _show_startup_error(message)
        return 1


__all__ = ["main"]
