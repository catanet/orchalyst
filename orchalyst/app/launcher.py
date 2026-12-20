"""Use the bundled UI dependencies only when entering the terminal app."""

import os
import sys


def load_vendor():
    # Keep the archive path intact when running from the release zipapp.
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "vendor")
    if path not in sys.path:
        sys.path.insert(0, path)


def launch():
    load_vendor()
    from .ui import run

    return run()
