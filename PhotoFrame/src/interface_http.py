#!/usr/bin/env python
# -*- coding: utf-8 -*-
from typing import Optional
import time
import os
import sys
import logging
import json
import threading
import base64
import io
import subprocess
import tempfile
import shutil
import re
import yaml
from datetime import datetime
from PIL import Image

try:
    from http.server import BaseHTTPRequestHandler, HTTPServer  # py3
    import urllib.parse as urlparse
except ImportError:
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer  # py2
    import urlparse

try:
    from pi_heif import register_heif_opener
except ImportError:
    register_heif_opener = None

EXTENSIONS = [".jpg", ".jpeg", ".png"]
EXTENSION_TO_MIMETYPE = {
    # Videos
    '.mp4': 'video/mp4',
    '.mkv': 'video/x-matroska',
    '.flv': 'video/x-flv',
    '.mov': 'video/quicktime',
    '.avi': 'video/x-msvideo',
    '.webm': 'video/webm',
    '.hevc': 'video/mp4',  # HEVC usually wrapped in MP4 container

    # Images
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png'
}
if register_heif_opener is not None:
    EXTENSIONS += [".heif", ".heic"]
    EXTENSION_TO_MIMETYPE.update({
        '.heif': 'image/heif',
        '.heic': 'image/heic'
    })

_UPLOAD_EXTS = frozenset({
    '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff', '.heic', '.heif',
    '.mp4', '.mkv', '.flv', '.mov', '.avi', '.webm', '.hevc', '.m4v', '.3gp', '.wmv',
})
_UPLOAD_MAX_BYTES = 500 * 1024 * 1024  # 500 MB per file


class ScheduleManager:
    """Manages daily on/off schedule for the display."""

    def __init__(self, schedule_file, controller):
        self._file = schedule_file
        self._controller = controller
        self._logger = logging.getLogger('interface_http.ScheduleManager')
        self._schedule = self._load()
        self._last_state = None
        t = threading.Thread(target=self._run, daemon=True)
        t.start()
        self._apply_current()

    def _load(self):
        try:
            with open(self._file) as f:
                d = json.load(f)
            # Migrate old flat format (on_time/off_time) to weekday/weekend
            if 'on_time' in d and 'weekday' not in d:
                slot = {'enabled': True, 'on_time': d['on_time'], 'off_time': d['off_time']}
                d = {'enabled': d.get('enabled', False),
                     'weekday': dict(slot), 'weekend': dict(slot)}
            # Migrate slots missing 'enabled' field
            for k in ('weekday', 'weekend'):
                if k in d and 'enabled' not in d[k]:
                    d[k]['enabled'] = True
            return d
        except Exception:
            return {'enabled': False,
                    'weekday': {'enabled': False, 'on_time': '07:00', 'off_time': '22:00'},
                    'weekend': {'enabled': False, 'on_time': '08:00', 'off_time': '23:00'}}

    def save(self, data):
        self._schedule = data
        try:
            with open(self._file, 'w') as f:
                json.dump(data, f, indent=2)
            self._last_state = None  # force re-evaluation
            self._apply_current()
        except Exception as e:
            self._logger.warning('Could not save schedule: %s', e)

    def get(self):
        return dict(self._schedule)

    def _should_be_on(self, now_hm, is_weekend):
        slot = self._schedule.get('weekend' if is_weekend else 'weekday',
                                  self._schedule)  # fallback for old flat format
        if not slot.get('enabled', True):
            return False
        on_t = slot.get('on_time', '07:00')
        off_t = slot.get('off_time', '22:00')
        if on_t == off_t:
            return True
        if on_t < off_t:
            return on_t <= now_hm < off_t
        else:  # overnight span
            return now_hm >= on_t or now_hm < off_t

    def _apply_current(self):
        if not self._schedule.get('enabled'):
            return
        now_dt = datetime.now()
        now_hm = now_dt.strftime('%H:%M')
        is_weekend = now_dt.weekday() >= 5
        should_on = self._should_be_on(now_hm, is_weekend)
        try:
            self._controller.display_is_on = should_on
            self._last_state = should_on
            self._logger.info('Schedule applied: display %s (now=%s, %s)', 'ON' if should_on else 'OFF', now_hm, 'weekend' if is_weekend else 'weekday')
        except Exception as e:
            self._logger.warning('Schedule apply error: %s', e)

    def _run(self):
        while True:
            time.sleep(30)
            if not self._schedule.get('enabled'):
                self._last_state = None
                continue
            now_dt = datetime.now()
            now_hm = now_dt.strftime('%H:%M')
            is_weekend = now_dt.weekday() >= 5
            should_on = self._should_be_on(now_hm, is_weekend)
            if should_on != self._last_state:
                self._logger.info('Schedule: turning display %s at %s (%s)', 'ON' if should_on else 'OFF', now_hm, 'weekend' if is_weekend else 'weekday')
                try:
                    self._controller.display_is_on = should_on
                    self._last_state = should_on
                except Exception as e:
                    self._logger.warning('Schedule transition error: %s', e)


