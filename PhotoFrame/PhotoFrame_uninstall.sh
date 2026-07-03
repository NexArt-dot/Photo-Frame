#!/bin/bash
# =============================================================================
# PhotoFrame UNINSTALLER for Raspberry Pi OS Bookworm
# Removes everything installed by PhotoFrame_autoinstall.sh
# Run as root: sudo bash /home/pi/PhotoFrame_uninstall.sh
# =============================================================================

INSTALL_DIR="/home/pi/PhotoFrame"
LOG_FILE="/home/pi/PhotoFrame_autoinstall.log"
STATE_FILE="/home/pi/.PhotoFrame_install_state"
SERVICE_NAME="PhotoFrame_autoinstall"
BASH_PROFILE="/home/pi/.bash_profile"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"; }

[ "$(id -u)" -ne 0 ] && echo "Run as root: sudo bash $0" && exit 1

log "============================================================"
log " PHOTOFRAME UNINSTALLER"
log "============================================================"

# ---- Stop running PhotoFrame ----
log "Stopping PhotoFrame process (if running)..."
pkill -f "venv_PhotoFrame/bin/PhotoFrame" 2>/dev/null && log "  PhotoFrame stopped." || log "  PhotoFrame was not running."
sleep 1

# ---- Remove installer service ----
log "Removing installer service..."
systemctl stop  "$SERVICE_NAME" 2>/dev/null || true
systemctl disable "$SERVICE_NAME" 2>/dev/null || true
rm -f "/etc/systemd/system/${SERVICE_NAME}.service"
systemctl daemon-reload 2>/dev/null || true
log "  Installer service removed."

# ---- Remove state file ----
rm -f "$STATE_FILE"
log "  State file removed."

# ---- Remove labwc autostart ----
log "Removing labwc autostart..."
rm -f /home/pi/.config/labwc/autostart
rm -f /home/pi/.config/labwc/rc.xml
log "  labwc autostart removed."

# ---- Remove labwc entry from .bash_profile ----
log "Removing labwc entry from .bash_profile..."
if [ -f "$BASH_PROFILE" ]; then
    sed -i '/# Auto-start labwc Wayland compositor/,/^fi$/d' "$BASH_PROFILE"
    # Remove trailing blank lines
    sed -i -e '/^[[:space:]]*$/{ /./!d }' "$BASH_PROFILE"
    log "  .bash_profile cleaned."
else
    log "  .bash_profile not found – skipping."
fi

# ---- Restore boot to console (B1 = console, login required) ----
log "Restoring boot mode to console (B1)..."
raspi-config nonint do_boot_behaviour B1 2>/dev/null \
    && log "  Boot mode restored to console (B1)." \
    || log "  WARNING: raspi-config failed – boot mode not changed."

# ---- Remove Samba config and user ----
log "Removing Samba config..."
smbpasswd -x pi 2>/dev/null && log "  Samba user 'pi' removed." || log "  Samba user 'pi' not found."
cat > /etc/samba/smb.conf <<'SMBDEFAULT'
[global]
   workgroup = WORKGROUP
   server role = standalone server
   map to guest = Bad User
SMBDEFAULT
systemctl restart smbd nmbd 2>/dev/null || true
log "  Samba config reset."

# ---- Remove PhotoFrame install directory ----
log "Removing $INSTALL_DIR ..."
if [ -d "$INSTALL_DIR" ]; then
    rm -rf "$INSTALL_DIR"
    log "  $INSTALL_DIR removed."
else
    log "  $INSTALL_DIR not found – skipping."
fi

# ---- Remove install log ----
rm -f "$LOG_FILE"
log "  Install log removed."

# ---- Remove this script and autoinstall script ----
log "Removing installer scripts..."
rm -f /home/pi/PhotoFrame_autoinstall.sh
log "  Scripts removed."

log "============================================================"
log " UNINSTALL COMPLETE"
log "============================================================"
log " Removed:"
log "   - /home/pi/PhotoFrame/  (venv, data, config, logs)"
log "   - systemd service: $SERVICE_NAME"
log "   - labwc autostart + rc.xml"
log "   - labwc entry in .bash_profile"
log "   - Boot mode restored to console B1 (login required)"
log "   - Samba PhotoFrame share and user"
log "   - Install log and state file"
log ""
log " NOT removed (system packages):"
log "   - labwc, samba, python3-venv, vlc, libsdl2-dev, ..."
log "   - To remove: sudo apt remove labwc samba vlc python3-venv"
log ""
log " Reboot to return to clean state:"
log "   sudo reboot"
log "============================================================"
