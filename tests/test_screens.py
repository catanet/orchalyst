"""Preview, confirmation and recovery with synthetic policy data."""

import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tests.helpers import temp_env
from tests.test_cli import NextTurn
from tests.test_policy import Fixture, catalog
from orchalyst import cli, core, settings
from orchalyst.app import screens
from orchalyst.settings import Edit

EMPTY = {"version": 1, "defaults": {}, "projects": {}}


class ScreenTests(unittest.TestCase):
    def test_alignment_and_changes_are_carried_into_confirmation(self):
        fixture = Fixture()
        with patch.object(core, "Host", return_value=fixture):
            without_alignment = screens.preview("p")
            preview = screens.preview("p", align=True)
            confirm = screens.open_page(preview.items[-1])

        switch = next(line for line in preview.lines if line[0].startswith("Switch idle chat "))
        self.assertIn(fixture.live["id"], switch[0])
        self.assertEqual(switch[1], "warn")
        self.assertIn(switch, confirm.lines)
        self.assertFalse(any("Switch idle chat" in line for line, _ in without_alignment.lines))
        for label in (
            "Auto review PRs: off",
            "Workers request a built-in review: off",
            "Orchestrator instructions: managed block updated",
            "reviewer codex/unset/unset -> claude-code/claude-opus-5-5/max",
        ):
            self.assertIn((label, ""), preview.lines)
            self.assertIn((label, ""), confirm.lines)

    def test_every_change_that_turns_bypass_on_is_a_warning(self):
        """The engine's lines can say where a mode comes from, before and after the change."""
        auto, bypass = "auto", "bypass-permissions"

        def config(shared, orchestrator, worker):
            return {
                "agentConfig": {"permissions": shared},
                "orchestrator": {"agentConfig": {"permissions": orchestrator}},
                "worker": {"agentConfig": {"permissions": worker}},
            }

        for old, new, lines in (
            (("", auto, auto), ("", auto, bypass), ["WARNING: worker approval auto -> bypass-permissions"]),
            ((bypass, auto, "default"), (bypass, auto, ""), [
                "WARNING: worker approval default -> bypass-permissions (project-wide)",
            ]),
            (("", "", ""), ("", bypass, ""), [
                "WARNING: orchestrator approval unset -> bypass-permissions",
                "WARNING: worker approval unset -> bypass-permissions (from the orchestrator)",
            ]),
            ((bypass, "", ""), (bypass, bypass, bypass), [
                "orchestrator approval bypass-permissions (project-wide) -> bypass-permissions",
                "worker approval bypass-permissions (project-wide) -> bypass-permissions",
            ]),
            (("", bypass, bypass), ("", bypass, auto), ["worker approval bypass-permissions -> auto"]),
            (("", auto, auto), ("", auto, "default"), ["worker approval auto -> default"]),
        ):
            with self.subTest(old=old, new=new):
                shown = [screens.change_line(line) for line in core.changes(config(*old), config(*new))]
                self.assertEqual(shown, [
                    (line, "warn" if line.startswith("WARNING: ") else "") for line in lines
                ])

    def test_restore_names_backup_date_and_warns_when_review_triggers_turn_on(self):
        fixture = Fixture()
        fixture.p["config"].update(autoReview=False, workersRequestReview=False)
        timestamp = datetime(2026, 12, 2, 1, 23, 45, tzinfo=timezone.utc)
        local_date = timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "p-20261202T012345123456Z.json"
            original = {"autoReview": True, "workersRequestReview": True}
            path.write_text(
                json.dumps({
                    "project": "p",
                    "rootHash": core.digest(fixture.p["path"]),
                    "expectedHash": core.digest(core.capture(fixture.p["config"], core.FIRST_MANAGED)),
                    "originalHash": core.digest(original),
                    "before": original,
                    "oldSession": None,
                    "targetSession": None,
                }),
                encoding="utf-8",
            )
            os.utime(path, (0, 0))
            with patch.object(core, "Host", return_value=fixture), patch.object(
                core, "backup_dirs", return_value=[path.parent]
            ):
                entry = screens.backups("p").items[0]
                self.assertEqual(entry.title, local_date)
                self.assertIn(path.name, entry.hint)
                preview = screens.open_page(entry)
                confirm = screens.open_page(preview.items[-1])

        for page in (preview, confirm):
            self.assertIn(("Restore from backup: " + local_date, "strong"), page.lines)
            self.assertIn(("WARNING: Auto review PRs: on", "warn"), page.lines)
            self.assertIn(("WARNING: Workers request a built-in review: on", "warn"), page.lines)

    def test_empty_projects_requires_success_on_all_hosts(self):
        ready = {"host": "local", "projects": [], "warnings": []}
        failed = {"host": "wsl:demo", "projects": [], "warnings": ["project ls: not running (exit 1)"]}
        empty = ("No registered projects found.", "muted")
        with patch.object(core, "inventory_rows", return_value=[ready, failed]):
            page = screens.project_list()
            self.assertNotIn(empty, page.lines)
            self.assertIn(("Start Orchestrator on this host, then retry.", "muted"), page.lines)
        with patch.object(core, "inventory_rows", return_value=[ready]):
            self.assertIn(empty, screens.project_list().lines)

    def test_error_remedies(self):
        entry = screens.Entry("Backup", "", "preview", ("p", "/synthetic/backup.json"))
        for exc, remedy in (
            (core.Issue("Orchestrator CLI not found"), "Install Orchestrator"),
            (core.Issue("call project.get: not running (exit 1)"), "Start Orchestrator"),
            (json.JSONDecodeError("Invalid JSON", "", 0), "Choose a readable backup"),
        ):
            with self.subTest(remedy=remedy):
                page = screens.error_page(exc, entry)
                (hint,) = (line for line, style in page.lines if style == "muted")
                self.assertTrue(hint.startswith(remedy))

    def test_a_backup_the_engine_refuses_shows_where_to_choose_another(self):
        remedy = ("Choose a readable backup from Restore a backup on this host.", "muted")
        with tempfile.TemporaryDirectory() as temp, patch.object(
            core, "ROOT", Path(temp)
        ), patch.object(core, "Host", return_value=Fixture()):
            (core.ROOT / "backups").mkdir()
            for name in ("backups/p-20261202T012345123456Z.json", "elsewhere.json"):
                path = core.ROOT / name
                path.write_text("{", encoding="utf-8")
                entry = screens.Entry("Backup", "", "preview", ("p", str(path)))
                with self.subTest(name=name):
                    with self.assertRaises(screens.SetupFailure) as refused:
                        screens.open_page(entry)
                    page = screens.error_page(refused.exception, entry)
                    self.assertEqual(page.lines, [(str(refused.exception), "warn"), remedy])

    def test_a_refused_preview_shows_the_notes_that_explain_it(self):
        notes = [
            "codex: call agent.models: not signed in (exit 1)",
            "Unverified families: astra, sol, terra",
        ]
        fixture = Fixture()
        claude = {name: m for name, m in catalog().items() if m["agent"] == "claude-code"}
        entry = screens.Entry("p", "", "preview", ("p", None))
        with temp_env(), patch.object(core, "Host", return_value=fixture), patch.object(
            fixture, "catalog", return_value=(claude, notes)
        ):
            with self.assertRaises(screens.SetupFailure) as refused:
                screens.open_page(entry)
        page = screens.error_page(refused.exception, entry)
        self.assertIn("worker: codex does not offer astra at max.", str(refused.exception))
        self.assertEqual(
            page.lines, [(text, "warn") for text in (str(refused.exception), *notes)]
        )

    def test_apply_failure_reports_the_backup_and_notes_but_no_planned_setting(self):
        note = "AGENTS.md points outside the project. Not inspected."
        fixture = Fixture()
        for cause in (core.Issue("Synthetic write refused."), OSError("Synthetic failure.")):
            name = type(cause).__name__
            with self.subTest(name), tempfile.TemporaryDirectory() as temp, patch.object(
                core, "ROOT", Path(temp)
            ), patch.object(core, "Host", return_value=fixture), patch.object(
                fixture, "catalog", return_value=(catalog(), [note])
            ), patch.object(core, "write_config", side_effect=cause):
                preview = screens.preview("p")
                confirmation = screens.open_page(preview.items[-1])
                apply = confirmation.items[-1]
                with self.assertRaises(screens.SetupFailure) as failure:
                    screens.open_page(apply)
                error = screens.error_page(failure.exception, apply)
                (backup,) = (Path(temp) / "backups").glob("*.json")
                planned = [line for line, _ in preview.lines if line.startswith("Bypass permissions")]
                self.assertTrue(planned)
                self.assertEqual(error.title, "Unable to complete")
                reason = str(cause) if name == "Issue" else name
                self.assertTrue(error.lines[0][0].startswith(reason), error.lines[0])
                self.assertEqual(error.lines[1:], [
                    (note, "warn"),
                    ("Backup written: " + str(backup), "warn"),
                    ("Check current settings before retrying or restoring.", "muted"),
                ])

    def test_apply_heading_reflects_setup_and_restore_status(self):
        for action in ("setup", "restore"):
            for result, heading in ((0, "Saved"), (1, "Incomplete")):
                with self.subTest(action=action, result=result), patch.object(
                    core, "setup", return_value=result
                ) as setup:
                    args = Namespace(project="p", action=action, apply=False)
                    entry = screens.Entry("Apply " + action, "", "apply", args)
                    receipt = screens.open_page(entry)
                    setup.assert_called_once_with(Namespace(project="p", action=action, apply=True))
                    self.assertEqual(receipt.title, f"{heading}  /  p")

    def test_incomplete_receipt_shows_whether_the_engine_saved_or_withheld(self):
        pending = core.pending_message("p")
        busy = Fixture()
        busy.live.update(status="working", activity={"state": "active"})
        cases = (
            ("saved, busy chat", busy, {}, [
                ("Chat p-1 not switched: busy, unavailable or would require changing agent", "warn"),
                ("Project settings saved and verified.", "warn"),
                ("Apply again once the chat is idle on the target agent, or switch it yourself.", "muted"),
            ]),
            ("saved, switch pending", Fixture(), {"align": lambda *args, **kwargs: False}, [
                ("Settings saved and verified.", "warn"), (pending, "warn"),
            ]),
            ("withheld, switch pending", Fixture(), {
                "read_pending": lambda marker: {"record": 1},
                "reconcile_pending": lambda record, live: (True, None),
            }, [
                (pending, "warn"),
                ("Project settings not saved yet. Waiting for the chat switch to become visible.", "warn"),
            ]),
        )
        for name, fixture, engine, expected in cases:
            args = Namespace(project="p", action="setup", align_idle=True, apply=False)
            with self.subTest(name), tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
                stack.enter_context(patch.object(core, "ROOT", Path(temp)))
                stack.enter_context(patch.object(core, "Host", return_value=fixture))
                for attribute, value in engine.items():
                    stack.enter_context(patch.object(core, attribute, value))
                receipt = screens.apply(args)
                self.assertEqual(receipt.title, "Incomplete  /  p")
                for line in expected:
                    self.assertIn(line, receipt.lines)
                text = [line for line, _ in receipt.lines]
                saved = name.startswith("saved")
                self.assertEqual(any("saved and verified" in line for line in text), saved)
                self.assertEqual(any(line.startswith("Backup written: ") for line in text), saved)
                self.assertEqual(("Workers request a built-in review: off", "") in receipt.lines, saved)
                self.assertFalse([line for line in text if " = " in line or line.startswith("note:")])
                self.assertFalse([line for line in text if "APPLY" in line or "Chat alignment" in line])

    def test_withheld_receipt_does_not_show_planned_settings_as_applied(self):
        class Recorded(NextTurn):
            writes = 0
            reads = 0
            busy_after = None

            def call(self, action, **kw):
                if action == "session.get":
                    self.reads += 1
                    if self.busy_after is not None and self.reads > self.busy_after:
                        return {"session": {**self.live, "status": "working", "activity": {"state": "active"}}}
                if action == "project.configure":
                    self.writes += 1
                return super().call(action, **kw)

        def queued_restore(fixture, temp):
            # An aligned setup that lands at once, then a restore whose switch waits for a turn.
            with patch.object(NextTurn, "cli", Fixture.cli):
                screens.apply(Namespace(project="p", action="setup", align_idle=True, apply=False))
            assert not fixture.p["config"].get("autoReview") and not fixture.p["config"].get("workersRequestReview")
            (backup,) = (Path(temp) / "backups").glob("*.json")
            return Namespace(project="p", action="restore", backup=str(backup), align_idle=True, apply=False)

        def busy_at_preflight(fixture, temp):
            # Both triggers are on; the chat turns busy after the plan reads it.
            fixture.busy_after = 1
            return Namespace(project="p", action="setup", align_idle=True, apply=False)

        cases = (
            ("restore waiting for a switch", queued_restore,
             "Settings not saved. Wait for the chat switch before retrying.",
             ("WARNING: Auto review PRs: on", "WARNING: Workers request a built-in review: on",
              "applied record removed")),
            ("setup deferred at preflight", busy_at_preflight,
             "Settings unchanged. Idle chat deferred (busy).",
             ("Auto review PRs: off", "Workers request a built-in review: off",
              "Orchestrator instructions: managed block updated",
              "WARNING: worker approval auto -> bypass-permissions",
              "reviewer codex/unset/unset -> claude-code/claude-opus-5-5/max")),
        )
        for name, prepare, outcome, planned in cases:
            fixture = Recorded()
            with self.subTest(name), tempfile.TemporaryDirectory() as temp, patch.object(
                core, "ROOT", Path(temp)
            ), patch.object(core, "Host", return_value=fixture):
                args = prepare(fixture, temp)
                before, writes = json.loads(json.dumps(fixture.p["config"])), fixture.writes
                receipt = screens.apply(args)
                self.assertEqual(fixture.p["config"], before)
                self.assertEqual(fixture.writes, writes)
                text = [line for line, _ in receipt.lines]
                self.assertEqual(receipt.title, "Incomplete  /  p")
                self.assertIn((outcome, "warn"), receipt.lines)
                self.assertIn(
                    ("Proposed changes not applied. Project settings are unchanged.", "warn"),
                    receipt.lines,
                )
                self.assertTrue([line for line in text if line.startswith("Backup written: ")])
                for label in planned:
                    self.assertNotIn(label, text)
                self.assertFalse([line for line in text if line.startswith("Switch idle chat")])
                self.assertFalse([line for line in text if line.startswith("Bypass permissions")])
                self.assertNotIn("Existing conversations may need an idle refresh for new rules.", text)
                if name.startswith("restore"):
                    self.assertIn((core.pending_message("p"), "warn"), receipt.lines)
                    self.assertTrue([line for line in text if line.startswith("Switch pending: idle chat p-1 ")])
                else:
                    self.assertFalse([line for line in text if "idle chat p-1" in line])

    def test_a_restore_that_changes_only_the_applied_record_can_be_applied(self):
        fixture = Fixture()
        original = json.loads(json.dumps(fixture.p["config"]))
        question = "Save these changes on this host?"
        with temp_env(), patch.object(core, "Host", return_value=fixture):
            confirm = screens.open_page(screens.preview("p").items[-1])
            self.assertEqual(confirm.lines[0], (question + " A private backup will be created.", "warn"))
            screens.open_page(confirm.items[-1])
            (backup,) = (core.ROOT / "backups").glob("*.json")
            fixture.p["config"] = original
            preview = screens.preview("p", str(backup))
            confirm = screens.open_page(preview.items[-1])
            receipt = screens.open_page(confirm.items[-1])
            self.assertIsNone(settings.load_applied(core.ROOT, "p"))
            # The project did not change, so no backup was written or promised.
            self.assertEqual(list((core.ROOT / "backups").glob("*.json")), [backup])
        self.assertEqual(confirm.lines[0], (question, "warn"))
        self.assertEqual(receipt.title, "Saved  /  p")
        for page in (preview, confirm, receipt):
            self.assertIn(("applied record removed", ""), page.lines)
        self.assertIn(("No changes to the project", ""), receipt.lines)

    def test_receipt_warns_when_a_restore_turns_a_review_trigger_on(self):
        def restore(args, buf, *, on_start=None):
            buf.write("p restore APPLY\n  workersRequestReview = True\n  verified complete project config\n")
            return 0

        args = Namespace(project="p", action="restore", apply=False)
        with patch.object(screens, "setup_output", side_effect=restore):
            receipt = screens.apply(args)
        self.assertEqual(receipt.title, "Saved  /  p")
        self.assertEqual(receipt.lines[:2], [
            ("WARNING: Workers request a built-in review: on", "warn"),
            ("Project settings saved and verified.", ""),
        ])

    def test_a_change_to_bypass_is_a_warning_from_preview_to_receipt(self):
        fixture = Fixture()
        fixture.p["config"]["orchestrator"] = {"agentConfig": {"permissions": "bypass-permissions"}}
        config = settings.edit(EMPTY, None, Edit(roles={"orchestrator": {"approval": "default"}}))
        with temp_env(), patch.object(core, "Host", return_value=fixture):
            settings.save(core.ROOT, config, EMPTY)
            preview = screens.preview("p")
            confirm = screens.open_page(preview.items[-1])
            receipt = screens.open_page(confirm.items[-1])
        self.assertEqual(receipt.title, "Saved  /  p")
        meaning = (
            "Bypass permissions lets agents act without asking you. It is orchalyst's built-in default. "
        )
        command = "orchalyst config --project p --worker --approval"
        keep = f"To leave approvals as they are: {command} keep"
        change = f"To change it: {command} default, then run setup again."
        for page, advice in ((preview, keep), (confirm, keep), (receipt, change)):
            with self.subTest(page.title):
                self.assertIn(("WARNING: worker approval auto -> bypass-permissions", "warn"), page.lines)
                self.assertIn(("orchestrator approval bypass-permissions -> default", ""), page.lines)
                self.assertIn((meaning + advice, "warn"), page.lines)


