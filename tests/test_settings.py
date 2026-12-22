"""Role settings: built-in defaults, the owner's changes and the files that hold them."""

import copy
import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import SYMLINKS
from orchalyst import core, files, settings
from orchalyst.settings import Edit, Role

EMPTY = {"version": 1, "defaults": {}, "projects": {}}


class ContractTests(unittest.TestCase):
    def test_core_shares_the_moved_names(self):
        # `except core.Issue` must catch what files and settings raise.
        for name in ("Issue", "private_dir", "write_private"):
            with self.subTest(name=name):
                self.assertIs(getattr(core, name), getattr(files, name))
        for name in ("FAMILIES", "AGENTS", "LEVELS", "parse_model"):
            with self.subTest(name=name):
                self.assertIs(getattr(core, name), getattr(settings, name))


class ModelTests(unittest.TestCase):
    def test_family_reads_names_and_exact_ids(self):
        for model, expected in (
            ("opus", "opus"),
            ("claude-opus-5-6", "opus"),
            ("terra", "terra"),
            ("gpt-6.10-astra", "astra"),
            ("claude-opus-5-6[1m]", None),
            ("example-1", None),
            ("", None),
        ):
            with self.subTest(model=model):
                self.assertEqual(settings.family(model), expected)

    def test_only_a_family_name_is_not_pinned(self):
        self.assertFalse(settings.pinned("opus"))
        self.assertTrue(settings.pinned("claude-opus-5-6"))
        self.assertTrue(settings.pinned("example-1"))


class ResolveTests(unittest.TestCase):
    def test_built_in_defaults(self):
        s = settings.resolve(EMPTY)
        self.assertEqual(s.orchestrator, Role("claude-code", "opus", "xhigh", "bypass-permissions"))
        self.assertEqual(s.worker, Role("codex", "astra", "max", "bypass-permissions"))
        self.assertEqual(s.reviewer, Role("claude-code", "opus", "max", "keep"))
        self.assertEqual((s.mode, s.prefer, s.sources["worker.effort"]), ("by-task", "", "built-in"))

    def test_project_beats_defaults_beats_built_in(self):
        c = settings.edit(EMPTY, None, Edit(roles={"worker": {"effort": "high"}}))
        c = settings.edit(c, "p", Edit(roles={"worker": {"effort": "low"}}))
        self.assertEqual(settings.resolve(c, "p").worker.effort, "low")
        self.assertEqual(settings.resolve(c, "q").worker.effort, "high")
        self.assertEqual(settings.resolve(c).worker.effort, "high")
        self.assertEqual(settings.resolve(c, "p").sources["worker.effort"], "project")
        self.assertEqual(settings.resolve(c, "q").sources["worker.effort"], "defaults")
        self.assertEqual(settings.resolve(c, "p").sources["worker.approval"], "built-in")

    def test_mode_and_preference_follow_the_same_order(self):
        c = settings.edit(EMPTY, None, Edit(only="opus"))
        c = settings.edit(c, "p", Edit(prefer="astra"))
        mine, theirs = settings.resolve(c, "p"), settings.resolve(c, "q")
        self.assertEqual((mine.mode, mine.prefer), ("by-task", "astra"))
        self.assertEqual((mine.sources["mode"], mine.sources["prefer"]), ("project", "project"))
        self.assertEqual((theirs.mode, theirs.prefer), ("only", ""))
        self.assertEqual((theirs.sources["mode"], theirs.sources["prefer"]), ("defaults", "defaults"))

    def test_every_value_has_a_source(self):
        fields = {f"{role}.{key}" for role in settings.ALL_ROLES for key in settings.FIELDS}
        self.assertEqual(settings.resolve(EMPTY).sources.keys(), fields | {"mode", "prefer"})

    def test_settings_as_plain_mappings(self):
        plain = settings.as_dict(settings.resolve(EMPTY))
        self.assertEqual(json.loads(json.dumps(plain)), plain)
        self.assertEqual(
            plain["worker"],
            {"agent": "codex", "model": "astra", "effort": "max", "approval": "bypass-permissions"},
        )
        self.assertEqual((plain["mode"], plain["prefer"]), ("by-task", ""))
        self.assertEqual(plain["sources"]["mode"], "built-in")


