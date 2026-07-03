#!/bin/bash
# PhotoFrame start script – called by labwc autostart
# Waits for Wayland socket, re-mounts configured network shares, then starts PhotoFrame.

LOG_DIR="/home/pi/PhotoFrame/PhotoFrame_logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/PhotoFrame_$(date +%Y%m%d_%H%M%S).log"

export HOME=/home/pi
# Do NOT override XDG_RUNTIME_DIR – labwc sets it correctly
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"

# Wait for Wayland socket to be ready (up to 30 s)
SOCKET_PATH="${XDG_RUNTIME_DIR}/${WAYLAND_DISPLAY}"
for i in $(seq 1 30); do
    [ -S "$SOCKET_PATH" ] && break
    sleep 1
done

# Re-mount configured network shares (skips already-mounted ones)
SHARES_FILE="/home/pi/PhotoFrame/PhotoFrame_data/config/shares.json"
if [ -f "$SHARES_FILE" ]; then
    /home/pi/PhotoFrame/venv_PhotoFrame/bin/python3 - "$SHARES_FILE" >> "$LOG_FILE" 2>&1 <<'PYEOF'
import json, subprocess, os, tempfile, sys
shares_file = sys.argv[1]
try:
    shares = json.load(open(shares_file))
except Exception as e:
    print(f"shares load error: {e}", file=sys.stderr); sys.exit(0)
for s in shares:
    mp = s.get('mountpoint', '')
    if not mp or os.path.ismount(mp):
        continue
    os.makedirs(mp, exist_ok=True)
    stype = s.get('type', 'smb')
    if stype == 'smb':
        device = '//{}/{}'.format(s['host'], s['share'])
        opts = ['uid={},gid={}'.format(os.getuid(), os.getgid())]
        cred_file = None
        try:
            if s.get('username') or s.get('password'):
                fd, cred_file = tempfile.mkstemp(suffix='.cred')
                with os.fdopen(fd, 'w') as cf:
                    if s.get('username'): cf.write('username={}\n'.format(s['username']))
                    if s.get('password'): cf.write('password={}\n'.format(s['password']))
                os.chmod(cred_file, 0o600)
                opts.append('credentials={}'.format(cred_file))
            if s.get('options'):
                opts.append(s['options'])
            r = subprocess.run(['sudo', 'mount', '-t', 'cifs', device, mp, '-o', ','.join(opts)],
                               capture_output=True, text=True, timeout=30)
            print('Mounted' if r.returncode == 0 else f'Mount failed: {(r.stderr or r.stdout).strip()}')
        finally:
            if cred_file and os.path.exists(cred_file): os.unlink(cred_file)
    elif stype == 'nfs':
        device = '{}:{}'.format(s['host'], s['share'])
        opts = s.get('options', '') or ''
        if 'nfsvers' not in opts and 'vers=' not in opts:
            opts = ('nfsvers=3,' + opts).rstrip(',') if opts else 'nfsvers=3'
        cmd = ['sudo', 'mount', '-t', 'nfs', '-o', opts, device, mp]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        print('Mounted' if r.returncode == 0 else f'Mount failed: {(r.stderr or r.stdout).strip()}')
PYEOF
fi

# Start PulseAudio if available
if command -v pulseaudio >/dev/null 2>&1; then
    pulseaudio --check 2>/dev/null || pulseaudio --start --exit-idle-time=-1 2>/dev/null || true
fi

# Refresh no_pictures.jpg with current system info (IP, hostname, model, RAM)
GENNOPIC="/home/pi/PhotoFrame/gen_nopic.py"
if [ -f "$GENNOPIC" ]; then
    /home/pi/PhotoFrame/venv_PhotoFrame/bin/python3 "$GENNOPIC" >> "$LOG_FILE" 2>&1 || true
fi

# Activate venv and start PhotoFrame
source /home/pi/PhotoFrame/venv_PhotoFrame/bin/activate
CONFIG="/home/pi/PhotoFrame/PhotoFrame_data/config/configuration.yaml"
if [ -f "$CONFIG" ]; then
    exec PhotoFrame "$CONFIG" >> "$LOG_FILE" 2>&1
else
    exec PhotoFrame >> "$LOG_FILE" 2>&1
fi
