from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from ..daemon import format_bytes  # noqa: E402
from ..daemon_client import DaemonClient, DaemonClientError  # noqa: E402
from ..version import __version__  # noqa: E402
from .dialogs import (  # noqa: E402
    ChangePasswordDialog,
    CreateTunnelDialog,
    EditTunnelDialog,
)

RELEASES_URL = "https://github.com/qin45/FireflyFrp-Linux-Client/releases"
LICENSE_URL = "https://github.com/qin45/FireflyFrp-Linux-Client/blob/master/LICENSE"
APP_ID = "com.fireflyfrp.Client"


def _load_css() -> None:
    css_path = Path(__file__).resolve().with_name("style.css")
    try:
        css = css_path.read_text(encoding="utf-8")
    except OSError:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(css.encode("utf-8"))
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )


def format_traffic_label(value: int) -> str:
    return format_bytes(value)


class FireflyWindow(Adw.ApplicationWindow):
    def __init__(self, app: "FireflyApplication"):
        super().__init__(application=app)
        self.app = app
        self.client: DaemonClient = app.client
        self.set_title("FireflyFrp")
        self.set_default_size(1080, 720)
        self.set_size_request(720, 520)
        self.status: dict[str, Any] = {}
        self._refreshing = False
        self._last_signature: Any = None
        self._last_toast: tuple[str, float] | None = None
        self._last_event_shown: str | None = None

        self.toast_overlay = Adw.ToastOverlay()
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.toast_overlay.set_child(self.stack)
        self.set_content(self.toast_overlay)

        self.login_view = LoginView(self)
        self.main_view = MainView(self)
        self.stack.add_named(self.login_view.widget, "login")
        self.stack.add_named(self.main_view.widget, "main")
        self.stack.set_visible_child_name("login")

        self._install_actions()
        self._poll_source = GLib.timeout_add_seconds(2, self._poll_tick)
        self.connect("close-request", self._on_close)
        self.refresh_status(initial=True)

    # ---- actions / menu ----

    def _install_actions(self) -> None:
        actions = {
            "change-password": lambda *_: self._change_password(),
            "toggle-theme": lambda *_: self._toggle_theme(),
            "check-updates": lambda *_: self._open_url(RELEASES_URL),
            "licenses": lambda *_: self._open_url(LICENSE_URL),
            "logout": lambda *_: self._logout(),
        }
        for name, callback in actions.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

    def _more_menu(self) -> Gio.Menu:
        style_manager = Adw.StyleManager.get_default()
        theme_label = "浅色模式" if style_manager.get_dark() else "深色模式"
        menu = Gio.Menu()
        menu.append("修改密码", "win.change-password")
        section = Gio.Menu()
        section.append(theme_label, "win.toggle-theme")
        section.append("检查更新", "win.check-updates")
        section.append("开源软件许可证", "win.licenses")
        menu.append_section(None, section)
        section2 = Gio.Menu()
        section2.append("退出登录", "win.logout")
        menu.append_section(None, section2)
        return menu

    # ---- dialogs / helpers ----

    def show_toast(self, message: str) -> None:
        import time

        now = time.time()
        if self._last_toast and self._last_toast[0] == message and now - self._last_toast[1] < 1.5:
            return
        self._last_toast = (message, now)
        try:
            self.toast_overlay.add_toast(Adw.Toast.new(message))
        except Exception:  # noqa: BLE001
            pass

    def _open_url(self, url: str) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except Exception:  # noqa: BLE001
            self.show_toast("无法打开浏览器")

    def _change_password(self) -> None:
        if not self.status.get("authenticated"):
            return
        ChangePasswordDialog(self).present()

    def _toggle_theme(self) -> None:
        style_manager = Adw.StyleManager.get_default()
        next_theme = "light" if style_manager.get_dark() else "dark"
        self.request_async(
            "set_theme",
            {"theme": next_theme},
            on_ok=lambda result: self.apply_status(result),
        )

    def _logout(self) -> None:
        self.request_async(
            "logout",
            {},
            on_ok=lambda result: self._present_login(result, "已退出登录。"),
        )

    def ask_confirm_async(
        self,
        heading: str,
        body: str,
        ok_label: str,
        callback: Callable[[bool], None],
        destructive: bool = False,
    ) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self, modal=True, heading=heading, body=body
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("ok", ok_label)
        dialog.set_response_appearance(
            "ok",
            Adw.ResponseAppearance.DESTRUCTIVE
            if destructive
            else Adw.ResponseAppearance.SUGGESTED,
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(d, response: str) -> None:
            try:
                d.destroy()
            except Exception:  # noqa: BLE001
                pass
            callback(response == "ok")

        dialog.connect("response", on_response)
        dialog.present()

    def ask_confirm_sync(self, heading: str, body: str, ok_label: str) -> bool:
        if threading.current_thread() is threading.main_thread():
            return False
        event = threading.Event()
        result = {"ok": False}

        def show() -> bool:
            dialog = Adw.MessageDialog(
                transient_for=self, modal=True, heading=heading, body=body
            )
            dialog.add_response("cancel", "取消")
            dialog.add_response("ok", ok_label)
            dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_close_response("cancel")

            def on_response(d, response: str) -> None:
                result["ok"] = response == "ok"
                try:
                    d.destroy()
                except Exception:  # noqa: BLE001
                    pass
                event.set()

            dialog.connect("response", on_response)
            dialog.present()
            return False

        GLib.idle_add(show)
        event.wait()
        return result["ok"]

    # ---- daemon requests ----

    def _request_with_prompts(
        self, method: str, params: dict[str, Any] | None
    ) -> Any:
        params = dict(params or {})
        while True:
            try:
                return self.client.request(method, params)
            except DaemonClientError as exc:
                if exc.code == "certificate_untrusted":
                    data = exc.data or {}
                    lines = [
                        f"主机：{data.get('host', '')}",
                        f"主题：{data.get('subject', '')}",
                        f"颁发者：{data.get('issuer', '')}",
                        f"SHA-256：{data.get('sha256', '')}",
                        f"问题：{data.get('error', '')}",
                        "",
                        "信任后会记住此证书，后续连接将自动信任。请仅在确认服务器身份时继续。",
                    ]
                    if self.ask_confirm_sync(
                        "服务器证书不受信任", "\n".join(lines), "信任并继续"
                    ):
                        self.client.request(
                            "trust_cert", {"fingerprint": data.get("sha256", "")}
                        )
                        continue
                    raise DaemonClientError(
                        "certificate_rejected", "已取消连接：服务器证书不受信任。"
                    ) from exc
                if exc.code == "confirmation_required":
                    message = (exc.data or {}).get("message") or exc.message
                    if self.ask_confirm_sync("启动隧道", message, "继续"):
                        params["force"] = True
                        continue
                    raise DaemonClientError("cancelled", "已取消操作。") from exc
                raise

    def request_async(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        on_ok: Callable[[Any], None] | None = None,
        on_error: Callable[[DaemonClientError], None] | None = None,
    ) -> None:
        def worker() -> None:
            try:
                result = self._request_with_prompts(method, params)
            except DaemonClientError as exc:
                GLib.idle_add(lambda: self._report_error(exc, on_error))
                return
            except Exception as exc:  # noqa: BLE001
                err = DaemonClientError("error", str(exc))
                GLib.idle_add(lambda: self._report_error(err, on_error))
                return
            GLib.idle_add(lambda: (on_ok(result) if on_ok else None) or False)

        threading.Thread(target=worker, daemon=True).start()

    def _report_error(
        self,
        exc: DaemonClientError,
        on_error: Callable[[DaemonClientError], None] | None,
    ) -> bool:
        if on_error is not None:
            on_error(exc)
        else:
            self.show_toast(exc.message)
            self.refresh_status()
        return False

    # ---- status / navigation ----

    def refresh_status(self, initial: bool = False) -> None:
        if self._refreshing:
            return
        self._refreshing = True

        def on_ok(status: Any) -> None:
            self._refreshing = False
            if not isinstance(status, dict):
                return
            self.apply_status(status, initial=initial)

        def on_error(exc: DaemonClientError) -> None:
            self._refreshing = False
            if initial:
                self.login_view.show_error(exc.message)

        self.request_async("status", {}, on_ok=on_ok, on_error=on_error)

    def _poll_tick(self) -> bool:
        if self.status.get("authenticated"):
            self.refresh_status()
        return True

    def _apply_theme(self, theme: str) -> None:
        style_manager = Adw.StyleManager.get_default()
        mapping = {
            "light": Adw.ColorScheme.FORCE_LIGHT,
            "dark": Adw.ColorScheme.FORCE_DARK,
        }
        style_manager.set_color_scheme(mapping.get(theme, Adw.ColorScheme.DEFAULT))

    def apply_status(self, status: dict[str, Any], initial: bool = False) -> None:
        if not isinstance(status, dict):
            return
        self.status = status
        self._apply_theme(str((status.get("settings") or {}).get("theme") or "system"))
        event = status.get("event") or {}
        event_message = str(event.get("message") or "")
        event_key = f"{event.get('type')}:{event_message}"
        if status.get("authenticated"):
            self.stack.set_visible_child_name("main")
            self.main_view.apply(status)
            if event_message and event_key != self._last_event_shown:
                self._last_event_shown = event_key
                self.show_toast(event_message)
        else:
            message = None
            if event_message:
                message = event_message
                if event_key != self._last_event_shown:
                    self._last_event_shown = event_key
                    self.login_view.set_notice(message)
                    self.client_request_quiet("clear_event")
            self.login_view.configure(status, initial=initial)

    def client_request_quiet(self, method: str, params: dict[str, Any] | None = None) -> None:
        def worker() -> None:
            try:
                self.client.request(method, params or {})
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _present_login(self, status: dict[str, Any], message: str) -> None:
        self.apply_status(status)
        self.login_view.set_notice(message)

    def after_mutation(self, result: Any) -> None:
        if isinstance(result, dict) and "authenticated" in result:
            if result.get("authenticated"):
                self.apply_status(result)
            else:
                self._present_login(result, None)
        else:
            self.refresh_status()

    def on_password_changed(self, result: dict[str, Any]) -> None:
        event = result.get("event") or {}
        self._present_login(result, str(event.get("message") or "密码已修改，请重新登录。"))

    def _on_close(self, *_args: Any) -> bool:
        try:
            GLib.source_remove(self._poll_source)
        except Exception:  # noqa: BLE001
            pass
        return False


class LoginView:
    def __init__(self, window: FireflyWindow):
        # Adw.ToolbarView is a final GType and cannot be subclassed in PyGObject.
        self.widget = Adw.ToolbarView()
        self.window = window
        self.status: dict[str, Any] = {}
        self._register_mode = False
        self._notice = ""

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="FireflyFrp"))
        self.widget.add_top_bar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_valign(Gtk.Align.CENTER)
        outer.set_halign(Gtk.Align.CENTER)
        outer.set_margin_top(24)
        outer.set_margin_bottom(24)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.set_size_request(380, -1)
        card.set_margin_start(24)
        card.set_margin_end(24)
        card.set_margin_top(24)
        card.set_margin_bottom(24)

        title = Gtk.Label(label="FireflyFrp", xalign=0.5)
        title.add_css_class("page-title")
        title.set_margin_bottom(8)
        card.append(title)

        self.server_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        server_label = Gtk.Label(label="服务端地址", xalign=0)
        server_label.add_css_class("section-title")
        self.server_entry = Gtk.Entry()
        self.server_entry.set_placeholder_text("https://api.example.com")
        self.server_box.append(server_label)
        self.server_box.append(self.server_entry)
        card.append(self.server_box)

        user_label = Gtk.Label(label="用户名", xalign=0)
        user_label.add_css_class("section-title")
        self.username_entry = Gtk.Entry()
        card.append(user_label)
        card.append(self.username_entry)

        pwd_label = Gtk.Label(label="密码", xalign=0)
        pwd_label.add_css_class("section-title")
        self.password_entry = Gtk.Entry()
        self.password_entry.set_visibility(False)
        self.password_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.password_entry.connect("activate", lambda *_: self._submit())
        card.append(pwd_label)
        card.append(self.password_entry)

        self.confirm_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        confirm_label = Gtk.Label(label="确认密码", xalign=0)
        confirm_label.add_css_class("section-title")
        self.confirm_entry = Gtk.Entry()
        self.confirm_entry.set_visibility(False)
        self.confirm_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.confirm_box.append(confirm_label)
        self.confirm_box.append(self.confirm_entry)
        self.confirm_box.set_visible(False)
        card.append(self.confirm_box)

        self.remember_check = Gtk.CheckButton(label="保存登录状态")
        self.remember_check.set_active(True)
        self.remember_check.set_margin_top(4)
        card.append(self.remember_check)

        self.error_label = Gtk.Label(label="", xalign=0, wrap=True)
        self.error_label.add_css_class("error-label")
        self.error_label.set_visible(False)
        card.append(self.error_label)

        self.status_label = Gtk.Label(label="", xalign=0, wrap=True)
        self.status_label.add_css_class("muted")
        self.status_label.set_visible(False)
        card.append(self.status_label)

        self.submit_button = Gtk.Button(label="登录")
        self.submit_button.add_css_class("suggested-action")
        self.submit_button.set_margin_top(8)
        self.submit_button.connect("clicked", lambda *_: self._submit())
        card.append(self.submit_button)

        self.switch_button = Gtk.Button(label="没有账号？立即注册")
        self.switch_button.add_css_class("flat")
        self.switch_button.add_css_class("link")
        self.switch_button.connect("clicked", lambda *_: self._toggle_mode())
        card.append(self.switch_button)

        outer.append(card)
        self.widget.set_content(outer)
        self.configure({})

    def configure(self, status: dict[str, Any], initial: bool = False) -> None:
        self.status = status
        cfg = status.get("config") or {}
        settings = status.get("settings") or {}
        visible = bool(cfg.get("server_url_visible", not cfg.get("lock_server_url")))
        self.server_box.set_visible(visible)
        if not self.server_entry.get_text():
            prefill = (
                settings.get("last_server_url")
                or cfg.get("server_url")
                or ""
            )
            if prefill:
                self.server_entry.set_text(str(prefill))
        if not self.username_entry.get_text():
            username = settings.get("last_username") or ""
            if username:
                self.username_entry.set_text(str(username))
        if cfg.get("load_error"):
            self.show_error(str(cfg["load_error"]))
        if self._notice:
            self.error_label.set_text(self._notice)
            self.error_label.set_visible(True)
        elif not cfg.get("load_error") and initial:
            self.error_label.set_visible(False)

    def set_notice(self, message: str | None) -> None:
        self._notice = message or ""
        if message:
            self.error_label.set_text(message)
            self.error_label.set_visible(True)
        else:
            self.error_label.set_visible(False)

    def show_error(self, message: str) -> None:
        self.error_label.set_text(message)
        self.error_label.set_visible(True)

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.submit_button.set_sensitive(not busy)
        self.server_entry.set_sensitive(not busy)
        self.username_entry.set_sensitive(not busy)
        self.password_entry.set_sensitive(not busy)
        self.confirm_entry.set_sensitive(not busy)
        self.remember_check.set_sensitive(not busy)
        self.status_label.set_text(message)
        self.status_label.set_visible(bool(message))

    def _toggle_mode(self) -> None:
        self._register_mode = not self._register_mode
        self.confirm_box.set_visible(self._register_mode)
        self.submit_button.set_label("注册并登录" if self._register_mode else "登录")
        self.switch_button.set_label(
            "已有账号？返回登录" if self._register_mode else "没有账号？立即注册"
        )
        self.error_label.set_visible(False)
        self._notice = ""

    def _submit(self) -> None:
        status = self.status or {}
        cfg = status.get("config") or {}
        self.error_label.set_visible(False)
        self._notice = ""
        server = ""
        if not cfg.get("lock_server_url"):
            server = self.server_entry.get_text().strip()
        elif not cfg.get("server_url"):
            server = self.server_entry.get_text().strip()
        username = self.username_entry.get_text().strip()
        password = self.password_entry.get_text()
        if not cfg.get("lock_server_url") and not server:
            self.show_error("请输入有效的服务端地址（http:// 或 https://）。")
            return
        if not username:
            self.show_error("请输入用户名。")
            return
        if not password:
            self.show_error("请输入密码。")
            return
        if self._register_mode:
            if self.confirm_entry.get_text() != password:
                self.show_error("两次输入的密码不一致。")
                return
            method = "register"
        else:
            method = "login"
        params = {
            "server_url": server,
            "username": username,
            "password": password,
            "remember": self.remember_check.get_active(),
        }
        self._set_busy(True, "正在注册…" if self._register_mode else "正在登录…")

        def on_ok(result: Any) -> None:
            self._set_busy(False)
            self.password_entry.set_text("")
            self.confirm_entry.set_text("")
            self.window.apply_status(result)
            self.window.refresh_status()

        def on_error(exc: DaemonClientError) -> None:
            self._set_busy(False)
            self.show_error(exc.message)

        self.window.request_async(method, params, on_ok=on_ok, on_error=on_error)