class EditTests(unittest.TestCase):
    def edited(self, *changes, pid=None):
        """Apply each change in turn to an empty config. Return the config and what it resolves to."""
        config = EMPTY
        for change in changes:
            config = settings.edit(config, pid, change)
        return config, settings.resolve(config, pid)

    def test_an_agent_alone_takes_its_main_family(self):
        claude = Edit(roles={"worker": {"agent": "claude-code"}})
        config, s = self.edited(claude)
        self.assertEqual(s.worker, Role("claude-code", "opus", "max", "bypass-permissions"))
        self.assertEqual(config["defaults"], {"worker": {"agent": "claude-code", "model": "opus"}})
        _, s = self.edited(claude, Edit(roles={"worker": {"agent": "codex"}}))
        self.assertEqual((s.worker.agent, s.worker.model), ("codex", "astra"))

    def test_naming_the_same_agent_keeps_the_model(self):
        _, s = self.edited(
            Edit(roles={"worker": {"model": "claude-opus-5-6"}}),
            Edit(roles={"worker": {"agent": "claude-code", "effort": "high"}}),
        )
        self.assertEqual(s.worker, Role("claude-code", "claude-opus-5-6", "high", "bypass-permissions"))

    def test_a_model_alone_takes_its_agent(self):
        config, s = self.edited(Edit(roles={"worker": {"model": "claude-opus-5-6"}}))
        self.assertEqual((s.worker.agent, s.worker.model), ("claude-code", "claude-opus-5-6"))
        self.assertEqual(
            config["defaults"], {"worker": {"agent": "claude-code", "model": "claude-opus-5-6"}}
        )
        _, s = self.edited(Edit(roles={"orchestrator": {"model": "sol"}}))
        self.assertEqual((s.orchestrator.agent, s.orchestrator.model), ("codex", "sol"))

    def test_an_agent_that_cannot_run_the_model_is_refused(self):
        for model in ("opus", "claude-opus-5-6"):
            with self.subTest(model=model), self.assertRaisesRegex(files.Issue, f"codex.*{model}"):
                self.edited(Edit(roles={"worker": {"agent": "codex", "model": model}}))

    def test_an_unknown_model_needs_its_agent(self):
        with self.assertRaisesRegex(files.Issue, "example-1.*--agent"):
            self.edited(Edit(roles={"worker": {"model": "example-1"}}))
        with self.assertRaisesRegex(files.Issue, "example-1.*--agent"):
            self.edited(Edit(only="example-1"))
        _, s = self.edited(Edit(only="example-1", roles={"worker": {"agent": "codex"}}))
        self.assertEqual((s.mode, s.worker.agent, s.worker.model), ("only", "codex", "example-1"))

    def test_a_family_name_may_have_any_letter_case(self):
        for change in (
            Edit(only="Opus"),
            Edit(only="OPUS", roles={"worker": {"agent": "claude-code"}}),
            Edit(only="opus", roles={"worker": {"model": "Opus"}}),
            Edit(roles={"worker": {"model": "Opus"}}),
        ):
            with self.subTest(change=change):
                _, s = self.edited(change)
                self.assertEqual((s.worker.agent, s.worker.model), ("claude-code", "opus"))
        with self.assertRaisesRegex(files.Issue, "codex does not run opus"):
            self.edited(Edit(roles={"worker": {"agent": "codex", "model": "Opus"}}))
        # The catalog decides how an exact ID is written.
        _, s = self.edited(Edit(roles={"worker": {"agent": "codex", "model": "Example-1"}}))
        self.assertEqual(s.worker.model, "Example-1")

    def test_only_sets_the_worker_and_the_mode(self):
        config, s = self.edited(Edit(only="opus"))
        self.assertEqual((s.mode, s.prefer), ("only", ""))
        self.assertEqual(s.worker, Role("claude-code", "opus", "max", "bypass-permissions"))
        self.assertEqual(s.sources["worker.effort"], "built-in")
        self.assertEqual(
            config["defaults"],
            {"mode": "only", "prefer": "", "worker": {"agent": "claude-code", "model": "opus"}},
        )

    def test_only_replaces_a_preference(self):
        _, s = self.edited(Edit(prefer="opus"), Edit(only="astra"))
        self.assertEqual((s.mode, s.prefer, s.worker.model), ("only", "", "astra"))

    def test_only_with_a_worker_effort_applies_both(self):
        _, s = self.edited(Edit(only="opus", roles={"worker": {"effort": "high"}}))
        self.assertEqual((s.mode, s.worker.model, s.worker.effort), ("only", "opus", "high"))

    def test_only_and_another_worker_model_are_refused(self):
        with self.assertRaisesRegex(files.Issue, "--only opus.*astra"):
            self.edited(Edit(only="opus", roles={"worker": {"model": "astra"}}))
        _, s = self.edited(Edit(only="opus", roles={"worker": {"model": "opus"}}))
        self.assertEqual((s.mode, s.worker.model), ("only", "opus"))

    def test_prefer_makes_its_family_the_worker(self):
        _, s = self.edited(Edit(only="astra"), Edit(prefer="opus"))
        self.assertEqual((s.mode, s.prefer), ("by-task", "opus"))
        self.assertEqual((s.worker.agent, s.worker.model), ("claude-code", "opus"))
        _, s = self.edited(Edit(prefer="opus", roles={"worker": {"effort": "high"}}))
        self.assertEqual((s.worker.model, s.worker.effort), ("opus", "high"))

    def test_a_worker_named_with_prefer_wins(self):
        for fields in ({"model": "astra"}, {"agent": "codex"}):
            with self.subTest(fields=fields):
                _, s = self.edited(Edit(prefer="opus", roles={"worker": fields}))
                self.assertEqual((s.mode, s.prefer), ("by-task", "opus"))
                self.assertEqual((s.worker.agent, s.worker.model), ("codex", "astra"))

    def test_by_task_drops_the_worker_that_only_set(self):
        only = Edit(only="opus", roles={"worker": {"effort": "high", "approval": "auto"}})
        config, s = self.edited(only, Edit(by_task=True))
        self.assertEqual((s.mode, s.prefer), ("by-task", ""))
        self.assertEqual(s.worker, Role("codex", "astra", "high", "auto"))
        self.assertEqual(
            config["defaults"],
            {"mode": "by-task", "prefer": "", "worker": {"effort": "high", "approval": "auto"}},
        )
        config, _ = self.edited(Edit(prefer="opus"), Edit(by_task=True))
        self.assertEqual(config["defaults"], {"mode": "by-task", "prefer": ""})

    def test_by_task_overrides_only_from_the_layer_below(self):
        config = settings.edit(EMPTY, None, Edit(only="opus"))
        config = settings.edit(config, "p", Edit(by_task=True))
        self.assertEqual(settings.resolve(config, "p").mode, "by-task")
        self.assertEqual(settings.resolve(config, "q").mode, "only")

    def test_by_task_keeps_a_worker_chosen_on_its_own(self):
        _, s = self.edited(Edit(roles={"worker": {"model": "opus"}}), Edit(by_task=True))
        self.assertEqual((s.mode, s.worker.agent, s.worker.model), ("by-task", "claude-code", "opus"))

    def test_reset_removes_a_role_or_the_whole_layer(self):
        roles = {"worker": {"effort": "low"}, "reviewer": {"effort": "high"}}
        config, _ = self.edited(Edit(roles=roles), Edit(reset=("worker",)), pid="p")
        self.assertEqual(config["projects"], {"p": {"reviewer": {"effort": "high"}}})
        for reset in (("worker", "reviewer"), ("all",)):
            with self.subTest(reset=reset):
                config, _ = self.edited(Edit(roles=roles), Edit(reset=reset), pid="p")
                self.assertEqual(config, EMPTY)
        config, _ = self.edited(Edit(only="opus"), Edit(reset=("all",)))
        self.assertEqual(config, EMPTY)

    def test_resetting_the_worker_also_drops_how_workers_are_chosen(self):
        # Otherwise only Opus would turn into only Astra.
        for chosen in (Edit(only="opus"), Edit(prefer="opus")):
            with self.subTest(chosen=chosen):
                config, s = self.edited(chosen, Edit(reset=("worker",)))
                self.assertEqual(config, EMPTY)
                self.assertEqual((s.mode, s.prefer), ("by-task", ""))
                self.assertEqual(s.worker, Role("codex", "astra", "max", "bypass-permissions"))
                self.assertEqual(set(s.sources.values()), {"built-in"})

    def test_resetting_a_projects_worker_returns_it_to_the_defaults(self):
        config = settings.edit(EMPTY, None, Edit(only="opus"))
        config = settings.edit(config, "p", Edit(only="astra"))
        self.assertEqual(settings.resolve(config, "p").worker.model, "astra")
        config = settings.edit(config, "p", Edit(reset=("worker",)))
        s = settings.resolve(config, "p")
        self.assertEqual((s.mode, s.worker.agent, s.worker.model), ("only", "claude-code", "opus"))
        self.assertEqual((s.sources["mode"], s.sources["worker.model"]), ("defaults", "defaults"))
        self.assertEqual(config["projects"], {})

    def test_resetting_another_role_leaves_the_mode_alone(self):
        roles = {"orchestrator": {"effort": "high"}, "reviewer": {"effort": "high"}}
        for chosen in (Edit(only="opus", roles=roles), Edit(prefer="opus", roles=roles)):
            with self.subTest(chosen=chosen):
                _, before = self.edited(chosen)
                config, s = self.edited(chosen, Edit(reset=("orchestrator", "reviewer")))
                self.assertEqual((s.mode, s.prefer, s.worker), (before.mode, before.prefer, before.worker))
                self.assertEqual(set(config["defaults"]), {"mode", "prefer", "worker"})

    def test_reset_comes_before_the_rest_of_the_change(self):
        for reset in ("all", "worker"):
            for change, mode, prefer in (
                (Edit(reset=(reset,), only="opus"), "only", ""),
                (Edit(reset=(reset,), prefer="opus"), "by-task", "opus"),
            ):
                with self.subTest(change=change):
                    earlier = Edit(only="astra", roles={"worker": {"effort": "low"}})
                    config, _ = self.edited(earlier, change)
                    worker = {"agent": "claude-code", "model": "opus"}
                    self.assertEqual(
                        config["defaults"], {"mode": mode, "prefer": prefer, "worker": worker}
                    )

    def test_an_edit_touches_one_layer_of_a_copy(self):
        config = settings.edit(EMPTY, "q", Edit(roles={"worker": {"effort": "low"}}))
        before = copy.deepcopy(config)
        change = Edit(only="opus", roles={"worker": {"effort": "high"}})
        edited = settings.edit(config, "p", change)
        self.assertEqual(config, before)
        self.assertEqual(change, Edit(only="opus", roles={"worker": {"effort": "high"}}))
        self.assertEqual(edited["defaults"], {})
        self.assertEqual(edited["projects"]["q"], {"worker": {"effort": "low"}})
        self.assertEqual(settings.edit(config, "p", Edit()), config)

    def test_a_value_the_file_could_not_hold_is_refused(self):
        for change, name in (
            (Edit(roles={"worker": {"effort": "extreme"}}), "worker.effort"),
            (Edit(roles={"worker": {"approval": "yolo"}}), "worker.approval"),
            (Edit(roles={"worker": {"agent": "example"}}), "worker.agent"),
            (Edit(roles={"worker": {"agent": "codex", "model": "--force"}}), "worker.model"),
            (Edit(roles={"worker": {"agent": "codex", "model": "a\nb"}}), "worker.model"),
            (Edit(prefer="sonnet"), "prefer"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(files.Issue, name):
                self.edited(change)


class OverviewTests(unittest.TestCase):
    def rows(self, config, pid=None):
        return settings.overview(settings.as_dict(settings.resolve(config, pid)))

    def test_built_in_values_have_no_origin(self):
        self.assertEqual(self.rows(EMPTY), [
            ("orchestrator", "claude-code / opus / xhigh / bypass-permissions", ""),
            ("worker", "codex / astra / max / bypass-permissions", ""),
            ("reviewer", "claude-code / opus / max / keep", ""),
            ("workers", "by task", ""),
        ])

    def test_rows_name_what_was_changed_and_where(self):
        config = settings.edit(EMPTY, None, Edit(only="opus"))
        _, worker, _, workers = self.rows(config)
        self.assertEqual(worker[1:], (
            "claude-code / opus / max / bypass-permissions", "agent, model: your defaults"
        ))
        self.assertEqual(workers, ("workers", "only the configured worker", "your defaults"))

        config = settings.edit(config, "p", Edit(roles={"worker": {"effort": "high"}}))
        _, worker, _, workers = self.rows(config, "p")
        self.assertEqual(worker[1:], (
            "claude-code / opus / high / bypass-permissions",
            "agent, model: your defaults; effort: this project",
        ))
        self.assertEqual(workers[2], "your defaults")

        config = settings.edit(config, "p", Edit(prefer="astra"))
        self.assertEqual(
            self.rows(config, "p")[3], ("workers", "by task, prefer astra", "this project")
        )


class ChangedValuesTests(unittest.TestCase):
    def changed(self, config, change, pid=None):
        edited = settings.edit(config, pid, change)
        old, new = (settings.as_dict(settings.resolve(c, pid)) for c in (config, edited))
        return settings.changed_values(old, new)

    def test_each_changed_value_gets_a_line(self):
        self.assertEqual(self.changed(EMPTY, Edit(only="opus")), [
            "worker agent codex -> claude-code",
            "worker model astra -> opus",
            "workers by task -> only the configured worker",
        ])
        change = Edit(roles={"reviewer": {"approval": "auto"}, "worker": {"effort": "high"}})
        self.assertEqual(self.changed(EMPTY, change, "p"), [
            "worker effort max -> high",
            "reviewer approval keep -> auto",
        ])
        config = settings.edit(EMPTY, None, Edit(prefer="astra"))
        self.assertEqual(self.changed(config, Edit(by_task=True)), [
            "workers by task, prefer astra -> by task",
        ])

    def test_a_value_that_resolves_the_same_is_left_out(self):
        # Writing down a value that already applies changes the file, not the settings.
        self.assertEqual(self.changed(EMPTY, Edit(roles={"worker": {"effort": "max"}})), [])


class StateTests(unittest.TestCase):
    """Run in a state folder that does not exist yet."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / ".orchalyst"

    def assert_only(self, *names):
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), sorted(names))

    def assert_private(self, file):
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)


class FileTests(StateTests):
    def setUp(self):
        super().setUp()
        self.file = self.root / "config.json"
        self.lock = self.root / "config.lock"

    def store(self, change, pid=None):
        """Change the stored settings the way a command does."""
        previous = settings.load(self.root)
        config = settings.edit(previous, pid, change)
        settings.save(self.root, config, previous)
        return config

    def put(self, text):
        """Write the file the way a person or another program would."""
        self.root.mkdir(exist_ok=True)
        self.file.write_text(text, encoding="utf-8")

    def test_a_missing_file_is_the_empty_config(self):
        self.assertEqual(settings.load(self.root), EMPTY)
        self.assertFalse(self.root.exists())

    def test_a_saved_config_comes_back_from_a_private_file(self):
        config = self.store(Edit(only="opus"))
        self.assertEqual(settings.load(self.root), config)
        self.assert_private(self.file)
        self.file.chmod(0o644)
        config = self.store(Edit(roles={"reviewer": {"effort": "high"}}), "p")
        self.assertEqual(settings.load(self.root), config)
        self.assert_private(self.file)
        self.assert_private(self.lock)
        self.assert_only("config.json", "config.lock")

    def test_a_failed_save_keeps_the_old_file_whole(self):
        before = self.store(Edit(only="opus"))
        with (
            patch.object(files.os, "fsync", side_effect=OSError),
            self.assertRaisesRegex(files.Issue, "config.json"),
        ):
            self.store(Edit(only="astra"))
        self.assertEqual(settings.load(self.root), before)
        self.assert_only("config.json", "config.lock")

    def test_a_save_refuses_a_file_changed_since_it_was_read(self):
        previous = settings.load(self.root)
        theirs = self.store(Edit(only="opus"))
        mine = settings.edit(previous, None, Edit(only="astra"))
        refusal = r"changed since they were read\. Nothing was saved\. Run the command again\.$"
        with self.assertRaisesRegex(files.Issue, refusal):
            settings.save(self.root, mine, previous)
        self.assertEqual(settings.load(self.root), theirs)
        self.assert_only("config.json", "config.lock")
        self.file.unlink()
        with self.assertRaisesRegex(files.Issue, refusal):
            settings.save(self.root, mine, theirs)
        self.assert_only("config.lock")

    def test_nothing_can_be_saved_between_the_comparison_and_the_replacement(self):
        previous = settings.load(self.root)
        mine, theirs = (settings.edit(previous, pid, Edit(only="opus")) for pid in ("p", "q"))
        replace, refusals = Path.replace, []

        def during(temp, target):
            with patch.object(Path, "replace", replace), self.assertRaises(files.Issue) as refused:
                settings.save(self.root, theirs, previous)
            refusals.append(str(refused.exception))
            return replace(temp, target)

        with patch.object(Path, "replace", during):
            settings.save(self.root, mine, previous)
        self.assertEqual(refusals, [
            "Another orchalyst command is saving settings. Nothing was saved. Run the command again."
        ])
        self.assertEqual(settings.load(self.root), mine)
        # Run again, the refused command reads the file first, so both changes stay.
        self.store(Edit(only="opus"), "q")
        self.assertEqual(sorted(settings.load(self.root)["projects"]), ["p", "q"])

    def test_a_mistake_in_the_file_is_an_error_that_names_it(self):
        def worker(fields):
            return '{"version": 1, "defaults": {"worker": ' + fields + "}}"

        for text, reason in (
            ("", "not valid JSON"),
            ('{"version": 1,\n "defaults": }', "line 2, column 14"),
            ("null", "JSON object"),
            ("[]", "JSON object"),
            ("{}", "version must be 1"),
            ('{"version": 2, "defaults": {}, "projects": {}}', "version must be 1"),
            ('{"version": true}', "version must be 1"),  # Python takes both for 1.
            ('{"version": 1.0}', "version must be 1"),
            ('{"version": 1, "project": {}}', 'unknown key "project"'),
            ('{"version": 1, "defaults": []}', "defaults must be an object"),
            ('{"version": 1, "projects": []}', "projects must be an object"),
            ('{"version": 1, "projects": {"p": 1}}', "projects.p must be an object"),
            ('{"version": 1, "defaults": {"wrker": {}}}', 'defaults has an unknown key "wrker"'),
            (worker('"max"'), "defaults.worker must be an object"),
            (worker('{"efort": "high"}'), 'defaults.worker has an unknown key "efort"'),
            (
                '{"version": 1, "projects": {"p": {"worker": {"efort": "high"}}}}',
                'projects.p.worker has an unknown key "efort"',
            ),
            (worker('{"effort": "extreme"}'), "defaults.worker.effort must be one of: none, minimal"),
            (worker('{"effort": ["high"]}'), "defaults.worker.effort must be one of"),
            (worker('{"approval": "bypass"}'), "defaults.worker.approval must be one of"),
            (worker('{"agent": "codex"}'), "defaults.worker must set agent and model together"),
            (worker('{"model": "opus"}'), "defaults.worker must set agent and model together"),
            (worker('{"agent": {}, "model": "opus"}'), "defaults.worker.agent must be one of"),
            (worker('{"agent": "codex", "model": 5}'), "defaults.worker.model must be"),
            (worker('{"agent": "codex", "model": "opus"}'), "codex does not run opus"),
            (worker('{"agent": "codex", "model": "Opus"}'), "codex does not run opus"),
            ('{"version": 1, "defaults": {"mode": "only"}}', "must set mode and prefer together"),
            (
                '{"version": 1, "defaults": {"mode": "by-task", "prefer": "none"}}',
                'defaults.prefer must be one of: "", opus, astra',
            ),
            (
                '{"version": 1, "defaults": {"mode": "only", "prefer": "opus"}}',
                "defaults.prefer must be empty",
            ),
            (
                '{"version": 1, "defaults": {"worker": {"effort": "low"}, "worker": {}}}',
                '"worker" appears twice',
            ),
        ):
            with self.subTest(text=text):
                self.put(text)
                with self.assertRaises(files.Issue) as caught:
                    settings.load(self.root)
                self.assertIn(reason, str(caught.exception))
                self.assertIn(str(self.file), str(caught.exception))
                self.assertEqual(self.file.read_text(encoding="utf-8"), text)

    def test_the_advice_to_move_the_file_aside_says_what_the_defaults_allow(self):
        self.put('{"version": 1, "defaults": {"worker": {"approvel": "default"}}}')
        with self.assertRaisesRegex(
            files.Issue, r"or move it aside to use the built-in defaults, which turn on Bypass permissions\.$"
        ):
            settings.load(self.root)

    def test_a_hand_edited_file_may_leave_sections_out(self):
        self.put('\ufeff{"version": 1, "defaults": {"worker": {"effort": "high"}}}')
        config = settings.load(self.root)
        self.assertEqual(config, {**EMPTY, "defaults": {"worker": {"effort": "high"}}})
        self.store(Edit(only="opus"), "p")
        self.assertEqual(settings.resolve(settings.load(self.root), "p").worker.effort, "high")

    def test_a_hand_written_family_name_may_have_any_letter_case(self):
        opus, haiku = (
            {"worker": {"agent": "claude-code", "model": model}} for model in ("Opus", "Haiku")
        )
        self.put(json.dumps({"version": 1, "defaults": opus, "projects": {"p": haiku}}))
        config = settings.load(self.root)
        self.assertEqual(settings.resolve(config).worker.model, "opus")
        self.assertEqual(settings.resolve(config, "p").worker.model, "haiku")
        # The next save still recognizes the file it read.
        self.store(Edit(only="opus"))

    def test_only_a_regular_file_is_read_or_replaced(self):
        self.file.mkdir(parents=True)
        with self.assertRaisesRegex(files.Issue, "regular file.*config.json"):
            settings.load(self.root)
        with self.assertRaisesRegex(files.Issue, "regular file.*config.json"):
            settings.save(self.root, EMPTY, EMPTY)
        self.assert_only("config.json", "config.lock")

    @unittest.skipUnless(SYMLINKS, "Creating symbolic links needs Developer Mode or elevation")
    def test_a_symbolic_link_is_refused(self):
        elsewhere = self.root.with_name("elsewhere")
        elsewhere.mkdir()
        target = elsewhere / "config.json"
        target.write_text('{"version": 1}', encoding="utf-8")

        def refused(use, message):
            with self.assertRaisesRegex(files.Issue, message):
                use()
            self.assertEqual([path.name for path in elsewhere.iterdir()], ["config.json"])
            self.assertEqual(target.read_text(encoding="utf-8"), '{"version": 1}')

        def load():
            settings.load(self.root)

        def save():
            settings.save(self.root, EMPTY, EMPTY)

        self.root.symlink_to(elsewhere, target_is_directory=True)
        refused(load, "symbolic link.*config.json")
        refused(save, "symlink in the settings lock path.*config.lock")
        self.root.unlink()
        self.root.mkdir()
        self.file.symlink_to(target)
        for use in (load, save):
            refused(use, "symbolic link.*config.json")
        self.assertTrue(self.file.is_symlink())
        self.file.unlink()
        self.lock.unlink()
        self.lock.symlink_to(target)
        refused(save, "symlink in the settings lock path.*config.lock")
        self.assert_only("config.lock")


class AppliedTests(StateTests):
    record = {
        "version": 1,
        "project": "p",
        "rootHash": "0" * 64,
        "policy": "1.1",
        "profile": "adaptive",
        "settings": settings.as_dict(settings.resolve(EMPTY)),
        "targets": {
            "orchestrator": vars(Role("claude-code", "claude-opus-5-5", "xhigh", "bypass-permissions")),
            "worker": vars(Role("codex", "gpt-6.3-astra", "max", "bypass-permissions")),
            "reviewer": vars(Role("claude-code", "claude-opus-5-5", "max", "keep")),
        },
        "choices": {
            "complex": [
                ["codex", "gpt-6.3-astra", ["high", "xhigh", "max"]],
                ["claude-code", "claude-opus-5-5", ["high"]],
            ],
            "standard": [],
            "mechanical": [["codex", "gpt-6.1-terra", ["low"]]],
        },
    }

    def setUp(self):
        super().setUp()
        self.file = self.root / f"applied-{hashlib.sha256(b'p').hexdigest()}.json"

    def test_a_record_comes_back_from_a_private_file(self):
        self.assertIsNone(settings.load_applied(self.root, "p"))
        self.assertFalse(self.root.exists())
        for record in (self.record, {**self.record, "policy": "1.2"}):
            settings.save_applied(self.root, "p", record)
            self.assertEqual(settings.load_applied(self.root, "p"), record)
            self.assert_private(self.file)
            self.assert_only(self.file.name)
        self.assertIsNone(settings.load_applied(self.root, "q"))

    def test_none_removes_the_record(self):
        settings.save_applied(self.root, "p", None)
        self.assertFalse(self.root.exists())
        settings.save_applied(self.root, "p", self.record)
        for _ in range(2):
            settings.save_applied(self.root, "p", None)
            self.assertIsNone(settings.load_applied(self.root, "p"))
        self.assert_only()

    def test_a_record_that_is_not_for_this_project_is_refused(self):
        settings.save_applied(self.root, "p", self.record)
        versions = [{**self.record, "version": version} for version in (2, True, 1.0)]
        for record in ({**self.record, "project": "q"}, *versions, {}):
            with self.subTest(record=record):
                with self.assertRaisesRegex(files.Issue, "not applied to p"):
                    settings.save_applied(self.root, "p", record)
                self.assertEqual(settings.load_applied(self.root, "p"), self.record)
        texts = [json.dumps({**self.record, "project": "q"}), "[]", "null", "{"]
        texts += map(json.dumps, versions)
        # Deep enough to exhaust the checks, not the JSON reader.
        nested = "[" * 600 + "]" * 600
        texts.append(json.dumps({**self.record, "settings": {"worker": "deep"}}).replace('"deep"', nested))
        for text in texts:
            with self.subTest(text=text[:40]):
                self.file.write_text(text, encoding="utf-8")
                with self.assertRaises(files.Issue) as caught:
                    settings.load_applied(self.root, "p")
                self.assertIn(str(self.file), str(caught.exception))
                # Setup and restore both read the record, so the advice has to fit either one.
                self.assertRegex(str(caught.exception), r"\. Remove it, then try again\.$")

    def test_a_value_setup_never_writes_is_refused(self):
        """A backup holds a record too, and anyone can edit that."""
        role, targets = self.record["targets"]["worker"], self.record["targets"]
        roles_only = {k: v for k, v in self.record["settings"].items() if k not in ("mode", "prefer")}
        changes = [((key,), None) for key in self.record if key != "profile"]
        changes += [(("settings", key), None) for key in self.record["settings"]]
        changes += [(("settings", "sources", key), None) for key in self.record["settings"]["sources"]]
        changes += [(("targets", name), None) for name in core.ROLES]
        changes += [((part, "worker", key), None) for part in ("settings", "targets") for key in role]
        changes += [(("choices", tier), None) for tier in self.record["choices"]]
        changes += [
            (("rootHash",), "0"),
            (("policy",), "1.1 or later"),
            (("profile",), "trusted"),
            (("settings",), []),
            (("settings",), roles_only),
            (("settings", "sources"), []),
            (("settings", "sources"), {}),
            (("settings", "sources", "note"), "built-in"),
            (("settings", "worker", "approval"), "FORGED"),
            (("settings", "note"), "FORGED"),
            (("settings", "sources", "mode"), "FORGED"),
            (("targets",), []),
            (("targets",), {}),
            (("targets", "worker"), "FORGED"),
            (("targets", "worker", "agent"), "other"),
            (("targets", "worker", "model"), "astra"),
            (("targets", "worker", "model"), "claude-opus-5-5"),
            (("targets", "worker", "model"), "gpt-6.3-astra --force"),
            (("targets", "worker", "effort"), "extreme"),
            (("targets", "worker", "approval"), "FORGED"),
            (("targets", "worker", "note"), "FORGED"),
            (("targets", "manager"), role),
            (("targets",), {**targets, "mode": "by-task", "prefer": ""}),
            (("choices", "any"), []),
            (("choices", "complex"), {}),
            (("choices", "complex"), "FORGED"),
            (("choices", "complex"), [["codex", "gpt-6.3-astra"]]),
            (("choices", "complex"), [["codex", "gpt-6.3-astra", []]]),
            (("choices", "complex"), [["codex", "gpt-6.3-astra", ["extreme"]]]),
            (("choices", "complex"), [["codex", "astra", ["max"]]]),
            (("choices", "complex"), [["codex", "claude-opus-5-5", ["max"]]]),
        ]
        settings.save_applied(self.root, "p", self.record)
        for path, value in changes:
            with self.subTest(path=path, value=value):
                record = copy.deepcopy(self.record)
                *parents, key = path
                part = record
                for name in parents:
                    part = part[name]
                if value is None:
                    del part[key]
                else:
                    part[key] = value
                self.assertFalse(settings.valid_applied(record, "p"))
                with self.assertRaisesRegex(files.Issue, "not applied to p"):
                    settings.save_applied(self.root, "p", record)
        self.assertEqual(settings.load_applied(self.root, "p"), self.record)

    def test_a_record_may_lack_routes_and_name_a_model_of_no_family(self):
        """Setup stops if the host does not offer a role's model, but not if a tier has none."""
        record = copy.deepcopy(self.record)
        record["choices"] = {tier: [] for tier in settings.FAMILIES}
        for part in ("settings", "targets"):
            record[part]["worker"].update(agent="claude-code", model="claude-fable-5-2")
        settings.save_applied(self.root, "p", record)
        self.assertEqual(settings.load_applied(self.root, "p"), record)

    def test_a_record_may_lack_a_target_for_the_reviewer(self):
        """Setup leaves a list of several reviewers alone, so it does not stop without one."""
        record = copy.deepcopy(self.record)
        del record["targets"]["reviewer"]
        settings.save_applied(self.root, "p", record)
        self.assertEqual(settings.load_applied(self.root, "p"), record)

    @unittest.skipUnless(SYMLINKS, "Creating symbolic links needs Developer Mode or elevation")
    def test_a_symbolic_link_is_refused(self):
        self.root.mkdir()
        target = self.root.with_name("target.json")
        target.write_text(json.dumps(self.record), encoding="utf-8")
        self.file.symlink_to(target)
        for use in (
            lambda: settings.load_applied(self.root, "p"),
            lambda: settings.save_applied(self.root, "p", self.record),
            lambda: settings.save_applied(self.root, "p", None),
        ):
            # Removing the record would not help if the link is the folder.
            with self.assertRaisesRegex(files.Issue, r"symbolic link.*applied-\w+\.json\.$"):
                use()
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), self.record)


if __name__ == "__main__":
    unittest.main()
