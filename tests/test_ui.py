"""Frame layout and background reads without connecting to a daemon."""

import asyncio
import io
import os
import re
import time
import unittest
from argparse import Namespace
from threading import Event, current_thread
from unittest.mock import patch

import tests  # noqa: F401 - installs the suite guard before application imports
from orchalyst import __version__, core
from orchalyst.app import launcher, screens

launcher.load_vendor()
from orchalyst.app import display, ui  # noqa: E402 - uses the bundled terminal libraries
from prompt_toolkit.application import Application
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput
from scripts import capture_app


class FrameTests(unittest.TestCase):
    def test_tiny_terminal_uses_one_line(self):
        page = screens.home()
        self.assertEqual(display.frame(page, 80, 3), "Enlarge the terminal")
        self.assertFalse(page.can_open)

    def test_wrapped_body_keeps_its_indent(self):
        page = screens.Page("Text")
        page.line("First line followed by several words that need more room.")
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            lines = display.frame(page, 30, 12).splitlines()
        body = [line for line in lines[3:-2] if line.strip()]
        self.assertGreater(len(body), 1)
        self.assertTrue(all(line.startswith("  ") for line in body))
        self.assertEqual(" ".join(line.strip() for line in body), page.lines[0][0])

    def test_body_treats_terminal_controls_as_literal_text(self):
        page = screens.Page("Text")
        page.line("chat\x1b]0;title\x07")
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            output = display.frame(page, 80, 10)
        self.assertIn("chat]0;title", output)
        self.assertNotIn("\x1b", output)
        self.assertNotIn("\x07", output)

    def test_enabled_review_triggers_warn_without_color(self):
        changes = [screens.change_line(f"{key} = True") for key in screens.REVIEW_LABELS]
        page = screens.confirm(Namespace(project="p", action="restore"), changes)
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            output = display.frame(page, 80, 12)
        self.assertIn("WARNING: Auto review PRs: on", output)
        self.assertIn("WARNING: Workers request a built-in review: on", output)
        self.assertNotIn("\x1b", output)


class CaptureTests(unittest.TestCase):
    def test_every_svg_fragment_reference_is_defined(self):
        with patch.dict(os.environ):
            generated = capture_app.render()
        committed = (capture_app.ROOT / ".github/assets/terminal.svg").read_text(encoding="utf-8")
        for name, svg in (("generated", generated), ("committed", committed)):
            with self.subTest(name):
                referenced = set(re.findall(r"url\(#([^)]+)\)", svg))
                self.assertIn("orch-line-0", referenced)
                self.assertEqual(referenced - set(re.findall(r'\bid="([^"]+)"', svg)), set())

    def test_the_committed_home_screen_shows_the_current_version(self):
        committed = (capture_app.ROOT / ".github/assets/terminal.svg").read_text(encoding="utf-8")
        self.assertIn(f"v{__version__}", committed)


class ReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_dismisses_daemon_read_and_allows_another_page(self):
        started = Event()
        release = Event()
        finished = Event()

        def open_page(item):
            if item.action == "slow":
                try:
                    self.assertTrue(current_thread().daemon)
                    started.set()
                    release.wait(5)
                finally:
                    finished.set()
            return screens.Page(item.title)

        with patch.object(ui, "open_page", side_effect=open_page):
            pending = asyncio.create_task(ui.read_page(screens.Entry("Old", "", "slow")))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                page = await ui.read_page(screens.Entry("New", "", "fast"))
                self.assertEqual(page.title, "New")
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 2))


class SizedOutput(DummyOutput):
    size = Size(rows=24, columns=80)

    def get_size(self):
        return self.size


