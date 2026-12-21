"""Run orchalyst.cmd under cmd.exe with controlled PATHs. Windows only."""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
import zipapp
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests import allow_program

ROOT = Path(__file__).resolve().parents[1]
# Report which interpreter the launcher chose, with which flags and arguments.
# "exit N" makes the archive exit with N, so the launcher must pass it through.
DIAGNOSTIC = """import json, sys
args = sys.argv[1:]
print(json.dumps({"exe": sys.executable, "version": sys.version_info[:2], "argv": args,
                  "flags": [sys.flags.isolated, sys.flags.no_site, sys.dont_write_bytecode]}))
if args[:1] == ["exit"]:
    sys.exit(int(args[1]))
"""
# A fake interpreter that answers the launcher's version probe as the version in its
# sidecar file, records every call, and reports its arguments when asked to run.
FAKE = """import json, sys
from pathlib import Path
me = Path(sys.argv[0])
spec = json.loads(me.with_suffix(".json").read_text(encoding="utf-8"))
args = sys.argv[1:]
with open(me.with_name("calls.jsonl"), "a", encoding="utf-8") as log:
    print(json.dumps({"exe": str(me), "args": args}), file=log)
if spec["require"]:
    if args[:1] != [spec["require"]]:
        sys.exit(1)
    args = args[1:]
if "-c" in args:
    sys.exit(tuple(spec["version"]) < (3, 10))
print(json.dumps({"fake": str(me), "args": args}))
"""
HINT = "orchalyst needs Python 3.10 or later, and none was found on PATH."
PROBE = ["-I", "-S", "-c", "import sys; sys.exit(sys.version_info < (3, 10))"]


def distlib_launcher():
    """pip's copy of the launcher that console scripts use: it runs the zip appended to it."""
    spec = importlib.util.find_spec("pip")
    if spec is None or not spec.submodule_search_locations:
        return None
    # sysconfig reads the build platform; platform.machine() can start "cmd /c ver".
    name = "t64-arm.exe" if sysconfig.get_platform() == "win-arm64" else "t64.exe"
    path = Path(next(iter(spec.submodule_search_locations))) / "_vendor/distlib" / name
    return path if path.is_file() else None


