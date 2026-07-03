# PictureFrame Powered by pi3d

Repository: https://github.com/NexArt-dot/Photo-Frame

## What Is PictureFrame?

PictureFrame is a Raspberry Pi digital photo frame viewer with local rendering, metadata overlays, filtering, and remote control interfaces.

## Highlights

- Smooth image transitions and mat effects
- Photo metadata overlays (title, location, date)
- Portrait pairing and slideshow controls
- Keyboard, mouse, and touch support
- Filtering by tags, location, directory, and date
- HTTP and MQTT-capable control interfaces

## Installation

Use the autoinstaller in this repository:

```bash
cd ~
git clone https://github.com/NexArt-dot/Photo-Frame.git
cd ~/Photo-Frame/picframe
chmod +x picframe_autoinstall.sh
sudo bash picframe_autoinstall.sh
```

The installer is GitHub-first and can auto-clone source in STATE 2 if the local source tree is incomplete.

Optional source override:

```bash
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash picframe_autoinstall.sh
```

Optional explicit user override:

```bash
sudo PICFRAME_USER="<USER>" PICFRAME_SAMBA_PASSWORD="<SMB_PASSWORD>" bash picframe_autoinstall.sh
```

## Documentation

- Installation guide: guide/INSTALL_GUIDE.md
- Installation quick README: guide/README_installation.md
- Dependency reference: guide/DEPENDENCIES.md

## License

MIT

## Acknowledgements

Thanks to the broader Pi3D and digital photo frame community for inspiration and contributions.
