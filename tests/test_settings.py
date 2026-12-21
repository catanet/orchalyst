"""Role settings: built-in defaults, the owner's changes and the files that hold them."""

import unittest

import tests  # noqa: F401 - installs the suite guard before application code loads
from orchalyst import core, files, settings


class ContractTests(unittest.TestCase):
    def test_core_shares_the_moved_names(self):
        # `except core.Issue` must catch what files and settings raise.
        for name in ("Issue", "private_dir", "write_private"):
            with self.subTest(name=name):
                self.assertIs(getattr(core, name), getattr(files, name))
        for name in ("FAMILIES", "AGENTS", "LEVELS", "parse_model"):
            with self.subTest(name=name):
                self.assertIs(getattr(core, name), getattr(settings, name))


if __name__ == "__main__":
    unittest.main()
