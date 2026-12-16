#!/usr/bin/env bash
# Build Debian packages into dist/:
#   fireflyfrp-cli_<version>_amd64.deb
#   fireflyfrp-gui_<version>_amd64.deb
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$REPO/dist"
mkdir -p "$DIST"
# dpkg-deb requires sane permissions on the control directory; build inside a
# real Linux temp filesystem instead of 9p/drvfs mounts.
WORKROOT="$(mktemp -d "${TMPDIR:-/tmp}/fireflyfrp-deb.XXXXXX")"
trap 'rm -rf "$WORKROOT"' EXIT
OUT="$WORKROOT/stage" "$REPO/packaging/stage.sh" >/dev/null
VERSION="$(cat "$WORKROOT/stage/version")"

build_deb() {
    local name="$1" arch="$2" depends="$3" description="$4" rootfs="$5" postinst="${6:-}"
    local work="$WORKROOT/$name"
    rm -rf "$work"
    mkdir -p "$work"
    cp -a "$rootfs/." "$work/"
    chmod -R u+rwX,go+rX "$work"
    mkdir -p "$work/DEBIAN"
    chmod 0755 "$work/DEBIAN"
    local installed_size
    installed_size="$(du -sk "$work" | cut -f1)"
    cat > "$work/DEBIAN/control" <<EOF
Package: $name
Version: $VERSION
Section: net
Priority: optional
Architecture: $arch
Maintainer: qin45 <https://github.com/qin45>
Depends: $depends
Installed-Size: $installed_size
Homepage: https://github.com/qin45/FireflyFrp-Linux-Client
Description: $description
EOF
    if [ -n "$postinst" ]; then
        printf '%s\n' "$postinst" > "$work/DEBIAN/postinst"
        chmod 0755 "$work/DEBIAN/postinst"
    fi
    dpkg-deb --build --root-owner-group "$work" "$DIST/${name}_${VERSION}_${arch}.deb" >/dev/null
    echo "built dist/${name}_${VERSION}_${arch}.deb"
}

build_deb "fireflyfrp-cli" "amd64" \
    "python3 (>= 3.11), ca-certificates" \
    "FireflyFrp Linux command-line client and daemon (bundles frpc)" \
    "$WORKROOT/stage/rootfs/cli"

build_deb "fireflyfrp-gui" "amd64" \
    "python3 (>= 3.11), ca-certificates, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1" \
    "FireflyFrp Linux GTK4 desktop client (standalone, bundles frpc and daemon)" \
    "$WORKROOT/stage/rootfs/gui" \
    "#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0"
