#!/bin/bash
# =============================================================================
# Picframe Auto-Installer for Raspberry Pi OS Bookworm (Wayland / labwc)
# Single script - handles ALL steps and reboots automatically
# Installs picframe from GitHub (default) or an already-present local source tree
# =============================================================================
#
# USAGE:
#   1. Flash Raspberry Pi OS Lite 64-bit with Raspberry Pi Imager.
#      In Imager "OS Customisation" set:
#        - hostname : photo-pi
#        - username : your login user (default examples use pi)
#        - WiFi credentials (optional - can use LAN only and configure WiFi later via admin portal)
#        - Enable SSH
#
#   2. Clone repository on the Pi:
#        cd ~
#        git clone https://github.com/NexArt-dot/Photo-Frame.git
#
#   3. Run once as root from the repo:
#        cd ~/Photo-Frame/picframe
#        sudo bash picframe_autoinstall.sh
#
#      Optional: override source repository/branch during install:
#        sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
#             GITHUB_BRANCH="main" \
#             bash picframe_autoinstall.sh
#
#   4. The script reboots automatically between phases and resumes itself.
#   5. After the final reboot picframe starts and shows no_pictures.jpg with
#      hostname, IP address, Pi model and RAM information.
#
# NETWORK:
#   - LAN  (eth0) : automatic DHCP, ready immediately after first boot
#   - WiFi (wlan0): configure via admin portal http://photo-pi.local:9000
#                   or via Pi Imager before flashing
#   - mDNS        : photo-pi.local (Avahi installed by this script)
#
# WHAT IT DOES:
#   Phase 0  - Update Raspberry Pi OS                           (reboot)
#   Phase 1  - Install system packages, Samba, verify deps      (reboot)
#   Phase 2  - Install picframe (editable) from <USER_HOME>/picframe/, verify (reboot)
#   Phase 3  - Configure autostart                              (reboot -> picframe runs)
#
# RESULT:
#   - Picframe installed in <USER_HOME>/picframe/
#   - Starts automatically on boot via labwc autostart
#   - Samba share \\PHOTO-PI\picframe  (user: <PICFRAME_USER>, pass: <PICFRAME_SAMBA_PASSWORD>)
#   - Pictures folder: <USER_HOME>/picframe/Pictures/
# =============================================================================

# User selection for systems where login username is not "pi"
PICFRAME_USER="${PICFRAME_USER:-${SUDO_USER:-pi}}"
PICFRAME_HOME="$(getent passwd "$PICFRAME_USER" | cut -d: -f6)"
[ -z "$PICFRAME_HOME" ] && { echo "FATAL: User '$PICFRAME_USER' not found. Set PICFRAME_USER correctly."; exit 1; }
PICFRAME_GROUP="$(id -gn "$PICFRAME_USER" 2>/dev/null || echo "$PICFRAME_USER")"
PICFRAME_SAMBA_PASSWORD="${PICFRAME_SAMBA_PASSWORD:-$PICFRAME_USER}"

INSTALL_DIR="$PICFRAME_HOME/picframe"
VENV_DIR="$INSTALL_DIR/venv_picframe"
LOG_FILE="$PICFRAME_HOME/picframe_autoinstall.log"
STATE_FILE="$PICFRAME_HOME/.picframe_install_state"
SERVICE_NAME="picframe_autoinstall"
DEFAULT_GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git"
DEFAULT_GITHUB_BRANCH="main"
# Script must live here to survive reboots
SCRIPT_PATH="$PICFRAME_HOME/picframe_autoinstall.sh"
# Source tree layout expected on Pi:
#   <USER_HOME>/picframe/pyproject.toml   <- package definition
#   <USER_HOME>/picframe/src/             <- Python source files

# =============================================================================
# Helper functions
# =============================================================================

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

die() {
    log "FATAL: $1"
    exit 1
}

get_state() {
    [ -f "$STATE_FILE" ] && cat "$STATE_FILE" || echo "0"
}

set_state() {
    echo "$1" > "$STATE_FILE"
    sync
}

# Install a systemd service that runs this script on boot
install_resume_service() {
    log "Installing resume-after-reboot service..."
    cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<SVCEOF
[Unit]
Description=Picframe Auto-Installer - resume after reboot
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash $SCRIPT_PATH
RemainAfterExit=yes
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
SVCEOF
    systemctl daemon-reload
    systemctl enable "$SERVICE_NAME"
    log "Resume service enabled."
}

