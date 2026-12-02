"""Staging and share writes for the mobile photo picker."""

import errno
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import time
from datetime import datetime

from PIL import Image, UnidentifiedImageError


CHUNK_SIZE = 1024 * 1024
MAX_PHOTO_BYTES = 64 * CHUNK_SIZE
MAX_STAGING_BYTES = 1024 * CHUNK_SIZE
STAGING_AGE = 2 * 60 * 60
PHOTO_FORMATS = {
    'JPEG': '.jpg', 'PNG': '.png', 'HEIF': '.heic', 'HEIC': '.heic',
}
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED = re.compile(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', re.IGNORECASE)


class UploadError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def valid_name(value):
    if not isinstance(value, str):
        raise UploadError('Enter a name')
    name = value.strip()
    if (
        not name or name.startswith('.') or name.endswith('.') or len(name.encode('utf-8')) > 200
        or INVALID_NAME.search(name) or WINDOWS_RESERVED.match(name)
    ):
        raise UploadError('Use a name without slashes, reserved characters or leading dots')
    return name


def remove_if_present(path):
    try:
        path.unlink()
    except FileNotFoundError:
        pass


class MobileUpload:
    def __init__(self, share_manager, staging_directory):
        self._shares = share_manager
        self._staging = Path(staging_directory)
        self._photos = {}
        self._new_folders = {}

    def _folder(self, share_id, relative_path, *, write=False):
        root = Path(self._shares.mobile_upload_root(share_id)).resolve()
        if not isinstance(relative_path, str) or relative_path.startswith('/') or '\\' in relative_path:
            raise UploadError('Invalid folder')
        folder = root
        for component in relative_path.split('/') if relative_path else ():
            if not component or component in ('.', '..') or component.startswith('.'):
                raise UploadError('Invalid folder')
            folder = folder / component
            if folder.is_symlink():
                raise UploadError('Linked folders cannot be upload destinations')
        if not folder.is_dir():
            raise UploadError('Folder does not exist', 404)
        if write and not os.access(folder, os.W_OK | os.X_OK):
            raise UploadError('This folder is read-only for PhotoFrame', 403)
        return folder

    def browse(self, share_id, relative_path):
        folder = self._folder(share_id, relative_path)
        with os.scandir(folder) as entries:
            names = sorted(
                (entry.name for entry in entries if not entry.name.startswith('.') and entry.is_dir(follow_symlinks=False)),
                key=str.casefold,
            )
        return names, os.access(folder, os.W_OK | os.X_OK)

    def create_folder(self, share_id, relative_path, name):
        self._prune()
        folder = self._folder(share_id, relative_path, write=True) / valid_name(name)
        try:
            folder.mkdir()
        except FileExistsError:
            raise UploadError('A folder or file with that name already exists', 409)
        path = '/'.join(filter(None, (relative_path, folder.name)))
        token = secrets.token_hex(16)
        self._new_folders[token] = (share_id, path, time.time())
        return {'path': path, 'folder_token': token}

    def rename_folder(self, share_id, relative_path, name, token):
        if not isinstance(token, str):
            raise UploadError('Only a folder created on this page can be renamed')
        created = self._new_folders.get(token)
        if not created or created[:2] != (share_id, relative_path) or time.time() - created[2] > STAGING_AGE:
            raise UploadError('Only a recently created folder can be renamed')
        parent = '/'.join(relative_path.split('/')[:-1])
        self._folder(share_id, parent, write=True)
        folder = self._folder(share_id, relative_path)
        renamed = folder.with_name(valid_name(name))
        if renamed == folder:
            return {'path': relative_path, 'folder_token': token}
        if any(folder.iterdir()):
            raise UploadError('Only an empty new folder can be renamed', 409)
        try:
            # Only empty folders created on this page are eligible for renaming.
            renamed.mkdir()
        except FileExistsError:
            raise UploadError('A folder or file with that name already exists', 409)
        try:
            folder.rmdir()
        except OSError:
            renamed.rmdir()
            raise
        path = '/'.join((*relative_path.split('/')[:-1], renamed.name))
        self._new_folders[token] = (share_id, path, time.time())
        return {'path': path, 'folder_token': token}

    def _prune(self):
        now = time.time()
        self._new_folders = {key: value for key, value in self._new_folders.items()
                             if now - value[2] <= STAGING_AGE}
        self._photos = {key: value for key, value in self._photos.items()
                        if now - value['time'] <= STAGING_AGE}
        size = 0
        for path in self._staging.glob('photo-*'):
            if path.is_file() and not path.is_symlink():
                stat = path.stat()
                if now - stat.st_mtime > STAGING_AGE:
                    path.unlink()
                else:
                    size += stat.st_size
        return size

    def stage(self, share_id, source, length, original_name):
        self._shares.mobile_upload_root(share_id)
        if not 0 < length <= MAX_PHOTO_BYTES:
            raise UploadError('Each photo must be between 1 byte and 64 MiB', 413)
        self._staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._prune() + length > MAX_STAGING_BYTES:
            raise UploadError('Upload staging is full. Save or discard the current selection first.', 507)
        token = secrets.token_hex(16)
        path = self._staging / ('photo-' + token)
        try:
            with path.open('xb') as file:
                remaining = length
                while remaining:
                    chunk = source.read(min(remaining, CHUNK_SIZE))
                    if not chunk:
                        raise UploadError('Transfer was interrupted')
                    file.write(chunk)
                    remaining -= len(chunk)
            extension, taken = self._photo_details(path)
        except Exception:
            remove_if_present(path)
            raise
        stem = INVALID_NAME.sub('_', Path(original_name).stem).strip(' .')[:48] or 'photo'
        if WINDOWS_RESERVED.match(stem):
            stem = 'photo-' + stem
        suggested = taken.strftime('%Y~%m~%d %H-%M-%S') if taken else stem
        self._photos[token] = {'share': share_id, 'time': time.time(), 'extension': extension}
        return {'token': token, 'name': suggested, 'extension': extension, 'has_date': taken is not None}

    @staticmethod
    def _photo_details(path):
        try:
            with Image.open(path) as image:
                extension = PHOTO_FORMATS.get(image.format)
                if not extension:
                    raise UploadError('Unsupported photo format', 415)
                image.verify()
            with Image.open(path) as image:
                timestamp = None
                try:
                    if image.format == 'PNG':
                        exif = Image.Exif()
                        if image.info.get('exif'):
                            exif.load(image.info['exif'])
                    else:
                        exif = image.getexif()
                    timestamp = exif.get_ifd(34665).get(36867) or exif.get(36867)
                except (ValueError, TypeError, OSError, SyntaxError, KeyError, IndexError):
                    pass
        except (UnidentifiedImageError, OSError, SyntaxError, RuntimeError, Image.DecompressionBombError):
            raise UploadError('The file is not a readable photo', 415)
        try:
            taken = datetime.strptime(str(timestamp).strip('\0 '), '%Y:%m:%d %H:%M:%S')
        except ValueError:
            taken = None
        return extension, taken

    def discard(self, tokens):
        for token in tokens:
            photo = self._photos.get(token)
            if photo and not photo.get('saved'):
                remove_if_present(self._staging / ('photo-' + token))
                del self._photos[token]

    def commit(self, share_id, relative_path, items):
        folder = self._folder(share_id, relative_path, write=True)
        self._prune()
        results = []
        written = 0
        for item in items:
            token = item['token']
            photo = self._photos.get(token)
            try:
                if not photo or photo['share'] != share_id:
                    raise UploadError('Photo preview expired. Select the photo again.')
                name = valid_name(item.get('name'))
                if photo.get('saved'):
                    if photo['request'] != (relative_path, name):
                        raise UploadError('This photo was already saved')
                    saved = photo['saved']
                else:
                    staged = self._staging / ('photo-' + token)
                    saved = self._save_photo(staged, folder, name, photo['extension'])
                    photo.update(saved=saved, request=(relative_path, name))
                    written += 1
                    remove_if_present(staged)
                results.append({'token': token, 'ok': True, 'name': saved})
            except UploadError as error:
                results.append({'token': token, 'ok': False, 'message': str(error)})
            except OSError:
                results.append({'token': token, 'ok': False, 'message': 'Could not write to the share'})
        return results, written

    @staticmethod
    def _save_photo(staged, folder, name, extension):
        with tempfile.NamedTemporaryFile(prefix='.photoframe-upload-', dir=folder) as temp:
            with staged.open('rb') as source:
                shutil.copyfileobj(source, temp, CHUNK_SIZE)
            temp.flush()
            try:
                os.fchmod(temp.fileno(), 0o644)
            except OSError as error:
                if error.errno not in (errno.EPERM, errno.ENOTSUP):
                    raise
            for number in range(1, 10000):
                suffix = '' if number == 1 else f'_{number}'
                target = folder / (name + suffix + extension)
                try:
                    os.link(temp.name, target)
                    return target.name
                except FileExistsError:
                    continue
                except OSError as error:
                    if error.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV):
                        raise
                    # Shares without hard-link support still reserve the final name exclusively.
                    try:
                        output = target.open('xb')
                    except FileExistsError:
                        continue
                    try:
                        with output, open(temp.name, 'rb') as ready:
                            shutil.copyfileobj(ready, output, CHUNK_SIZE)
                    except OSError:
                        remove_if_present(target)
                        raise
                    return target.name
        raise UploadError('Too many files with the same name', 409)
