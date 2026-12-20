"""Keep every test away from the user's home, live CLI and daemon."""

import atexit
import os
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


def _guard(event, args):
    if event == "subprocess.Popen":
        executable, argv, _, _ = args
        if os.fsdecode(executable) not in _programs or (
            isinstance(argv, (list, tuple)) and os.fsdecode(argv[0]) not in _programs
        ):
            raise AssertionError(f"Unexpected test subprocess: {executable}")


sys.addaudithook(_guard)
