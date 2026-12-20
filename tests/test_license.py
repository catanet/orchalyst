import unittest
from pathlib import Path

import tests  # noqa: F401 - installs the suite guard before anything else


ROOT = Path(__file__).resolve().parents[1]


class LicenseTests(unittest.TestCase):
    def test_license_has_mit_header_and_copyright(self):
        lines = (ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "MIT License")
        self.assertRegex(lines[2], r"^Copyright \(c\) \d{4}(?:-\d{4})? Catalyst$")

    def test_license_has_an_explicit_lf_attribute(self):
        self.assertIn("LICENSE text eol=lf", (ROOT / ".gitattributes").read_text().splitlines())

    def test_license_bytes_use_lf(self):
        data = (ROOT / "LICENSE").read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.endswith(b"\n"))
