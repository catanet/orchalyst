"""Keep every test away from the user's home, live CLI and daemon."""

import atexit
import os
import subprocess
import sys
from contextlib import ExitStack
from unittest.mock import patch

from .helpers import FAKE_AO, temp_env

_suite = ExitStack()
_suite.enter_context(temp_env())
atexit.register(_suite.close)
_programs = {str(FAKE_AO): True}


def allow_program(program):
    """Only the installer and CLI smoke tests need a real interpreter or zipapp."""
    return patch.dict(_programs, {os.fspath(program): True})


def _starts(line, argv):
    head = subprocess.list2cmdline(argv)
    return line == head or line.startswith(head + " ")


def _allowed(executable, argv):
    if isinstance(argv, str):
        # Windows passes one command line and usually no executable. Its first argument names
        # the program, and list2cmdline quotes any path with spaces, so match it exactly.
        return executable is None and (
            any(_starts(argv, [program]) for program in _programs)
            or _starts(argv, [sys.executable, str(FAKE_AO)])
        )
    return os.fsdecode(executable) in _programs and (
        not isinstance(argv, (list, tuple)) or os.fsdecode(argv[0]) in _programs
    )


def _guard(event, args):
    if event == "subprocess.Popen":
        executable, argv, _, _ = args
        if not _allowed(executable, argv):
            raise AssertionError(f"Unexpected test subprocess: {executable or argv}")


if os.name == "nt":
    _run = subprocess.run

    def _run_fake_ao(args, *rest, **kwargs):
        # Windows cannot start a script from its shebang line, so run the fake CLI with this
        # interpreter. The audit hook accepts only this exact pair.
        if isinstance(args, list) and args and os.fspath(args[0]) == str(FAKE_AO):
            args = [sys.executable, *args]
        return _run(args, *rest, **kwargs)

    _suite.enter_context(patch.object(subprocess, "run", _run_fake_ao))

sys.addaudithook(_guard)
