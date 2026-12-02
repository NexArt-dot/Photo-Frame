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
from socketserver import ThreadingMixIn
from contextlib import nullcontext
from PIL import Image, ImageOps
from PhotoFrame.mobile_upload import MobileUpload, UploadError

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
_action_logger = logging.getLogger('interface_http.UserAction')
_action_logger.setLevel(logging.INFO)
_control_actions = {
    'paused': 'Pause / resume',
    'next': 'Next item',
    'back': 'Previous item',
    'display_is_on': 'Display power',
    'brightness': 'Brightness',
    'time_delay': 'Slide duration',
    'fade_time': 'Fade duration',
}


def _log_user_action(message, *args, failed=False):
    if logging.getLogger().level <= logging.WARNING:
        _action_logger.log(logging.WARNING if failed else logging.INFO, message, *args)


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
        fd, path = tempfile.mkstemp(dir=os.path.dirname(self._file), suffix='.json.tmp')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(data, f, indent=2)
            os.replace(path, self._file)
        finally:
            if os.path.exists(path):
                os.unlink(path)
        self._schedule = data
        self._last_state = None
        self._apply_current()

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
            _log_user_action('Display schedule applied: display %s (%s)', 'ON' if should_on else 'OFF', now_hm)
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
                try:
                    self._controller.display_is_on = should_on
                    self._last_state = should_on
                    _log_user_action('Scheduled display transition: display %s (%s)', 'ON' if should_on else 'OFF', now_hm)
                except Exception as e:
                    self._logger.warning('Schedule transition error: %s', e)


