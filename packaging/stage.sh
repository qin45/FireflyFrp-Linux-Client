#!/usr/bin/env bash
# Build rootfs staging trees for the two packages:
#   build/rootfs/cli  -> fireflyfrp-cli
#   build/rootfs/gui  -> fireflyfrp-gui
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$REPO/src/fireflyfrp/version.py")"
OUT="${OUT:-$REPO/build}"
CLI="$OUT/rootfs/cli"
GUI="$OUT/rootfs/gui"

if [ -z "$VERSION" ]; then
    echo "无法从 src/fireflyfrp/version.py 读取版本号" >&2
    exit 1
fi

if [ ! -f "$REPO/vendor/frpc-linux-amd64" ]; then
    echo "缺少 vendor/frpc-linux-amd64，请先运行 scripts/build-frpc.sh" >&2
    exit 1
fi

rm -rf "$CLI" "$GUI"

# ---- fireflyfrp-cli ----
mkdir -p \
    "$CLI/usr/lib/fireflyfrp/fireflyfrp" \
    "$CLI/usr/bin" \
    "$CLI/usr/lib/systemd/user" \
    "$CLI/etc/fireflyfrp" \
    "$CLI/usr/share/licenses/fireflyfrp-cli"

cp "$REPO"/src/fireflyfrp/*.py "$CLI/usr/lib/fireflyfrp/fireflyfrp/"
find "$CLI/usr/lib/fireflyfrp" -name '__pycache__' -type d -prune -exec rm -rf {} +
cp "$REPO/vendor/frpc-linux-amd64" "$CLI/usr/lib/fireflyfrp/frpc"
chmod 0755 "$CLI/usr/lib/fireflyfrp/frpc"
install -m 0755 "$REPO/resources/wrappers/fireflyfrp-cli" "$CLI/usr/bin/fireflyfrp-cli"
install -m 0644 "$REPO/resources/fireflyfrp.service" "$CLI/usr/lib/systemd/user/fireflyfrp.service"
install -m 0644 "$REPO/resources/client.config.json" "$CLI/etc/fireflyfrp/client.config.json"
install -m 0644 "$REPO/LICENSE" "$CLI/usr/share/licenses/fireflyfrp-cli/LICENSE"
install -m 0644 "$REPO/licenses/Apache-2.0.txt" "$CLI/usr/share/licenses/fireflyfrp-cli/Apache-2.0.txt"
install -m 0644 "$REPO/THIRD_PARTY_NOTICES.md" "$CLI/usr/share/licenses/fireflyfrp-cli/THIRD_PARTY_NOTICES.md"

# ---- fireflyfrp-gui (standalone: bundles core modules and frpc) ----
GUI_LIB="$GUI/usr/lib/fireflyfrp-gui"
mkdir -p \
    "$GUI_LIB/fireflyfrp/gui" \
    "$GUI/usr/bin" \
    "$GUI/usr/share/applications" \
    "$GUI/usr/share/licenses/fireflyfrp-gui"

cp "$REPO"/src/fireflyfrp/*.py "$GUI_LIB/fireflyfrp/"
cp "$REPO"/src/fireflyfrp/gui/*.py "$REPO/src/fireflyfrp/gui/style.css" \
    "$GUI_LIB/fireflyfrp/gui/"
find "$GUI_LIB" -name '__pycache__' -type d -prune -exec rm -rf {} +
cp "$REPO/vendor/frpc-linux-amd64" "$GUI_LIB/frpc"
install -m 0755 "$REPO/resources/wrappers/fireflyfrp" "$GUI/usr/bin/fireflyfrp"
install -m 0644 "$REPO/resources/fireflyfrp.desktop" "$GUI/usr/share/applications/fireflyfrp.desktop"
install -m 0644 "$REPO/LICENSE" "$GUI/usr/share/licenses/fireflyfrp-gui/LICENSE"
install -m 0644 "$REPO/licenses/Apache-2.0.txt" "$GUI/usr/share/licenses/fireflyfrp-gui/Apache-2.0.txt"
install -m 0644 "$REPO/THIRD_PARTY_NOTICES.md" "$GUI/usr/share/licenses/fireflyfrp-gui/THIRD_PARTY_NOTICES.md"
for size in 16 24 32 48 64 128 256; do
    icon="$REPO/resources/icon/fireflyfrp-${size}.png"
    if [ -f "$icon" ]; then
        dir="$GUI/usr/share/icons/hicolor/${size}x${size}/apps"
        mkdir -p "$dir"
        install -m 0644 "$icon" "$dir/fireflyfrp.png"
    fi
done

# Normalize permissions (source files may come from a permissive filesystem).
find "$CLI" "$GUI" -type d -exec chmod 0755 {} +
find "$CLI" "$GUI" -type f -exec chmod 0644 {} +
chmod 0755 "$CLI/usr/lib/fireflyfrp/frpc" "$CLI/usr/bin/fireflyfrp-cli" "$GUI_LIB/frpc" "$GUI/usr/bin/fireflyfrp"

echo "$VERSION" > "$OUT/version"
echo "staged fireflyfrp-cli and fireflyfrp-gui $VERSION in $OUT/rootfs"
