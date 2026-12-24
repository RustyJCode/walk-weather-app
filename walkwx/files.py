"""Files and folders, done the same way on Linux and Windows.

Where things live:

    Linux    settings  ~/.config/walkwx/config.toml
             memory    ~/.local/state/walkwx/   (what was sent; also the log)
    Windows  settings  %APPDATA%\\walkwx\\config.toml
             memory    %LOCALAPPDATA%\\walkwx\\   (what was sent; also log.txt)
"""
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

WINDOWS = os.name == "nt"

if WINDOWS:
    import msvcrt
else:
    import fcntl

LOCK_TIMEOUT = 120   # seconds to wait for another walkwx run to finish (Windows)


def config_dir():
    if WINDOWS:
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "walkwx"
    return Path.home() / ".config" / "walkwx"


def state_dir():
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "walkwx"
    return Path.home() / ".local" / "state" / "walkwx"


def log_path():
    return state_dir() / "log.txt"


@contextmanager
def locked(path):
    """Hold an exclusive lock on `path` (a small lock file) while inside."""
    with open(path, "a+b") as f:
        if not WINDOWS:
            fcntl.flock(f, fcntl.LOCK_EX)       # released when the file closes
            yield
            return
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def replace(src, dst, tries=5):
    """os.replace, retried briefly on Windows, where a virus scanner or the
    search indexer can hold a just-written file open for a moment."""
    for attempt in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not WINDOWS or attempt == tries - 1:
                raise
            time.sleep(0.2 * (attempt + 1))


def _sync_folder(folder):
    if WINDOWS:
        return          # Windows can't open a folder like this; NTFS journals the rename
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_text_safely(path, text, private=False):
    """Write the whole file to disk before swapping it in, so a crash or power
    cut leaves either the old file or the new one, never half of one.
    private=True: readable by this user only (Linux; Windows keeps a user's
    AppData folders private already)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    if private and not WINDOWS:
        os.chmod(tmp, 0o600)        # in case an old .tmp had looser permissions
    replace(tmp, path)
    _sync_folder(path.parent)


def save_json(path, data):
    write_text_safely(path, json.dumps(data, indent=1, sort_keys=True))


def readable_by_others(path):
    """True if other users on this computer could read the file (Linux only:
    Windows permissions work differently, and AppData is private)."""
    if WINDOWS:
        return False
    return bool(os.stat(path).st_mode & 0o077)