class ShareManager:
    """Manages persistent network share configurations and mount/unmount operations."""

    ALLOWED_SHARE_TYPES = ('smb', 'nfs')

    _IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.heif', '.heic', '.gif', '.bmp', '.tiff', '.webp'}
    _VIDEO_EXTS = {'.mp4', '.mkv', '.flv', '.mov', '.avi', '.webm', '.hevc', '.wmv', '.m4v', '.3gp'}

    def __init__(self, shares_file, pic_dir='', config_file=''):
        self._shares_file = shares_file
        self._pic_dir = os.path.expanduser(pic_dir) if pic_dir else ''
        self._config_file = config_file
        self._logger = logging.getLogger("interface_http.ShareManager")
        os.makedirs(os.path.dirname(shares_file), exist_ok=True)

    def _load(self):
        if os.path.exists(self._shares_file):
            with open(self._shares_file, 'r') as f:
                return json.load(f)
        return []

    def _save(self, shares):
        with open(self._shares_file, 'w') as f:
            json.dump(shares, f, indent=2)

    def _get_mounted_paths(self):
        try:
            result = subprocess.run(['mount'], capture_output=True, text=True, timeout=5)
            paths = set()
            for line in result.stdout.splitlines():
                parts = line.split(' on ')
                if len(parts) >= 2:
                    mp = parts[1].split(' type')[0].strip()
                    paths.add(os.path.normpath(mp))
            return paths
        except Exception:
            return set()

    def list_shares(self):
        shares = self._load()
        mounted = self._get_mounted_paths()
        result = []
        for s in shares:
            entry = {k: v for k, v in s.items() if k != 'password'}
            entry['has_password'] = bool(s.get('password'))
            entry['mounted'] = os.path.normpath(s['mountpoint']) in mounted
            entry.setdefault('selected_folders', [])
            result.append(entry)
        return result

    def add_share(self, share_id, share_type, host, share_path, mountpoint='', username='', password='', options=''):
        if not share_id or not all(c.isalnum() or c in '-_' for c in share_id):
            return False, "Share ID must be alphanumeric (hyphens and underscores allowed)"
        if share_type not in self.ALLOWED_SHARE_TYPES:
            return False, "Share type must be 'smb' or 'nfs'"
        if not host or not share_path:
            return False, "host and share are required"
        if not mountpoint:
            mountpoint = os.path.expanduser('~/mnt/{}'.format(share_id))
        shares = self._load()
        if any(s['id'] == share_id for s in shares):
            return False, "Share with this ID already exists"
        share = {
            'id': share_id,
            'type': share_type,
            'host': host,
            'share': share_path,
            'mountpoint': mountpoint,
            'username': username,
            'password': password,
            'options': options,
            'selected_folders': [],
        }
        self._logger.info('Adding share %s (%s %s:%s -> %s)', share_id, share_type, host, share_path, mountpoint)
        ok, msg = self._do_mount(share)
        self._logger.info('Add share %s: %s - %s', share_id, 'OK' if ok else 'FAIL', msg)
        shares.append(share)
        self._save(shares)
        return ok, msg

    def remove_share(self, share_id):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, "Share not found"
        self._logger.info('Removing share %s', share_id)
        # Remove symlinks for this share
        self._remove_symlinks(share_id, share.get('selected_folders', []))
        link_dir = self._symlink_dir(share_id)
        try:
            if os.path.isdir(link_dir) and not os.listdir(link_dir):
                os.rmdir(link_dir)
        except Exception:
            pass
        ok, msg = self._do_unmount(share)
        try:
            if os.path.isdir(share['mountpoint']) and not os.listdir(share['mountpoint']):
                os.rmdir(share['mountpoint'])
        except Exception:
            pass
        shares = [s for s in shares if s['id'] != share_id]
        self._save(shares)
        result_msg = "Share removed" + ('' if ok else f" (unmount warning: {msg})")
        self._logger.info('Remove share %s: %s', share_id, result_msg)
        return True, result_msg

    def browse(self, share_id, path=''):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, 'Share not found', []
        mountpoint = os.path.normpath(share['mountpoint'])
        if not os.path.ismount(mountpoint):
            return False, 'Share is not mounted', []
        if path:
            full = os.path.normpath(os.path.join(mountpoint, path))
            if not full.startswith(mountpoint + os.sep) and full != mountpoint:
                return False, 'Invalid path', []
        else:
            full = mountpoint
        if not os.path.isdir(full):
            return False, 'Path not found', []
        try:
            entries = []
            # At root level: add special entry for files directly in the share root
            if not path:
                root_photos, root_videos = 0, 0
                try:
                    for item in os.listdir(full):
                        if item.startswith('.'):
                            continue
                        if os.path.isfile(os.path.join(full, item)):
                            ext = os.path.splitext(item)[1].lower()
                            if ext in self._IMAGE_EXTS:
                                root_photos += 1
                            elif ext in self._VIDEO_EXTS:
                                root_videos += 1
                except PermissionError:
                    pass
                if root_photos or root_videos:
                    entries.append({'name': '¦ Koren sdíení (soubory prímo v koren)', 'path': '.',
                                    'has_children': False, 'photos': root_photos,
                                    'videos': root_videos, 'is_root': True})
            for name in sorted(os.listdir(full)):
                if name.startswith('.'):
                    continue
                child = os.path.join(full, name)
                if not os.path.isdir(child):
                    continue
                rel = os.path.relpath(child, mountpoint)
                try:
                    has_children = any(
                        os.path.isdir(os.path.join(child, x))
                        for x in os.listdir(child) if not x.startswith('.')
                    )
                except PermissionError:
                    has_children = False
                # Count photos and videos (direct children only)
                photos, videos = 0, 0
                try:
                    for item in os.listdir(child):
                        ext = os.path.splitext(item)[1].lower()
                        if ext in self._IMAGE_EXTS:
                            photos += 1
                        elif ext in self._VIDEO_EXTS:
                            videos += 1
                except PermissionError:
                    pass
                entries.append({'name': name, 'path': rel, 'has_children': has_children,
                                'photos': photos, 'videos': videos})
            return True, 'ok', entries
        except PermissionError as e:
            return False, str(e), []

    def save_folders(self, share_id, folders):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, 'Share not found'
        if not self._pic_dir:
            return False, 'pic_dir not configured'
        mountpoint = os.path.normpath(share['mountpoint'])
        old_folders = set(share.get('selected_folders', []))
        new_folders = set(folders)
        # Remove symlinks for deselected folders
        self._remove_symlinks(share_id, old_folders - new_folders)
        # Create symlinks for newly selected folders
        link_dir = self._symlink_dir(share_id)
        os.makedirs(link_dir, exist_ok=True)
        for rel in sorted(new_folders - old_folders):
            if rel == '.':
                src = mountpoint  # root of the share
            else:
                src = os.path.normpath(os.path.join(mountpoint, rel))
                if not src.startswith(mountpoint + os.sep):
                    continue  # security check
            link = self._symlink_path(share_id, rel)
            if not os.path.exists(link) and not os.path.islink(link):
                try:
                    os.symlink(src, link)
                except Exception as e:
                    self._logger.warning('symlink error %s: %s', link, e)
        share['selected_folders'] = sorted(new_folders)
        self._save(shares)
        if new_folders:
            self._ensure_follow_links()
        return True, f'Uloženo {len(new_folders)} složek'

    def _ensure_follow_links(self):
        """Set follow_links: True in config YAML so PhotoFrame follows symlinks to share folders."""
        if not self._config_file or not os.path.exists(self._config_file):
            return
        try:
            with open(self._config_file, 'r') as f:
                cfg = yaml.safe_load(f)
            if cfg.get('model', {}).get('follow_links', False):
                return  # already enabled
            cfg.setdefault('model', {})['follow_links'] = True
            new_yaml = yaml.dump(cfg, allow_unicode=True, default_flow_style=False, sort_keys=False)
            dir_ = os.path.dirname(self._config_file)
            fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.yaml.tmp')
            with os.fdopen(fd, 'w') as f:
                f.write(new_yaml)
            shutil.move(tmp, self._config_file)
            self._logger.info('Enabled follow_links in config for share symlinks')
        except Exception as e:
            self._logger.warning('Could not update follow_links: %s', e)

    def _symlink_dir(self, share_id):
        if not self._pic_dir:
            return ''
        return os.path.join(self._pic_dir, share_id)

    def _symlink_path(self, share_id, rel_path):
        safe = '__root__' if rel_path == '.' else rel_path.replace(os.sep, '__').replace('/', '__')
        return os.path.join(self._symlink_dir(share_id), safe)

    def _remove_symlinks(self, share_id, folders):
        for rel in folders:
            link = self._symlink_path(share_id, rel)
            if os.path.islink(link):
                try:
                    os.unlink(link)
                except Exception:
                    pass

    def mount_share(self, share_id):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, "Share not found"
        return self._do_mount(share)

    def unmount_share(self, share_id):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, "Share not found"
        return self._do_unmount(share)

    def _do_mount(self, share):
        mountpoint = share['mountpoint']
        os.makedirs(mountpoint, exist_ok=True)
        self._logger.info('Mounting %s %s:%s -> %s', share['type'].upper(), share['host'], share['share'], mountpoint)
        if share['type'] == 'smb':
            ok, msg = self._mount_smb(share, mountpoint)
        elif share['type'] == 'nfs':
            ok, msg = self._mount_nfs(share, mountpoint)
        else:
            return False, "Unknown share type"
        if ok:
            self._logger.info('Mount OK: %s', mountpoint)
        else:
            self._logger.warning('Mount FAIL: %s – %s', mountpoint, msg)
        return ok, msg

    def _mount_smb(self, share, mountpoint):
        device = '//{}/{}'.format(share['host'], share['share'])
        opts_parts = ['uid={}'.format(os.getuid()), 'gid={}'.format(os.getgid())]
        cred_file = None
        try:
            if share.get('username') or share.get('password'):
                cred_content = ''
                if share.get('username'):
                    cred_content += 'username={}\n'.format(share['username'])
                if share.get('password'):
                    cred_content += 'password={}\n'.format(share['password'])
                fd, cred_file = tempfile.mkstemp(suffix='.cred')
                with os.fdopen(fd, 'w') as f:
                    f.write(cred_content)
                os.chmod(cred_file, 0o600)
                opts_parts.append('credentials={}'.format(cred_file))
            if share.get('options'):
                opts_parts.append(share['options'])
            cmd = ['sudo', 'mount', '-t', 'cifs', device, mountpoint, '-o', ','.join(opts_parts)]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return True, "Mounted successfully"
            return False, (result.stderr or result.stdout).strip()
        except subprocess.TimeoutExpired:
            return False, "Mount timed out"
        except Exception as e:
            return False, str(e)
        finally:
            if cred_file and os.path.exists(cred_file):
                os.unlink(cred_file)

    def _mount_nfs(self, share, mountpoint):
        device = '{}:{}'.format(share['host'], share['share'])
        opts = share.get('options', '') or ''
        # Kernel 6.x + nfs-utils 2.8.x: without explicit nfsvers the mount helper
        # fails to pass the remote address to the kernel (fsconfig bug).
        # Default to nfsvers=3 when the caller hasn't specified a version.
        if 'nfsvers' not in opts and 'vers=' not in opts:
            opts = ('nfsvers=3,' + opts).rstrip(',') if opts else 'nfsvers=3'
        cmd = ['sudo', 'mount', '-t', 'nfs', '-o', opts, device, mountpoint]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return True, "Mounted successfully"
            return False, (result.stderr or result.stdout).strip()
        except subprocess.TimeoutExpired:
            return False, "Mount timed out"
        except Exception as e:
            return False, str(e)

    def _do_unmount(self, share):
        mountpoint = share['mountpoint']
        if not os.path.ismount(mountpoint):
            self._logger.info('Unmount %s: already not mounted', mountpoint)
            return True, "Not mounted"
        self._logger.info('Unmounting %s', mountpoint)
        try:
            result = subprocess.run(['sudo', 'umount', mountpoint], capture_output=True, text=True, timeout=15)
            if result.returncode == 0:
                self._logger.info('Unmount OK: %s', mountpoint)
                return True, "Unmounted successfully"
            msg = (result.stderr or result.stdout).strip()
            self._logger.warning('Unmount FAIL: %s – %s', mountpoint, msg)
            return False, msg
        except subprocess.TimeoutExpired:
            self._logger.warning('Unmount timeout: %s', mountpoint)
            return False, "Unmount timed out"
        except Exception as e:
            self._logger.warning('Unmount error: %s – %s', mountpoint, e)
            return False, str(e)


