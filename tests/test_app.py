"""The terminal and CLI share policy behavior. No daemon is required."""

import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests import allow_program
from orchalyst import core
from orchalyst.app import launcher, screens
from tests.test_policy import Fixture

launcher.load_vendor()
from orchalyst.app.display import clean, frame  # noqa: E402 - uses the bundled Rich above


class TerminalTests(unittest.TestCase):
    def test_control_sequences_are_literal(self):
        self.assertNotIn("\x1b", clean("x\x1b[31m"))
        self.assertNotIn("\n", clean("x\ny"))

    def test_home(self):
        with patch.dict(os.environ, {"NO_COLOR": "1", "WSL_DISTRO_NAME": "demo"}):
            s = frame(screens.home(), 80, 20)
        self.assertIn("demo", s)
        self.assertIn("Projects", s)
        self.assertIn("Restore a backup", s)
        self.assertNotIn("…", s)
        self.assertNotIn("\x1b", s)
        self.assertEqual(len(s.splitlines()), 20)

    def test_narrow_selection(self):
        menu = screens.home()
        menu.index = 6
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            s = frame(menu, 36, 9)
            self.assertIn("› Quit", s)
            self.assertTrue(menu.can_open)
            menu.offset = 0
            frame(menu, 36, 9)
            self.assertFalse(menu.can_open)

    def test_confirmation_defaults_to_cancel(self):
        f = Fixture()
        with patch.object(core, "Host", return_value=f), patch.object(core, "snapshot") as spy:
            page = screens.preview("p")
            self.assertEqual(page.items[page.index].action, "back")
            confirm = screens.open_page(page.items[-1])
            self.assertEqual(confirm.items[confirm.index].action, "back")
            spy.assert_not_called()
            f.p["config"]["autoInjectCI"] = True
            with self.assertRaisesRegex(screens.SetupFailure, "changed"):
                screens.open_page(confirm.items[-1])
            spy.assert_not_called()

    def test_fresh_preview_apply(self):
        f = Fixture()
        with patch.object(core, "Host", return_value=f), patch.object(core, "snapshot") as spy:
            preview = screens.preview("p")
            confirm = screens.open_page(preview.items[-1])
            receipt = screens.open_page(confirm.items[-1])
            self.assertIn("Saved", receipt.title)
            spy.assert_called_once()
            self.assertFalse(f.p["config"].get("autoReview"))

    def test_review_data(self):
        result = {
            "project": "demo",
            "issues": [],
            "reviews": [
                dict(
                    worker="demo-3",
                    pr=7,
                    source="agent",
                    status="completed",
                    pending=False,
                    hasReviewId=True,
                )
            ],
        }
        lines = str(screens.detail("test", result, True).lines)
        self.assertIn("#7", lines)
        self.assertIn("agent", lines)
        self.assertIn("GitHub review ID recorded", lines)

    @allow_program(sys.executable)
    def test_automation_no_ui_dependencies(self):
        code = "import sys;from orchalyst import cli;assert 'rich' not in sys.modules and 'prompt_toolkit' not in sys.modules"
        subprocess.run([sys.executable, "-S", "-B", "-c", code], check=True)
        result = subprocess.run(
            [sys.executable, "-S", "-B", "-m", "orchalyst"],
            input=b"",
            capture_output=True,
            check=True,
        )
        self.assertIn(b"usage: orchalyst", result.stdout)
        self.assertNotIn(b"\x1b", result.stdout)

    def test_loading_title_is_clean(self):
        import asyncio
        from types import SimpleNamespace
        from orchalyst.app import ui
        from tests.helpers import HOSTILE

        page = screens.Page("Projects")
        page.item(HOSTILE, "", "project")
        with (
            patch.object(ui, "home", return_value=page),
            patch.object(ui, "Application") as application,
            patch.object(ui, "open_page", return_value=page),
            patch.object(ui, "frame", return_value="") as render,
        ):
            app = application.return_value

            def press_enter():
                options = application.call_args.kwargs
                binding = next(b for b in options["key_bindings"].bindings if b.keys == ("c-m",))
                app.invalidate.side_effect = options["layout"].current_control.text
                app.create_background_task.side_effect = asyncio.run
                binding.handler(SimpleNamespace(app=app))

            app.run.side_effect = press_enter
            self.assertEqual(ui.run(), 0)
            self.assertEqual(render.call_args_list[0].args[3], "Loading " + clean(HOSTILE) + "…")
