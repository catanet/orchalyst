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