def heif_to_image(fname: str) -> Optional[Image.Image]:
    """
    Converts a HEIF image file to a PIL Image object.

    This function attempts to use the `pi_heif` library to register a HEIF opener
    for handling HEIF image files. If the library is not installed, it logs a warning
    and skips the conversion.

    Args:
        fname (str): The file path to the HEIF image.

    Returns:
        PIL.Image.Image: The converted image as a PIL Image object. If the conversion
        fails, the function logs a warning and returns None.

    Notes:
        - The function ensures the image is in "RGB" mode. If the image is not in
          "RGB" or "RGBA" mode, it will be converted to "RGB".
        - Ensure the `pi_heif` library is installed to enable HEIF image handling.
    """
    try:
        try:
            from pi_heif import register_heif_opener
            register_heif_opener()
        except ImportError:
            register_heif_opener = None

        image = Image.open(fname)
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGB")
        return image
    except (OSError, IOError) as e:
        logger = logging.getLogger("interface_http.heif_to_jpg")
        logger.warning("Failed attempt to convert %s due to %s \n** Have you installed pi_heif? **", fname, e)
        return None

class RequestHandler(BaseHTTPRequestHandler):

    def do_AUTHHEAD(self):
        if self.server._auth is not None:
            if self.headers.get("Authorization") == None:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Restricted"')
                self.send_header("Content-type", "text/html")
                self.end_headers()
                response_message = "Error: No authorization header received. Please provide valid credentials.\n"
                self.wfile.write(response_message.encode('utf-8'))
                self.connection.close()
                return False
            elif self.headers.get("Authorization") != "Basic " + self.server._auth:
                self.send_response(403)
                self.send_header("Content-type", "text/html")
                self.end_headers()
                response_message = "Error: Invalid authentication credentials. Access denied.\n"
                self.wfile.write(response_message.encode('utf-8'))
                self.connection.close()
                return False
        return True

    def do_GET(self):  # noqa: C901
        if not self.do_AUTHHEAD():
            source_ip = self.client_address[0]
            log_message = f"Authentication failed for source IP: {source_ip}"
            self.server._logger.warning(log_message)
            return
        try:
            # Admin API routes
            pure_path = self.path.split("?")[0]
            if pure_path.startswith('/api/'):
                qs = {}
                if '?' in self.path:
                    qs = dict(urlparse.parse_qsl(self.path.split('?', 1)[1]))
                self._handle_api('GET', pure_path, qs)
                return

            path_split = self.path.split("?")
            page_ok = False
            if len(path_split) == 1:  # i.e. no ? - just serve index.html or image
                if path_split[0] != "/":  # serve static page from html_path...
                    html_page = path_split[0].strip("/")
                else:
                    html_page = "index.html"
                _, extension = os.path.splitext(html_page)
                if extension not in [".html", ".js", ".css"]:
                    page = self.server._controller.get_current_path()
                    if page is None:
                        self.send_response(503)
                        self.end_headers()
                        return
                    extension = os.path.splitext(page)[1].lower()
                    content_type = EXTENSION_TO_MIMETYPE.get(extension, 'application/octet-stream')
                    if html_page != "current_image_original":
                        from PhotoFrame.video_streamer import VIDEO_EXTENSIONS
                        if extension in ('.heic', '.heif'):
                            # as current_image may be heic
                            image = heif_to_image(page)
                            if image is not None:
                                buf = io.BytesIO()
                                image.save(buf, format="JPEG")
                                buf.seek(0)
                                page_bytes = buf.read()
                            else:
                                page_bytes = b""
                            content_type = EXTENSION_TO_MIMETYPE['.jpg']
                            is_bytes = True
                        elif extension in VIDEO_EXTENSIONS:
                            # as current_image may be video
                            file = os.path.splitext(page)[0]
                            page = file + ".1.frame"
                            content_type = EXTENSION_TO_MIMETYPE['.jpg']
                            is_bytes = False
                        else:
                            is_bytes = False
                    else:
                        is_bytes = False
                else:
                    page = os.path.join(self.server._html_path, html_page)
                    content_type = "text/html"
                    is_bytes = False
                page = urlparse.unquote(page)
                if (not is_bytes and os.path.isfile(page)) or is_bytes:
                    self.send_response(200)
                    self.send_header('Content-type', content_type)
                    file_size = os.path.getsize(page)
                    self.send_header('Content-Length', str(file_size))
                    filename = os.path.basename(page)
                    if is_bytes:
                        filename += ".jpg"
                    filename_encoded = urlparse.quote(filename)
                    self.send_header('Content-Disposition', f'inline; filename="{filename}"; filename*=utf-8\'\'{filename_encoded}')
                    # TODO check if html or js - in which case application/javascript
                    # really should filter out attempts to render all other file types (jpg etc?)
                    self.end_headers()
                    if is_bytes:
                        self.wfile.write(page_bytes)
                    else:
                        # Stream the file in chunks
                        with open(page, "rb") as f:
                            while True:
                                chunk = f.read(64 * 1024)  # 64 KB chunks
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    self.connection.close()
                    page_ok = True
            else:  # server type request - get or set info
                start_time = time.time()
                message = {}
                self.send_response(200)
                self.server._logger.debug('http request from: ' + self.client_address[0])

                for key, value in dict(urlparse.parse_qsl(path_split[1], True)).items():
                    self.send_header('Content-type', 'text')
                    self.end_headers()
                    if key == "all":
                        for subkey in self.server._setters:
                            message[subkey] = getattr(self.server._controller, subkey)
                    elif key in dir(self.server._controller):
                        if value != "" or key in ("subdirectory", "location_filter", "tags_filter"):  # parse_qsl can return empty string for value when just querying
                            lwr_val = value.lower()
                            if lwr_val in ("true", "on", "yes"):  # this only works for simple values *not* json style kwargs # noqa: E501
                                value = True
                            elif lwr_val in ("false", "off", "no"):
                                value = False
                            try:
                                if key in self.server._setters:
                                    setattr(self.server._controller, key, value)
                                else:
                                    value = value.replace("\'", "\"")  # only " permitted in json
                                    # value must be json kwargs
                                    getattr(self.server._controller, key)(**json.loads(value))
                            except Exception as e:
                                message['ERROR'] = 'Excepton:{}>{};'.format(key, e)
                        if key in self.server._setters:  # can get info back from controller TODO
                            message[key] = getattr(self.server._controller, key)

                    self.wfile.write(bytes(json.dumps(message), "utf8"))
                    self.connection.close()
                    page_ok = True

                self.server._logger.info(message)
                self.server._logger.debug("request finished in:  %s seconds" % (time.time() - start_time))
            if not page_ok:
                self.send_response(404)
                self.connection.close()
        except Exception as e:
            self.server._logger.warning(e)
            self.send_response(400)
            self.connection.close()

        return

    def log_request(self, code):
        pass

    def do_POST(self):
        if not self.do_AUTHHEAD():
            source_ip = self.client_address[0]
            self.server._logger.warning("Authentication failed for source IP: %s", source_ip)
            return
        try:
            pure_path = self.path.split("?")[0]
            if pure_path.startswith('/api/'):
                if pure_path == '/api/upload':
                    self._api_upload_multipart()
                    return
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length) if content_length > 0 else b'{}'
                try:
                    data = json.loads(body) if body.strip() else {}
                except json.JSONDecodeError:
                    data = {}
                self._handle_api('POST', pure_path, data)
                return
        except Exception as e:
            self.server._logger.warning("do_POST error: %s", e)
            self.send_response(400)
            self.connection.close()
            return
        self.do_GET()

    def do_DELETE(self):
        if not self.do_AUTHHEAD():
            return
        try:
            pure_path = self.path.split("?")[0]
            if pure_path.startswith('/api/'):
                qs = {}
                if '?' in self.path:
                    qs = dict(urlparse.parse_qsl(self.path.split('?', 1)[1]))
                self._handle_api('DELETE', pure_path, qs)
                return
        except Exception as e:
            self.server._logger.warning("do_DELETE error: %s", e)
        self.send_response(405)
        self.connection.close()

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.connection.close()

    def _handle_api(self, method, path, data):
        parts = [p for p in path.strip('/').split('/') if p]
        # parts[0] == 'api', parts[1] == resource, ...
        resource = parts[1] if len(parts) > 1 else ''

        if resource == 'config':
            self._api_config(method, parts[2:], data)
        elif resource == 'restart':
            self._api_restart(method)
        elif resource == 'rescan':
            self._api_rescan(method)
        elif resource == 'playback-folder':
            self._api_playback_folder(method, data)
        elif resource == 'shares':
            self._api_shares(method, parts[2:], data)
        elif resource == 'network':
            self._api_network(method, data)
        elif resource == 'log':
            self._api_log(method, data)
        elif resource == 'upload':
            self._api_upload(method, parts[2:], data)
        elif resource == 'schedule':
            self._api_schedule(method, data)
        else:
            self._send_json(404, {'error': 'Unknown API endpoint'})

    def _api_config(self, method, sub_parts, data):
        config_file = self.server._config_file
        sub = sub_parts[0] if sub_parts else ''

        if sub == 'parsed':
            # Return/save config as structured JSON
            if method == 'GET':
                try:
                    with open(config_file, 'r') as f:
                        cfg = yaml.safe_load(f)
                    self._send_json(200, cfg)
                except Exception as e:
                    self._send_json(500, {'error': str(e)})
            elif method == 'POST':
                try:
                    with open(config_file, 'r') as f:
                        cfg = yaml.safe_load(f)
                    # Deep merge submitted data into current config
                    for section in ('viewer', 'model', 'http'):
                        if section in data:
                            cfg.setdefault(section, {}).update(data[section])
                    new_yaml = yaml.dump(cfg, allow_unicode=True, default_flow_style=False, sort_keys=False)
                    dir_ = os.path.dirname(config_file)
                    fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.yaml.tmp')
                    with os.fdopen(fd, 'w') as f:
                        f.write(new_yaml)
                    shutil.move(tmp, config_file)
                    self._send_json(200, {'ok': True, 'message': 'Uloženo – restartujte pro aplikaci zmen'})
                except Exception as e:
                    self._send_json(500, {'error': str(e)})
            else:
                self._send_json(405, {'error': 'Method not allowed'})
        else:
            # Raw YAML get/set
            if method == 'GET':
                try:
                    with open(config_file, 'r') as f:
                        content = f.read()
                    self._send_json(200, {'config': content})
                except Exception as e:
                    self._send_json(500, {'error': str(e)})
            elif method == 'POST':
                content = data.get('config', '')
                try:
                    yaml.safe_load(content)
                except yaml.YAMLError as e:
                    self._send_json(400, {'error': 'Invalid YAML: {}'.format(e)})
                    return
                try:
                    dir_ = os.path.dirname(config_file)
                    fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.yaml.tmp')
                    with os.fdopen(fd, 'w') as f:
                        f.write(content)
                    shutil.move(tmp, config_file)
                    self._send_json(200, {'ok': True, 'message': 'Config saved – restart to apply'})
                except Exception as e:
                    self._send_json(500, {'error': str(e)})
            else:
                self._send_json(405, {'error': 'Method not allowed'})

    def _api_rescan(self, method):
        if method != 'POST':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        try:
            self._trigger_rescan()
            self._send_json(200, {'ok': True, 'message': 'Rescan spušten'})
        except Exception as e:
            self._send_json(500, {'error': str(e)})

    def _api_playback_folder(self, method, data):
        if method != 'POST':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        try:
            rel = str(data.get('path', '') or '').strip().strip('/\\')
            play_now = bool(data.get('play_now', True))
            if rel:
                safe = os.path.normpath(rel)
                if safe == '.' or safe.startswith('..') or os.path.isabs(safe):
                    self._send_json(400, {'ok': False, 'message': 'Neplatna cesta slozky'})
                    return
                target = os.path.normpath(os.path.join(self.server._pic_dir, safe))
                pic_root = os.path.normpath(self.server._pic_dir)
                if target != pic_root and not target.startswith(pic_root + os.sep):
                    self._send_json(400, {'ok': False, 'message': 'Slozka je mimo knihovnu'})
                    return
                if not os.path.isdir(target):
                    self._send_json(404, {'ok': False, 'message': 'Slozka neexistuje'})
                    return
                rel = safe.replace(os.sep, '/')
            else:
                target = os.path.normpath(self.server._pic_dir)

            ctrl = self.server._controller
            # Shared folders are exposed as symlinks under Pictures. Make sure the
            # running cache follows them even if the service was started with the
            # older follow_links=False setting.
            if rel and self._path_contains_symlink(target):
                try:
                    ctrl.set_follow_links(True)
                except Exception:
                    pass
            try:
                ctrl.update_image_cache()
            except Exception as e:
                self.server._logger.warning('Playback folder cache update failed: %s', e)
            setattr(ctrl, 'subdirectory', rel)
            if play_now:
                try:
                    ctrl.next()
                except Exception:
                    pass
            count = 0
            try:
                count = ctrl.get_number_of_files()
            except Exception:
                pass
            self._send_json(200, {
                'ok': True,
                'path': rel,
                'files': count,
                'message': 'Prehravani prepnuto'
            })
        except Exception as e:
            self.server._logger.warning('Playback folder error: %s', e)
            self._send_json(500, {'ok': False, 'message': str(e)})

    def _path_contains_symlink(self, path):
        root = os.path.normpath(self.server._pic_dir)
        current = root
        rel = os.path.relpath(os.path.normpath(path), root)
        if rel in ('.', ''):
            return os.path.islink(root)
        for part in rel.split(os.sep):
            current = os.path.join(current, part)
            if os.path.islink(current):
                return True
        return False

    def _api_schedule(self, method, data):
        mgr = self.server._schedule_manager
        if method == 'GET':
            self._send_json(200, mgr.get())
        elif method == 'POST':
            if 'enabled' not in data:
                self._send_json(400, {'error': 'Missing field: enabled'}); return
            for slot in ('weekday', 'weekend'):
                if slot not in data or not isinstance(data[slot], dict):
                    self._send_json(400, {'error': f'Missing or invalid slot: {slot}'}); return
                for t in ('on_time', 'off_time'):
                    if t not in data[slot]:
                        self._send_json(400, {'error': f'Missing {slot}.{t}'}); return
                    if not re.match(r'^\d{2}:\d{2}$', str(data[slot][t])):
                        self._send_json(400, {'error': f'Invalid format {slot}.{t} (use HH:MM)'}); return
            mgr.save({
                'enabled': bool(data['enabled']),
                'weekday': {
                    'enabled': bool(data['weekday'].get('enabled', True)),
                    'on_time': data['weekday']['on_time'],
                    'off_time': data['weekday']['off_time'],
                },
                'weekend': {
                    'enabled': bool(data['weekend'].get('enabled', True)),
                    'on_time': data['weekend']['on_time'],
                    'off_time': data['weekend']['off_time'],
                },
            })
            self._send_json(200, {'ok': True})
        else:
            self._send_json(405, {'error': 'Method not allowed'})

    def _api_restart(self, method):
        if method != 'POST':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        self._send_json(200, {'ok': True, 'message': 'Restarting...'})
        def _do_restart():
            time.sleep(0.5)
            os._exit(1)  # exit code 1 ? systemd Restart=on-failure triggers restart
        threading.Thread(target=_do_restart, daemon=True).start()

    def _api_shares(self, method, sub_parts, data):
        mgr = self.server._share_manager
        if not sub_parts:
            if method == 'GET':
                self._send_json(200, {'shares': mgr.list_shares()})
            elif method == 'POST':
                ok, msg = mgr.add_share(
                    share_id=data.get('id', ''),
                    share_type=data.get('type', 'smb'),
                    host=data.get('host', ''),
                    share_path=data.get('share', ''),
                    mountpoint=data.get('mountpoint', ''),
                    username=data.get('username', ''),
                    password=data.get('password', ''),
                    options=data.get('options', ''),
                )
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            else:
                self._send_json(405, {'error': 'Method not allowed'})
        else:
            share_id = sub_parts[0]
            action = sub_parts[1] if len(sub_parts) > 1 else None
            if method == 'DELETE' and action is None:
                ok, msg = mgr.remove_share(share_id)
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'POST' and action == 'mount':
                ok, msg = mgr.mount_share(share_id)
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'POST' and action == 'unmount':
                ok, msg = mgr.unmount_share(share_id)
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'GET' and action == 'browse':
                path = data.get('path', '')
                ok, msg, entries = mgr.browse(share_id, path)
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg, 'entries': entries})
            elif method == 'POST' and action == 'folders':
                folders = data.get('folders', [])
                ok, msg = mgr.save_folders(share_id, folders)
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            else:
                self._send_json(405, {'error': 'Method not allowed'})

    # ------------------------------------------------------------------
    # Network API  GET /api/network  -> current config
    #              POST /api/network -> apply new config
    # ------------------------------------------------------------------
    def _api_log(self, method, data):
        log_file = self.server._log_file
        if method == 'GET':
            lines = []
            if os.path.exists(log_file):
                try:
                    with open(log_file, 'r', errors='replace') as f:
                        lines = f.readlines()[-300:]
                except Exception as e:
                    lines = ['(chyba ctení logu: {})'.format(e)]
            root = logging.getLogger()
            enabled = root.level < logging.CRITICAL
            self._send_json(200, {
                'lines': [l.rstrip() for l in lines],
                'enabled': enabled,
                'level': logging.getLevelName(root.level),
            })
        elif method == 'POST':
            action = data.get('action', '')
            if action == 'clear':
                try:
                    open(log_file, 'w').close()
                    self._send_json(200, {'ok': True, 'message': 'Log smazán'})
                except Exception as e:
                    self._send_json(200, {'ok': False, 'message': str(e)})
            elif action == 'set_level':
                level_name = str(data.get('level', 'WARNING')).upper()
                level = getattr(logging, level_name, logging.WARNING)
                logging.getLogger().setLevel(level)
                label = 'vypnuto' if level == logging.CRITICAL else level_name
                # Persist to config YAML so it survives restart
                config_file = self.server._config_file
                if config_file and os.path.exists(config_file):
                    try:
                        with open(config_file, 'r') as f:
                            _cfg = yaml.safe_load(f)
                        _cfg.setdefault('model', {})['log_level'] = level_name
                        _new_yaml = yaml.dump(_cfg, allow_unicode=True, default_flow_style=False, sort_keys=False)
                        _dir = os.path.dirname(config_file)
                        _fd, _tmp = tempfile.mkstemp(dir=_dir, suffix='.yaml.tmp')
                        with os.fdopen(_fd, 'w') as f:
                            f.write(_new_yaml)
                        shutil.move(_tmp, config_file)
                    except Exception as _e:
                        self._logger.warning('Could not persist log_level: %s', _e)
                self._send_json(200, {'ok': True, 'message': 'Úroven logu: ' + label})
            elif action == 'set_enabled':
                enabled = bool(data.get('value', True))
                logging.getLogger().setLevel(logging.DEBUG if enabled else logging.CRITICAL)
                self._send_json(200, {'ok': True, 'message': 'Logování ' + ('zapnuto' if enabled else 'vypnuto')})
            else:
                self._send_json(400, {'error': 'Unknown action'})
        else:
            self._send_json(405, {'error': 'Method not allowed'})

    def _api_network(self, method, data):
        if method == 'GET':
            try:
                self._send_json(200, self._net_read())
            except Exception as e:
                self._send_json(500, {'error': str(e)})
        elif method == 'POST':
            try:
                result = self._net_apply(data)
                self._send_json(200, result)
            except Exception as e:
                self._send_json(500, {'error': str(e)})
        else:
            self._send_json(405, {'error': 'Method not allowed'})

    def _net_read(self):
        """Return current network configuration."""
        import socket, subprocess as sp
        info = {}

        # --- current IPs ---
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            info['current_ip'] = s.getsockname()[0]
            s.close()
        except Exception:
            info['current_ip'] = ''

        # --- detect backend: NetworkManager or dhcpcd ---
        has_nm = os.path.exists('/usr/bin/nmcli') or os.path.exists('/usr/local/bin/nmcli')
        info['backend'] = 'NetworkManager' if has_nm else 'dhcpcd'

        # --- list interfaces ---
        try:
            r = sp.run(['ip', '-o', 'link', 'show'], capture_output=True, text=True)
            ifaces = [ln.split(':')[1].strip() for ln in r.stdout.splitlines() if ':' in ln]
            info['interfaces'] = [i for i in ifaces if i not in ('lo',)]
        except Exception:
            info['interfaces'] = []

        # --- WiFi networks ---
        try:
            r = sp.run(['nmcli', '-t', '-f', 'SSID,SIGNAL,SECURITY', 'dev', 'wifi', 'list'],
                       capture_output=True, text=True, timeout=10)
            nets = []
            seen = set()
            for ln in r.stdout.splitlines():
                parts = ln.split(':')
                if len(parts) >= 2 and parts[0] and parts[0] not in seen:
                    seen.add(parts[0])
                    nets.append({'ssid': parts[0],
                                 'signal': int(parts[1]) if parts[1].isdigit() else 0,
                                 'secured': parts[2] != '--' if len(parts) > 2 else True})
            info['wifi_networks'] = sorted(nets, key=lambda x: -x['signal'])
        except Exception:
            info['wifi_networks'] = []

        # --- currently connected WiFi SSID ---
        try:
            r = sp.run(['iwgetid', '-r'], capture_output=True, text=True)
            info['wifi_ssid'] = r.stdout.strip()
        except Exception:
            info['wifi_ssid'] = ''

        # --- WiFi enabled state ---
        try:
            r = sp.run(['nmcli', 'radio', 'wifi'], capture_output=True, text=True)
            info['wifi_enabled'] = r.stdout.strip().lower() == 'enabled'
        except Exception:
            try:
                r = sp.run(['rfkill', 'list', 'wifi'], capture_output=True, text=True)
                info['wifi_enabled'] = 'Soft blocked: yes' not in r.stdout
            except Exception:
                info['wifi_enabled'] = True  # assume on if can't detect

        # --- eth0 mode (DHCP / static) via nmcli ---
        eth_mode = 'dhcp'
        eth_ip = ''
        eth_gw = ''
        eth_dns = ''
        if has_nm:
            try:
                r = sp.run(['nmcli', '-t', '-f', 'ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns',
                            'con', 'show', '--active'], capture_output=True, text=True)
                for ln in r.stdout.splitlines():
                    k, _, v = ln.partition(':')
                    k = k.strip()
                    if k == 'ipv4.method':
                        eth_mode = 'static' if v.strip() == 'manual' else 'dhcp'
                    elif k == 'ipv4.addresses':
                        eth_ip = v.strip().split('/')[0]
                    elif k == 'ipv4.gateway':
                        eth_gw = v.strip()
                    elif k == 'ipv4.dns':
                        eth_dns = v.strip().replace(',', ', ')
            except Exception:
                pass
        else:
            # dhcpcd.conf fallback
            dhcpcd = '/etc/dhcpcd.conf'
            if os.path.exists(dhcpcd):
                content = open(dhcpcd).read()
                if 'static ip_address' in content:
                    eth_mode = 'static'
                    for ln in content.splitlines():
                        ln = ln.strip()
                        if ln.startswith('static ip_address'):
                            eth_ip = ln.split('=')[-1].strip().split('/')[0]
                        elif ln.startswith('static routers'):
                            eth_gw = ln.split('=')[-1].strip()
                        elif ln.startswith('static domain_name_servers'):
                            eth_dns = ln.split('=')[-1].strip()

        info['eth_mode'] = eth_mode
        info['eth_ip'] = eth_ip
        info['eth_gateway'] = eth_gw
        info['eth_dns'] = eth_dns
        return info

    def _net_apply(self, data):
        """Apply network settings. Runs in HTTP thread â€” returns immediately, changes apply async."""
        import subprocess as sp

        action = data.get('action', '')
        has_nm = os.path.exists('/usr/bin/nmcli') or os.path.exists('/usr/local/bin/nmcli')

        if action in ('wifi_enable', 'wifi_disable'):
            enable = action == 'wifi_enable'
            if has_nm:
                val = 'on' if enable else 'off'
                r = sp.run(['sudo', '-n', 'nmcli', 'radio', 'wifi', val],
                           capture_output=True, text=True, timeout=10)
                ok = r.returncode == 0
                return {'ok': ok, 'message': ('WiFi zapnuto' if enable else 'WiFi vypnuto') if ok else r.stderr.strip()}
            else:
                cmd = ['sudo', '-n', 'rfkill', 'unblock' if enable else 'block', 'wifi']
                r = sp.run(cmd, capture_output=True, text=True, timeout=10)
                ok = r.returncode == 0
                return {'ok': ok, 'message': ('WiFi zapnuto' if enable else 'WiFi vypnuto') if ok else r.stderr.strip()}

        elif action == 'wifi_connect':
            ssid = data.get('ssid', '').strip()
            password = data.get('password', '').strip()
            if not ssid:
                return {'ok': False, 'message': 'SSID nesmí být prázdné'}
            if has_nm:
                cmd = ['sudo', '-n', 'nmcli', 'dev', 'wifi', 'connect', ssid]
                if password:
                    cmd += ['password', password]
                r = sp.run(cmd, capture_output=True, text=True, timeout=30)
                ok = r.returncode == 0
                return {'ok': ok, 'message': r.stdout.strip() or r.stderr.strip()}
            else:
                # wpa_supplicant / dhcpcd path
                try:
                    import subprocess, tempfile, shutil
                    entry = '\nnetwork={{\n    ssid="{}"\n    psk="{}"\n}}\n'.format(ssid, password)
                    wpa = '/etc/wpa_supplicant/wpa_supplicant.conf'
                    with open(wpa, 'a') as f:
                        f.write(entry)
                    subprocess.run(['sudo', '-n', 'wpa_cli', '-i', 'wlan0', 'reconfigure'],
                                   capture_output=True)
                    return {'ok': True, 'message': 'WiFi konfigurace pridána, cekejte na pripojení'}
                except Exception as e:
                    return {'ok': False, 'message': str(e)}

        elif action == 'set_eth':
            iface = data.get('iface', 'eth0')
            mode = data.get('mode', 'dhcp')
            if has_nm:
                # Find active connection name for this interface
                r = sp.run(['nmcli', '-t', '-f', 'NAME,DEVICE', 'con', 'show', '--active'],
                           capture_output=True, text=True)
                con_name = None
                for ln in r.stdout.splitlines():
                    name, _, dev = ln.partition(':')
                    if dev.strip() == iface:
                        con_name = name.strip()
                        break
                if not con_name:
                    con_name = iface  # fallback
                if mode == 'dhcp':
                    cmds = [
                        ['sudo', '-n', 'nmcli', 'con', 'mod', con_name, 'ipv4.method', 'auto',
                         'ipv4.addresses', '', 'ipv4.gateway', '', 'ipv4.dns', ''],
                        ['sudo', '-n', 'nmcli', 'con', 'up', con_name],
                    ]
                else:
                    ip = data.get('ip', '').strip()
                    prefix = data.get('prefix', '24').strip()
                    gw = data.get('gateway', '').strip()
                    dns = data.get('dns', '8.8.8.8').strip()
                    cmds = [
                        ['sudo', '-n', 'nmcli', 'con', 'mod', con_name, 'ipv4.method', 'manual',
                         'ipv4.addresses', '{}/{}'.format(ip, prefix),
                         'ipv4.gateway', gw, 'ipv4.dns', dns],
                        ['sudo', '-n', 'nmcli', 'con', 'up', con_name],
                    ]
                for cmd in cmds:
                    r = sp.run(cmd, capture_output=True, text=True, timeout=15)
                    if r.returncode != 0:
                        return {'ok': False, 'message': r.stderr.strip() or r.stdout.strip()}
                return {'ok': True, 'message': 'Sítová konfigurace uložena'}
            else:
                # dhcpcd.conf
                dhcpcd = '/etc/dhcpcd.conf'
                content = open(dhcpcd).read() if os.path.exists(dhcpcd) else ''
                # Remove existing static block for this interface
                import re
                content = re.sub(
                    r'\ninterface {}\n.*?(?=\ninterface |\Z)'.format(re.escape(iface)),
                    '', content, flags=re.DOTALL)
                if mode == 'static':
                    ip = data.get('ip', '').strip()
                    prefix = data.get('prefix', '24').strip()
                    gw = data.get('gateway', '').strip()
                    dns = data.get('dns', '8.8.8.8').strip()
                    content += '\ninterface {}\nstatic ip_address={}/{}\nstatic routers={}\nstatic domain_name_servers={}\n'.format(
                        iface, ip, prefix, gw, dns)
                with open(dhcpcd, 'w') as f:
                    f.write(content)
                sp.run(['sudo', '-n', 'systemctl', 'restart', 'dhcpcd'], capture_output=True)
                return {'ok': True, 'message': 'dhcpcd.conf aktualizován, sít se restartuje'}

        else:
            return {'ok': False, 'message': 'Neznámá akce: {}'.format(action)}

    def _api_upload_multipart(self):
        """Handle multipart/form-data file upload to the Pictures directory."""
        upload_dir = self.server._upload_dir
        try:
            content_type = self.headers.get('Content-Type', '')
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length > 2 * 1024 * 1024 * 1024:
                self._send_json(413, {'ok': False, 'message': 'Príliš velký požadavek (max 2 GB)'})
                return
            # Extract multipart boundary from Content-Type header
            boundary = None
            for token in content_type.split(';'):
                token = token.strip()
                if token.lower().startswith('boundary='):
                    boundary = token[9:].strip().strip('"')
                    break
            if not boundary:
                self._send_json(400, {'ok': False, 'message': 'Chybí multipart boundary'})
                return
            body = self.rfile.read(content_length)
            # Split on CRLF+--+boundary to avoid false matches inside binary payloads
            sep = b'\r\n--' + boundary.encode('ascii')
            chunks = (b'\r\n' + body).split(sep)
            fields = {}
            file_parts = []
            for chunk in chunks[1:]:
                if chunk.startswith(b'--'):
                    break  # closing boundary (--boundary--)
                if chunk.startswith(b'\r\n'):
                    chunk = chunk[2:]
                hdr_end = chunk.find(b'\r\n\r\n')
                if hdr_end == -1:
                    continue
                hdr = {}
                for line in chunk[:hdr_end].split(b'\r\n'):
                    if b':' in line:
                        k, _, v = line.partition(b':')
                        hdr[k.strip().lower().decode('ascii', errors='replace')] = v.strip()
                data_bytes = chunk[hdr_end + 4:]
                cd = hdr.get('content-disposition', b'').decode('utf-8', errors='replace')
                name = filename = None
                for token in cd.split(';'):
                    token = token.strip()
                    if token.startswith('name='):
                        name = token[5:].strip('"')
                    elif token.startswith('filename='):
                        filename = token[9:].strip('"')
                if name == 'file' and filename:
                    file_parts.append((filename, data_bytes))
                elif name:
                    fields[name] = data_bytes.decode('utf-8', errors='replace').strip()
            subdir = fields.get('subdir', '').strip().strip('/')
            if subdir:
                safe_subdir = os.path.normpath(subdir)
                if safe_subdir.startswith('..') or os.path.isabs(safe_subdir):
                    self._send_json(400, {'ok': False, 'message': 'Neplatný podadresár'})
                    return
                target_dir = os.path.join(upload_dir, safe_subdir)
            else:
                target_dir = upload_dir
            os.makedirs(target_dir, exist_ok=True)
            results = []
            for filename, file_data in file_parts:
                fname = os.path.basename(filename.replace('\\', '/'))
                ext = os.path.splitext(fname)[1].lower()
                if ext not in _UPLOAD_EXTS:
                    results.append({'name': fname, 'ok': False,
                                    'message': 'Nepodporovaný formát: {}'.format(ext)})
                    continue
                safe = ''.join(c for c in os.path.splitext(fname)[0] if c.isalnum() or c in ' ._-')
                safe = (safe.strip() or 'upload') + ext
                dest = os.path.join(target_dir, safe)
                if os.path.exists(dest):
                    base, ex = os.path.splitext(safe)
                    n = 1
                    while os.path.exists(os.path.join(target_dir, '{}_{}{}'.format(base, n, ex))):
                        n += 1
                    dest = os.path.join(target_dir, '{}_{}{}'.format(base, n, ex))
                if len(file_data) > _UPLOAD_MAX_BYTES:
                    results.append({'name': fname, 'ok': False,
                                    'message': 'Soubor príliš velký (max 500 MB)'})
                    continue
                with open(dest, 'wb') as f:
                    f.write(file_data)
                results.append({'name': os.path.basename(dest), 'ok': True,
                                'message': 'Nahráno ({:.1f} MB)'.format(len(file_data) / 1048576)})
            if any(r['ok'] for r in results):
                self._trigger_rescan()
            self._send_json(200, {'ok': True, 'files': results})
        except Exception as e:
            self.server._logger.warning('Upload error: %s', e)
            self._send_json(500, {'ok': False, 'message': str(e)})

    def _api_upload(self, method, sub_parts, data):
        """GET /api/upload[?path=...] – list; DELETE /api/upload?path=... – remove file."""
        upload_dir = self.server._upload_dir
        if method == 'DELETE':
            rel = data.get('path', '').strip().strip('/')
            if not rel:
                self._send_json(400, {'error': 'Chybí parametr path'})
                return
            safe = os.path.normpath(rel)
            if safe.startswith('..') or os.path.isabs(safe):
                self._send_json(400, {'error': 'Neplatná cesta'})
                return
            target = os.path.join(upload_dir, safe)
            if not os.path.isfile(target):
                self._send_json(404, {'error': 'Soubor neexistuje'})
                return
            try:
                os.remove(target)
                self._trigger_rescan()
                self._send_json(200, {'ok': True})
            except Exception as e:
                self._send_json(500, {'error': str(e)})
            return
        if method != 'GET':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        rel = data.get('path', '').strip().strip('/')
        if rel:
            safe = os.path.normpath(rel)
            if safe.startswith('..') or os.path.isabs(safe):
                self._send_json(400, {'error': 'Invalid path'})
                return
            target = os.path.join(upload_dir, safe)
        else:
            target = upload_dir
        if not os.path.isdir(target):
            self._send_json(200, {'ok': True, 'entries': []})
            return
        try:
            entries = []
            for name in sorted(os.listdir(target)):
                full = os.path.join(target, name)
                if os.path.isdir(full):
                    entries.append({'name': name, 'type': 'dir'})
                elif os.path.splitext(name)[1].lower() in _UPLOAD_EXTS:
                    entries.append({'name': name, 'type': 'file',
                                     'size': os.path.getsize(full)})
            self._send_json(200, {'ok': True, 'entries': entries})
        except Exception as e:
            self._send_json(500, {'error': str(e)})

    def _trigger_rescan(self):
        try:
            ctrl = self.server._controller
            # Run an immediate image cache scan in background so new symlinks are found
            def _do_rescan():
                try:
                    # Ensure the running ImageCache follows symlinks (may have started with False)
                    ctrl.set_follow_links(True)
                except Exception:
                    pass
                try:
                    ctrl.update_image_cache()
                except Exception:
                    pass
                try:
                    current_subdir = getattr(ctrl, 'subdirectory', '')
                    setattr(ctrl, 'subdirectory', current_subdir)
                    ctrl.next()
                except Exception:
                    pass
            threading.Thread(target=_do_rescan, daemon=True).start()
        except Exception:
            pass

    def end_headers(self):
        try:
            super().end_headers()
        except BrokenPipeError as e:
            self.connection.close()
            self.server._logger.error('httpserver error: {}'.format(e))


