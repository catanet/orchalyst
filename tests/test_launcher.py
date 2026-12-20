"""Run orchalyst.cmd under cmd.exe with controlled PATHs. Windows only."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipapp
from pathlib import Path

from tests import allow_program

ROOT = Path(__file__).resolve().parents[1]
# Report which interpreter the launcher chose, with which flags and arguments.
DIAGNOSTIC = """import json, sys
print(json.dumps({"exe": sys.executable, "version": sys.version_info[:2], "argv": sys.argv[1:],
                  "flags": [sys.flags.isolated, sys.flags.no_site, sys.dont_write_bytecode]}))
"""
HINT = "orchalyst needs Python 3.10 or later, and none was found on PATH."


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class WindowsLauncherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        # cmd.exe treats spaces, ! and parentheses specially, so the launcher folder has all three.
        self.app = self.tmp / "app dir !x (y)"
        self.app.mkdir()
        shutil.copyfile(ROOT / "orchalyst.cmd", self.app / "orchalyst.cmd")
        source = self.tmp / "source"
        source.mkdir()
        (source / "__main__.py").write_text(DIAGNOSTIC, encoding="utf-8")
        zipapp.create_archive(source, self.app / "orchalyst.pyz")
        # An interpreter that fails the probe, as a Microsoft Store alias or Python 3.9 does.
        self.broken = self.tmp / "broken"
        self.broken.mkdir()
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        for name in ("python3.15.exe", "python.exe", "py.exe"):
            shutil.copyfile(system / "System32/whoami.exe", self.broken / name)
        self.real = Path(sys.executable).parent

    def launch(self, *path, args=(), cwd=None):
        env = {
            "PATH": os.pathsep.join(map(str, path)),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
            "USERPROFILE": str(self.tmp),
        }
        launcher = self.app / "orchalyst.cmd"
        with allow_program(launcher):
            return subprocess.run(
                [str(launcher), *args], env=env, cwd=cwd or self.tmp,
                capture_output=True, text=True, timeout=60, check=False,
            )

    def chosen(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_skips_failing_interpreters_and_passes_arguments_unchanged(self):
        result = self.chosen(
            self.launch(self.broken, self.real, args=["two words", "bang!", "a!b!c"])
        )
        self.assertTrue(os.path.samefile(result["exe"], sys.executable))
        self.assertEqual(result["argv"], ["two words", "bang!", "a!b!c"])
        self.assertEqual(result["flags"], [1, 1, True])

    def test_no_qualifying_python_prints_the_install_hint(self):
        for path in ([self.broken], [], [""]):
            with self.subTest(path=path):
                result = self.launch(*path, args=["--version"])
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(HINT, result.stderr)

    def test_relative_path_entries_are_never_probed(self):
        # A relative entry resolves against the current folder, which may hold any program.
        result = self.launch(".", self.real.name, args=["--version"], cwd=self.real)
        self.assertEqual(result.returncode, 2)
        self.assertIn(HINT, result.stderr)
        self.chosen(self.launch(".", self.real, cwd=self.real))

    def test_missing_archive(self):
        (self.app / "orchalyst.pyz").unlink()
        result = self.launch(self.real, args=["--version"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("Place orchalyst.pyz next to this launcher.", result.stderr)

    def test_py_launcher_selects_python_3(self):
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        py = system / "py.exe"
        if not py.is_file():
            self.skipTest("The Python launcher is not installed")
        with allow_program(py):
            probe = subprocess.run(
                [str(py), "-3", "-c", "import sys; print(sys.version_info >= (3, 10))"],
                capture_output=True, text=True, timeout=60, check=False,
            )
        if probe.stdout.strip() != "True":
            self.skipTest("The Python launcher finds no Python 3.10 or later")
        result = self.chosen(self.launch(self.tmp / "none", system))
        self.assertGreaterEqual(tuple(result["version"]), (3, 10))
