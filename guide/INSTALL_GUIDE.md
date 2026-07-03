# PhotoFrame Installation Guide (Raspberry Pi OS Bookworm)

Repository: https://github.com/NexArt-dot/Photo-Frame

## Prerequisites

- Raspberry Pi 4 or 5
- Fresh Raspberry Pi OS Lite (Bookworm, 64-bit)
- SSH enabled in Raspberry Pi Imager
- A login user with sudo rights (pi or custom username)
- Network access from Pi to GitHub

## 1. Connect to the Pi

```bash
ssh <USER>@photo-pi.local
```

If mDNS is not available, use the IP address:

```bash
ssh <USER>@<PI_IP>
```

## 2. Clone the repository from GitHub

```bash
cd ~
git clone https://github.com/NexArt-dot/Photo-Frame.git
```

For a specific branch:

```bash
cd ~
git clone --branch <BRANCH_NAME> https://github.com/NexArt-dot/Photo-Frame.git
```

## 3. Run the autoinstaller

```bash
cd ~/Photo-Frame/PhotoFrame
chmod +x PhotoFrame_autoinstall.sh
sudo bash PhotoFrame_autoinstall.sh
```

The installer is state-based and resumes automatically after reboot.

If the local source tree in your home directory is missing or incomplete, STATE 2 automatically clones from GitHub.

## 3a. Override source repository or branch (optional)

```bash
cd ~/Photo-Frame/PhotoFrame
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash PhotoFrame_autoinstall.sh
```

## 3b. Explicit user override (optional)

If the installer is launched by root directly (without sudo context), set the target account explicitly:

```bash
cd ~/Photo-Frame/PhotoFrame
sudo PHOTOFRAME_USER="<USER>" bash PhotoFrame_autoinstall.sh
```

You can also set Samba password explicitly:

```bash
sudo PHOTOFRAME_USER="<USER>" PHOTOFRAME_SAMBA_PASSWORD="<SMB_PASSWORD>" bash PhotoFrame_autoinstall.sh
```

Default behavior:

- PHOTOFRAME_USER defaults to SUDO_USER
- PHOTOFRAME_SAMBA_PASSWORD defaults to PHOTOFRAME_USER

Use this mode for testing custom forks or non-default branches.

## 4. What the installer does

| State | Action | Reboot |
|---|---|---|
| 0 | OS update and upgrade | Yes |
| 1 | System packages, Samba, hostname, boot mode | Yes |
| 2 | Python venv, pip editable install, data initialization | Yes |
| 3 | Autostart setup (labwc + systemd user service), finalization | Yes |

## 5. Add photos

Use SMB from Windows Explorer:

```text
\\PHOTO-PI\PhotoFrame\Pictures
```

Credentials by default:

- Username: pi
- Password: pi

## 6. Configuration

Main configuration file:

```bash
nano /home/pi/PhotoFrame/PhotoFrame_data/config/configuration.yaml
```

Common settings:

```yaml
picture_dir: /home/pi/PhotoFrame/Pictures
video_enable_audio: true
```

## 7. Service and logs

```bash
# Check service status
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user status PhotoFrame.service"

# Restart service
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart PhotoFrame.service"

# Follow logs
tail -f /home/pi/PhotoFrame/PhotoFrame_logs/PhotoFrame_*.log

# Installer log
tail -f /home/pi/PhotoFrame_autoinstall.log
```

## 8. Post-install directory layout

```text
/home/pi/
├── PhotoFrame/
│   ├── Pictures/
│   ├── PhotoFrame_data/
│   │   ├── config/
│   │   ├── data/
│   │   └── html/
│   ├── PhotoFrame_logs/
│   ├── venv_PhotoFrame/
│   ├── start_PhotoFrame.sh
│   └── start_PhotoFrame_service.sh
└── PhotoFrame_autoinstall.log
```

## 9. Notes on 32-bit vs 64-bit

This guide targets 64-bit Raspberry Pi OS Lite.
32-bit systems can fail on modern Python wheels (for example pi_heif and some numpy builds), and memory headroom is lower.

Recommendation: use 64-bit Bookworm.