remove_resume_service() {
    log "Removing resume service..."
    systemctl disable "$SERVICE_NAME" 2>/dev/null || true
    rm -f "/etc/systemd/system/${SERVICE_NAME}.service"
    systemctl daemon-reload 2>/dev/null || true
    log "Resume service removed."
}

# Wait until apt/dpkg locks are free
wait_for_apt() {
    local waited=0
    while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 \
       || fuser /var/lib/apt/lists/lock >/dev/null 2>&1 \
       || fuser /var/cache/apt/archives/lock >/dev/null 2>&1; do
        if [ $waited -eq 0 ]; then log "Waiting for apt lock to be released..."; fi
        waited=$((waited + 1))
        sleep 5
    done
}

apt_install() {
    wait_for_apt
    DEBIAN_FRONTEND=noninteractive apt-get install -y "$@" 2>&1 | tee -a "$LOG_FILE"
}

fix_dpkg() {
    log "Checking/fixing dpkg state..."
    wait_for_apt
    dpkg --configure -a 2>&1 | tee -a "$LOG_FILE" || true
    apt-get -f install -y 2>&1 | tee -a "$LOG_FILE" || true
}

check_internet() {
    log "Waiting for internet connection..."
    local retries=0
    while ! wget -q --spider --timeout=10 --tries=1 http://www.google.com; do
        retries=$((retries + 1))
        [ $retries -ge 36 ] && die "No internet connection after 3 minutes. Check network and re-run."
        log "No internet yet, retrying in 5s... ($retries/36)"
        sleep 5
    done
    log "Internet connection OK."
}

# Save state and reboot. Script resumes at next state after boot.
reboot_to_state() {
    local next="$1"
    local msg="$2"
    log "--- $msg ---"
    install_resume_service
    set_state "$next"
    log "Rebooting in 3 seconds (will resume at state $next)..."
    sleep 3
    reboot
    exit 0
}

# =============================================================================
# Verification functions
# =============================================================================

