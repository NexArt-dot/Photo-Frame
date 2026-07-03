# Picframe Installation Guide (Raspberry Pi OS Bookworm)

Repository: https://github.com/NexArt-dot/Photo-Frame

## Prerequisites

- Raspberry Pi 4 or 5
- Fresh Raspberry Pi OS Lite (Bookworm, 64-bit)
- SSH enabled in Raspberry Pi Imager
- User configured as pi (password pi) or your own user with sudo rights
- Network access from Pi to GitHub

## 1. Connect to the Pi

```bash
ssh pi@photo-pi.local
```

If mDNS is not available, use the IP address:

```bash
ssh pi@<PI_IP>
```

## 2. Clone the repository from GitHub

```bash
cd /home/pi
git clone https://github.com/NexArt-dot/Photo-Frame.git
```

For a specific branch:

```bash
cd /home/pi
git clone --branch <BRANCH_NAME> https://github.com/NexArt-dot/Photo-Frame.git
```

## 3. Run the autoinstaller

```bash
cd /home/pi/Photo-Frame/picframe
chmod +x picframe_autoinstall.sh
sudo bash picframe_autoinstall.sh
```

The installer is state-based and resumes automatically after reboot.

If the local source tree in /home/pi/picframe is missing or incomplete, STATE 2 automatically clones from GitHub.

## 3a. Override source repository or branch (optional)

```bash
cd /home/pi/Photo-Frame/picframe
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash picframe_autoinstall.sh
```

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
\\PHOTO-PI\picframe\Pictures
```

Credentials by default:

- Username: pi
- Password: pi

## 6. Configuration

Main configuration file:

```bash
nano /home/pi/picframe/picframe_data/config/configuration.yaml
```

Common settings:

```yaml
picture_dir: /home/pi/picframe/Pictures
video_enable_audio: true
```

## 7. Service and logs

```bash
# Check service status
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user status picframe.service"

# Restart service
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart picframe.service"

# Follow logs
tail -f /home/pi/picframe/picframe_logs/picframe_*.log

# Installer log
tail -f /home/pi/picframe_autoinstall.log
```

## 8. Post-install directory layout

```text
/home/pi/
├── picframe/
│   ├── Pictures/
│   ├── picframe_data/
│   │   ├── config/
│   │   ├── data/
│   │   └── html/
│   ├── picframe_logs/
│   ├── venv_picframe/
│   ├── start_picframe.sh
│   └── start_picframe_service.sh
└── picframe_autoinstall.log
```

## 9. Notes on 32-bit vs 64-bit

This guide targets 64-bit Raspberry Pi OS Lite.
32-bit systems can fail on modern Python wheels (for example pi_heif and some numpy builds), and memory headroom is lower.

Recommendation: use 64-bit Bookworm.
