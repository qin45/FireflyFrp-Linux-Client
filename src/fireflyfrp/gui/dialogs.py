from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402


def _make_window(parent, app, title: str, width: int = 440, height: int = 440):
    window = Adw.Window(application=app, modal=True, transient_for=parent, title=title)
    window.set_default_size(width, height)
    window.set_resizable(False)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(Adw.HeaderBar())
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.set_margin_top(20)
    content.set_margin_bottom(20)
    content.set_margin_start(24)
    content.set_margin_end(24)
    toolbar.set_content(content)
    window.set_content(toolbar)
    return window, content


def _label(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0)
    label.add_css_class("section-title")
    return label


def _entry(text: str = "", placeholder: str = "", password: bool = False) -> Gtk.Entry:
    entry = Gtk.Entry()
    if text:
        entry.set_text(text)
    if placeholder:
        entry.set_placeholder_text(placeholder)
    if password:
        entry.set_visibility(False)
        entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    return entry


def _error_label() -> Gtk.Label:
    label = Gtk.Label(label="", xalign=0, wrap=True)
    label.add_css_class("error-label")
    label.set_visible(False)
    return label


class CreateTunnelDialog:
    def __init__(self, window, enabled_types: list[str]):
        self.window = window
        self.dialog, content = _make_window(window, window.app, "新建隧道", 440, 460)
        types = [str(t).lower() for t in enabled_types] or ["tcp"]
        self.type_dropdown = Gtk.DropDown.new_from_strings([t.upper() for t in types])
        self.types = types
        self.name_entry = _entry()
        self.ip_entry = _entry("127.0.0.1", "127.0.0.1")
        self.port_entry = _entry(placeholder="22")
        self.error_label = _error_label()
        content.append(_label("隧道类型"))
        content.append(self.type_dropdown)
        content.append(_label("名称"))
        content.append(self.name_entry)
        content.append(_label("本地 IP"))
        content.append(self.ip_entry)
        content.append(_label("本地端口"))
        content.append(self.port_entry)
        content.append(self.error_label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        buttons.set_margin_top(12)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda *_: self.dialog.close())
        create = Gtk.Button(label="创建")
        create.add_css_class("suggested-action")
        create.connect("clicked", lambda *_: self._submit(create))
        buttons.append(cancel)
        buttons.append(create)
        content.append(buttons)

    def present(self) -> None:
        self.dialog.present()

    def _show_error(self, message: str) -> None:
        self.error_label.set_text(message)
        self.error_label.set_visible(True)

    def _submit(self, button: Gtk.Button) -> None:
        self.error_label.set_visible(False)
        name = self.name_entry.get_text().strip()
        if not name:
            self._show_error("请输入隧道名称。")
            return
        try:
            port = int(self.port_entry.get_text().strip())
        except ValueError:
            self._show_error("请输入有效的本地端口（1-65535）。")
            return
        if not (1 <= port <= 65535):
            self._show_error("请输入有效的本地端口（1-65535）。")
            return
        index = self.type_dropdown.get_selected()
        tunnel_type = self.types[index] if 0 <= index < len(self.types) else "tcp"
        ip = self.ip_entry.get_text().strip() or "127.0.0.1"
        button.set_sensitive(False)

        def on_error(exc) -> None:
            button.set_sensitive(True)
            self._show_error(exc.message)

        def on_ok(result) -> None:
            button.set_sensitive(True)
            self.dialog.close()
            self.window.after_mutation(result)

        self.window.request_async(
            "create",
            {
                "type": tunnel_type,
                "name": name,
                "local_ip": ip,
                "local_port": port,
            },
            on_ok=on_ok,
            on_error=on_error,
        )


