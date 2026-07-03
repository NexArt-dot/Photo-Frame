# PhotoFrame powered by pi3d

Repository: https://github.com/NexArt-dot/Photo-Frame

## What Is PhotoFrame?

PhotoFrame is a Raspberry Pi digital photo frame application with a pi3d-based viewer, local media cache, video playback, and an HTTP admin/API interface.

## Current Functionality

### Slideshow and Viewer

- Image slideshow with fade transitions and configurable delay
- Portrait pairing mode
- Optional Ken Burns effect
- Optional blur edges and fit behavior
- Mat rendering with multiple mat styles and color controls
- Clock overlay and configurable text overlay fields

### Metadata and Filtering

- EXIF/IPTC metadata extraction from images
- Optional reverse geolocation for photo location display
- Filters by date range, tags, location, and subdirectory
- Sort and shuffle behavior configurable in model config

### Video

- Video playback in slideshow using VLC/SDL-based streamer
- Video watchdog and end-of-playback handling in viewer loop
- Optional audio toggle for video playback
- Video metadata extraction using ffprobe

Supported video extensions:

- .mp4, .mkv, .flv, .mov, .avi, .webm, .hevc, .wmv, .m4v, .3gp, .asf

Supported image extensions:

- .jpg, .jpeg, .png, .heif, .heic

### HTTP Admin and API

- Built-in HTTP server with optional HTTPS
- Admin page and JSON API endpoints under /api/
- Runtime control: pause, next, previous, delete, text visibility, display on/off
- Config read/write through API (YAML-backed)
- Upload/list/delete media through API
- Network management API for Wi-Fi and related system actions
- Share management API for SMB/NFS mounts and folder selection
- Schedule API for weekday/weekend display on/off windows

### Network Shares and Scheduling

- SMB/NFS share definitions persisted in shares.json
- Mount/unmount, browse, and symlink integration for remote folders
- Automatic follow_links enablement for share-backed content
- Daily schedule manager with separate weekday/weekend slots

### Startup and Runtime

- CLI entrypoint via PhotoFrame command
- Initialize mode to create PhotoFrame_data structure
- Version/dependency check mode
- Rotating runtime logs in ~/PhotoFrame/PhotoFrame_logs
- Dynamic no_pictures image generation with hostname/IP/system info

## Notes

- Primary remote control path is the HTTP admin/API interface.

## Installation

Use the autoinstaller in this repository:

```bash
cd ~
git clone https://github.com/NexArt-dot/Photo-Frame.git
cd ~/Photo-Frame/PhotoFrame
chmod +x PhotoFrame_autoinstall.sh
sudo bash PhotoFrame_autoinstall.sh
```

The installer is GitHub-first and can auto-clone source in STATE 2 if the local source tree is incomplete.

Optional source override:

```bash
sudo GITHUB_REPO="https://github.com/NexArt-dot/Photo-Frame.git" \
	GITHUB_BRANCH="main" \
	bash PhotoFrame_autoinstall.sh
```

Optional explicit user override:

```bash
sudo PHOTOFRAME_USER="<USER>" PHOTOFRAME_SAMBA_PASSWORD="<SMB_PASSWORD>" bash PhotoFrame_autoinstall.sh
```

After install, main runtime configuration is typically in:

- ~/PhotoFrame/PhotoFrame_data/config/configuration.yaml

## Documentation

- Installation guide: guide/INSTALL_GUIDE.md
- Installation quick README: guide/README_installation.md
- Dependency reference: guide/DEPENDENCIES.md

## License

MIT

## Acknowledgements

Thanks to the broader Pi3D and digital photo frame community for inspiration and contributions.