class DetailTests(unittest.TestCase):
    def inspected(self, config):
        """The stored inventory row of a project checked against these settings."""
        return {
            "project": "p",
            "profile": "adaptive",
            "defaults": {role: ("codex", "gpt-6.3-astra", "max") for role in core.ROLES},
            "settings": settings.as_dict(settings.resolve(config, "p")),
            "sessions": [],
            "notes": [],
            "issues": [],
        }

    def test_details_show_the_settings_and_what_is_overridden(self):
        config = settings.edit(EMPTY, None, Edit(only="opus"))
        config = settings.edit(config, "p", Edit(roles={"worker": {"effort": "high"}}))
        lines = screens.detail("local", self.inspected(config), False).lines
        start = lines.index(("ORCHALYST SETTINGS", "accent"))
        self.assertEqual(lines[start + 1 : lines.index(("ACTIVE COORDINATORS", "accent"))], [
            ("Orchestrator   claude-code / opus / xhigh / bypass-permissions", ""),
            ("Worker         claude-code / opus / high / bypass-permissions", ""),
            ("               agent, model: your defaults; effort: this project", "muted"),
            ("Reviewer       claude-code / opus / max / keep", ""),
            ("Workers        only the configured worker", ""),
            ("               your defaults", "muted"),
        ])

    def test_details_do_not_guess_the_settings_of_another_host(self):
        remote = self.inspected(EMPTY)
        del remote["settings"]  # The engine leaves out what it cannot read from here.
        lines = screens.detail("wsl:demo", remote, False).lines
        start = lines.index(("ORCHALYST SETTINGS", "accent"))
        self.assertEqual(lines[start + 1 : lines.index(("ACTIVE COORDINATORS", "accent"))], [
            ("This host keeps its own settings. Run orchalyst there to see them.", "muted"),
        ])