class ShareManager:
    """Manages persistent network share configurations and mount/unmount operations."""

    ALLOWED_SHARE_TYPES = ('smb', 'nfs')

    _IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.heif', '.heic', '.gif', '.bmp', '.tiff', '.webp'}
    _VIDEO_EXTS = {'.mp4', '.mkv', '.flv', '.mov', '.avi', '.webm', '.hevc', '.wmv', '.m4v', '.3gp'}

    def __init__(self, shares_file, pic_dir='', config_file=''):
        self._shares_file = shares_file
        self._selection_file = os.path.join(os.path.dirname(shares_file), 'share_selections.json')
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
        self._write_json(self._shares_file, shares)

    @staticmethod
    def _write_json(destination, data):
        fd, path = tempfile.mkstemp(dir=os.path.dirname(destination), suffix='.json.tmp')
        try:
            with os.fdopen(fd, 'w') as file:
                json.dump(data, file, indent=2)
            os.replace(path, destination)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    @staticmethod
    def _share_key(share):
        return json.dumps([share[key] for key in ('id', 'type', 'host', 'share')])

    def _saved_selections(self):
        try:
            with open(self._selection_file) as file:
                return json.load(file)
        except FileNotFoundError:
            return {}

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
            entry['access'] = self._folder_access(s['mountpoint']) if entry['mounted'] else None
            entry.setdefault('selected_folders', [])
            entry.setdefault('mobile_upload', False)
            result.append(entry)
        return result

    @staticmethod
    def _folder_access(path):
        if not os.access(path, os.R_OK | os.X_OK):
            return 'none'
        return 'rw' if os.access(path, os.W_OK | os.X_OK) else 'ro'

    def set_mobile_upload(self, share_id, enabled):
        shares = self._load()
        share = next((entry for entry in shares if entry['id'] == share_id), None)
        if share is None:
            raise UploadError('Share not found', 404)
        share['mobile_upload'] = enabled
        self._save(shares)

    def mobile_upload_targets(self):
        return [
            {'id': share['id'], 'mounted': os.path.ismount(os.path.realpath(share['mountpoint']))}
            for share in self._load() if share.get('mobile_upload') is True
        ]

    def mobile_upload_root(self, share_id):
        share = next((entry for entry in self._load() if entry['id'] == share_id), None)
        if not share or share.get('mobile_upload') is not True:
            raise UploadError('Mobile uploads are not allowed on this share', 403)
        root = os.path.realpath(share['mountpoint'])
        if not os.path.ismount(root):
            raise UploadError('This share is not mounted', 409)
        return root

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
        }
        share['selected_folders'] = self._saved_selections().get(self._share_key(share), [])
        self._logger.info('Adding share %s (%s %s:%s -> %s)', share_id, share_type, host, share_path, mountpoint)
        ok, msg = self._do_mount(share)
        self._logger.info('Add share %s: %s', share_id, 'OK' if ok else 'FAIL')
        shares.append(share)
        self._save(shares)
        if ok:
            self._restore_folder_links(share)
        return ok, msg

    def remove_share(self, share_id):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, "Share not found"
        self._logger.info('Removing share %s', share_id)
        selections = self._saved_selections()
        selections[self._share_key(share)] = share.get('selected_folders', [])
        self._write_json(self._selection_file, selections)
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
            return False, 'Share not found', [], None
        mountpoint = os.path.normpath(share['mountpoint'])
        if not os.path.ismount(mountpoint):
            return False, 'Share is not mounted', [], None
        if path:
            full = os.path.normpath(os.path.join(mountpoint, path))
            if not full.startswith(mountpoint + os.sep) and full != mountpoint:
                return False, 'Invalid path', [], None
        else:
            full = mountpoint
        if not os.path.isdir(full):
            return False, 'Path not found', [], None
        try:
            access = self._folder_access(full)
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
                    entries.append({'name': '¦ Share root (files directly in root)', 'path': '.',
                                    'has_children': False, 'photos': root_photos,
                                    'videos': root_videos, 'is_root': True, 'access': access})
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
                                'photos': photos, 'videos': videos, 'access': self._folder_access(child)})
            return True, 'ok', entries, access
        except PermissionError as e:
            return False, str(e), [], None

    def save_folders(self, share_id, folders):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, 'Share not found'
        if not self._pic_dir:
            return False, 'pic_dir not configured'
        old_folders = set(share.get('selected_folders', []))
        new_folders = set(folders)
        self._remove_symlinks(share_id, old_folders - new_folders)
        share['selected_folders'] = sorted(new_folders)
        self._save(shares)
        self._restore_folder_links(share)
        if new_folders:
            self._ensure_follow_links()
        return True, f'Saved {len(new_folders)} folders'

    def restore_mounted_folders(self):
        for share in self._load():
            self._restore_folder_links(share)

    def _restore_folder_links(self, share):
        folders = share.get('selected_folders', [])
        mountpoint = os.path.abspath(share['mountpoint'])
        if not folders or not self._pic_dir or not os.path.ismount(mountpoint):
            return
        link_dir = self._symlink_dir(share['id'])
        if os.path.islink(link_dir):
            self._logger.warning('Cannot restore share folders through linked directory %r', link_dir)
            return
        try:
            os.makedirs(link_dir, exist_ok=True)
        except OSError as error:
            self._logger.warning('Could not create playback folder %r: %s', link_dir, error)
            return
        restored = 0
        for rel in folders:
            src = os.path.normpath(os.path.join(mountpoint, rel))
            if os.path.commonpath((mountpoint, src)) != mountpoint or not os.path.isdir(src):
                self._logger.warning('Selected share folder unavailable: share=%r, path=%r', share['id'], rel)
                continue
            link = self._symlink_path(share['id'], rel)
            try:
                os.symlink(src, link)
                restored += 1
            except FileExistsError:
                if not os.path.islink(link) or os.path.realpath(link) != os.path.realpath(src):
                    self._logger.warning('Share folder link conflicts with existing path %r', link)
            except OSError as error:
                self._logger.warning('Could not restore share folder link %r: %s', link, error)
        if restored:
            _log_user_action('Restored %d playback folder links for share %r', restored, share['id'])
            self._ensure_follow_links()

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
        if not self._pic_dir or os.path.islink(self._symlink_dir(share_id)):
            return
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
        ok, message = self._do_mount(share)
        if ok:
            self._restore_folder_links(share)
        return ok, message

    def unmount_share(self, share_id):
        shares = self._load()
        share = next((s for s in shares if s['id'] == share_id), None)
        if not share:
            return False, "Share not found"
        return self._do_unmount(share)

    def _do_mount(self, share):
        mountpoint = share['mountpoint']
        if os.path.ismount(mountpoint):
            return True, 'Already mounted'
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
            self._logger.warning('Mount failed: %s', mountpoint)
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
            if pure_path == '/preview':
                self._serve_preview()
                return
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
                    file_size = len(page_bytes) if is_bytes else os.path.getsize(page)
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
            else:
                self._handle_controls(path_split[1])
                return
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

    def _handle_controls(self, query):
        ctrl = self.server._controller
        setters = self.server._setters
        params = dict(urlparse.parse_qsl(query, True))
        allow_empty = ('subdirectory', 'location_filter', 'tags_filter')
        mutates = any(key != 'all' and (value or key in allow_empty) for key, value in params.items())
        message = {}
        with self.server._controls_lock if mutates else nullcontext():
            for key, value in params.items():
                if key == 'all':
                    message.update((setting, getattr(ctrl, setting)) for setting in setters)
                    message['current_path'] = ctrl.get_current_path()
                elif key in dir(ctrl):
                    if value or key in allow_empty:
                        if value.lower() in ('true', 'on', 'yes'):
                            value = True
                        elif value.lower() in ('false', 'off', 'no'):
                            value = False
                        try:
                            if key in setters:
                                setattr(ctrl, key, value)
                                if key in _control_actions:
                                    _log_user_action('Controls: %s = %r', _control_actions[key], getattr(ctrl, key))
                            else:
                                getattr(ctrl, key)(**json.loads(value.replace("'", '"')))
                                if key in _control_actions:
                                    _log_user_action('Controls: %s requested', _control_actions[key])
                        except Exception as error:
                            if key in _control_actions:
                                _log_user_action('Controls: %s failed (%s)', _control_actions[key],
                                                 type(error).__name__, failed=True)
                            message['ERROR'] = 'Excepton:{}>{};'.format(key, error)
                    if key in setters:
                        message[key] = getattr(ctrl, key)
        self._send_json(200, message)

    def _serve_preview(self):
        ctrl = self.server._controller
        source = ctrl.get_photo_preview()
        current = ctrl.get_current_path()
        try:
            if source and source[0] == current:
                image = source[1]
                contents = self.server.photo_preview_bytes((current, id(image)), image)
            elif current and os.path.splitext(current)[1].lower() in ShareManager._VIDEO_EXTS:
                frame = os.path.splitext(current)[0] + '.1.frame'
                key = (frame, os.stat(frame).st_mtime_ns)
                contents = self.server.photo_preview_bytes(key, None, frame)
            else:
                raise FileNotFoundError
        except (OSError, ValueError):
            self.send_response(503)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Content-Length', str(len(contents)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(contents)

    def do_POST(self):
        if not self.do_AUTHHEAD():
            source_ip = self.client_address[0]
            self.server._logger.warning("Authentication failed for source IP: %s", source_ip)
            return
        try:
            pure_path = self.path.split("?")[0]
            if pure_path.startswith('/api/'):
                if pure_path == '/api/mobile-upload/stage':
                    with self.server._upload_lock:
                        self._stage_mobile_photo()
                    return
                if pure_path == '/api/upload':
                    self._send_json(405, {'ok': False, 'message': 'Use the mobile upload page'})
                    return
                content_length = int(self.headers.get('Content-Length', 0))
                if pure_path.startswith('/api/mobile-upload') and not 0 <= content_length <= 65536:
                    self._send_json(413, {'ok': False, 'message': 'Upload metadata is too large'})
                    return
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
        lock = self.server._mutation_locks.get(resource) if method in ('POST', 'DELETE') else None
        with lock if lock is not None else nullcontext():
            # Share mutations can update both shares.json and the main config.
            with self.server._config_lock if lock is not None and resource == 'shares' else nullcontext():
                self._dispatch_api(method, resource, parts[2:], data)

    def _dispatch_api(self, method, resource, sub_parts, data):
        if resource == 'config':
            self._api_config(method, sub_parts, data)
        elif resource == 'restart':
            self._api_restart(method)
        elif resource == 'rescan':
            self._api_rescan(method)
        elif resource == 'playback-folder':
            self._api_playback_folder(method, data)
        elif resource == 'playlist':
            self._api_playlist(method, sub_parts, data)
        elif resource == 'shares':
            self._api_shares(method, sub_parts, data)
        elif resource == 'network':
            self._api_network(method, data)
        elif resource == 'log':
            self._api_log(method, data)
        elif resource == 'upload':
            self._api_upload(method, sub_parts, data)
        elif resource == 'mobile-upload':
            self._api_mobile_upload(method, sub_parts, data)
        elif resource == 'schedule':
            self._api_schedule(method, data)
        else:
            self._send_json(404, {'error': 'Unknown API endpoint'})

    def _api_playlist(self, method, sub_parts, data):
        ctrl = self.server._controller
        if method == 'GET' and not sub_parts:
            self._send_json(200, ctrl.get_playlist(data.get('revision')))
        elif method == 'POST' and sub_parts == ['select']:
            try:
                index = data.get('index')
                if type(index) is not int:
                    raise ValueError('Playlist index must be an integer')
                ctrl.select_file(index, data.get('revision'))
                _log_user_action('Playlist item selected: position=%d', index + 1)
                self._send_json(200, {'ok': True})
            except (TypeError, ValueError, IndexError) as e:
                _log_user_action('Playlist item selection rejected', failed=True)
                self._send_json(400, {'ok': False, 'message': str(e)})
        else:
            self._send_json(405, {'error': 'Method not allowed'})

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
                    changed = []
                    for section in ('viewer', 'model', 'http'):
                        if section in data:
                            current = cfg.setdefault(section, {})
                            changed.extend(f'{section}.{key}' for key, value in data[section].items()
                                           if key not in current or current[key] != value)
                            current.update(data[section])
                    new_yaml = yaml.dump(cfg, allow_unicode=True, default_flow_style=False, sort_keys=False)
                    dir_ = os.path.dirname(config_file)
                    fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.yaml.tmp')
                    with os.fdopen(fd, 'w') as f:
                        f.write(new_yaml)
                    shutil.move(tmp, config_file)
                    _log_user_action('Configuration saved: changed settings=%r', sorted(changed))
                    self._send_json(200, {'ok': True, 'message': 'Saved – restart to apply changes'})
                except Exception as e:
                    _log_user_action('Configuration save failed (%s)', type(e).__name__, failed=True)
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
                    _log_user_action('Configuration save rejected: invalid YAML', failed=True)
                    self._send_json(400, {'error': 'Invalid YAML: {}'.format(e)})
                    return
                try:
                    dir_ = os.path.dirname(config_file)
                    fd, tmp = tempfile.mkstemp(dir=dir_, suffix='.yaml.tmp')
                    with os.fdopen(fd, 'w') as f:
                        f.write(content)
                    shutil.move(tmp, config_file)
                    _log_user_action('Configuration saved: YAML replaced')
                    self._send_json(200, {'ok': True, 'message': 'Config saved – restart to apply'})
                except Exception as e:
                    _log_user_action('Configuration save failed (%s)', type(e).__name__, failed=True)
                    self._send_json(500, {'error': str(e)})
            else:
                self._send_json(405, {'error': 'Method not allowed'})

    def _api_rescan(self, method):
        if method != 'POST':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        try:
            self._trigger_rescan()
            self._send_json(200, {'ok': True, 'message': 'Rescan started'})
        except Exception as e:
            self._send_json(500, {'error': str(e)})

    def _api_playback_folder(self, method, data):
        if method != 'POST':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        try:
            rel = str(data.get('path', '') or '').strip().strip('/\\')
            play_now = bool(data.get('play_now', True))
            continue_library = data.get('continue_library') is True
            if rel:
                safe = os.path.normpath(rel)
                if safe == '.' or safe.startswith('..') or os.path.isabs(safe):
                    self._send_json(400, {'ok': False, 'message': 'Invalid folder path'})
                    return
                target = os.path.normpath(os.path.join(self.server._pic_dir, safe))
                pic_root = os.path.normpath(self.server._pic_dir)
                if target != pic_root and not target.startswith(pic_root + os.sep):
                    self._send_json(400, {'ok': False, 'message': 'Folder is outside the library'})
                    return
                if not os.path.isdir(target):
                    self._send_json(404, {'ok': False, 'message': 'Folder does not exist'})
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
                ctrl.update_image_cache(force=continue_library)
            except Exception as e:
                self.server._logger.warning('Playback folder cache update failed: %s', e)
                if continue_library:
                    self._send_json(500, {'ok': False, 'message': 'Could not refresh the photo library'})
                    return
            folder_label = rel or 'entire library'
            playback_logger = self.server._playback_logger
            log_playback = logging.getLogger().level <= logging.WARNING
            if continue_library:
                try:
                    start_path = ctrl.go_to_library_folder(rel)
                except ValueError as e:
                    if log_playback:
                        playback_logger.warning('Start here rejected for folder %r: %s', folder_label, e)
                    self._send_json(404, {'ok': False, 'message': str(e)})
                    return
            else:
                ctrl.subdirectory = rel
                if play_now:
                    ctrl.next()
            if log_playback:
                if continue_library:
                    playback_logger.info(
                        'Start here: folder=%r, first file=%r, scope=entire library', folder_label, start_path
                    )
                elif play_now:
                    playback_logger.info('Play now: folder=%r', folder_label)
                else:
                    playback_logger.info('Apply playback folder: folder=%r', folder_label)
            count = 0
            try:
                count = ctrl.get_number_of_files()
            except Exception:
                pass
            self._send_json(200, {
                'ok': True,
                'path': '' if continue_library else rel,
                'files': count,
                'message': 'Playback switched'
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
            schedule = {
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
            }
            try:
                mgr.save(schedule)
            except OSError as e:
                _log_user_action('Display schedule save failed (%s)', type(e).__name__, failed=True)
                self._send_json(500, {'ok': False, 'error': 'Could not save display schedule'})
                return
            _log_user_action('Display schedule saved: %s', schedule)
            self._send_json(200, {'ok': True})
        else:
            self._send_json(405, {'error': 'Method not allowed'})

    def _api_restart(self, method):
        if method != 'POST':
            self._send_json(405, {'error': 'Method not allowed'})
            return
        _log_user_action('PhotoFrame restart requested from administration')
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
                _log_user_action('Add share: id=%r, success=%s', data.get('id', ''), ok, failed=not ok)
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
                _log_user_action('Remove share: id=%r, success=%s', share_id, ok, failed=not ok)
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'POST' and action == 'mount':
                ok, msg = mgr.mount_share(share_id)
                _log_user_action('Mount share: id=%r, success=%s', share_id, ok, failed=not ok)
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'POST' and action == 'unmount':
                ok, msg = mgr.unmount_share(share_id)
                _log_user_action('Unmount share: id=%r, success=%s', share_id, ok, failed=not ok)
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'GET' and action == 'browse':
                path = data.get('path', '')
                ok, msg, entries, access = mgr.browse(share_id, path)
                self._send_json(200 if ok else 400, {
                    'ok': ok, 'message': msg, 'entries': entries, 'access': access,
                })
            elif method == 'POST' and action == 'folders':
                folders = data.get('folders', [])
                ok, msg = mgr.save_folders(share_id, folders)
                _log_user_action('Save shared folders: id=%r, count=%d, success=%s',
                                 share_id, len(folders), ok, failed=not ok)
                if ok:
                    self._trigger_rescan()
                self._send_json(200 if ok else 400, {'ok': ok, 'message': msg})
            elif method == 'POST' and action == 'mobile-upload':
                if (self.headers.get('X-PhotoFrame-Upload') != '1' or not isinstance(data, dict)
                        or type(data.get('enabled')) is not bool):
                    self._send_json(400, {'ok': False, 'message': 'Invalid upload permission'})
                    return
                try:
                    mgr.set_mobile_upload(share_id, data['enabled'])
                except UploadError as error:
                    self._send_json(error.status, {'ok': False, 'message': str(error)})
                else:
                    _log_user_action('Mobile upload permission: share=%r, enabled=%s', share_id, data['enabled'])
                    self._send_json(200, {'ok': True})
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
                    with open(log_file, 'rb') as f:
                        size = f.seek(0, os.SEEK_END)
                        start = max(0, size - 256 * 1024)
                        f.seek(start)
                        tail = f.read(256 * 1024)
                    if start:
                        tail = tail.partition(b'\n')[2]
                    lines = tail.decode('utf-8', errors='replace').splitlines()[-300:]
                except Exception as e:
                    lines = ['(log read error: {})'.format(e)]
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
                    _action_logger.info('Log cleared from administration')
                    self._send_json(200, {'ok': True, 'message': 'Log cleared'})
                except Exception as e:
                    _log_user_action('Could not clear log (%s)', type(e).__name__, failed=True)
                    self._send_json(200, {'ok': False, 'message': str(e)})
            elif action == 'set_level':
                level_name = str(data.get('level', 'WARNING')).upper()
                if level_name not in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
                    self._send_json(400, {'ok': False, 'message': 'Invalid log level'})
                    return
                level = getattr(logging, level_name)
                label = 'off' if level == logging.CRITICAL else level_name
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
                        _action_logger.warning('Could not save log level (%s)', type(_e).__name__)
                        self._send_json(500, {'ok': False, 'message': 'Could not save log level'})
                        return
                root = logging.getLogger()
                old_level = logging.getLevelName(root.level)
                root.setLevel(level)
                _action_logger.info('Log level changed: %s to %s', old_level, label)
                self._send_json(200, {'ok': True, 'message': 'Log level: ' + label})
            elif action == 'set_enabled':
                enabled = bool(data.get('value', True))
                logging.getLogger().setLevel(logging.DEBUG if enabled else logging.CRITICAL)
                _action_logger.info('Logging %s from administration', 'enabled' if enabled else 'disabled')
                self._send_json(200, {'ok': True, 'message': 'Logging ' + ('enabled' if enabled else 'disabled')})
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
            action = data.get('action')
            known_actions = ('wifi_enable', 'wifi_disable', 'wifi_connect', 'set_eth')
            action_label = action if action in known_actions else 'unknown'
            try:
                _log_user_action('Network action requested: %s', action_label)
                result = self._net_apply(data)
                _log_user_action('Network action result: %s, success=%s', action_label,
                                 bool(result.get('ok')), failed=not result.get('ok'))
                self._send_json(200, result)
            except Exception as e:
                _log_user_action('Network action failed: %s (%s)', action_label, type(e).__name__, failed=True)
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
                return {'ok': ok, 'message': ('Wi-Fi enabled' if enable else 'Wi-Fi disabled') if ok else r.stderr.strip()}
            else:
                cmd = ['sudo', '-n', 'rfkill', 'unblock' if enable else 'block', 'wifi']
                r = sp.run(cmd, capture_output=True, text=True, timeout=10)
                ok = r.returncode == 0
                return {'ok': ok, 'message': ('Wi-Fi enabled' if enable else 'Wi-Fi disabled') if ok else r.stderr.strip()}

        elif action == 'wifi_connect':
            ssid = data.get('ssid', '').strip()
            password = data.get('password', '').strip()
            if not ssid:
                return {'ok': False, 'message': 'SSID must not be empty'}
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
                    return {'ok': True, 'message': 'Wi-Fi configuration added, wait for connection'}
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
                return {'ok': True, 'message': 'Network configuration saved'}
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
                return {'ok': True, 'message': 'dhcpcd.conf updated, network is restarting'}

        else:
            return {'ok': False, 'message': 'Unknown action: {}'.format(action)}

    def _api_upload(self, method, sub_parts, data):
        """Browse the playback library for the folder chooser."""
        upload_dir = self.server._upload_dir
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

    def _stage_mobile_photo(self):
        if self.headers.get('X-PhotoFrame-Upload') != '1':
            self._send_json(403, {'ok': False, 'message': 'Use the mobile upload page'})
            return
        try:
            self.connection.settimeout(45)
            result = self.server._mobile_upload.stage(
                self.headers.get('X-PhotoFrame-Share', ''),
                self.rfile,
                int(self.headers.get('Content-Length', 0)),
                urlparse.unquote(self.headers.get('X-PhotoFrame-Filename', 'photo')),
            )
            self._send_json(200, {'ok': True, **result})
        except UploadError as error:
            _log_user_action('Mobile photo preparation rejected: %s', error, failed=True)
            self._send_json(error.status, {'ok': False, 'message': str(error)})
        except (OSError, ValueError) as error:
            _log_user_action('Mobile photo preparation failed (%s)', type(error).__name__, failed=True)
            self._send_json(400, {'ok': False, 'message': 'Could not receive the photo'})

    def _api_mobile_upload(self, method, parts, data):
        uploader = self.server._mobile_upload
        try:
            if method == 'GET' and not parts:
                share = data.get('share')
                if share is None:
                    self._send_json(200, {'ok': True, 'shares': self.server._share_manager.mobile_upload_targets()})
                else:
                    folders, writable = uploader.browse(share, data.get('path', ''))
                    self._send_json(200, {'ok': True, 'folders': folders, 'writable': writable})
                return
            if method != 'POST' or len(parts) != 1:
                self._send_json(405, {'ok': False, 'message': 'Method not allowed'})
                return
            if self.headers.get('X-PhotoFrame-Upload') != '1':
                raise UploadError('Use the mobile upload page', 403)
            if not isinstance(data, dict):
                raise UploadError('Invalid upload request')
            share, path = data.get('share', ''), data.get('path', '')
            action = parts[0]
            if action in ('create-folder', 'rename-folder'):
                if action == 'create-folder':
                    result = uploader.create_folder(share, path, data.get('name'))
                else:
                    result = uploader.rename_folder(share, path, data.get('name'), data.get('folder_token'))
                _log_user_action('Mobile upload %s: share=%r, path=%r', action, share, result['path'])
                self._send_json(200, {'ok': True, **result})
            elif action == 'commit':
                items = data.get('items')
                if (
                    not isinstance(items, list) or not 1 <= len(items) <= 100
                    or any(not isinstance(item, dict) or not isinstance(item.get('token'), str) for item in items)
                ):
                    raise UploadError('Select between 1 and 100 photos')
                results, written = uploader.commit(share, path, items)
                rejected = sum(not entry['ok'] for entry in results)
                _log_user_action('Mobile upload: share=%r, folder=%r, saved=%d, rejected=%d',
                                 share, path or '.', written, rejected, failed=bool(rejected))
                if written:
                    self._trigger_rescan()
                self._send_json(200, {'ok': True, 'files': results})
            elif action == 'discard':
                tokens = data.get('tokens')
                if not isinstance(tokens, list) or len(tokens) > 100 or any(not isinstance(token, str) for token in tokens):
                    raise UploadError('Invalid photo selection')
                uploader.discard(tokens)
                self._send_json(200, {'ok': True})
            else:
                raise UploadError('Unknown upload action', 404)
        except UploadError as error:
            _log_user_action('Mobile upload rejected: %s', error, failed=True)
            self._send_json(error.status, {'ok': False, 'message': str(error)})
        except OSError as error:
            _log_user_action('Mobile upload share operation failed (%s)', type(error).__name__, failed=True)
            self._send_json(500, {'ok': False, 'message': 'Could not access the share'})

    def _trigger_rescan(self):
        ctrl = self.server._controller
        logger = logging.getLogger('interface_http.Rescan')
        # Keep scan status visible at the default WARNING setting.
        logger.setLevel(logging.INFO)

        def _do_rescan():
            started = time.monotonic()
            if logging.getLogger().level <= logging.WARNING:
                logger.info('Photo rescan started')
            try:
                ctrl.set_follow_links(True)
                stats = ctrl.update_image_cache(force=True)
                if stats is None:
                    return
                if logging.getLogger().level <= logging.WARNING:
                    logger.info(
                        'Photo rescan DB commit: candidates=%(candidates)d, files processed=%(files_processed)d, '
                        'files pending=%(pending)d, folders refreshed=%(folders_updated)d, '
                        'folders removed=%(folders_removed)d, files removed separately=%(files_removed)d, '
                        'missing-file cleanup=%(purge_status)s', stats
                    )
                ctrl.subdirectory = ctrl.subdirectory
                ctrl.next()
            except Exception:
                if logging.getLogger().level < logging.CRITICAL:
                    logger.exception('Photo rescan failed after %.1f seconds', time.monotonic() - started)
            else:
                if logging.getLogger().level <= logging.WARNING:
                    logger.info('Photo rescan completed in %.1f seconds', time.monotonic() - started)

        threading.Thread(target=_do_rescan, daemon=True).start()

    def end_headers(self):
        try:
            super().end_headers()
        except BrokenPipeError as e:
            self.connection.close()
            self.server._logger.error('httpserver error: {}'.format(e))


class InterfaceHttp(ThreadingMixIn, HTTPServer):
    daemon_threads = True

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
        self._request_slots = threading.BoundedSemaphore(8)
        self._controls_lock = threading.Lock()
        self._upload_lock = threading.Lock()
        self._config_lock = threading.Lock()
        self._mutation_locks = {
            'playlist': self._controls_lock,
            'playback-folder': self._controls_lock,
            'shares': self._upload_lock,
            'mobile-upload': self._upload_lock,
            'config': self._config_lock,
            'log': self._config_lock,
            'schedule': threading.Lock(),
            'network': threading.Lock(),
        }
        self._preview_lock = threading.Lock()
        self._preview_cache = None
        # Show explicit playback actions at the default WARNING setting.
        self._playback_logger = logging.getLogger('interface_http.Playback')
        self._playback_logger.setLevel(logging.INFO)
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
        self._mobile_upload = MobileUpload(self._share_manager, os.path.join(os.path.dirname(shares_file), '.mobile-uploads'))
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
        for handler in logging.getLogger().handlers:
            if isinstance(handler, logging.FileHandler):
                self._log_file = handler.baseFilename
                break
        self._auth = None
        if auth:
            self._auth = base64.b64encode(f"{username}:{password}".encode()).decode()
        # TODO check below works with all decorated methods.. seems to work
        controller_class = controller.__class__
        self._setters = [method for method in dir(controller_class)
                         if 'setter' in dir(getattr(controller_class, method))]
        t = threading.Thread(target=self.serve_forever)
        t.start()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()

    def photo_preview_bytes(self, key, image, frame=None):
        with self._preview_lock:
            if self._preview_cache is not None and self._preview_cache[0] == key:
                return self._preview_cache[1]
            if frame is not None:
                with Image.open(frame) as source:
                    preview = ImageOps.contain(source, (960, 960), method=Image.Resampling.BILINEAR)
            else:
                preview = ImageOps.contain(image, (960, 960), method=Image.Resampling.BILINEAR)
            with io.BytesIO() as data:
                preview.convert('RGB').save(data, format='JPEG', quality=82)
                result = data.getvalue()
            self._preview_cache = (key, result)
            return result

    def stop(self):
        self.shutdown()
        self.server_close()
