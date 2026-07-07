# PhotoFrame Dependencies

Repository: https://github.com/NexArt-dot/Photo-Frame

This file summarizes system and Python dependencies used by the current installer and package metadata.

## System Packages (apt)

### Core tools

- git
- curl
- wget
- python3-venv
- python3-dev
- python3-pip
- expect

### Image and graphics libraries

- libfreetype6-dev
- libjpeg-dev
- libpng-dev
- libwebp-dev
- libopenjp2-7-dev
- zlib1g-dev
- libtiff5-dev
- libsdl2-dev

### Video and audio

- vlc
- vlc-bin
- vlc-plugin-base
- ffmpeg
- alsa-utils
- libasound2-dev

### Wayland desktop runtime

- xwayland
- labwc
- wlr-randr
- foot

### Networking and sharing

- network-manager
- cifs-utils
- nfs-common
- avahi-daemon
- samba
- samba-common-bin

## Python Packages (pip)

Defined in PhotoFrame/pyproject.toml:

- Pillow>=10.2.0
- defusedxml
- pi3d>=2.54
- PyYAML
- IPTCInfo3
- numpy
- ninepatch>=0.2.0
- pi_heif>=0.8.0
- python-vlc
- pysdl2

## Runtime Utilities

- systemctl (systemd user service control)
- mount/umount (network share remounts)
- vcgencmd and wlr-randr (display-related tooling, when available)

## Compatibility

- Raspberry Pi 4 and 5 recommended
- Raspberry Pi 3 supported with a reduced runtime profile applied by the installer
- Raspberry Pi OS Bookworm (64-bit) recommended
- Python 3.11+ recommended on Bookworm

## Known Notes

### 32-bit OS limitations

32-bit Raspberry Pi OS is not supported by the autoinstaller.
Some Python wheels are less reliable on 32-bit systems (for example pi_heif and some numpy builds), and memory headroom is lower.

### Build fallback for Pillow

If wheel installation fails, install build tools:

```bash
sudo apt-get install -y build-essential
```

### Audio troubleshooting

Verify audio devices and sinks:

```bash
aplay -l
pactl list sinks short
```

Enable or disable video audio in configuration.yaml:

```yaml
video_enable_audio: true
```