class ModelPageTests(unittest.TestCase):
    """What runs where no project has its own settings."""

    def lines(self, *changes, missing=(), notes=()):
        config = EMPTY
        for pid, change in changes:
            config = settings.edit(config, pid, change)
        models = {key: model for key, model in catalog().items() if model["id"] not in missing}
        host = Fixture()
        with temp_env(), patch.object(host, "catalog", return_value=(models, notes)), patch.object(
            core, "Host", return_value=host
        ):
            settings.save(core.ROOT, config, EMPTY)
            return screens.model_page().lines

    def tiers(self, lines):
        start = [i for i, (_, style) in enumerate(lines) if style == "accent"][1]
        return [text for text, _ in lines[start:-1]]

    def test_built_in_settings_name_the_exact_models(self):
        lines = self.lines(("p", Edit(only="opus")))
        self.assertEqual(lines[:5], [
            ("SETTINGS FOR ALL PROJECTS", "accent"),
            ("Orchestrator   claude-code / claude-opus-5-5 / xhigh / bypass-permissions", ""),
            ("Worker         codex / gpt-6.3-astra / max / bypass-permissions", ""),
            ("Reviewer       claude-code / claude-opus-5-5 / max / keep", ""),
            ("Workers        by task", ""),
        ])
        self.assertEqual(self.tiers(lines), [
            "COMPLEX", "gpt-6.3-astra   high / xhigh / max", "claude-opus-5-5   high / xhigh / max",
            "STANDARD", "gpt-6.2-sol   low / medium / high", "claude-sonnet-5-5   low / medium / high",
            "MECHANICAL", "gpt-6.1-terra   low", "claude-haiku-5-5   low",
        ])

    def test_tiers_follow_the_mode_and_the_preference(self):
        lines = self.lines((None, Edit(prefer="opus")))
        self.assertIn(("Workers        by task, prefer opus", ""), lines)
        self.assertIn(("               agent, model: your defaults", "muted"), lines)
        self.assertEqual(self.tiers(lines), [
            "COMPLEX", "claude-opus-5-5   high / xhigh / max",
            "STANDARD", "claude-sonnet-5-5   low / medium / high",
            "MECHANICAL", "claude-haiku-5-5   low",
        ])
        lines = self.lines((None, Edit(only="opus")))
        self.assertIn(("Workers        only the configured worker", ""), lines)
        self.assertEqual(self.tiers(lines), ["EVERY TASK", "claude-opus-5-5   max"])

    def test_a_role_this_host_cannot_run_is_a_warning(self):
        lines = self.lines((None, Edit(only="astra")), missing=("gpt-6.3-astra",))
        self.assertIn(("worker: codex does not offer astra at max.", "warn"), lines)
        self.assertEqual(self.tiers(lines), [
            "EVERY TASK", "No verified model available. Ask before delegating.",
        ])

    def test_an_agent_without_a_catalog_is_a_warning_only_if_the_settings_use_it(self):
        codex = {model["id"] for model in catalog().values() if model["agent"] == "codex"}
        notes = ("codex: not signed in (exit 1)", "Unverified families: astra, sol, terra")
        lines = self.lines(missing=codex, notes=notes)
        self.assertEqual(lines[:2], [(note, "warn") for note in notes])
        lines = self.lines((None, Edit(only="opus")), missing=codex, notes=notes)
        self.assertEqual([text for text, style in lines if style == "warn"], [])
        self.assertEqual(lines[-3:-1], [
            ("codex: not signed in (exit 1). The settings do not use it.", "muted"),
            ("Unverified families that the settings do not use: astra, sol, terra", "muted"),
        ])