class EditTunnelDialog:
    def __init__(self, window, tunnel: dict):
        self.window = window
        self.dialog, content = _make_window(window, window.app, "编辑隧道", 440, 500)
        self.name_entry = _entry(str(tunnel.get("name") or ""))
        self.ip_entry = _entry(str(tunnel.get("local_ip") or "127.0.0.1"))
        self.port_entry = _entry(str(tunnel.get("local_port") or ""))
        self.error_label = _error_label()
        content.append(_label("隧道类型"))
        type_label = Gtk.Label(label=str(tunnel.get("type") or "").upper(), xalign=0)
        content.append(type_label)
        content.append(_label("名称"))
        content.append(self.name_entry)
        content.append(_label("本地 IP"))
        content.append(self.ip_entry)
        content.append(_label("本地端口"))
        content.append(self.port_entry)
        hint = Gtk.Label(
            label="修改本地 IP 或端口会重置隧道令牌；正在本机运行的隧道会先停止再用新配置重启。",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("muted")
        content.append(hint)
        content.append(self.error_label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        buttons.set_margin_top(12)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda *_: self.dialog.close())
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", lambda *_: self._submit(tunnel, save))
        buttons.append(cancel)
        buttons.append(save)
        content.append(buttons)

    def present(self) -> None:
        self.dialog.present()

    def _show_error(self, message: str) -> None:
        self.error_label.set_text(message)
        self.error_label.set_visible(True)

    def _submit(self, tunnel: dict, button: Gtk.Button) -> None:
        self.error_label.set_visible(False)
        name = self.name_entry.get_text().strip()
        if not name:
            self._show_error("请输入隧道名称。")
            return
        try:
            port = int(self.port_entry.get_text().strip())
        except ValueError:
            self._show_error("请输入有效的本地端口（1-65535）。")
            return
        if not (1 <= port <= 65535):
            self._show_error("请输入有效的本地端口（1-65535）。")
            return
        ip = self.ip_entry.get_text().strip() or "127.0.0.1"
        button.set_sensitive(False)

        def on_error(exc) -> None:
            button.set_sensitive(True)
            self._show_error(exc.message)

        def on_ok(result) -> None:
            button.set_sensitive(True)
            self.dialog.close()
            self.window.after_mutation(result)

        self.window.request_async(
            "edit",
            {
                "ref": tunnel.get("id"),
                "name": name,
                "local_ip": ip,
                "local_port": port,
            },
            on_ok=on_ok,
            on_error=on_error,
        )


class ChangePasswordDialog:
    def __init__(self, window):
        self.window = window
        self.dialog, content = _make_window(window, window.app, "修改密码", 420, 420)
        self.old_entry = _entry(password=True)
        self.new_entry = _entry(password=True)
        self.confirm_entry = _entry(password=True)
        self.error_label = _error_label()
        content.append(_label("原密码"))
        content.append(self.old_entry)
        content.append(_label("新密码（8-72 位）"))
        content.append(self.new_entry)
        content.append(_label("确认新密码"))
        content.append(self.confirm_entry)
        content.append(self.error_label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        buttons.set_margin_top(12)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda *_: self.dialog.close())
        save = Gtk.Button(label="确认修改")
        save.add_css_class("suggested-action")
        save.connect("clicked", lambda *_: self._submit(save))
        buttons.append(cancel)
        buttons.append(save)
        content.append(buttons)

    def present(self) -> None:
        self.dialog.present()

    def _show_error(self, message: str) -> None:
        self.error_label.set_text(message)
        self.error_label.set_visible(True)

    def _submit(self, button: Gtk.Button) -> None:
        self.error_label.set_visible(False)
        old = self.old_entry.get_text()
        new = self.new_entry.get_text()
        confirm = self.confirm_entry.get_text()
        if not old:
            self._show_error("请输入原密码。")
            return
        if not (8 <= len(new) <= 72):
            self._show_error("新密码长度需为 8-72 位。")
            return
        if new == old:
            self._show_error("新密码不能与原密码相同。")
            return
        if new != confirm:
            self._show_error("两次输入的新密码不一致。")
            return
        button.set_sensitive(False)

        def on_error(exc) -> None:
            button.set_sensitive(True)
            self._show_error(exc.message)

        def on_ok(result) -> None:
            button.set_sensitive(True)
            self.dialog.close()
            self.window.on_password_changed(result)

        self.window.request_async(
            "password",
            {"old_password": old, "new_password": new},
            on_ok=on_ok,
            on_error=on_error,
        )
