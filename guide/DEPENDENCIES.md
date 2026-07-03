# Picframe Dependencies - Version 2025.9.10

## 📋 Systémové balíčky (apt)

### Základní vývojové nástroje
- `git` - verzování a stahování zdrojových kódů
- `python3-dev` - Python development headers pro C extensions
- `python3-venv` - Python virtual environments
- `python3-pip` - Python package installer

### Grafické a multimedia knihovny
- `libsdl2-dev` - Simple DirectMedia Layer pro grafiku
- `xwayland` - X11 podpora pro Wayland
- `labwc` - lightweight Wayland compositor
- `wlr-randr` - display management pro Wayland
- `vlc` - multimedia framework

### Audio podpora
- `alsa-utils` - ALSA audio system utilities
- `pulseaudio` - PulseAudio audio server
- `pulseaudio-utils` - PulseAudio management tools

### Obrazové zpracování knihovny (pro Pillow)
- `libfreetype6-dev` - font rendering
- `libjpeg-dev` - JPEG image support
- `libpng-dev` - PNG image support
- `libtiff5-dev` - TIFF image support
- `libwebp-dev` - WebP image support
- `libopenjp2-7-dev` - JPEG2000 support
- `zlib1g-dev` - compression library

## 🐍 Python balíčky (pip)

### Základní závislosti
- `Pillow>=10.2.0` - Python Imaging Library
- `numpy` - numerical computing
- `PyYAML` - YAML parser pro konfiguraci
- `pi3d>=2.54` - 3D graphics library
- `defusedxml` - bezpečné XML parsing

### Metadata a formáty
- `IPTCInfo3` - IPTC metadata extractor
- `pi_heif>=0.8.0` - HEIF/HEIC image support (Apple formáty)
- `ninepatch>=0.2.0` - 9-patch image support pro mat effects

### Multimedia
- `python-vlc` - VLC Python bindings pro video

### Síťové (volitelné, pokud chcete MQTT)
- `paho-mqtt>=2.1.0` - MQTT client library

## 🔧 Systémové nástroje používané za běhu

### Display management
- `vcgencmd` - Raspberry Pi display power control
- `xset` - X11 display settings
- `wlr-randr` - Wayland display settings

### System integration
- `systemctl` - systemd service management
- `subprocess` - Python system calls

## 📊 Kompatibilita

### Raspberry Pi
- ✅ Raspberry Pi 2, 3, 4, 5
- ✅ Raspberry Pi OS Bookworm
- ✅ Wayland display server
- ✅ Legacy X11 support

### Python verze
- ✅ Python 3.7+
- ✅ Python 3.11 (doporučeno)
- ✅ Python 3.12

## 🚨 Známé problémy

### Pillow compilation
Některé Pillow závislosti mohou vyžadovat další dev balíčky:
```bash
sudo apt-get install build-essential
```

### Pi3D na novějších systémech
Pi3D může vyžadovat specifické OpenGL nastavení:
```bash
export LIBGL_ALWAYS_SOFTWARE=1  # software rendering
```

### Audio konfigurace pro video přehrávání
Picframe 2025.9.10 podporuje audio u video souborů:
```bash
# Ověření audio zařízení
aplay -l
pactl list sinks short

# Konfigurace v /home/pi/picframe_data/config/configuration.yaml:
video_enable_audio: true  # zapnout audio u videí
```

## 💡 Optimalizace pro Raspberry Pi 4

### GPU memory split
```bash
sudo raspi-config
# Advanced Options > Memory Split > 128
```

### Audio group membership
Uživatel musí být ve skupině audio pro správnou funkcionalitu:
```bash
sudo usermod -a -G audio pi
```

### GPU acceleration
```bash
# V /boot/config.txt
dtoverlay=vc4-kms-v3d
gpu_mem=128
```