# verify_packages pkg1 pkg2 ...
# Checks each package is installed (dpkg ii). Retries apt-get once on failure.
verify_packages() {
    local failed=()
    log "--- Verifying installed packages ---"
    for pkg in "$@"; do
        if dpkg -l "$pkg" 2>/dev/null | grep -q "^ii"; then
            log "  OK: $pkg"
        else
            log "  MISSING: $pkg - retrying installation..."
            wait_for_apt
            DEBIAN_FRONTEND=noninteractive apt-get install -y "$pkg" 2>&1 | tee -a "$LOG_FILE"
            if dpkg -l "$pkg" 2>/dev/null | grep -q "^ii"; then
                log "  OK: $pkg (installed on retry)"
            else
                log "  FAILED: $pkg could not be installed"
                failed+=("$pkg")
            fi
        fi
    done
    if [ ${#failed[@]} -gt 0 ]; then
        die "The following packages failed to install: ${failed[*]}
Check your internet connection and re-run (delete $STATE_FILE to restart from state 1)."
    fi
    log "--- All required packages verified OK ---"
}

# verify_venv
# Checks the Python virtual environment was created successfully.
verify_venv() {
    log "--- Verifying Python virtual environment ---"
    [ -f "$VENV_DIR/bin/python3" ] || die "venv missing python3 binary: $VENV_DIR/bin/python3"
    [ -f "$VENV_DIR/bin/pip"     ] || die "venv missing pip binary: $VENV_DIR/bin/pip"
    local py_ver
    py_ver=$(su - "$PICFRAME_USER" -c "'$VENV_DIR/bin/python3' --version" 2>&1)
    log "  OK: $py_ver"
    log "--- Virtual environment verified OK ---"
}

# verify_picframe
# Checks that the picframe binary is present and returns version info.
verify_picframe() {
    log "--- Verifying picframe installation ---"
    [ -f "$VENV_DIR/bin/picframe" ] || die "picframe binary not found: $VENV_DIR/bin/picframe
Check $LOG_FILE - pip install may have failed."
    local ver
    ver=$(su - "$PICFRAME_USER" -c "'$VENV_DIR/bin/picframe' -v 2>&1" | head -1)
    log "  OK: $ver"
    log "--- Picframe installation verified OK ---"
}

# verify_data_files
# Checks critical data files. Falls back to copying from $INSTALL_DIR/src/ if anything is missing.
verify_data_files() {
    log "--- Verifying picframe data files ---"
    local data_dir="$INSTALL_DIR/picframe_data/data"
    local cfg_dir="$INSTALL_DIR/picframe_data/config"

    # ---- data/ (no_pictures.jpg, shaders/, fonts/) ----
    if [ ! -f "$data_dir/no_pictures.jpg" ] \
    || [ ! -d "$data_dir/shaders" ] \
    || [ ! -d "$data_dir/fonts" ]; then
        log "  Data files incomplete - copying from $INSTALL_DIR/src/data/ ..."
        if [ -d "$INSTALL_DIR/src/data" ]; then
            mkdir -p "$data_dir"
            cp -r "$INSTALL_DIR/src/data/." "$data_dir/"
            chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR/picframe_data"
            log "  Data files copied from source."
        else
            die "Data files missing and $INSTALL_DIR/src/data not found.
Make sure src/ contents were copied to $INSTALL_DIR/ before running this script."
        fi
    fi
    [ -f "$data_dir/no_pictures.jpg" ] || die "no_pictures.jpg still missing after copy attempt."
    log "  OK: no_pictures.jpg"
    log "  OK: shaders/"
    log "  OK: fonts/"

    # ---- config/configuration.yaml ----
    if [ ! -f "$cfg_dir/configuration.yaml" ]; then
        log "  configuration.yaml missing - copying config/ from source ..."
        if [ -d "$INSTALL_DIR/src/config" ]; then
            mkdir -p "$cfg_dir"
            cp -r "$INSTALL_DIR/src/config/." "$cfg_dir/"
            chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR/picframe_data"
        fi
        local example="$cfg_dir/configuration_example.yaml"
        if [ -f "$example" ] && [ ! -f "$cfg_dir/configuration.yaml" ]; then
            sed "s|~/picframe/picframe_data|$INSTALL_DIR/picframe_data|g; \
                 s|~/picframe/Pictures|$INSTALL_DIR/Pictures|g; \
                 s|en_US.utf8|en_US.UTF-8|g" \
                "$example" > "$cfg_dir/configuration.yaml"
            chown "$PICFRAME_USER:$PICFRAME_GROUP" "$cfg_dir/configuration.yaml"
            log "  configuration.yaml generated from example."
        fi
    fi
    [ -f "$cfg_dir/configuration.yaml" ] || die "configuration.yaml still missing after copy attempt."
    log "  OK: configuration.yaml"
    log "--- Data files verified OK ---"
}

# tune_low_memory_config
# Applies conservative defaults for low-memory devices.
tune_low_memory_config() {
    local cfg="$INSTALL_DIR/picframe_data/config/configuration.yaml"
    [ -f "$cfg" ] || return 0

    log "Applying low-memory defaults to configuration.yaml ..."
    # Viewer
    sed -i 's/^\([[:space:]]*fps:[[:space:]]*\).*/\110/' "$cfg"
    sed -i 's/^\([[:space:]]*show_text_tm:[[:space:]]*\).*/\18/' "$cfg"
    sed -i 's/^\([[:space:]]*show_text:[[:space:]]*\).*/\1name/' "$cfg"
    sed -i 's/^\([[:space:]]*video_enable_audio:[[:space:]]*\).*/\1false/' "$cfg"
    sed -i 's/^\([[:space:]]*show_clock:[[:space:]]*\).*/\1false/' "$cfg"

    # Model
    sed -i 's/^\([[:space:]]*time_delay:[[:space:]]*\).*/\120.0/' "$cfg"
    sed -i 's/^\([[:space:]]*fade_time:[[:space:]]*\).*/\11.0/' "$cfg"
    sed -i 's/^\([[:space:]]*update_interval:[[:space:]]*\).*/\1900.0/' "$cfg"
    sed -i 's/^\([[:space:]]*follow_links:[[:space:]]*\).*/\1false/' "$cfg"
    sed -i 's/^\([[:space:]]*log_level:[[:space:]]*\).*/\1WARNING/' "$cfg"
    chown "$PICFRAME_USER:$PICFRAME_GROUP" "$cfg" 2>/dev/null || true
    log "Low-memory defaults applied."
}

# ensure_swapfile
# Creates and enables persistent disk swap (in addition to zram).
ensure_swapfile() {
    log "Ensuring persistent swapfile (/swapfile, 2G) ..."
    if [ ! -f /swapfile ]; then
        fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
        chmod 600 /swapfile
        mkswap /swapfile >/dev/null
    fi
    swapon -p 10 /swapfile || true
    grep -qE '^/swapfile[[:space:]]+none[[:space:]]+swap[[:space:]]' /etc/fstab || \
        echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
    log "Swapfile ready."
}

# =============================================================================
# Pre-flight checks
# =============================================================================

[ "$(id -u)" -ne 0 ] && die "This script must be run as root: sudo bash $0"

# Ensure target user home exists
mkdir -p "$PICFRAME_HOME"
chown "$PICFRAME_USER:$PICFRAME_GROUP" "$PICFRAME_HOME"

# Copy script to stable location if invoked from elsewhere
REAL_PATH="$(realpath "$0" 2>/dev/null || echo "$0")"
if [ "$REAL_PATH" != "$SCRIPT_PATH" ]; then
    cp "$REAL_PATH" "$SCRIPT_PATH"
    chmod +x "$SCRIPT_PATH"
    log "Script copied to $SCRIPT_PATH (required for reboot persistence)."
fi

# Ensure log file is writable by target user
touch "$LOG_FILE"
chown "$PICFRAME_USER:$PICFRAME_GROUP" "$LOG_FILE" 2>/dev/null || true

CURRENT_STATE=$(get_state)
log "============================================================"
log "PICFRAME AUTO-INSTALLER  |  state=$CURRENT_STATE"
log "============================================================"

# =============================================================================
# STATE 0 - Update Raspberry Pi OS
# =============================================================================
if [ "$CURRENT_STATE" -eq 0 ]; then
    log ">>> STATE 0: Updating Raspberry Pi OS <<<"
    check_internet
    fix_dpkg
    wait_for_apt
    log "Running apt-get update..."
    apt-get update 2>&1 | tee -a "$LOG_FILE"
    log "Running apt-get upgrade..."
    DEBIAN_FRONTEND=noninteractive apt-get upgrade -y 2>&1 | tee -a "$LOG_FILE"
    log "OS update complete."
    reboot_to_state 1 "OS updated - rebooting before package installation"
fi

# =============================================================================
# STATE 1 - Install system packages, configure Samba & boot mode
# =============================================================================
if [ "$CURRENT_STATE" -eq 1 ]; then
    log ">>> STATE 1: Installing system packages <<<"
    check_internet
    fix_dpkg
    wait_for_apt

    log "Installing core packages..."
    apt_install \
        git curl wget \
        python3-venv python3-dev python3-pip \
        libfreetype6-dev libjpeg-dev libpng-dev libwebp-dev \
        libopenjp2-7-dev zlib1g-dev libtiff5-dev \
        libsdl2-dev \
        vlc vlc-bin vlc-plugin-base \
        alsa-utils libasound2-dev \
        ffmpeg cifs-utils nfs-common \
        avahi-daemon \
        expect

    log "Installing Wayland/labwc packages..."
    # foot = Wayland terminal emulator (F12 emergency access – WiFi config, debugging)
    apt_install xwayland labwc wlr-randr foot || \
        log "WARNING: Some Wayland packages failed – continuing anyway."

    # network-manager provides nmtui/nmcli for WiFi configuration from terminal
    apt_install network-manager

    log "Installing Samba..."
    apt_install samba samba-common-bin

    # Add target user to audio group
    usermod -a -G audio "$PICFRAME_USER"
    log "$PICFRAME_USER added to audio group."

    # ---- Configure sudoers for mount without password ----
    log "Configuring sudoers for picframe (mount/umount)..."
    cat > /etc/sudoers.d/picframe-mount <<SUDOEOF
# Allow picframe user to mount/umount network shares without password
$PICFRAME_USER ALL=(ALL) NOPASSWD: /bin/mount, /bin/umount, /usr/bin/mount, /usr/bin/umount
SUDOEOF
    chmod 0440 /etc/sudoers.d/picframe-mount
    log "sudoers for mount configured."

    # ---- Configure Samba ----
    log "Configuring Samba..."
    cat > /etc/samba/smb.conf <<SMBCONF
[global]
   netbios name = PHOTO-PI
   server string = Raspberry Pi Photo Frame
   security = user
   workgroup = WORKGROUP
   server role = standalone server
   map to guest = never
   encrypt passwords = yes
   obey pam restrictions = no
   client min protocol = SMB2
   client max protocol = SMB3

[picframe]
   comment = Picframe Photos & Config
   path = $INSTALL_DIR
   browseable = yes
   read only = no
   create mask = 0664
   directory mask = 0775
   valid users = $PICFRAME_USER
SMBCONF

    # Create Samba user for target user
    if ! pdbedit -L 2>/dev/null | grep -q "^${PICFRAME_USER}:"; then
        (echo "$PICFRAME_SAMBA_PASSWORD"; echo "$PICFRAME_SAMBA_PASSWORD") | smbpasswd -s -a "$PICFRAME_USER"
        log "Samba user '$PICFRAME_USER' created."
    else
        log "Samba user '$PICFRAME_USER' already exists."
    fi

    systemctl enable smbd nmbd
    systemctl restart smbd nmbd
    log "Samba configured and started."

    # ---- Verify all critical packages were installed ----
    verify_packages \
        python3-venv python3-dev python3-pip \
        libsdl2-dev vlc-bin \
        ffmpeg cifs-utils nfs-common \
        avahi-daemon samba labwc

    # Add persistent disk swap to improve resilience against OOM
    ensure_swapfile

    # ---- Set hostname to photo-pi ----
    CURRENT_HOSTNAME=$(hostname)
    if [ "$CURRENT_HOSTNAME" != "photo-pi" ]; then
        hostnamectl set-hostname photo-pi
        # Update /etc/hosts to reflect new hostname
        if grep -q "$CURRENT_HOSTNAME" /etc/hosts 2>/dev/null; then
            sed -i "s/\b${CURRENT_HOSTNAME}\b/photo-pi/g" /etc/hosts
        elif ! grep -q 'photo-pi' /etc/hosts; then
            echo '127.0.1.1\tphoto-pi' >> /etc/hosts
        fi
        log "Hostname set to photo-pi (was: $CURRENT_HOSTNAME)."
    else
        log "Hostname already set to photo-pi."
    fi

    # ---- Enable avahi-daemon for mDNS (photo-pi.local) ----
    systemctl enable avahi-daemon
    systemctl restart avahi-daemon 2>/dev/null || true
    log "Avahi mDNS enabled - Pi will be reachable as photo-pi.local after reboot."

    # ---- Boot to console autologin ----
    log "Configuring boot to console autologin (B2)..."
    raspi-config nonint do_boot_behaviour B2
    log "Boot mode set to console autologin."

    reboot_to_state 2 "System packages installed - rebooting before Python install"
fi

# =============================================================================
# STATE 2 - Install picframe from GitHub or local source and initialize
# =============================================================================
if [ "$CURRENT_STATE" -eq 2 ]; then
    log ">>> STATE 2: Installing picframe (editable) from $INSTALL_DIR <<<"

    # GitHub-first bootstrap: if source tree is missing/incomplete, clone from repo.
    if [ ! -d "$INSTALL_DIR/src" ] || [ ! -f "$INSTALL_DIR/pyproject.toml" ]; then
        local_repo="${GITHUB_REPO:-$DEFAULT_GITHUB_REPO}"
        local_branch="${GITHUB_BRANCH:-$DEFAULT_GITHUB_BRANCH}"
        clone_dir="/tmp/picframe_github_clone"

        log "Local source incomplete - cloning from GitHub."
        log "Repo: $local_repo"
        log "Branch: $local_branch"

        check_internet
        rm -rf "$clone_dir"
        mkdir -p "$clone_dir"

        if ! timeout 600 git clone --depth 1 --branch "$local_branch" "$local_repo" "$clone_dir" 2>&1 | tee -a "$LOG_FILE"; then
            die "Failed to clone source from GitHub.
Repo: $local_repo
Branch: $local_branch
Fix network or repository settings and run installer again."
        fi

        rm -rf "$INSTALL_DIR"
        mkdir -p "$INSTALL_DIR"

        # Repository layout can be either repo-root=picframe package or repo-root containing picframe/.
        if [ -f "$clone_dir/picframe/pyproject.toml" ] && [ -d "$clone_dir/picframe/src" ]; then
            cp -a "$clone_dir/picframe/." "$INSTALL_DIR/"
        elif [ -f "$clone_dir/pyproject.toml" ] && [ -d "$clone_dir/src" ]; then
            cp -a "$clone_dir/." "$INSTALL_DIR/"
        else
            rm -rf "$clone_dir"
            die "GitHub clone succeeded, but expected picframe source layout was not found.
Expected one of:
  $clone_dir/picframe/{pyproject.toml,src/}
  $clone_dir/{pyproject.toml,src/}"
        fi

        rm -rf "$clone_dir"
        chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR"
        log "GitHub source prepared at $INSTALL_DIR"
    fi

    # Check that source tree was copied to INSTALL_DIR.
    # Robust: if root pyproject.toml is missing but src/ exists, generate it automatically.
    if [ ! -f "$INSTALL_DIR/pyproject.toml" ]; then
        if [ -d "$INSTALL_DIR/src" ] && [ -f "$INSTALL_DIR/src/__init__.py" ]; then
            log "Root pyproject.toml missing - auto-generating from src/ structure..."
            cat > "$INSTALL_DIR/pyproject.toml" <<'PYPROJECTEOF'
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = "picframe"
version = "2026.5.29"
description = "Picture frame viewer"
requires-python = ">=3.7"
dependencies = [
    "Pillow>=10.2.0",
    "defusedxml",
    "pi3d>=2.54",
    "PyYAML",
    "IPTCInfo3",
    "numpy",
    "ninepatch>=0.2.0",
    "pi_heif>=0.8.0",
    "python-vlc",
    "pysdl2",
]

[project.scripts]
picframe = "picframe.start:main"

[tool.setuptools]
include-package-data = true
packages = ["picframe"]

[tool.setuptools.package-dir]
"picframe" = "src"
PYPROJECTEOF
            chown "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR/pyproject.toml"
            log "pyproject.toml generated OK."
        else
                        die "Picframe source not found at $INSTALL_DIR (pyproject.toml and src/ missing).
Run from repository checkout or set GITHUB_REPO/GITHUB_BRANCH and re-run installer."
        fi
    fi
    # Create stub README.md if missing (referenced in pyproject.toml)
    [ -f "$INSTALL_DIR/README.md" ] || echo '# picframe' > "$INSTALL_DIR/README.md"
    log "Source tree: $INSTALL_DIR"

    # Create user-data subdirectories (source tree already owns INSTALL_DIR)
    log "Creating user-data directories..."
    mkdir -p "$INSTALL_DIR/Pictures"
    mkdir -p "$INSTALL_DIR/picframe_logs"
    mkdir -p "$PICFRAME_HOME/mnt"
    chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR"
    chown "$PICFRAME_USER:$PICFRAME_GROUP" "$PICFRAME_HOME/mnt"

    # Create Python virtual environment
    log "Creating Python virtual environment at $VENV_DIR ..."
    su - "$PICFRAME_USER" -c "python3 -m venv '$VENV_DIR'" 2>&1 | tee -a "$LOG_FILE" \
        || die "Failed to create virtual environment."

    # Verify venv was created correctly
    verify_venv

    # Upgrade pip
    log "Upgrading pip..."
    su - "$PICFRAME_USER" -c "'$VENV_DIR/bin/pip' install --upgrade pip" 2>&1 | tee -a "$LOG_FILE"

    # Install picframe as editable package - PyPI dependencies go into venv,
    # picframe code stays in $INSTALL_DIR (no copy into site-packages)
    log "Installing picframe (editable) from $INSTALL_DIR ..."
    su - "$PICFRAME_USER" -c "'$VENV_DIR/bin/pip' install -e '$INSTALL_DIR'" 2>&1 | tee -a "$LOG_FILE" \
        || die "pip install -e failed.
Check $LOG_FILE for details. Common causes:
  - Missing system libraries (re-run from state 1 by deleting $STATE_FILE and setting it to 1)
  - Corrupt source tree under $INSTALL_DIR"

    # Verify picframe binary and version
    verify_picframe

    # Copy picframe data files from source tree into user-data directory
    log "Copying picframe data files from $INSTALL_DIR/src/ ..."
    mkdir -p "$INSTALL_DIR/picframe_data/html" \
             "$INSTALL_DIR/picframe_data/config" \
             "$INSTALL_DIR/picframe_data/data"
    cp -r "$INSTALL_DIR/src/html/."   "$INSTALL_DIR/picframe_data/html/"
    cp -r "$INSTALL_DIR/src/config/." "$INSTALL_DIR/picframe_data/config/"
    cp -r "$INSTALL_DIR/src/data/."   "$INSTALL_DIR/picframe_data/data/"
    log "Data files copied."

    # Initialize shares.json (network shares configuration for admin portal)
    if [ ! -f "$INSTALL_DIR/picframe_data/config/shares.json" ]; then
        echo '[]' > "$INSTALL_DIR/picframe_data/config/shares.json"
        chown "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR/picframe_data/config/shares.json"
        log "shares.json initialized as empty list."
    fi

    # Verify data files exist
    verify_data_files

    # Apply conservative runtime defaults for low-memory devices
    tune_low_memory_config

    # Fix all ownership
    chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR"

    reboot_to_state 3 "Picframe installed - rebooting before autostart setup"
fi

# =============================================================================
# STATE 3 - Configure autostart (labwc) and finish
# =============================================================================
if [ "$CURRENT_STATE" -eq 3 ]; then
    log ">>> STATE 3: Configuring autostart <<<"

    # ---- Create picframe start script (with auto-remount of network shares) ----
    log "Creating start script..."
    mkdir -p "$INSTALL_DIR"
    cat > "$INSTALL_DIR/start_picframe_service.sh" <<STARTSCRIPT
#!/bin/bash
# Picframe start script - called by labwc autostart
# Waits for Wayland socket, re-mounts configured network shares, then starts picframe.

LOG_DIR="$INSTALL_DIR/picframe_logs"
mkdir -p "$LOG_DIR"
LOG_FILE="\$LOG_DIR/picframe_\$(date +%Y%m%d_%H%M%S).log"

export HOME="$PICFRAME_HOME"
# Do NOT override XDG_RUNTIME_DIR - labwc sets it correctly
export WAYLAND_DISPLAY="\${WAYLAND_DISPLAY:-wayland-0}"

# Wait for Wayland socket to be ready (up to 30 s)
SOCKET_PATH="\${XDG_RUNTIME_DIR}/\${WAYLAND_DISPLAY}"
for i in $(seq 1 30); do
    [ -S "\$SOCKET_PATH" ] && break
    sleep 1
done

# Re-mount configured network shares (skips already-mounted ones)
SHARES_FILE="$INSTALL_DIR/picframe_data/config/shares.json"
if [ -f "\$SHARES_FILE" ]; then
    "$VENV_DIR/bin/python3" - "\$SHARES_FILE" >> "\$LOG_FILE" 2>&1 <<'PYEOF'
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
GENNOPIC="$INSTALL_DIR/src/gen_nopic.py"
if [ -f "$GENNOPIC" ]; then
    "$VENV_DIR/bin/python3" "$GENNOPIC" >> "\$LOG_FILE" 2>&1 || true
fi

# Activate venv and start picframe
source "$VENV_DIR/bin/activate"
CONFIG="$INSTALL_DIR/picframe_data/config/configuration.yaml"
if [ -f "$CONFIG" ]; then
    exec picframe "$CONFIG" >> "\$LOG_FILE" 2>&1
else
    exec picframe >> "\$LOG_FILE" 2>&1
fi
STARTSCRIPT

    chmod +x "$INSTALL_DIR/start_picframe_service.sh"
    chown "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR/start_picframe_service.sh"
    log "Start script created: $INSTALL_DIR/start_picframe_service.sh"

    # ---- Create systemd user service for picframe (enables Restart=on-failure) ----
    log "Creating systemd user service..."
    mkdir -p "$PICFRAME_HOME/.config/systemd/user/default.target.wants"
    cat > "$PICFRAME_HOME/.config/systemd/user/picframe.service" <<USERSVCEOF
[Unit]
Description=PicFrame digital photo frame
After=graphical-session.target

[Service]
Type=simple
ExecStart=$INSTALL_DIR/start_picframe_service.sh
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
USERSVCEOF
    # Create enable symlink manually (systemctl --user not available during install as root)
    ln -sf "$PICFRAME_HOME/.config/systemd/user/picframe.service" \
        "$PICFRAME_HOME/.config/systemd/user/default.target.wants/picframe.service"
    chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$PICFRAME_HOME/.config/systemd"
    log "Systemd user service created and enabled."

    # ---- Save original no_pictures image as base template for dynamic generation ----
    NOPIC_SRC="$INSTALL_DIR/picframe_data/data/no_pictures.jpg"
    NOPIC_BASE="$INSTALL_DIR/picframe_data/data/no_pictures_base.jpg"
    if [ -f "$NOPIC_SRC" ] && [ ! -f "$NOPIC_BASE" ]; then
        cp "$NOPIC_SRC" "$NOPIC_BASE"
        chown "$PICFRAME_USER:$PICFRAME_GROUP" "$NOPIC_BASE"
        log "no_pictures_base.jpg saved as template."
    fi

    # ---- gen_nopic.py is part of the source tree (src/gen_nopic.py) ----
    # No inline generation needed - the file is already at $INSTALL_DIR/src/gen_nopic.py
    # (provided by GitHub checkout or local source tree).
    [ -f "$INSTALL_DIR/src/gen_nopic.py" ] || die "src/gen_nopic.py not found in $INSTALL_DIR/src/.
Verify repository content and rerun installer (or set GITHUB_REPO/GITHUB_BRANCH)."
    chmod +x "$INSTALL_DIR/src/gen_nopic.py"
    log "gen_nopic.py found in src/ OK."

    # Pre-generate no_pictures.jpg immediately (IP may not be final, but better than blank)
    log "Pre-generating no_pictures.jpg with system info..."
    su - "$PICFRAME_USER" -c "'$VENV_DIR/bin/python3' '$INSTALL_DIR/src/gen_nopic.py'" 2>&1 | tee -a "$LOG_FILE" || \
        log "gen_nopic.py pre-generation failed (non-critical; will retry on first start)."

    # ---- Configure labwc autostart ----
    log "Configuring labwc autostart..."
    su - "$PICFRAME_USER" -c "mkdir -p '$PICFRAME_HOME/.config/labwc'"

    cat > "$PICFRAME_HOME/.config/labwc/autostart" <<'LABWCAUTO'
systemctl --user import-environment WAYLAND_DISPLAY XDG_RUNTIME_DIR DISPLAY DBUS_SESSION_BUS_ADDRESS
systemctl --user start picframe
LABWCAUTO
    chown "$PICFRAME_USER:$PICFRAME_GROUP" "$PICFRAME_HOME/.config/labwc/autostart"

    # labwc rc.xml – disable window decorations for full-screen kiosk
    # F12 opens foot terminal (emergency access: WiFi config via nmtui, debugging)
    cat > "$PICFRAME_HOME/.config/labwc/rc.xml" <<'RCXML'
<?xml version="1.0" encoding="UTF-8"?>
<labwc_config>
  <windowRules>
    <windowRule identifier="*" serverDecoration="no" skipTaskbar="yes" />
  </windowRules>
  <keyboard>
    <keybind key="F12">
      <action name="Execute">
        <command>foot</command>
      </action>
    </keybind>
  </keyboard>
</labwc_config>
RCXML
    chown "$PICFRAME_USER:$PICFRAME_GROUP" "$PICFRAME_HOME/.config/labwc/rc.xml"
    log "labwc configured."

    # ---- Launch labwc from .bash_profile on console login ----
    BASH_PROFILE="$PICFRAME_HOME/.bash_profile"
    if ! grep -q "labwc" "$BASH_PROFILE" 2>/dev/null; then
        cat >> "$BASH_PROFILE" <<'BPEOF'

# Auto-start labwc Wayland compositor on tty1 (added by picframe installer)
# To temporarily disable: touch ~/.no_labwc   To re-enable: rm ~/.no_labwc
if [ -z "$WAYLAND_DISPLAY" ] && [ -z "$DISPLAY" ] && [ "$(tty)" = "/dev/tty1" ] && [ ! -f "$HOME/.no_labwc" ]; then
    exec labwc
fi
BPEOF
        chown "$PICFRAME_USER:$PICFRAME_GROUP" "$BASH_PROFILE"
        log "labwc start added to $BASH_PROFILE"
    else
        log ".bash_profile already contains labwc entry."
    fi

    # Enable linger so XDG_RUNTIME_DIR is available even before user login
    loginctl enable-linger "$PICFRAME_USER" 2>/dev/null || log "WARNING: loginctl enable-linger failed (non-critical)."

    # Fix all ownership
    chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$INSTALL_DIR"
    chown -R "$PICFRAME_USER:$PICFRAME_GROUP" "$PICFRAME_HOME/.config"

    # ---- Remove install service and state file ----
    remove_resume_service
    rm -f "$STATE_FILE"

    log "============================================================"
    log " PICFRAME INSTALLATION COMPLETE!"
    log "============================================================"
    log " Source / Python code : $INSTALL_DIR/src/"
    log " Pictures folder      : $INSTALL_DIR/Pictures/"
    log " Config file     : $INSTALL_DIR/picframe_data/config/configuration.yaml"
    log " Log files       : $INSTALL_DIR/picframe_logs/"
    log " Samba share     : \\\\PHOTO-PI\\picframe"
    log "                   user: $PICFRAME_USER   password: $PICFRAME_SAMBA_PASSWORD"
    log " Start script    : $INSTALL_DIR/start_picframe_service.sh"
    log "============================================================"
    log " On next boot picframe will start automatically."
    log " If the Pictures folder is empty, no_pictures.jpg will show."
    log "============================================================"

    log "Rebooting in 5 seconds to start picframe..."
    sleep 5
    reboot
    exit 0
fi

die "Unknown state: $CURRENT_STATE - delete $STATE_FILE and re-run to start over."
