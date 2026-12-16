#!/usr/bin/env bash
# Cross-compile the Linux amd64 frpc binary from FireflyFrp-Core.
# Works on Linux (native go) and on Windows Git Bash (go.exe).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CORE="${FIREFLYFRP_CORE:-$REPO/../FireflyFrp-Core}"

if [ ! -d "$CORE/cmd/frpc" ]; then
    echo "找不到 FireflyFrp-Core 源码目录: $CORE" >&2
    exit 1
fi

GO_BIN="${GO:-}"
if [ -z "$GO_BIN" ]; then
    if command -v go >/dev/null 2>&1; then
        GO_BIN="go"
    elif [ -x "/c/Program Files/Go/bin/go.exe" ]; then
        GO_BIN="/c/Program Files/Go/bin/go.exe"
    else
        echo "未找到 go，可通过 GO=/path/to/go 指定" >&2
        exit 1
    fi
fi

mkdir -p "$REPO/vendor"
cd "$CORE"
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 GOTOOLCHAIN=local \
    "$GO_BIN" build -trimpath -tags "frpc,noweb" -ldflags "-s -w" \
    -o "$REPO/vendor/frpc-linux-amd64" ./cmd/frpc
ls -l "$REPO/vendor/frpc-linux-amd64"
