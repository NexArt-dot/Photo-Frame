# Picframe Installation README

Repository: https://github.com/NexArt-dot/Photo-Frame

This document is a quick reference for installing and operating Picframe on Raspberry Pi.

## Recommended Installation Flow

```bash
ssh <USER>@photo-pi.local
cd ~
git clone https://github.com/NexArt-dot/Photo-Frame.git
cd ~/Photo-Frame/picframe
chmod +x picframe_autoinstall.sh
sudo bash picframe_autoinstall.sh
```

The installer resumes automatically after each reboot until all states are complete.

In STATE 2, if the target home/picframe directory does not contain a valid source tree, the installer clones from GitHub automatically.

## Source Override (Optional)

```bash
cd ~/Photo-Frame/picframe
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash picframe_autoinstall.sh
```

This is useful when validating changes from another branch or fork.

Optional explicit user and Samba password override:

```bash
sudo PICFRAME_USER="<USER>" PICFRAME_SAMBA_PASSWORD="<SMB_PASSWORD>" bash picframe_autoinstall.sh
```

## Installer States

| State | Description |
|---|---|
| 0 | OS update and upgrade |
| 1 | System dependencies, Samba, hostname, boot behavior |
| 2 | Python virtual environment and Picframe installation |
| 3 | Autostart setup, systemd user service, final reboot |

## Installed Components

- Python virtual environment at /home/pi/picframe/venv_picframe
- Runtime data at /home/pi/picframe/picframe_data
- Logs at /home/pi/picframe/picframe_logs
- Systemd user service: picframe.service
- SMB share: \\PHOTO-PI\picframe

## Common Commands

```bash
# Service status
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user status picframe.service"

# Restart service
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart picframe.service"

# Follow runtime logs
tail -f /home/pi/picframe/picframe_logs/picframe_*.log

# Follow installer log
tail -f /home/pi/picframe_autoinstall.log
```

## Troubleshooting

### Installer interrupted or failed

Re-run the same command:

```bash
cd /home/pi/Photo-Frame/picframe
sudo bash picframe_autoinstall.sh
```

The script uses a state file and continues from the last successful stage.

### GitHub clone failed

- Verify internet connectivity on the Pi
- Verify repository URL and branch
- Retry clone manually before running the installer

### Service does not start

- Check service logs with journalctl:

```bash
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 journalctl --user -u picframe.service -n 100 --no-pager"
```

- Confirm that /home/pi/picframe/picframe_data/config/configuration.yaml exists.

## Additional References

- Detailed guide: INSTALL_GUIDE.md
- Dependency list: DEPENDENCIES.md
