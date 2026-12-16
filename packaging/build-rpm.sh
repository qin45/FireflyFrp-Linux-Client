#!/usr/bin/env bash
# Build RPM packages into dist/ using rpmbuild (requires rpm package):
#   fireflyfrp-cli-<version>-1.*.x86_64.rpm
#   fireflyfrp-gui-<version>-1.*.noarch.rpm
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if ! command -v rpmbuild >/dev/null 2>&1; then
    echo "未找到 rpmbuild，请先安装 rpm 包（例如: sudo apt install rpm）" >&2
    exit 1
fi

"$REPO/packaging/stage.sh" >/dev/null
VERSION="$(cat "$REPO/build/version")"
DIST="$REPO/dist"
TOPDIR="$REPO/build/rpm"
rm -rf "$TOPDIR"
mkdir -p "$TOPDIR"/{BUILD,RPMS,SOURCES,SPECS,SRPMS} "$DIST"

# Source tarball containing cli/ and gui/ rootfs trees
SRC="$REPO/build/rpm-src/fireflyfrp-$VERSION"
rm -rf "$REPO/build/rpm-src"
mkdir -p "$SRC"
cp -a "$REPO/build/rootfs/cli" "$SRC/cli"
cp -a "$REPO/build/rootfs/gui" "$SRC/gui"
tar -C "$REPO/build/rpm-src" -czf "$TOPDIR/SOURCES/fireflyfrp-$VERSION.tar.gz" "fireflyfrp-$VERSION"

sed "s/@VERSION@/$VERSION/g" "$REPO/packaging/rpm/fireflyfrp.spec" > "$TOPDIR/SPECS/fireflyfrp.spec"
mkdir -p "$TOPDIR/rpmdb"
rpm --dbpath "$TOPDIR/rpmdb" --initdb >/dev/null 2>&1 || true
rpmbuild -bb --define "_topdir $TOPDIR" --define "_dbpath $TOPDIR/rpmdb" "$TOPDIR/SPECS/fireflyfrp.spec"
find "$TOPDIR/RPMS" -name '*.rpm' -exec cp -v {} "$DIST/" \;
