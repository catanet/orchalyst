"""Private state files: folders and files only their owner can open, and the error they raise."""

import json
import os
import sys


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