class MainView:
    def __init__(self, window: FireflyWindow):
        self.widget = Adw.ToolbarView()
        self.window = window
        self.status: dict[str, Any] = {}
        self.tunnels: list[dict[str, Any]] = []
        self.enabled_types: list[str] = []

        header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.title_label = Gtk.Label(label="隧道", xalign=0)
        self.title_label.add_css_class("page-title")
        self.username_label = Gtk.Label(label="", xalign=0)
        self.username_label.add_css_class("muted")
        title_box.append(self.title_label)
        title_box.append(self.username_label)
        header.set_title_widget(title_box)

        self.new_button = Gtk.Button(label="新建隧道")
        self.new_button.add_css_class("suggested-action")
        self.new_button.connect("clicked", lambda *_: self._new_tunnel())
        refresh_button = Gtk.Button(label="刷新")
        refresh_button.connect("clicked", lambda *_: self.window.refresh_status())
        self.more_button = Gtk.MenuButton()
        self.more_button.set_icon_name("open-menu-symbolic")
        self.more_button.set_tooltip_text("更多")
        self._menu_theme_label = (
            "浅色模式" if Adw.StyleManager.get_default().get_dark() else "深色模式"
        )
        self.more_button.set_menu_model(self.window._more_menu())
        header.pack_end(self.more_button)
        header.pack_end(refresh_button)
        header.pack_end(self.new_button)
        self.widget.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_top(16)
        content.set_margin_bottom(16)
        content.set_margin_start(20)
        content.set_margin_end(20)

        # stats panel
        stats = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        stats.add_css_class("card")
        stats.add_css_class("stats-card")
        stats.set_homogeneous(False)

        remaining_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        remaining_box.set_hexpand(True)
        rem_title = Gtk.Label(label="剩余流量", xalign=0)
        rem_title.add_css_class("section-title")
        self.remaining_label = Gtk.Label(label="—", xalign=0)
        self.remaining_label.add_css_class("stat-value")
        self.quota_bar = Gtk.ProgressBar()
        self.quota_bar.set_show_text(False)
        self.quota_text = Gtk.Label(label="已用 — / 总配额 —", xalign=0)
        self.quota_text.add_css_class("muted")
        remaining_box.append(rem_title)
        remaining_box.append(self.remaining_label)
        remaining_box.append(self.quota_bar)
        remaining_box.append(self.quota_text)
        stats.append(remaining_box)

        rate_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        rate_box.set_size_request(160, -1)
        rate_title = Gtk.Label(label="限速", xalign=0)
        rate_title.add_css_class("section-title")
        self.rate_label = Gtk.Label(label="—", xalign=0)
        self.rate_label.add_css_class("stat-value")
        rate_box.append(rate_title)
        rate_box.append(self.rate_label)
        stats.append(rate_box)

        active_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        active_box.set_size_request(160, -1)
        active_title = Gtk.Label(label="并发上限", xalign=0)
        active_title.add_css_class("section-title")
        self.active_label = Gtk.Label(label="—", xalign=0)
        self.active_label.add_css_class("stat-value")
        active_box.append(active_title)
        active_box.append(self.active_label)
        stats.append(active_box)
        content.append(stats)

        self.connection_label = Gtk.Label(label="", xalign=0, wrap=True)
        self.connection_label.add_css_class("error-label")
        self.connection_label.set_visible(False)
        content.append(self.connection_label)

        self.flow_box = Gtk.FlowBox()
        self.flow_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.flow_box.set_max_children_per_line(3)
        self.flow_box.set_min_children_per_line(1)
        self.flow_box.set_homogeneous(True)
        self.flow_box.set_column_spacing(16)
        self.flow_box.set_row_spacing(16)
        self.flow_box.set_valign(Gtk.Align.START)
        self.flow_box.set_hexpand(True)

        scroll = Gtk.ScrolledWindow()
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.flow_box)

        self.empty_label = Gtk.Label(label="暂无隧道", halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.empty_label.add_css_class("muted")
        self.empty_label.set_visible(False)

        list_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        list_area.set_vexpand(True)
        list_area.append(scroll)
        list_area.append(self.empty_label)
        content.append(list_area)

        self.widget.set_content(content)

    # ---- apply status ----

    def apply(self, status: dict[str, Any]) -> None:
        self.status = status
        user = status.get("user") or {}
        self.username_label.set_text(str(status.get("username") or ""))
        self.remaining_label.set_text(
            format_bytes(int(user.get("traffic_remaining_bytes") or 0))
        )
        used = int(user.get("traffic_used_bytes") or 0)
        quota = int(user.get("traffic_quota_bytes") or 0)
        self.quota_text.set_text(
            f"已用 {format_bytes(used)} / 总配额 {format_bytes(quota)}"
        )
        self.quota_bar.set_fraction(
            max(0.0, min(1.0, used / quota)) if quota > 0 else 0.0
        )
        rate = int(user.get("rate_limit_mbps") or 0)
        self.rate_label.set_text(f"{rate} Mbps" if rate > 0 else "不限速")
        self.active_label.set_text(f"{int(user.get('max_active_tunnels') or 0)} 条")
        self.enabled_types = [
            str(t).lower() for t in (status.get("enabled_tunnel_types") or [])
        ]
        connection_error = str(status.get("connection_error") or "")
        self.connection_label.set_text(f"连接中断：{connection_error}" if connection_error else "")
        self.connection_label.set_visible(bool(connection_error))
        # Rebuilding the menu model every poll closes an open popover, so only
        # replace it when the theme label actually changes.
        theme_label = (
            "浅色模式" if Adw.StyleManager.get_default().get_dark() else "深色模式"
        )
        if getattr(self, "_menu_theme_label", None) != theme_label:
            self._menu_theme_label = theme_label
            self.more_button.set_menu_model(self.window._more_menu())

        tunnels = list(status.get("tunnels") or [])
        self.tunnels = tunnels
        signature = [
            (
                t.get("id"),
                t.get("name"),
                t.get("type"),
                t.get("status_kind"),
                t.get("status_label"),
                t.get("local_target"),
                t.get("public_address"),
                t.get("active"),
                t.get("traffic_in_bytes"),
                t.get("traffic_out_bytes"),
                t.get("local_running"),
                t.get("error"),
            )
            for t in tunnels
        ]
        self.empty_label.set_visible(not tunnels)
        if signature == self.window._last_signature:
            return
        self.window._last_signature = signature
        self._rebuild_cards(tunnels)

    def _rebuild_cards(self, tunnels: list[dict[str, Any]]) -> None:
        child = self.flow_box.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.flow_box.remove(child)
            child = next_child
        for tunnel in tunnels:
            self.flow_box.append(self._build_card(tunnel))

    def _build_card(self, item: dict[str, Any]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")
        card.add_css_class("tunnel-card")
        card.set_hexpand(True)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name = Gtk.Label(label=str(item.get("name") or str(item.get("id", ""))[:8]), xalign=0)
        name.add_css_class("heading")
        name.set_hexpand(True)
        name.set_halign(Gtk.Align.START)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        switch = Gtk.Switch()
        switch.set_active(bool(item.get("local_running")))
        switch.set_valign(Gtk.Align.CENTER)
        switch.connect("state-set", self._on_switch, item)
        top.append(name)
        top.append(switch)
        card.append(top)

        meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        chip = Gtk.Label(label=str(item.get("type") or "").upper())
        chip.add_css_class("type-chip")
        status_label = Gtk.Label(label=str(item.get("status_label") or ""))
        status_label.add_css_class(f"status-{item.get('status_kind', 'closed')}")
        meta.append(chip)
        meta.append(status_label)
        card.append(meta)

        local = Gtk.Label(label=f"本地 {item.get('local_target', '')}", xalign=0)
        local.add_css_class("muted")
        local.set_ellipsize(Pango.EllipsizeMode.END)
        local.set_halign(Gtk.Align.START)
        card.append(local)

        if item.get("active") and item.get("public_address"):
            address = Gtk.Button(label=str(item["public_address"]))
            address.add_css_class("flat")
            address.add_css_class("address-button")
            address.set_halign(Gtk.Align.START)
            address.set_tooltip_text("点击复制")
            address.connect("clicked", self._on_copy_address, str(item["public_address"]))
            card.append(address)
        else:
            placeholder = Gtk.Label(label="启动隧道以开放映射地址", xalign=0)
            placeholder.add_css_class("placeholder-label")
            placeholder.set_halign(Gtk.Align.START)
            card.append(placeholder)

        traffic_value = int(item.get("traffic_in_bytes") or 0) + int(
            item.get("traffic_out_bytes") or 0
        )
        traffic = Gtk.Label(label=f"流量 {format_bytes(traffic_value)}", xalign=0)
        traffic.add_css_class("muted")
        traffic.set_halign(Gtk.Align.START)
        card.append(traffic)

        error = str(item.get("error") or "")
        if error:
            error_label = Gtk.Label(label=error, xalign=0, wrap=True)
            error_label.add_css_class("error-label")
            error_label.set_halign(Gtk.Align.START)
            error_label.set_max_width_chars(38)
            card.append(error_label)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions.set_halign(Gtk.Align.END)
        actions.set_margin_top(6)
        if item.get("status_kind") == "other":
            takeover = Gtk.Button(label="接管")
            takeover.add_css_class("flat")
            takeover.add_css_class("card-button")
            takeover.connect("clicked", self._on_takeover, item)
            actions.append(takeover)
        edit = Gtk.Button(label="编辑")
        edit.add_css_class("flat")
        edit.add_css_class("card-button")
        edit.connect("clicked", self._on_edit, item)
        delete = Gtk.Button(label="删除")
        delete.add_css_class("flat")
        delete.add_css_class("card-button")
        delete.connect("clicked", self._on_delete, item)
        actions.append(edit)
        actions.append(delete)
        card.append(actions)
        return card

    # ---- card actions ----

    def _on_copy_address(self, _button: Gtk.Button, address: str) -> None:
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(address)
            self.window.show_toast("已复制到剪贴板")
        except Exception:  # noqa: BLE001
            self.window.show_toast("复制失败，请重试。")

    def _on_switch(self, _switch: Gtk.Switch, state: bool, item: dict[str, Any]) -> bool:
        current = bool(item.get("local_running"))
        if state == current:
            return True
        method = "start" if state else "stop"
        self.window.request_async(
            method,
            {"ref": item.get("id")},
            on_ok=self.window.after_mutation,
            on_error=self._action_error,
        )
        return True

    def _action_error(self, exc: DaemonClientError) -> None:
        self.window.show_toast(exc.message)
        self.window.refresh_status()

    def _on_takeover(self, _button: Gtk.Button, item: dict[str, Any]) -> None:
        self.window.request_async(
            "takeover",
            {"ref": item.get("id")},
            on_ok=self.window.after_mutation,
            on_error=self._action_error,
        )

    def _on_edit(self, _button: Gtk.Button, item: dict[str, Any]) -> None:
        EditTunnelDialog(self.window, item).present()

    def _on_delete(self, _button: Gtk.Button, item: dict[str, Any]) -> None:
        name = str(item.get("name") or item.get("id"))

        def confirmed(ok: bool) -> None:
            if not ok:
                return
            self.window.request_async(
                "delete",
                {"ref": item.get("id")},
                on_ok=self.window.after_mutation,
                on_error=self._action_error,
            )

        self.window.ask_confirm_async(
            "删除隧道",
            f"确定删除隧道 {name}？在线隧道会先断开，其他隧道不受影响。",
            "删除",
            confirmed,
            destructive=True,
        )

    def _new_tunnel(self) -> None:
        CreateTunnelDialog(self.window, self.enabled_types).present()


class FireflyApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS
        )
        self.client = DaemonClient()
        self.window: FireflyWindow | None = None

    def do_activate(self) -> None:
        try:
            if self.window is None:
                self.window = FireflyWindow(self)
            self.window.present()
        except Exception:  # noqa: BLE001 - log instead of failing silently
            import traceback

            traceback.print_exc()
            try:
                from .. import paths

                paths.ensure_directories()
                with (paths.logs_dir() / "gui.log").open("a", encoding="utf-8") as handle:
                    handle.write(traceback.format_exc() + "\n")
            except Exception:  # noqa: BLE001
                pass

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        _load_css()


def run_gui(argv: list[str] | None = None) -> int:
    app = FireflyApplication()
    return app.run(argv if argv is not None else sys.argv)
