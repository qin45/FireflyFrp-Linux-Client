%global _build_id_links none
%global debug_package %{nil}

Name:           fireflyfrp-cli
Version:        @VERSION@
Release:        1%{?dist}
Summary:        FireflyFrp command-line client and daemon
License:        MIT
URL:            https://github.com/qin45/FireflyFrp-Linux-Client
Source0:        fireflyfrp-%{version}.tar.gz
ExclusiveArch:  x86_64
BuildArch:      x86_64
Requires:       python3 >= 3.11
Requires:       ca-certificates

%description
FireflyFrp（萤火内网穿透）命令行客户端与守护进程，内置 Linux amd64 frpc 可执行文件。

%package -n fireflyfrp-gui
Summary:        FireflyFrp GTK4 desktop client
License:        MIT
Requires:       python3 >= 3.11
Requires:       ca-certificates
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       gobject-introspection

%description -n fireflyfrp-gui
FireflyFrp GTK4 图形界面客户端，独立打包（包含守护进程核心模块和 frpc），不依赖 fireflyfrp-cli。

%prep
%setup -q -n fireflyfrp-%{version}

%build

%install
mkdir -p %{buildroot}
cp -a cli/. %{buildroot}/
cp -a gui/. %{buildroot}/
find %{buildroot} -type d -exec chmod 0755 {} +
find %{buildroot} -type f -exec chmod 0644 {} +
chmod 0755 %{buildroot}/usr/lib/fireflyfrp/frpc %{buildroot}/usr/bin/fireflyfrp-cli \
    %{buildroot}/usr/lib/fireflyfrp-gui/frpc %{buildroot}/usr/bin/fireflyfrp

%post -n fireflyfrp-gui
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || :
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || :
fi

%files
/usr/lib/fireflyfrp/fireflyfrp/*.py
/usr/lib/fireflyfrp/frpc
/usr/bin/fireflyfrp-cli
/usr/lib/systemd/user/fireflyfrp.service
%config(noreplace) /etc/fireflyfrp/client.config.json
/usr/share/licenses/fireflyfrp-cli

%files -n fireflyfrp-gui
/usr/lib/fireflyfrp-gui/fireflyfrp
/usr/lib/fireflyfrp-gui/frpc
/usr/bin/fireflyfrp
/usr/share/applications/fireflyfrp.desktop
/usr/share/icons/hicolor/*/apps/fireflyfrp.png
/usr/share/licenses/fireflyfrp-gui

%changelog
* Thu Dec 17 2026 qin45 <https://github.com/qin45> - @VERSION@-1
- Standalone GUI package (no dependency on fireflyfrp-cli)
- Fix GUI startup crash (Adw.ToolbarView is a final type)