class KeyTests(unittest.TestCase):
    def drive(self, scenario, open_page, *, size=Size(rows=24, columns=80)):
        output = SizedOutput()
        output.size = size
        failures = []
        completed = False
        rendered = ""

        def capture(*args):
            nonlocal rendered
            rendered = display.frame(*args)
            return rendered

        with create_pipe_input() as pipe:
            def application(**kwargs):
                app = Application[None](**kwargs, input=pipe, output=output)

                async def expect(text):
                    # Bound the wait by time: before Python 3.13 the Windows clock ticks every
                    # 15.6 ms, so asyncio ends shorter sleeps at once.
                    deadline = time.monotonic() + 2
                    while text not in rendered:
                        if time.monotonic() > deadline:
                            self.fail(f"Expected {text!r} in terminal frame:\n{rendered}")
                        await asyncio.sleep(0.01)

                def press(*keys):
                    app.key_processor.feed_multiple([KeyPress(key) for key in keys])
                    app.key_processor.process_keys()

                def resize(rows, columns):
                    output.size = Size(rows, columns)
                    app.invalidate()

                async def check():
                    nonlocal completed
                    try:
                        await asyncio.wait_for(scenario(press, expect, resize), 8)
                        completed = True
                    except Exception as exc:
                        failures.append(exc)
                    finally:
                        if not app.is_done:
                            app.exit()

                def start_check():
                    app.create_background_task(check())

                def unhandled(loop, context):
                    # By default the application prints the error and waits for Enter.
                    failures.append(context.get("exception") or RuntimeError(context["message"]))
                    app.exit()

                app._handle_exception = unhandled
                app.pre_run_callables.append(start_check)
                return app

            with patch.object(ui, "Application", application), patch.object(
                ui, "open_page", open_page
            ), patch.object(ui, "frame", capture), patch.dict(os.environ, {"NO_COLOR": "1"}):
                ui.run()

        if failures:
            raise failures[0]
        self.assertTrue(completed, "The terminal exited before the key sequence finished")

    def test_resize_refits_selection_and_page_keys_move_by_visible_rows(self):
        async def scenario(press, expect, resize):
            await expect("› Projects")
            press(Keys.Up)
            await expect("› Quit")
            resize(8, 40)
            await expect("↑↓  Enter")
            await expect("› Quit")
            press(Keys.PageUp)
            await expect("› PR reviews")
            press(Keys.PageUp)
            await expect("› Projects")
            press(Keys.PageDown)
            await expect("› Restore a backup")

        self.drive(scenario, screens.open_page)

    def test_enter_reveals_hidden_focus_before_opening(self):
        calls = []

        def open_page(item):
            calls.append(item.action)
            page = screens.Page("Text")
            for n in range(12):
                page.line(f"Change {n}")
            page.item("Done", "", "back")
            return page

        async def scenario(press, expect, _resize):
            await expect("› Projects")
            press(Keys.ControlM)
            await expect("› Done")
            press(Keys.PageUp)
            await expect("Change 6")
            press(Keys.ControlM)
            await expect("› Done")
            self.assertEqual(calls, ["projects"])
            press(Keys.ControlM)
            await expect("› Projects")

        self.drive(scenario, open_page, size=Size(10, 80))

    def test_five_row_confirmation_requires_every_wrapped_row(self):
        args = Namespace(project="p", action="setup")
        first = "First change"
        changed = "Change the current routing to the displayed model and use the proposed effort."
        last = "WARNING: Auto review PRs: on"
        confirm = screens.confirm(args, [(first, ""), (changed, ""), (last, "warn")])
        applied = Event()

        def open_page(item, **kwargs):
            if item.action == "apply":
                applied.set()
                return screens.Page("Saved")
            return confirm

        async def scenario(press, expect, resize):
            await expect("› Projects")
            press(Keys.ControlM)
            await expect("› Cancel")
            press(Keys.Down)
            await expect("› Apply setup")
            press(Keys.ControlM)
            await expect("Save these changes")
            self.assertFalse(applied.is_set())
            press(Keys.PageDown, Keys.PageDown, Keys.PageDown, Keys.PageDown, Keys.PageDown)
            await expect("WARNING: Auto review PRs: on")
            press(Keys.ControlM)
            await expect("› Apply setup")
            press(Keys.ControlM)
            await expect("created.")
            self.assertFalse(applied.is_set())
            press(Keys.PageDown)
            await expect("First change")
            press(Keys.PageDown)
            await expect("Change the current routing")
            press(Keys.PageDown)
            await expect("proposed effort")
            press(Keys.PageDown)
            await expect("WARNING: Auto review PRs: on")
            press(Keys.ControlM)
            await expect("› Apply setup")
            resize(5, 65)
            await expect("PgUp/PgDn to review before applying")
            press(Keys.ControlM)
            await expect("Save these changes")
            self.assertFalse(applied.is_set())
            press(Keys.PageDown)
            await expect("created.")
            press(Keys.PageDown)
            await expect("First change")
            press(Keys.PageDown)
            await expect("Change the current routing")
            press(Keys.PageDown)
            await expect("proposed effort")
            press(Keys.PageDown)
            await expect("WARNING: Auto review PRs: on")
            press(Keys.ControlM)
            await expect("› Apply setup")
            press(Keys.ControlM)
            await expect("Saved")
            self.assertTrue(applied.is_set())

        self.drive(scenario, open_page, size=Size(5, 60))

    def test_esc_discards_read_without_unlocking_newer_read(self):
        started = [Event(), Event()]
        release = [Event(), Event()]
        finished = Event()
        calls = []

        def open_page(item):
            attempt = len(calls)
            calls.append(item.action)
            started[attempt].set()
            release[attempt].wait(4)
            if attempt == 0:
                finished.set()
            return screens.Page(("Old result", "New result")[attempt])

        async def scenario(press, expect, _resize):
            try:
                await expect("› Projects")
                press(Keys.ControlM)
                self.assertTrue(await asyncio.to_thread(started[0].wait, 2))
                press(Keys.Escape, Keys.ControlM)
                self.assertTrue(await asyncio.to_thread(started[1].wait, 2))
                await expect("Loading Projects")
                release[0].set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 2))
                press(Keys.Down)
                await asyncio.sleep(0.05)
                await expect("› Projects")
                release[1].set()
                await expect("New result")
                self.assertEqual(calls, ["projects", "projects"])
            finally:
                for event in release:
                    event.set()

        self.drive(scenario, open_page)

    def test_write_waits_for_dismissed_preview_and_ignores_dismissal_keys(self):
        preview_started = Event()
        release_preview = Event()
        write_started = Event()
        release_write = Event()
        args = Namespace(project="p", action="setup")

        def setup(options):
            if options.apply:
                write_started.set()
                release_write.wait(4)
            else:
                preview_started.set()
                release_preview.wait(4)
            return 0

        def open_page(item, **kwargs):
            if item.action == "projects":
                page = screens.Page("Preview")
                page.item("Refresh this preview", "", "toggle")
                page.item("Continue", "", "confirm", (args, [("Change routing", "")]))
                return page
            if item.action == "toggle":
                screens.setup_output(Namespace(apply=False), io.StringIO())
                return screens.Page("Dismissed preview")
            return screens.open_page(item, **kwargs)

        async def scenario(press, expect, _resize):
            try:
                await expect("› Projects")
                press(Keys.ControlM)
                await expect("› Refresh this preview")
                press(Keys.ControlM)
                self.assertTrue(await asyncio.to_thread(preview_started.wait, 2))
                press(Keys.Escape, Keys.Down, Keys.ControlM)
                await expect("› Cancel")
                press(Keys.Down, Keys.ControlM)
                await expect("Waiting for the previous read")
                self.assertFalse(write_started.is_set())
                release_preview.set()
                self.assertTrue(await asyncio.to_thread(write_started.wait, 2))
                await expect("Saving and verifying")
                press("q", Keys.ControlC, Keys.Escape, Keys.Backspace)
                await asyncio.sleep(0.05)
                await expect("Saving and verifying")
                release_write.set()
                await expect("Saved")
                press(Keys.Escape)
                await expect("› Projects")
            finally:
                release_preview.set()
                release_write.set()

        with patch.object(core, "setup", side_effect=setup):
            self.drive(scenario, open_page)

    def test_a_refused_preview_opens_the_error_page(self):
        def open_page(item):
            if item.action == "projects":
                page = screens.Page("Projects")
                page.item("Preview p", "", "preview", ("p", None))
                return page
            return screens.open_page(item)

        async def scenario(press, expect, _resize):
            await expect("› Projects")
            press(Keys.ControlM)
            await expect("› Preview p")
            press(Keys.ControlM)
            await expect("Unable to complete")
            await expect("Synthetic refusal.")
            press(Keys.ControlM)
            await expect("› Preview p")

        with patch.object(core, "setup", side_effect=core.Issue("Synthetic refusal.")):
            self.drive(scenario, open_page)

    def test_toggle_keeps_cursor(self):
        def open_page(item):
            page = screens.Page("Preview")
            page.item("Go back", "", "back")
            page.item("Alignment on" if item.action == "toggle" else "Alignment off", "", "toggle")
            return page

        async def scenario(press, expect, _resize):
            await expect("› Projects")
            press(Keys.ControlM)
            await expect("› Go back")
            press(Keys.Down, Keys.ControlM)
            await expect("› Alignment on")

        self.drive(scenario, open_page)
