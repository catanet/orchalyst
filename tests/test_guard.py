"""Test isolation must not depend on which test module happens to load first."""

import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import FAKE_AO
from orchalyst import core


class GuardTests(unittest.TestCase):
    def test_suite_guard_is_active_without_per_test_patching(self):
        self.assertFalse(any(key.startswith("AO_") for key in os.environ))
        self.assertEqual(core.ROOT, Path.home() / ".orchalyst")
        self.assertEqual(core.LEGACY_ROOT, Path.home() / ".orch-policy")
        self.assertEqual(core.local_ao(), str(FAKE_AO))
        with self.assertRaisesRegex(AssertionError, "Unexpected test subprocess"):
            subprocess.run([sys.executable, "--version"], check=False)

    def test_each_module_imports_tests_before_application_code(self):
        # Without -t ., unittest imports test files as top-level modules.
        for path in Path(__file__).parent.rglob("test*.py"):
            with self.subTest(module=path.name):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                body = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
                guarded = False
                for statement in body:
                    if isinstance(statement, ast.ImportFrom):
                        modules = [statement.module or ""]
                    elif isinstance(statement, ast.Import):
                        modules = [name.name for name in statement.names]
                    else:
                        break
                    if modules[0].split(".")[0] == "tests" and not statement.col_offset:
                        guarded = True
                        break
                    if any(m.split(".")[0] not in sys.stdlib_module_names for m in modules):
                        break
                self.assertTrue(guarded, "Import tests before application code")
