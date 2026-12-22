import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from functools import cache
from modulefinder import ModuleFinder
from pathlib import Path
from unittest.mock import patch

from tests import allow_program
from tests.helpers import child_env
from scripts import vendor


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "orchalyst/vendor"


@cache
def importable():
    """Every module the program can import, including from inside a function."""
    finder = ModuleFinder([str(ROOT), str(VENDOR)], excludes=["rich.__main__"])  # Rich's own demo
    finder.import_hook("orchalyst.cli")
    return set(finder.modules)


class VendorRefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # refresh() resolves its own path, and on Windows that expands an 8.3 short
        # name such as RUNNER~1 in TEMP, so compare against the resolved form.
        root = Path(temp.name).resolve()
        self.dest = root / "orchalyst/vendor"
        self.dest.mkdir(parents=True)
        self.previous = self.dest.with_name(".vendor-previous")
        self.old = self.dest / "old.py"
        self.old.write_text("available = True", encoding="utf-8")
        (self.dest / "VENDORED.json").write_text("[]", encoding="utf-8")

        patches = (
            patch.object(vendor, "__file__", str(root / "scripts/vendor.py")),
            patch.object(vendor, "PACKAGES", ()),
            patch.object(vendor.subprocess, "run"),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_refresh_retries_interrupted_cleanup(self):
        remove = vendor.shutil.rmtree

        def interrupt_cleanup(path, *args, **kwargs):
            if path == self.previous:
                (self.previous / "VENDORED.json").unlink()
                raise OSError("cleanup interrupted")
            return remove(path, *args, **kwargs)

        with patch.object(vendor.shutil, "rmtree", side_effect=interrupt_cleanup):
            with self.assertRaisesRegex(OSError, "cleanup interrupted"):
                vendor.refresh()
        self.assertTrue((self.previous / self.old.name).is_file())
        self.assertTrue((self.dest / "VENDORED.json").is_file())

        vendor.refresh()
        self.assertTrue((self.dest / "VENDORED.json").is_file())
        self.assertFalse(self.previous.exists())

    def test_refresh_requests_universal_python_wheels(self):
        with patch.object(vendor.subprocess, "run") as download:
            vendor.refresh()
        download.assert_called_once()
        (command,) = download.call_args.args
        self.assertEqual(command[:4], [sys.executable, "-m", "pip", "download"])
        arguments = list(zip(command, command[1:]))
        self.assertIn(("--platform", "any"), arguments)
        self.assertIn(("--implementation", "py"), arguments)

    def test_refresh_restores_previous_tree_when_publication_fails(self):
        rename = Path.rename

        def interrupt_publish(source, target):
            if target == self.dest and source.name == self.dest.name:
                raise OSError("publication failed")
            return rename(source, target)

        with patch.object(Path, "rename", interrupt_publish):
            with self.assertRaisesRegex(OSError, "publication failed"):
                vendor.refresh()
        self.assertEqual(self.old.read_text(encoding="utf-8"), "available = True")
        self.assertTrue((self.dest / "VENDORED.json").is_file())
        self.assertFalse(self.previous.exists())

        vendor.refresh()
        self.assertTrue((self.dest / "VENDORED.json").is_file())
        self.assertFalse(self.old.exists())


class VendoredDependenciesTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((VENDOR / "VENDORED.json").read_text(encoding="utf-8"))

    def test_manifest_matches_pins_and_vendor_tree(self):
        self.assertEqual(
            self.manifest,
            [
                dict(name=name, module=module, version=version, sha256=digest)
                for name, module, version, digest in vendor.PACKAGES
            ],
        )
        expected = {"LICENSES", "VENDORED.json"}
        for entry in self.manifest:
            module = entry["module"]
            info = entry["name"].replace("-", "_") + "-" + entry["version"] + ".dist-info"
            self.assertTrue((VENDOR / module / "__init__.py").is_file())
            self.assertTrue((VENDOR / info / "METADATA").is_file())
            expected.update({module, info})
        self.assertEqual({p.name for p in VENDOR.iterdir()} - {"__pycache__"}, expected)

    def test_each_package_has_a_license(self):
        for entry in self.manifest:
            name = entry["name"]
            with self.subTest(package=name):
                licenses = (VENDOR / "LICENSES" / name).iterdir()
                self.assertTrue(any(p.is_file() and p.stat().st_size for p in licenses))

    def test_the_program_can_import_every_package(self):
        used = {name.partition(".")[0] for name in importable()}
        for entry in self.manifest:
            with self.subTest(package=entry["name"]):
                self.assertIn(entry["module"], used)

    def test_nothing_imports_the_markdown_module_of_rich(self):
        # It needs markdown-it-py, which is not shipped, so the app would stop at the import.
        self.assertNotIn("rich.markdown", importable())

    def test_only_the_app_loads_vendored_dependencies(self):
        code = textwrap.dedent("""
            import sys
            from pathlib import Path

            root, *modules = sys.argv[1:]
            vendored = Path(root) / "orchalyst/vendor"
            sys.path.insert(0, root)
            from orchalyst import cli

            try:
                cli.run(["--version"])
            except SystemExit as exc:
                assert exc.code == 0
            else:
                raise AssertionError("Expected the CLI version flag to exit")
            assert str(vendored) not in sys.path
            assert not set(modules).intersection(sys.modules)

            from orchalyst.app import launcher
            launcher.load_vendor()
            from orchalyst.app import ui

            assert callable(ui.run)
            for name in ("rich", "prompt_toolkit"):
                assert Path(sys.modules[name].__file__).is_relative_to(vendored)
        """)
        with tempfile.TemporaryDirectory() as home, allow_program(sys.executable):
            subprocess.run(
                [
                    sys.executable, "-I", "-S", "-B", "-c", code, str(ROOT),
                    *(entry["module"] for entry in self.manifest),
                ],
                cwd=home,
                env=child_env(home, LANG="C.UTF-8"),
                capture_output=True,
                check=True,
                timeout=10,
            )
