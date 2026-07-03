# Required Updates for PhotoFrame_autoinstall.sh

This document summarizes installer and runtime changes introduced across 2025-2026 sessions.

Repository: https://github.com/NexArt-dot/Photo-Frame

## STATE 1 - System Packages

### 1. Add required packages to apt_install

```bash
apt_install \
    ...existing packages... \
    ffmpeg \         # video metadata via ffprobe and playback support
    cifs-utils \     # SMB/CIFS mount support
    nfs-common        # NFS mount support
```

Without ffmpeg, video metadata extraction can fail and directory scans may break.

Also extend verify_packages:

```bash
verify_packages \
    ...existing packages... \
    ffmpeg \
    cifs-utils \
    nfs-common
```

### 2. Add sudoers rule for passwordless mount operations

```bash
log "Configuring sudoers for PhotoFrame mount..."
cat > /etc/sudoers.d/PhotoFrame-mount <<'SUDOEOF'
# Allow PhotoFrame to mount/umount network shares without password
pi ALL=(ALL) NOPASSWD: /bin/mount, /bin/umount, /usr/bin/mount, /usr/bin/umount
SUDOEOF
chmod 0440 /etc/sudoers.d/PhotoFrame-mount
```

## STATE 2 - PhotoFrame Data Initialization

### 3. Ensure admin.html is copied to runtime HTML data

```bash
cp "$INSTALL_DIR/src/html/admin.html" "$INSTALL_DIR/PhotoFrame_data/html/admin.html"
```

### 4. Initialize shares.json

```bash
echo '[]' > "$INSTALL_DIR/PhotoFrame_data/config/shares.json"
chown pi:pi "$INSTALL_DIR/PhotoFrame_data/config/shares.json"
```

### 5. Create mountpoint root

```bash
mkdir -p /home/pi/mnt
chown pi:pi /home/pi/mnt
```

## STATE 3 - Autostart and User Service

Replace legacy direct autostart with a systemd user service and a wrapper script.

### 6. Create start_PhotoFrame_service.sh

The wrapper waits for the Wayland socket and re-mounts configured shares from shares.json before launching PhotoFrame.

Key behavior:

- Wait up to 30 seconds for WAYLAND_DISPLAY socket
- Read and process SMB/NFS mounts from shares.json
- Start PhotoFrame with configuration.yaml

### 7. Create PhotoFrame.service (user service)

```ini
[Unit]
Description=PhotoFrame digital photo frame
After=graphical-session.target

[Service]
Type=simple
ExecStart=/home/pi/PhotoFrame/start_PhotoFrame_service.sh
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

### 8. Enable user service

```bash
loginctl enable-linger pi
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user daemon-reload"
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user enable PhotoFrame.service"
```

## New/Important Paths

| Path | Purpose |
|---|---|
| /etc/sudoers.d/PhotoFrame-mount | Passwordless mount/umount permissions |
| /home/pi/mnt | Mountpoint root for network shares |
| /home/pi/PhotoFrame/PhotoFrame_data/html/admin.html | Web admin page |
| /home/pi/PhotoFrame/PhotoFrame_data/config/shares.json | Share definitions |
| /home/pi/PhotoFrame/start_PhotoFrame_service.sh | Startup wrapper |
| /home/pi/.config/systemd/user/PhotoFrame.service | User service |

## Python Files Changed in This Workstream

| File | Main change |
|---|---|
| src/interface_http.py | ShareManager, REST endpoints, rescan trigger |
| src/controller.py | restart, purge_files, cache update, follow_links setter |
| src/model.py | get_configfile, cache update, follow_links setter |
| src/image_cache.py | follow_links setter and loop-safe update behavior |
| src/video_streamer.py | FileNotFoundError handling around ffprobe |
| src/start.py | os.execv restart loop |

## 2026-05-20 Stability Additions (Low-Memory Pi)

### A) OOM mitigation in renderer

viewer_display.py adds a protective downscale in texture load path before allocating large textures.

### B) Low-memory defaults in configuration.yaml

Apply conservative defaults after configuration file creation:

```bash
CFG="$INSTALL_DIR/PhotoFrame_data/config/configuration.yaml"

# Viewer
sed -i 's/^\([[:space:]]*fps:[[:space:]]*\).*/\110/' "$CFG"
sed -i 's/^\([[:space:]]*show_text_tm:[[:space:]]*\).*/\18/' "$CFG"
sed -i 's/^\([[:space:]]*show_text:[[:space:]]*\).*/\1name/' "$CFG"
sed -i 's/^\([[:space:]]*video_enable_audio:[[:space:]]*\).*/\1false/' "$CFG"
sed -i 's/^\([[:space:]]*show_clock:[[:space:]]*\).*/\1false/' "$CFG"

# Model
sed -i 's/^\([[:space:]]*time_delay:[[:space:]]*\).*/\120.0/' "$CFG"
sed -i 's/^\([[:space:]]*fade_time:[[:space:]]*\).*/\11.0/' "$CFG"
sed -i 's/^\([[:space:]]*update_interval:[[:space:]]*\).*/\1900.0/' "$CFG"
sed -i 's/^\([[:space:]]*follow_links:[[:space:]]*\).*/\1false/' "$CFG"
sed -i 's/^\([[:space:]]*log_level:[[:space:]]*\).*/\1WARNING/' "$CFG"
```

### C) Optional persistent swap for 1 GB RAM devices

```bash
if [ ! -f /swapfile ]; then
    fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
    chmod 600 /swapfile
    mkswap /swapfile
fi
swapon -p 10 /swapfile || true
grep -qE '^/swapfile\s+none\s+swap\s' /etc/fstab || \
    echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
```

## 2026-05-20 UI and Rendering Additions

### D) Mat frame symmetry fix when fit=true

mat_image.py scales with additional headroom so drop shadows do not force asymmetric borders.

### E) Admin UI selector for mat_type

admin.html includes mat_type selection and UI state management that disables blur/kenburns when mat framing is active.

### F) Random mat style per image

viewer_display.py supports random selection from:

- float
- float_polaroid
- float_color_wrap
- single_bevel

### G) Black borders when fit=true and blur_edges=false

viewer_display.py sets edge alpha dynamically to avoid mirrored edge fill in this mode.

## Service Restart Note

PhotoFrame runs as a user service. Use:

```bash
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart PhotoFrame.service"
```

Do not use system-level restart command for this unit.