class HelpTests(unittest.TestCase):
    def test_every_command_on_the_help_screen_exists(self):
        commands = [text.split()[1] for text, style in screens.help_page().lines if style == "accent"]
        self.assertIn("config", commands)
        for command in commands:
            with (
                self.subTest(command=command),
                redirect_stdout(io.StringIO()),
                self.assertRaises(SystemExit) as done,
            ):
                cli.run([command, "--help"])
            self.assertEqual(done.exception.code, 0)


class HostLabelTests(unittest.TestCase):
    def test_host_label_reads_the_name_without_starting_a_process(self):
        # On Windows before Python 3.12, platform.node() starts "cmd /c ver" to read the version.
        with (
            patch.dict(os.environ, {"WSL_DISTRO_NAME": ""}),
            patch("socket.gethostname", return_value="demo"),
            patch("platform.uname", side_effect=AssertionError("starts a process on Windows")),
        ):
            self.assertEqual(screens.host_label(), "demo")
        # A failed lookup must not break the header.
        with (
            patch.dict(os.environ, {"WSL_DISTRO_NAME": ""}),
            patch("socket.gethostname", side_effect=OSError("lookup failed")),
        ):
            self.assertEqual(screens.host_label(), "Local")
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": ""}), patch("socket.gethostname", return_value=""):
            self.assertEqual(screens.host_label(), "Local")
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": "Demo"}):
            self.assertEqual(screens.host_label(), "Demo")