class FixtureTests(unittest.TestCase):
    def test_finding_the_launcher_stub_starts_no_process(self):
        # On Windows before Python 3.12, platform.machine() first runs "cmd /c ver", which
        # the suite guard refuses before a single fake interpreter exists.
        refused = AssertionError("starts cmd /c ver on Windows")
        with (
            patch("platform.uname", side_effect=refused),
            patch("platform.machine", side_effect=refused),
            patch("subprocess.Popen", side_effect=AssertionError("started a process")),
        ):
            distlib_launcher()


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
        self.real = Path(sys.executable).parent

    def fake(self, folder, name, version, require=""):
        """Create a fake interpreter at folder/name that reports the given version."""
        launcher = distlib_launcher()
        if launcher is None:
            self.skipTest("pip's distlib launcher is needed for fake interpreters")
        body = io.BytesIO()
        with zipfile.ZipFile(body, "w") as archive:
            archive.writestr("__main__.py", FAKE)
        shebang = b'#!"' + os.fsencode(sys.executable) + b'"\n'
        path = self.tmp / folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(launcher.read_bytes() + shebang + body.getvalue())
        spec = {"version": [int(part) for part in version.split(".")], "require": require}
        path.with_suffix(".json").write_text(json.dumps(spec), encoding="utf-8")
        return path

    def broken(self):
        """A folder whose candidates all fail the probe, as Microsoft Store aliases do."""
        for name in ("py.exe", "python3.15.exe", "python.exe"):
            fake = self.fake("broken", name, "3.9")
        return fake.parent

    def calls(self, fake):
        log = fake.with_name("calls.jsonl")
        if not log.exists():
            return []
        return [json.loads(line)["args"] for line in log.read_text(encoding="utf-8").splitlines()]

    def launch(self, *path, args=(), cwd=None, **extra):
        env = {
            "PATH": os.pathsep.join(map(str, path)),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
            "USERPROFILE": str(self.tmp),
            **extra,
        }
        launcher = self.app / "orchalyst.cmd"
        with allow_program(launcher):
            return subprocess.run(
                [str(launcher), *args], env=env, cwd=cwd or self.tmp,
                capture_output=True, text=True, timeout=60, check=False,
            )

    def chosen(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.splitlines()[0])

    def ran(self, fake, result, *args):
        """Assert that the launcher ran the archive through this fake, with these arguments."""
        self.assertEqual(
            self.chosen(result),
            {"fake": str(fake), "args": ["-I", "-S", "-B", str(self.app / "orchalyst.pyz"), *args]},
        )

    def assert_hint(self, result):
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn(HINT, result.stderr)

    def test_skips_failing_interpreters_and_passes_arguments_unchanged(self):
        result = self.chosen(
            self.launch(self.broken(), self.real, args=["two words", "bang!", "a!b!c"])
        )
        self.assertTrue(os.path.samefile(result["exe"], sys.executable))
        self.assertEqual(result["argv"], ["two words", "bang!", "a!b!c"])
        self.assertEqual(result["flags"], [1, 1, True])

    def test_the_archive_exit_code_passes_through(self):
        for code in (0, 1, 2, 3, 130):
            with self.subTest(code=code):
                result = self.launch(self.real, args=["exit", str(code)])
                self.assertEqual(result.returncode, code, result.stderr)
        # A variable named ERRORLEVEL replaces the real exit code in %errorlevel%.
        result = self.launch(self.real, args=["exit", "3"], ERRORLEVEL="0")
        self.assertEqual(result.returncode, 3, result.stderr)

    def test_no_qualifying_python_prints_the_install_hint(self):
        for path in ([self.broken()], [], [""]):
            with self.subTest(path=path):
                self.assert_hint(self.launch(*path, args=["--version"]))

    def test_versions_before_3_10_are_skipped(self):
        old = self.fake("old", "python.exe", "3.9")
        self.assert_hint(self.launch(old.parent))
        self.assertEqual(self.calls(old), [PROBE])
        new = self.fake("new", "python.exe", "3.10")
        self.ran(new, self.launch(old.parent, new.parent, args=["a"]), "a")

    def test_the_python_launcher_runs_with_minus_3(self):
        # The fake refuses to start without -3, as only py -3 guarantees a Python 3.
        py = self.fake("launcher", "py.exe", "3.12", require="-3")
        self.ran(py, self.launch(py.parent, self.real, args=["a"]), "a")
        self.assertEqual([call[0] for call in self.calls(py)], ["-3", "-3"])

    def test_path_order_comes_first_then_names_within_a_folder(self):
        first = self.fake("first", "python.exe", "3.12")
        later = self.fake("later", "python3.15.exe", "3.15")
        self.ran(first, self.launch(first.parent, later.parent))
        versioned = self.fake("first", "python3.12.exe", "3.12")
        self.ran(versioned, self.launch(first.parent, later.parent))
        py = self.fake("first", "py.exe", "3.12", require="-3")
        self.ran(py, self.launch(first.parent, later.parent))

    def test_quoted_entries_keep_their_semicolons(self):
        # Windows lets a quoted PATH entry name a folder whose name contains a semicolon.
        for folder in ("tools;py", "R&D;py (x86) !x"):
            with self.subTest(folder=folder):
                fake = self.fake(folder, "python.exe", "3.12")
                entry = '"' + str(fake.parent) + '"'
                self.ran(fake, self.launch(self.tmp / "none", entry, self.real))
        # Quotes around an entry without a semicolon are dropped as well.
        plain = self.fake("quoted plain", "python.exe", "3.12")
        self.ran(plain, self.launch('"' + str(plain.parent) + '"'))

    def test_a_quoted_drive_relative_entry_is_never_probed(self):
        # "C:;tools" means the folder ;tools under the current folder of drive C:.
        relative = self.fake(";tools", "python.exe", "3.12")
        later = self.fake("later", "python.exe", "3.12")
        drive = self.tmp.drive
        self.ran(later, self.launch('"' + drive + ';tools"', later.parent, cwd=self.tmp))
        self.assertEqual(self.calls(relative), [])
        self.ran(relative, self.launch('"' + str(relative.parent) + '"', later.parent))

    def test_absolute_check_accepts_drive_and_unc_folders_only(self):
        # Run the launcher's own check on each entry; it reads no file, so the UNC
        # server below never has to exist.
        lines = (ROOT / "orchalyst.cmd").read_text(encoding="ascii").splitlines()
        start = lines.index('  set "ABS="')
        end = next(i for i, line in enumerate(lines) if line.startswith("  if defined ABS for %%N"))
        cases = {
            "C:\\x": True, "C:/x": True, "C:\\": True, "C:\\;tools": True,
            "\\\\server\\share\\dir": True, "//server/share/dir": True,
            "C:": False, "C:x": False, "C:;tools": False, ".": False, "x": False, "\\x": False,
            "\\\\<\\C:\\x": False, "\\\\.\\C:\\x": False, "x<C:\\y": False,
        }
        entries = " ".join('"' + entry + '"' for entry in cases)
        harness = self.tmp / "check.cmd"
        harness.write_text(
            "\r\n".join([
                "@echo off", "setlocal DisableDelayedExpansion",
                "for %%D in (" + entries + ") do (",
                *lines[start:end],
                "  if defined ABS (echo accept %%~D) else echo reject %%~D",
                ")", "",
            ]),
            encoding="ascii",
        )
        with allow_program(harness):
            result = subprocess.run(
                [str(harness)], capture_output=True, text=True, timeout=60, check=False,
                env={
                    "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
                    "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
                },
            )
        verdicts = dict(line.split(" ", 1)[::-1] for line in result.stdout.splitlines())
        self.assertEqual(verdicts, {entry: "accept" if ok else "reject" for entry, ok in cases.items()})

    def test_extended_length_and_device_entries_are_skipped(self):
        # FOR treats ? as a wildcard, and these prefixes are not supported.
        later = self.fake("later", "python.exe", "3.12")
        for prefix in ("\\\\?\\", "\\\\.\\"):
            with self.subTest(prefix=prefix):
                self.ran(later, self.launch(prefix + str(self.real), later.parent))

    def test_a_caret_in_a_folder_name(self):
        caret = self.fake("caret^x", "python.exe", "3.12")
        self.ran(caret, self.launch(caret.parent))

    def test_a_malformed_path_hides_no_entry(self):
        fake = self.fake("after", "python.exe", "3.12")
        # An unmatched quote does not swallow the entries after it.
        self.ran(fake, self.launch('"' + str(self.tmp / "none"), fake.parent))
        # A bar is not a separator, so x|<folder> never names that folder.
        decoy = self.fake("decoy", "python.exe", "3.12")
        result = self.chosen(self.launch("x|" + str(decoy.parent), self.real))
        self.assertTrue(os.path.samefile(result["exe"], sys.executable))
        self.assertEqual(self.calls(decoy), [])

    def test_percent_signs_in_path_stay_literal(self):
        # cmd expands %NAME% again in anything passed through CALL.
        literal = self.fake("py%PICK%", "python.exe", "3.10")
        self.fake("py315", "python.exe", "3.15")
        self.ran(literal, self.launch(literal.parent, PICK="315"))
        bare = self.fake("50%full", "python.exe", "3.12")
        self.ran(bare, self.launch(bare.parent))

    def test_forward_slashes_are_absolute_too(self):
        fake = self.fake("forward", "python.exe", "3.12")
        for entry in (fake.parent.as_posix(), fake.parent.as_posix() + "/"):
            with self.subTest(entry=entry):
                self.chosen(self.launch(entry))

    def test_relative_path_entries_are_never_probed(self):
        # A relative entry resolves against the current folder, which may hold any program.
        result = self.launch(".", self.real.name, "C:", args=["--version"], cwd=self.real)
        self.assert_hint(result)
        self.chosen(self.launch(".", self.real, cwd=self.real))

    def test_an_empty_file_is_never_started(self):
        # Windows can open a dialog for an empty .exe, which would stall the launcher.
        empty = self.tmp / "empty/python.exe"
        empty.parent.mkdir()
        empty.touch()
        fake = self.fake("next", "python.exe", "3.12")
        self.ran(fake, self.launch(empty.parent, fake.parent))

    def test_missing_archive(self):
        (self.app / "orchalyst.pyz").unlink()
        result = self.launch(self.real, args=["--version"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("Place orchalyst.pyz next to this launcher.", result.stderr)

    def test_installed_python_launcher_selects_python_3(self):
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
