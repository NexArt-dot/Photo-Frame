#!/bin/bash
# Minimal bootstrap entrypoint for end users.
# Download this single file and run:
#   sudo bash ~/install_photoframe.sh

set -e

PHOTOFRAME_USER="${PHOTOFRAME_USER:-${SUDO_USER:-pi}}"
PHOTOFRAME_HOME="$(getent passwd "$PHOTOFRAME_USER" | cut -d: -f6)"
[ -z "$PHOTOFRAME_HOME" ] && { echo "FATAL: User '$PHOTOFRAME_USER' not found."; exit 1; }
SCRIPT_PATH="$PHOTOFRAME_HOME/PhotoFrame_autoinstall.sh"
BOOTSTRAP_URL="${PHOTOFRAME_BOOTSTRAP_URL:-https://raw.githubusercontent.com/NexArt-dot/Photo-Frame/main/PhotoFrame/PhotoFrame_autoinstall.sh}"

[ "$(id -u)" -ne 0 ] && { echo "FATAL: Run as root: sudo bash $0"; exit 1; }

mkdir -p "$PHOTOFRAME_HOME"
chown "$PHOTOFRAME_USER:$(id -gn "$PHOTOFRAME_USER" 2>/dev/null || echo "$PHOTOFRAME_USER")" "$PHOTOFRAME_HOME" 2>/dev/null || true

download_with_available_tool() {
    local url="$1"
    local out="$2"
    if command -v wget >/dev/null 2>&1; then
        wget -O "$out" "$url"
    elif command -v curl >/dev/null 2>&1; then
        curl -fsSL -o "$out" "$url"
    else
        apt-get update
        DEBIAN_FRONTEND=noninteractive apt-get install -y wget ca-certificates
        wget -O "$out" "$url"
    fi
}

tmp_script="$(mktemp /tmp/photoframe-bootstrap.XXXXXX.sh)"
trap 'rm -f "$tmp_script"' EXIT

echo "Downloading PhotoFrame installer..."
download_with_available_tool "$BOOTSTRAP_URL" "$tmp_script"
install -m 0755 "$tmp_script" "$SCRIPT_PATH"
chown "$PHOTOFRAME_USER:$(id -gn "$PHOTOFRAME_USER" 2>/dev/null || echo "$PHOTOFRAME_USER")" "$SCRIPT_PATH" 2>/dev/null || true

exec bash "$SCRIPT_PATH" "$@"
