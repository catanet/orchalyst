"""Settings from a command to a project and back, with the real engine and the synthetic ao."""

import copy
import json

from tests.helpers import written
from tests.test_cli import CliCase
from orchalyst import core, files, settings
from orchalyst.app import screens


class SettingsFlowTests(CliCase):
    def setUp(self):
        super().setUp()
        # The running chat already matches the settings, so only the project is in play.
        self.state["sessions"][0].update(model="claude-opus-5-5", effort="xhigh")
        self.save()
        self.config = core.ROOT / settings.CONFIG

    def daemon(self):
        """Everything Orchestrator holds: its projects, their settings and the chats."""
        return json.loads(self.file.read_text(encoding="utf-8"))

    def saved(self, pid="p"):
        return self.daemon()["projects"][pid]["config"]

    def test_a_default_reaches_a_project_and_restore_undoes_it(self):
        before = self.daemon()
        self.invoke(0, "config", "--only", "opus")
        config = self.config.read_bytes()

        out, _ = self.invoke(0, "setup", "p")
        for line in (
            "worker unset/unset/unset -> claude-code/claude-opus-5-5/max",
            "worker approval auto -> bypass-permissions",
            "reviewer codex/unset/unset -> claude-code/claude-opus-5-5/max",
        ):
            self.assertIn(line, out)
        self.assertEqual(self.daemon(), before)
        self.assertEqual(written(core.ROOT), ["config.json"])

        self.invoke(0, "setup", "p", "--apply")
        opus = {"model": "claude-opus-5-5", "effort": "max"}
        self.assertEqual(self.saved()["worker"], {
            "agent": "claude-code", "agentConfig": {**opus, "permissions": "bypass-permissions"},
        })
        self.assertEqual(self.saved()["reviewers"], [{"harness": "claude-code", "agentConfig": opus}])
        out, _ = self.invoke(0, "check", "p", "--json")
        report = json.loads(out)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["settings"]["mode"], "only")
        record = settings.load_applied(core.ROOT, "p")
        assert record
        self.assertEqual(record["settings"], report["settings"])
        self.assertEqual(record["targets"]["worker"]["model"], "claude-opus-5-5")

        (backup,) = core.ROOT.glob("backups/*.json")
        applied = self.daemon()
        self.invoke(0, "restore", "p", str(backup))
        self.assertEqual(self.daemon(), applied)
        self.invoke(0, "restore", "p", str(backup), "--apply")
        self.assertEqual(self.daemon(), before)
        self.assertIsNone(settings.load_applied(core.ROOT, "p"))
        # Restore is about the project. The owner's settings stay as they are.
        self.assertEqual(self.config.read_bytes(), config)

    def test_restore_returns_to_the_previous_setup_and_its_record(self):
        self.invoke(0, "setup", "p", "--apply")
        first, record = self.daemon(), settings.load_applied(core.ROOT, "p")
        self.assertIsNotNone(record)
        out, _ = self.invoke(0, "config", "--project", "p", "--worker", "--effort", "high")
        self.assertIn("orchalyst setup p", out)
        self.invoke(1, "check", "p")
        self.invoke(0, "setup", "p", "--apply")
        self.invoke(0, "check", "p")
        self.assertNotEqual(settings.load_applied(core.ROOT, "p"), record)

        newest = max(core.ROOT.glob("backups/*.json"))
        self.invoke(0, "restore", "p", str(newest), "--apply")
        self.assertEqual(self.daemon(), first)
        self.assertEqual(settings.load_applied(core.ROOT, "p"), record)

    def test_each_project_keeps_to_its_own_workers(self):
        self.state["projects"]["q"] = {**copy.deepcopy(self.state["projects"]["p"]), "id": "q"}
        self.save()
        for pid, family, model in (
            ("p", "opus", "claude-opus-5-5"), ("q", "astra", "gpt-6.3-astra"),
        ):
            self.invoke(0, "config", "--project", pid, "--only", family)
            self.invoke(0, "setup", pid, "--apply")
            self.assertEqual(self.saved(pid)["worker"]["agentConfig"]["model"], model)
        self.assertNotIn("Astra", self.saved("p")["orchestratorRules"])
        self.assertIn("Astra", self.saved("q")["orchestratorRules"])
        for pid in ("p", "q"):
            self.invoke(0, "check", pid)

    def test_the_bypass_note_names_a_command_that_works(self):
        # First the built-in default, then a choice made for this project only.
        for choice in ((), ("--project", "p", "--worker", "--approval", "bypass")):
            with self.subTest(choice=choice):
                self.invoke(0, "config", *choice)
                out, _ = self.invoke(0, "setup", "p")
                (note,) = (line for line in out.splitlines() if "note: Bypass permissions" in line)
                self.assertEqual("built-in default" in note, not choice)
                _, _, command = note.partition("To change it: orchalyst ")
                self.invoke(0, *command.split())
                self.assertEqual(settings.load(core.ROOT)["defaults"], {})
                out, _ = self.invoke(0, "setup", "p")
                self.assertIn("worker approval auto -> default", out)
                self.assertNotIn("bypass", out.lower())

    def test_a_refused_write_can_simply_be_retried(self):
        change = ("setup", "p", "--only", "opus")
        out, _ = self.invoke(0, *change)
        self.assertIn("override workers by task -> only the configured worker", out)
        self.assertEqual(written(core.ROOT), [])

        # Another client saves first, so Orchestrator refuses the write.
        self.state["raceConfigure"] = True
        self.save()
        self.invoke(3, *change, "--apply")
        self.assertEqual(self.saved()["worker"], self.state["projects"]["p"]["config"]["worker"])
        self.assertEqual(settings.load(core.ROOT)["projects"]["p"]["mode"], "only")
        self.assertIsNone(settings.load_applied(core.ROOT, "p"))
        self.invoke(1, "check", "p")

        self.invoke(0, *change, "--apply")
        self.assertEqual(self.saved()["worker"]["agentConfig"]["model"], "claude-opus-5-5")
        self.assertIsNotNone(settings.load_applied(core.ROOT, "p"))
        self.invoke(0, "check", "p")

    def test_a_change_refused_during_another_save_works_when_run_again(self):
        for command in (
            ("config", "--only", "opus"),
            ("setup", "p", "--worker", "--effort", "high", "--apply"),
        ):
            with self.subTest(command=command[0]):
                before, config = self.daemon(), settings.load(core.ROOT)
                with files.hold_lock(self.config.with_suffix(".lock"), "settings", str):
                    _, err = self.invoke(3, *command)
                self.assertIn("Nothing was saved. Run the command again.", err)
                self.assertEqual(self.daemon(), before)
                self.assertEqual(settings.load(core.ROOT), config)
                self.invoke(0, *command)
                self.assertNotEqual(settings.load(core.ROOT), config)

    def test_a_damaged_applied_record_stops_setup_and_restore_until_it_is_removed(self):
        original = self.daemon()
        self.invoke(0, "setup", "p", "--apply")
        record, applied = settings.load_applied(core.ROOT, "p"), self.daemon()
        (backup,) = core.ROOT.glob("backups/*.json")
        file = settings.applied_file(core.ROOT, "p")
        for command, state, kept in (
            (("setup", "p"), applied, record),
            (("restore", "p", str(backup)), original, None),
        ):
            with self.subTest(command=command[0]):
                file.write_text("{", encoding="utf-8")
                for args in (command, (*command, "--apply")):
                    _, err = self.invoke(3, *args)
                    self.assertRegex(
                        err, r"applied-\w+\.json is not valid JSON.*Remove it, then try again\."
                    )
                self.assertEqual(self.daemon(), applied)
                file.unlink()
                self.invoke(0, *command, "--apply")
                self.assertEqual(self.daemon(), state)
                self.assertEqual(settings.load_applied(core.ROOT, "p"), kept)

    def test_settings_changed_after_the_preview_are_refused_as_stale(self):
        before = self.daemon()
        confirm = screens.open_page(screens.preview("p").items[-1])
        self.invoke(0, "config", "--worker", "--effort", "high")
        with self.assertRaisesRegex(screens.SetupFailure, "Open a new preview"):
            screens.open_page(confirm.items[-1])
        self.assertEqual(self.daemon(), before)
        self.assertEqual(written(core.ROOT), ["config.json"])

        confirm = screens.open_page(screens.preview("p").items[-1])
        self.assertEqual(screens.open_page(confirm.items[-1]).title, "Saved  /  p")
        self.assertEqual(self.saved()["worker"]["agentConfig"]["effort"], "high")

    def test_the_app_shows_the_settings_the_engine_uses(self):
        self.invoke(0, "config", "--project", "p", "--only", "opus")
        page = screens.open_page(screens.project_list().items[0])
        start = page.lines.index(("Workers        only the configured worker", ""))
        self.assertEqual(page.lines[start + 1], ("               this project", "muted"))

    def test_a_typo_in_the_config_file_stops_every_command_and_is_named(self):
        core.ROOT.mkdir(mode=0o700)
        self.config.write_text(
            '{"version": 1, "defaults": {"worker": {"effrot": "high"}}}', encoding="utf-8"
        )
        before = self.daemon(), self.config.read_bytes()
        for args in (
            ("check", "p"),
            ("inventory", "--local"),
            ("setup", "p"),
            ("setup", "p", "--apply"),
            ("config",),
            ("config", "--worker", "--effort", "high"),
        ):
            with self.subTest(args=args):
                self.assertIn("effrot", "".join(self.invoke(3, *args)))
        self.assertEqual((self.daemon(), self.config.read_bytes()), before)
        self.assertEqual(written(core.ROOT), ["config.json"])
