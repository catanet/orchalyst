"""Private state files: folders, files and locks only their owner can open, and their error."""

import errno
import json
import os
import stat
import sys
from contextlib import contextmanager


class Issue(Exception):
    pass


def private_dir(path):
    """Create a missing folder with exactly owner access. An existing folder is left as it is."""
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        return
    if sys.platform != "win32":
        # mkdir honors the umask, and a new folder without owner write access, such as one
        # created under umask 0277, would block every later apply.
        os.chmod(path, 0o700)


def write_private(file, record):
    with os.fdopen(
        os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as f:
        json.dump(record, f, ensure_ascii=True, indent=2)
        f.flush()
        os.fsync(f.fileno())


def check_path(file):
    """Refuse a state file reached through a symbolic link, or one that is not a regular file."""
    try:
        if file.parent.is_symlink() or file.is_symlink():
            raise Issue(f"Refusing a symbolic link in the path of {file}.")
        if file.exists() and not file.is_file():
            raise Issue(f"Expected a regular file: {file}.")
    except OSError:
        raise Issue(f"Cannot inspect {file}.") from None


def read_private(file):
    """Read the JSON object in a state file. None if there is no file."""

    def unique(pairs):
        # JSON readers keep only the last of two equal keys, which would hide a setting.
        record = dict(pairs)
        if len(record) != len(pairs):
            keys = [key for key, _ in pairs]
            twice = next(key for key in keys if keys.count(key) > 1)
            raise Issue(f'"{twice}" appears twice in one object in {file}.')
        return record

    check_path(file)
    try:
        # A Windows editor can save a byte order mark.
        record = json.loads(file.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise Issue(f"{file} is not valid JSON: line {exc.lineno}, column {exc.colno}.") from None
    except (OSError, ValueError, RecursionError):
        raise Issue(f"Cannot read {file}.") from None
    if not isinstance(record, dict):
        raise Issue(f"Expected one JSON object in {file}.")
    return record


def replace_private(file, record, verify=lambda: None):
    """Write beside the file, then swap the result in, so a failure leaves the old file whole."""
    check_path(file)
    temp = file.with_suffix(f".{os.urandom(8).hex()}.tmp")
    try:
        private_dir(file.parent)
        try:
            write_private(temp, record)
            verify()
            temp.replace(file)
        finally:
            temp.unlink(missing_ok=True)
    except OSError:
        raise Issue(f"Cannot write {file}. It was not changed.") from None


def remove_private(file):
    check_path(file)
    try:
        file.unlink(missing_ok=True)
    except OSError:
        raise Issue(f"Cannot remove {file}.") from None


# Windows locks are mandatory over their byte range, so lock a byte past anything in the file.
LOCK_OFFSET = 1 << 20


def lock_issue(lock, reason):
    return Issue(f"{reason}: {lock}. Nothing was changed.")


def take_lock(fd):
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def release_lock(fd):
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def contended(exc):
    if sys.platform == "win32":
        return exc.errno in (errno.EACCES, errno.EDEADLK)
    return isinstance(exc, BlockingIOError)


def open_lock(lock):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        return os.open(lock, flags, 0o600)
    except PermissionError:
        if sys.platform == "win32":
            raise
    # A file of this user's with no group or other access, such as one created under umask
    # 0277, is repaired in place so every holder keeps locking the same file.
    found = os.lstat(lock)
    if not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid() or found.st_mode & 0o077:
        raise PermissionError(lock)
    os.chmod(lock, 0o600)
    return os.open(lock, flags, 0o600)


@contextmanager
def hold_lock(lock, name, busy):
    """Hold the lock on a file, or refuse at once with busy(fd) while another process has it.

    The operating system releases the lock when its process exits, crash included, so a
    leftover lock file never blocks a later command and nothing has to guess at staleness.
    """
    try:
        if lock.parent.is_symlink() or lock.is_symlink():
            raise lock_issue(lock, f"Refusing a symlink in the {name} lock path")
        private_dir(lock.parent)
        fd = open_lock(lock)
    except PermissionError:
        remedy = "Make it readable and writable by your user only (chmod 600)"
        raise lock_issue(lock, f"Cannot open the {name} lock. {remedy}") from None
    except OSError:
        raise lock_issue(lock, f"Cannot open the {name} lock") from None
    try:
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, os.lstat(lock)):
                raise lock_issue(lock, f"Expected a regular {name} lock file")
            # The creating open honors the umask; set exactly owner read and write.
            if sys.platform != "win32" and stat.S_IMODE(opened.st_mode) != 0o600:
                os.fchmod(fd, 0o600)
            take_lock(fd)
        except OSError as exc:
            if contended(exc):
                raise Issue(busy(fd)) from None
            raise lock_issue(lock, f"Cannot take the {name} lock") from None
        try:
            yield fd
        finally:
            release_lock(fd)
    finally:
        os.close(fd)
