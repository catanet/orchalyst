#!/bin/sh
# Release template. scripts/build_release.py embeds the verified zipapp.
# curl -fsSL https://github.com/catanet/orchalyst/releases/latest/download/install.sh | sh
set -eu

# A truncated download must not run a partial installer.
main() {
    command -v python3 >/dev/null 2>&1 || {
        echo 'orchalyst requires Python 3.10 or later.' >&2
        exit 1
    }
    python3 -I -S - "$@" <<'PYTHON'
import base64
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

if sys.version_info < (3, 10):
    sys.exit("orchalyst requires Python 3.10 or later.")
if sys.argv[1:]:
    sys.exit("Usage: sh install.sh")
version = "@VERSION@"
expected = "@DIGEST@"
encoded = """
@PAYLOAD@
"""
if version.startswith("@"):
    sys.exit("Source template. Build with python3 scripts/build_release.py and use dist/install.sh.")
payload = base64.b64decode("".join(encoded.split()), validate=True)
if hashlib.sha256(payload).hexdigest() != expected:
    sys.exit("Installer payload is damaged. Download the release again.")

home = Path.home()
if not home.is_absolute() or home == Path("/"):
    sys.exit("Set HOME to your user home directory.")
root = home / ".orchalyst"
bin_dir = home / ".local/bin"
command = bin_dir / "orchalyst"
target = root / "orchalyst.pyz"
if root.is_symlink() or target.is_symlink():
    sys.exit("Refusing a redirected installation directory or payload.")
if command.is_symlink():
    if command.readlink() != target:
        sys.exit(f"Another installation owns {command}.")
elif command.exists():
    sys.exit(f"Refusing to overwrite {command}.")
if target.exists() and not (command.is_symlink() and command.readlink() == target):
    sys.exit(
        f"Unmanaged file at {target}. If it is the payload from a previous installation, "
        "remove it and rerun the installer."
    )

caller_mask = os.umask(0o077)
path_mode = 0o755 & ~caller_mask
if path_mode & 0o300 != 0o300 and not bin_dir.is_dir():
    sys.exit('The current umask prevents creating usable PATH directories. Run "umask 022" and retry.')

root.mkdir(mode=0o700, exist_ok=True)
os.umask(caller_mask)
for directory in (bin_dir.parent, bin_dir):
    try:
        directory.mkdir(mode=path_mode)
    except FileExistsError:
        if not directory.is_dir():
            raise
        continue
    # Default ACLs and inherited mode bits can affect mkdir independently of umask.
    actual_mode = stat.S_IMODE(directory.lstat().st_mode)
    if actual_mode & ~path_mode:
        directory.chmod(actual_mode & path_mode, follow_symlinks=False)
os.umask(0o077)
with tempfile.TemporaryDirectory(dir=root) as staging:
    candidate = Path(staging) / "orchalyst.pyz"
    candidate.write_bytes(payload)
    candidate.chmod(0o700)
    found = subprocess.check_output(
        [sys.executable, "-I", "-S", str(candidate), "--version"], text=True
    ).strip()
    if found != version:
        sys.exit("Version check failed before installation.")
    if command.is_symlink() and command.readlink() == target:
        candidate.replace(target)
    else:
        # A first installation must not overwrite an existing command or payload.
        os.link(candidate, target)
        try:
            command.symlink_to(target)
        except BaseException:
            if not command.is_symlink() or command.readlink() != target:
                target.unlink()
            raise
print(f"Installed orchalyst {version} at {command}")
if not any(Path(entry) == bin_dir for entry in os.get_exec_path()):
    print('Add this directory to your shell: export PATH="$HOME/.local/bin:$PATH"')
print("Run orchalyst to open the menu. Project settings are unchanged.")
PYTHON
}
main "$@"
