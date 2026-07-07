# PhotoFrame Installation Guide (Raspberry Pi OS Bookworm)

Repository: https://github.com/NexArt-dot/Photo-Frame

## Prerequisites

- Raspberry Pi 4 or 5 recommended
- Raspberry Pi 3 supported with a reduced runtime profile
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

## 2. Download the single-file installer

Download the file `install_photoframe.sh` to the Pi.

## 3. Run the autoinstaller

```bash
sudo bash ~/install_photoframe.sh
```

The installer is state-based and resumes automatically after reboot.

The installer bootstraps itself:

- it downloads the current internal autoinstaller into the user's home directory
- STATE 1 installs `git`, `curl`, `wget` and the rest of the system prerequisites
- STATE 2 clones the PhotoFrame repository automatically into `~/PhotoFrame/` if the local source tree is missing or incomplete

## 3a. Override source repository or branch (optional)

```bash
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash ~/install_photoframe.sh
```

## 3b. Explicit user override (optional)

If the installer is launched by root directly (without sudo context), set the target account explicitly:

```bash
sudo PHOTOFRAME_USER="<USER>" bash ~/install_photoframe.sh
```

You can also set Samba password explicitly:

```bash
sudo PHOTOFRAME_USER="<USER>" PHOTOFRAME_SAMBA_PASSWORD="<SMB_PASSWORD>" bash ~/install_photoframe.sh
```

Default behavior:

- PHOTOFRAME_USER defaults to SUDO_USER
- PHOTOFRAME_SAMBA_PASSWORD defaults to PHOTOFRAME_USER

Use this mode for testing custom forks or non-default branches.

## 3c. Optional local repository workflow

If you already have a local checkout on the Pi, the same script still works from there:

```bash
cd ~/Photo-Frame/PhotoFrame
sudo bash PhotoFrame_autoinstall.sh
```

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
32-bit systems are not supported by the autoinstaller. The installer stops immediately on 32-bit Raspberry Pi OS.

Reason: modern Python wheels (for example pi_heif and some numpy builds) are less reliable on 32-bit systems, and memory headroom is lower.

Recommendation: use 64-bit Bookworm.

## 10. Hardware Profiles Applied by the Installer

The autoinstaller detects the Raspberry Pi model during startup and applies a runtime profile automatically:

- Pi 3 / Zero 2 class devices: reduced profile with lower FPS, disabled clock overlay, disabled auto-matting, muted video, and longer slide timing.
- Pi 4 / Pi 5: full-feature profile with standard timings and overlays enabled.
- Unknown models: conservative generic profile.

Important:

- This is still one installer and one package set.
- Pi 3 uses a safer configuration profile, not a separate build.
- On Pi 3, video playback and HEIF/HEIC support remain best-effort and may still be too heavy for some media libraries.
