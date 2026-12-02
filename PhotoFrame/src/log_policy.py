"""Size and retention policy for every PhotoFrame-owned log."""

import argparse
from contextlib import contextmanager
import fcntl
import logging
import os
from pathlib import Path
import re
import sys


MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_LOG_FILES = 3  # Includes the active file.
READ_BYTES = 64 * 1024


class RollingLog:
    def __init__(self, path):
        self.path = Path(path).expanduser().absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            prefix = self.path.name + '.'
            for entry in self.path.parent.iterdir():
                suffix = entry.name[len(prefix):]
                if entry.name.startswith(prefix) and suffix.isdecimal() and int(suffix) >= MAX_LOG_FILES:
                    entry.unlink()
            for index in range(MAX_LOG_FILES):
                path = self._file(index)
                if path.is_file() and path.stat().st_size > MAX_LOG_BYTES:
                    with path.open('r+b') as file:
                        file.seek(-MAX_LOG_BYTES, os.SEEK_END)
                        tail = file.read()
                        file.seek(0)
                        file.write(tail)
                        file.truncate()

    @contextmanager
    def _locked(self):
        # A stable lock survives renames without creating another log file.
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _file(self, index):
        return self.path if index == 0 else self.path.with_name(f'{self.path.name}.{index}')

    def _rotate(self):
        for index in range(MAX_LOG_FILES - 1, 0, -1):
            source = self._file(index - 1)
            if source.exists():
                source.replace(self._file(index))
        if MAX_LOG_FILES == 1 and self.path.exists():
            self.path.unlink()

    def write(self, data):
        with self._locked():
            for start in range(0, len(data), MAX_LOG_BYTES):
                chunk = data[start:start + MAX_LOG_BYTES]
                if self.path.exists() and self.path.stat().st_size + len(chunk) > MAX_LOG_BYTES:
                    self._rotate()
                with self.path.open('ab') as file:
                    file.write(chunk)

    def migrate_service_logs(self):
        pattern = re.compile(r'PhotoFrame_\d{8}_\d{6}\.log')
        for path in sorted(self.path.parent.iterdir()):
            if not pattern.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            with path.open('rb') as previous:
                while True:
                    chunk = previous.read(READ_BYTES)
                    if not chunk:
                        break
                    self.write(chunk)
            path.unlink()


class BoundedFileHandler(logging.FileHandler):
    def __init__(self, path):
        super().__init__(os.path.expanduser(path), encoding='utf-8', delay=True)
        self._log = RollingLog(self.baseFilename)
        self.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))

    def emit(self, record):
        try:
            self._log.write((self.format(record) + self.terminator).encode('utf-8', errors='backslashreplace'))
        except Exception:
            self.handleError(record)


def main():
    parser = argparse.ArgumentParser(description='Write a bounded PhotoFrame log from standard input')
    parser.add_argument('path')
    parser.add_argument('--tee', action='store_true', help='also copy input to standard output')
    parser.add_argument('--migrate-service-logs', action='store_true')
    args = parser.parse_args()
    log = RollingLog(args.path)
    if args.migrate_service_logs:
        log.migrate_service_logs()
    while True:
        chunk = sys.stdin.buffer.read1(READ_BYTES)
        if not chunk:
            break
        log.write(chunk)
        if args.tee:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()


if __name__ == '__main__':
    main()
