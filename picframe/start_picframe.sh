#!/bin/bash
# Picframe start script – called by labwc autostart

LOG_DIR="/home/pi/picframe/picframe_logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/picframe.log"

export HOME=/home/pi
# Do NOT override XDG_RUNTIME_DIR – labwc sets it correctly
# Ensure WAYLAND_DISPLAY is set (labwc exports it, but be explicit)
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"

# Wait for Wayland socket to be ready (up to 30 s)
SOCKET_PATH="${XDG_RUNTIME_DIR}/${WAYLAND_DISPLAY}"
for i in $(seq 1 30); do
    [ -S "$SOCKET_PATH" ] && break
    sleep 1
done

# Start PulseAudio if available
if command -v pulseaudio >/dev/null 2>&1; then
    pulseaudio --check 2>/dev/null || pulseaudio --start --exit-idle-time=-1 2>/dev/null || true
fi

# Activate venv and start picframe in a restart loop
source /home/pi/picframe/venv_picframe/bin/activate
CONFIG="/home/pi/picframe/picframe_data/config/configuration.yaml"
while true; do
    if [ -f "$CONFIG" ]; then
        picframe "$CONFIG" >> "$LOG_FILE" 2>&1
    else
        picframe >> "$LOG_FILE" 2>&1
    fi
    echo "$(date '+%Y-%m-%d %H:%M:%S') - picframe exited (code $?), restarting in 3s..." >> "$LOG_FILE"
    sleep 3
done
