# PhotoFrame Installation README

Repository: https://github.com/NexArt-dot/Photo-Frame

This document is a quick reference for installing and operating PhotoFrame on Raspberry Pi.

## Recommended Installation Flow

```bash
ssh <USER>@photo-pi.local
sudo bash ~/install_photoframe.sh
```

The installer resumes automatically after each reboot until all states are complete.

The bootstrap flow is fully self-contained:

- the single downloaded script is enough to start
- it downloads the real internal autoinstaller automatically
- STATE 1 installs `git` and other prerequisites
- STATE 2 clones the repository automatically into `~/PhotoFrame/`

## Source Override (Optional)

```bash
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash ~/install_photoframe.sh
```

This is useful when validating changes from another branch or fork.

Optional explicit user and Samba password override:

```bash
sudo PHOTOFRAME_USER="<USER>" PHOTOFRAME_SAMBA_PASSWORD="<SMB_PASSWORD>" bash ~/install_photoframe.sh
```

## Installer States

| State | Description |
|---|---|
| 0 | OS update and upgrade |
| 1 | System dependencies, Samba, hostname, boot behavior |
| 2 | Python virtual environment and PhotoFrame installation |
| 3 | Autostart setup, systemd user service, final reboot |

## Installed Components

- Python virtual environment at /home/pi/PhotoFrame/venv_PhotoFrame
- Runtime data at /home/pi/PhotoFrame/PhotoFrame_data
- Logs at /home/pi/PhotoFrame/PhotoFrame_logs
- Systemd user service: PhotoFrame.service
- SMB share: \\PHOTO-PI\PhotoFrame

## Common Commands

```bash
# Service status
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user status PhotoFrame.service"

# Restart service
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart PhotoFrame.service"

# Follow runtime logs
tail -f /home/pi/PhotoFrame/PhotoFrame_logs/PhotoFrame_*.log

# Follow installer log
tail -f /home/pi/PhotoFrame_autoinstall.log
```

## Troubleshooting

### Installer interrupted or failed

Re-run the same command:

```bash
sudo bash /home/pi/PhotoFrame_autoinstall.sh
```

The script uses a state file and continues from the last successful stage.

### GitHub clone failed

- Verify internet connectivity on the Pi
- Verify repository URL and branch
- Retry clone manually before running the installer

### Service does not start

- Check service logs with journalctl:

```bash
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 journalctl --user -u PhotoFrame.service -n 100 --no-pager"
```

- Confirm that /home/pi/PhotoFrame/PhotoFrame_data/config/configuration.yaml exists.

## Additional References

- Detailed guide: INSTALL_GUIDE.md
- Dependency list: DEPENDENCIES.md
