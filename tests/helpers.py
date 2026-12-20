"""Isolated test homes and a synthetic Orchestrator CLI."""

import os
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from orchalyst import core

FAKE_AO = Path(__file__).resolve().parent / "fixtures/bin/ao"
_ALLOWED = (
    "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "COMSPEC",
    "PATHEXT", "PYTHONIOENCODING", "PYTHONUTF8", "TZ",
)


def python_bin(home):
    """Expose the current interpreter without adding its siblings to PATH."""
    directory = home / "bin"
    directory.mkdir()
    (directory / "python3").symlink_to(sys.executable)
    return str(directory)


@contextmanager
def temp_env():
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        env = {k: v for k, v in os.environ.items() if k in _ALLOWED}
        path = [str(FAKE_AO.parent)]
        if os.name != "nt":
            path.append(python_bin(home))
        env.update(
            PATH=os.pathsep.join(path),
            HOME=str(home),
            USERPROFILE=str(home),
            PYTHONDONTWRITEBYTECODE="1",
        )
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(core, "ROOT", home / ".orchalyst"),
            patch.object(core, "LEGACY_ROOT", home / ".orch-policy"),
        ):
            yield home



def written(root):
    """Paths an operation left under root, apart from the reusable per-project apply locks."""
    if not root.exists():
        return []
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if not re.fullmatch(r"apply-[0-9a-f]{64}\.lock", path.name)
    )

HOSTILE = "demo\x1b]0;title\x07\x1b[2J\x9b31m\x85\x9d\u202e\u2066\u2028\u2029\r\n\tend"