class InterfaceHttp(HTTPServer):
    def __init__(
            self,
            controller,
            html_path,
            pic_dir,
            no_files_img,
            port=9000,
            auth=False,
            username=None,
            password=None,
            config_file=None,
        ):
        super(InterfaceHttp, self).__init__(("0.0.0.0", port), RequestHandler)
        # NB name mangling throws a spanner in the works here!!!!!
        # *no* __dunders
        self._logger = logging.getLogger("simple_server.InterfaceHttp")
        self._logger.info("creating an instance of InterfaceHttp")
        self._controller = controller
        self._pic_dir = os.path.expanduser(pic_dir)
        self._no_files_img = os.path.expanduser(no_files_img)
        self._html_path = os.path.expanduser(html_path)
        self._config_file = os.path.expanduser(config_file) if config_file else None
        # Build shares.json path next to config file
        if self._config_file:
            shares_file = os.path.join(os.path.dirname(self._config_file), 'shares.json')
        else:
            shares_file = os.path.join(os.path.expanduser('~/PhotoFrame/PhotoFrame_data/config'), 'shares.json')
        self._share_manager = ShareManager(shares_file, pic_dir=self._pic_dir,
                                            config_file=self._config_file or '')
        if self._config_file:
            schedule_file = os.path.join(os.path.dirname(self._config_file), 'schedule.json')
        else:
            schedule_file = os.path.join(os.path.expanduser('~/PhotoFrame/PhotoFrame_data/config'), 'schedule.json')
        self._schedule_manager = ScheduleManager(schedule_file, controller)
        self._upload_dir = self._pic_dir
        # Log file is two levels up from html_path: PhotoFrame_data/html -> PhotoFrame
        self._log_file = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(self._html_path))),
            'PhotoFrame_logs', 'PhotoFrame.log')
        self._auth = None
        if auth:
            self._auth = base64.b64encode(f"{username}:{password}".encode()).decode()
        # TODO check below works with all decorated methods.. seems to work
        controller_class = controller.__class__
        self._setters = [method for method in dir(controller_class)
                         if 'setter' in dir(getattr(controller_class, method))]
        t = threading.Thread(target=self.serve_forever)
        t.start()

    def stop(self):
        t = threading.Thread(target=self.shutdown, daemon=True)
        t.start()
