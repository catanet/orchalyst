"""Inject failures on both sides of each project or chat write."""

import argparse
import copy
import io
import json
import os
import subprocess
import unittest
from contextlib import ExitStack, redirect_stdout
from typing import Any
from unittest.mock import patch

from tests.helpers import SYMLINKS, temp_env, written
from orchalyst import core, settings
from orchalyst.settings import BUILT_IN, Edit
from tests.test_policy import Fixture, catalog


class Case(unittest.TestCase):
    """One synthetic project and its chat, in a throwaway home."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(temp_env())
        self.h = Fixture()
        self.original = self.h.project("p")
        self.selection = core.identity(self.h.live)
        self.desired = core.proposed(self.original, catalog(), "adaptive", BUILT_IN)
        self.goal = core.selection(core.targets(catalog(), BUILT_IN)["orchestrator"])
        self.args = argparse.Namespace(project="p", action="setup", apply=True, align_idle=True)
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(core, "Host", return_value=self.h))

    def backup(self):
        return next(core.ROOT.glob("backups/*.json"))

    def newest(self):
        return max(core.ROOT.glob("backups/*.json"), key=lambda path: path.name)

    def restore(self, source=None, align=True, apply=True):
        return core.setup(
            argparse.Namespace(
                project="p", action="restore", backup=str(source or self.backup()),
                apply=apply, align_idle=align,
            )
        )

    def assert_original(self):
        self.assertEqual(self.h.p, self.original)
        self.assertEqual(core.identity(self.h.live), self.selection)

    def configure(self, change, pid=None):
        """Save a change the way `orchalyst config` does."""
        previous = settings.load(core.ROOT)
        settings.save(core.ROOT, settings.edit(previous, pid, change), previous)

    def preview(self, **options):
        """The lines a dry run prints."""
        self.output.seek(0)
        self.output.truncate()
        values = {**vars(self.args), "apply": False, "align_idle": False, **options}
        self.assertEqual(core.setup(argparse.Namespace(**values)), 0)
        return [line.strip() for line in self.output.getvalue().splitlines()]

    def record(self) -> Any:
        return settings.load_applied(core.ROOT, "p")


class RecoveryTests(Case):
    def test_snapshot_failure_prevents_both_writes(self):
        with patch.object(core, "snapshot", side_effect=OSError), self.assertRaises(OSError):
            core.setup(self.args)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])
        self.assertEqual(core.setup(self.args), 0)
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_configure_failure_reports_not_written_and_skips_switch(self):
        call = self.h.call

        def fail(action, **kw):
            if action == "project.configure":
                raise core.Issue("CONFIG_CONFLICT")
            return call(action, **kw)

        with (
            patch.object(self.h, "call", side_effect=fail),
            patch.object(self.h, "cli") as switch,
            self.assertRaisesRegex(core.Issue, "CONFIG_CONFLICT.*not written"),
        ):
            core.setup(self.args)
        switch.assert_not_called()
        self.assert_original()
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_timeout_after_write_rereads_once_and_backup_restores_settings_only(self):
        call = self.h.call
        project = self.h.project
        after_timeout = []

        def timeout(action, **kw):
            result = call(action, **kw)
            if action == "project.configure":
                after_timeout.append("timeout")
                raise subprocess.TimeoutExpired("private", 18)
            return result

        def read(pid):
            if after_timeout:
                after_timeout.append("read")
            return project(pid)

        with (
            patch.object(self.h, "call", side_effect=timeout),
            patch.object(self.h, "project", side_effect=read),
            self.assertRaisesRegex(core.Issue, "settings written") as caught,
        ):
            core.setup(self.args)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(after_timeout, ["timeout", "read"])
        self.assertEqual(self.h.p["config"], self.desired)
        self.assertEqual(core.identity(self.h.live), self.selection)
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_configure_timeout_before_write_and_failed_reread(self):
        with (
            patch.object(self.h, "call", side_effect=core.Issue("TimeoutExpired")),
            patch.object(self.h, "project", side_effect=[self.original, core.Issue("offline")]) as read,
            self.assertRaisesRegex(core.Issue, "whether settings were written"),
        ):
            core.write_config(self.h, self.original, self.desired)
        self.assertEqual(read.call_count, 2)
        self.assert_original()

    def test_readback_mismatch_prevents_switch_and_preserves_unrelated_changes(self):
        call = self.h.call

        def change(action, **kw):
            result = call(action, **kw)
            if action == "project.configure":
                self.h.p["config"]["autoInjectCI"] = True
            return result

        with (
            patch.object(self.h, "call", side_effect=change),
            self.assertRaisesRegex(core.Issue, "Readback mismatch.*autoInjectCI"),
        ):
            core.setup(self.args)
        self.assertEqual(core.identity(self.h.live), self.selection)
        self.assertEqual(self.restore(), 0)
        self.original["config"]["autoInjectCI"] = True
        self.assert_original()

    def test_switch_failure_after_settings_restores_without_retrying_switch(self):
        with (
            patch.object(self.h, "cli", side_effect=core.Issue("switch failed")) as switch,
            self.assertRaisesRegex(core.Issue, "switch failed"),
        ):
            core.setup(self.args)
        self.assertEqual(self.h.p["config"], self.desired)
        self.assertEqual(self.restore(), 1)
        self.assertEqual(self.restore(align=False), 1)
        switch.assert_called_once()
        self.assert_original()

    def test_interrupted_switch_leaves_protection_before_readback(self):
        with (
            patch.object(self.h, "cli", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            core.setup(self.args)
        marker = next(core.ROOT.glob("pending-*.json"))
        self.assertEqual(self.restore(), 1)
        self.assertTrue(marker.exists())
        self.assertEqual(self.h.p["config"], self.desired)

    def test_switch_readback_failure_keeps_the_record(self):
        current = core.current_session

        def read(*args):
            if list(core.ROOT.glob("pending-*.json")):
                raise core.Issue("session readback failed")
            return current(*args)

        with (
            patch.object(core, "current_session", side_effect=read),
            patch.object(self.h, "cli") as switch,
            self.assertRaisesRegex(core.Issue, "session readback failed.*orchalyst check p"),
        ):
            core.setup(self.args)
        switch.assert_called_once()
        self.assertEqual(self.restore(), 1)
        self.assertEqual(self.h.p["config"], self.desired)

    def test_cannot_submit_switch_if_record_write_fails(self):
        write = core.write_private

        def fail(file, record):
            if file.name.startswith("pending-"):
                raise PermissionError
            write(file, record)

        with (
            patch.object(core, "write_private", side_effect=fail),
            patch.object(self.h, "cli") as switch,
            self.assertRaisesRegex(core.Issue, "No switch submitted.*pending-"),
        ):
            core.setup(self.args)
        switch.assert_not_called()
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_chat_busy_at_preflight_defers_before_writing(self):
        with (
            patch.object(core, "snapshot", side_effect=lambda *a: self.h.live.update(status="working")),
            patch.object(self.h, "cli") as switch,
        ):
            self.assertEqual(core.setup(self.args), 1)
        switch.assert_not_called()
        self.assertIn("settings unchanged", self.output.getvalue())
        self.assert_original()

    def test_restore_with_no_chat_in_the_backup_can_apply_during_pending_switch(self):
        core.snapshot(self.original, self.desired, None, None)
        source = self.backup()
        with patch.object(self.h, "cli") as switch:
            self.assertEqual(core.setup(self.args), 1)
            self.assertEqual(self.restore(source, align=True), 1)
            switch.assert_called_once()
        self.assert_original()
        self.assertTrue(list(core.ROOT.glob("pending-*.json")))

    def test_legacy_record_blocks_early_retry_and_clears_after_switch(self):
        with patch.object(self.h, "cli"):
            self.assertEqual(core.setup(self.args), 1)
        marker = next(core.ROOT.glob("pending-*.json"))
        record = json.loads(marker.read_text())
        marker.write_text(json.dumps({k: record[k] for k in ("previous", "sync")}))
        self.assertEqual(self.restore(), 1)
        self.assertEqual(self.h.p["config"], self.desired)
        self.h.live.update(model=self.goal[1], effort=self.goal[2])
        self.assertEqual(self.restore(), 0)
        self.assert_original()
        self.assertFalse(marker.exists())

    def test_switch_timeout_after_change_can_restore_both(self):
        cli = self.h.cli

        def switch(*args):
            cli(*args)
            raise core.Issue("TimeoutExpired")

        with (
            patch.object(self.h, "cli", side_effect=switch),
            self.assertRaisesRegex(core.Issue, "TimeoutExpired"),
        ):
            core.setup(self.args)
        self.assertEqual(self.h.p["config"], self.desired)
        self.assertEqual(core.identity(self.h.live), self.goal)
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_switch_can_take_effect_next_turn(self):
        with patch.object(self.h, "cli") as switch, patch.object(core.time, "sleep") as pause:
            self.assertEqual(core.setup(self.args), 1)
        switch.assert_called_once_with(
            "session", "switch", "p-1", "--model", self.goal[1], "--effort", self.goal[2]
        )
        pause.assert_not_called()
        self.assertIn("Chat switch pending or unconfirmed", self.output.getvalue())
        self.assertNotIn("verified complete", self.output.getvalue())
        self.assertNotIn("verified idle chat", self.output.getvalue())
        self.assertEqual(self.h.p["config"], self.desired)
        self.assertEqual(core.identity(self.h.live), self.selection)
        self.h.live.update(model=self.goal[1], effort=self.goal[2])
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_switch_mismatch_refuses_to_overwrite_a_third_selection(self):
        def switch(*args):
            self.h.live["effort"] = "max"

        with (
            patch.object(self.h, "cli", side_effect=switch),
            patch.object(core.time, "sleep"),
            self.assertRaisesRegex(core.Issue, "chat selection"),
        ):
            core.setup(self.args)
        with self.assertRaisesRegex(core.Issue, "Chat has since changed"):
            self.restore()
        self.assertEqual(self.restore(align=False), 0)
        self.assertEqual(self.h.p, self.original)
        self.assertEqual(self.h.live["effort"], "max")

    def snapshot_before_switch(self):
        core.snapshot(
            self.original, self.desired, {"id": "p-1", "selection": self.selection}, self.goal
        )
        self.h.live.update(model=self.goal[1], effort=self.goal[2])

    def test_chat_only_rollback_with_legacy_full_hash_and_unrelated_edit(self):
        self.snapshot_before_switch()
        source = self.backup()
        record = json.loads(source.read_text())
        record["originalHash"] = core.digest(self.original["config"])
        source.write_text(json.dumps(record))
        self.h.p["config"]["autoInjectCI"] = True

        def switch(*args):
            self.h.live.update(model=self.selection[1], effort=self.selection[2])

        with (
            patch.object(self.h, "cli", side_effect=switch),
            patch.object(self.h, "call", wraps=self.h.call) as call,
        ):
            self.assertEqual(self.restore(source), 0)
        self.assertNotIn("project.configure", [c.args[0] for c in call.call_args_list])
        self.original["config"]["autoInjectCI"] = True
        self.assert_original()

    def test_legacy_partial_apply_with_model_synced_to_project(self):
        self.snapshot_before_switch()
        self.h.p["config"]["orchestrator"] = {
            "agent": "claude-code", "agentConfig": {"model": self.goal[1]}
        }
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_restore_does_not_read_rules_or_catalog(self):
        core.setup(self.args)
        with (
            patch.object(core, "source_rules", side_effect=AssertionError),
            patch.object(self.h, "catalog", side_effect=AssertionError),
        ):
            self.assertEqual(self.restore(), 0)
        self.assert_original()

    @unittest.skipUnless(SYMLINKS, "Creating symbolic links needs Developer Mode or elevation")
    def test_backup_modes_and_symlink_refusal(self):
        core.snapshot(self.original, self.desired, None, None)
        source = self.backup()
        if os.name == "posix":
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)
            self.assertEqual(source.parent.stat().st_mode & 0o777, 0o700)
        link = source.with_name("link.json")
        link.symlink_to(source)
        with self.assertRaisesRegex(core.Issue, "backup"):
            self.restore(link)
        outside = self.home / "outside.json"
        outside.write_bytes(source.read_bytes())
        with self.assertRaisesRegex(core.Issue, "backup"):
            self.restore(outside)
        for directory in (core.ROOT / "backups", core.ROOT):
            moved = directory.rename(directory.with_name("moved"))
            directory.symlink_to(moved, target_is_directory=True)
            with self.assertRaises(core.Issue):
                core.snapshot(self.original, self.desired, None, None)
            with self.assertRaises(core.Issue):
                self.restore(source)
            directory.unlink()
            moved.rename(directory)
        self.assert_original()

    def test_restore_refuses_unrelated_or_malformed_records(self):
        core.setup(self.args)
        source = self.backup()
        record = json.loads(source.read_text())
        for other in (dict(record, project="other"), dict(record, rootHash=core.digest("elsewhere"))):
            source.write_text(json.dumps(other))
            with self.assertRaisesRegex(core.Issue, "different project"):
                self.restore(source)
        for data in (
            "{", "[]", "{}",
            json.dumps(dict(record, before={"autoInjectCI": True})),
            json.dumps(dict(record, oldSession={"id": "p-1", "selection": []})),
            json.dumps(dict(record, targetSession=["missing fields"])),
        ):
            with self.subTest(data=data[:5]), self.assertRaises(core.Issue):
                source.write_text(data)
                self.restore(source)
            self.assertEqual(self.h.p["config"], self.desired)
            self.assertEqual(core.identity(self.h.live), self.goal)

    def test_restore_rejects_managed_edit_even_if_chat_matches(self):
        core.setup(self.args)
        self.h.p["config"]["agentRules"] = "changed"
        with self.assertRaisesRegex(core.Issue, "Managed fields changed"):
            self.restore()
        self.assertEqual(self.h.p["config"]["agentRules"], "changed")
        self.assertEqual(core.identity(self.h.live), self.goal)

    def test_local_and_project_guards(self):
        with patch.object(self.h, "external", True), self.assertRaisesRegex(core.Issue, "local"):
            core.setup(self.args)
        self.args.project = "bad/id"
        with self.assertRaisesRegex(core.Issue, "Unsupported project"):
            core.setup(self.args)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])

    def test_stale_preview_when_chat_becomes_busy(self):
        self.args.apply = False
        core.setup(self.args)
        self.h.live["activity"]["state"] = "working"
        self.args.apply = True
        with self.assertRaisesRegex(core.Issue, "new preview"):
            core.setup(self.args)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])

    def test_apply_defers_busy_chat_but_verifies_settings(self):
        self.h.live["status"] = "working"
        with patch.object(self.h, "cli") as switch:
            self.assertEqual(core.setup(self.args), 1)
            switch.assert_not_called()
        self.assertEqual(self.h.p["config"], self.desired)
        self.assertIsNone(json.loads(self.backup().read_text())["oldSession"])
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_project_changed_before_snapshot(self):
        changed = copy.deepcopy(self.original)
        changed["config"]["autoInjectCI"] = True
        with (
            patch.object(self.h, "project", side_effect=[self.original, changed]),
            self.assertRaisesRegex(core.Issue, "changed during preview"),
        ):
            core.setup(self.args)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])

    def test_chat_changed_before_submit(self):
        with (
            patch.object(core, "snapshot", side_effect=lambda *a: self.h.live.update(effort="max")),
            self.assertRaisesRegex(core.Issue, "Chat changed"),
        ):
            core.setup(self.args)
        self.assertEqual(self.h.p, self.original)
        self.assertEqual(self.h.live["effort"], "max")

    def test_session_must_still_belong_to_project(self):
        with (
            patch.object(self.h, "call", return_value={"session": dict(self.h.live, projectId="q")}),
            self.assertRaisesRegex(core.Issue, "session changed"),
        ):
            core.setup(self.args)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])

    def test_final_read_catches_edit_after_switch(self):
        switch = self.h.cli

        def edit(*args):
            switch(*args)
            self.h.p["config"]["autoInjectCI"] = True

        with (
            patch.object(self.h, "cli", side_effect=edit),
            self.assertRaisesRegex(core.Issue, "Final settings check failed"),
        ):
            core.setup(self.args)
        self.assertEqual(self.restore(), 0)
        self.original["config"]["autoInjectCI"] = True
        self.assert_original()

    def test_switch_first_refuses_concurrent_edit(self):
        core.setup(self.args)
        switch = self.h.cli

        def edit(*args):
            switch(*args)
            self.h.p["config"]["agentRules"] = "newer"

        with (
            patch.object(self.h, "cli", side_effect=edit),
            self.assertRaisesRegex(core.Issue, "Concurrent edit after chat change"),
        ):
            self.restore()
        self.assertEqual(self.h.p["config"]["agentRules"], "newer")

    def test_effort_only_switch_and_already_aligned(self):
        core.ROOT.mkdir()
        self.h.live["model"] = self.goal[1]
        with patch.object(self.h, "cli") as switch:
            core.align(self.h, self.original, "p-1", self.goal)
            switch.assert_called_once_with("session", "switch", "p-1", "--effort", self.goal[2])
            self.h.live["effort"] = self.goal[2]
            core.align(self.h, self.original, "p-1", self.goal)
            self.assertEqual(switch.call_count, 1)

    def test_configure_failure_after_alias_switch_recovers_from_sync(self):
        # The saved alias and the explicit Chat model must remain distinct.
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        self.h.p["config"]["orchestrator"] = {
            "agent": "claude-code", "agentConfig": {"model": "opus", "effort": "xhigh"}
        }
        self.h.live["model"] = "claude-opus-5-4"
        self.original = self.h.project("p")
        self.selection = core.identity(self.h.live)
        call = self.h.call

        def fail(action, **kw):
            if action == "project.configure":
                self.assertEqual(core.identity(self.h.live), self.goal)
                raise core.Issue("TimeoutExpired")
            return call(action, **kw)

        with (
            patch.object(self.h, "catalog", return_value=(models, [])),
            patch.object(self.h, "call", side_effect=fail),
            self.assertRaisesRegex(core.Issue, "TimeoutExpired.*not written"),
        ):
            core.setup(self.args)
        self.assertEqual(core.identity(self.h.live), self.goal)
        self.assertEqual(core.saved(self.h.p["config"], "orchestrator")[1], self.goal[1])
        self.assertEqual(self.restore(), 0)
        self.assert_original()

    def test_a_switch_can_save_the_first_setting_of_an_empty_project(self):
        # Syncing the alias also brings the daemon's empty sections. Nobody else edited the project.
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        self.h.p["config"] = {}

        def switch(*args):
            self.h.live["effort"] = args[-1]
            self.h.p["config"] = {
                "agentConfig": {}, "worker": {"agentConfig": {}},
                "orchestrator": {"agent": "claude-code", "agentConfig": {"model": "opus"}},
            }

        with (
            patch.object(self.h, "catalog", return_value=(models, [])),
            patch.object(self.h, "cli", side_effect=switch) as cli,
        ):
            self.assertEqual(core.setup(self.args), 0)
        cli.assert_called_once_with("session", "switch", "p-1", "--effort", "xhigh")
        self.assertEqual(core.saved(self.h.p["config"], "orchestrator"), self.goal)

    def test_a_timeout_after_the_first_save_reports_it_as_written(self):
        self.h.p["config"] = {}
        call = self.h.call

        def timeout(action, **kw):
            result = call(action, **kw)
            if action == "project.configure":
                self.h.p["config"].update(agentConfig={}, trackerIntake={})
                raise subprocess.TimeoutExpired("ao", 18)
            return result

        with (
            patch.object(self.h, "call", side_effect=timeout),
            self.assertRaisesRegex(core.Issue, r"^TimeoutExpired\. Project settings written\.$"),
        ):
            core.setup(self.args)

    def test_configure_error_with_unexpected_managed_state_protects_new_edits(self):
        call = self.h.call

        def fail(action, **kw):
            if action == "project.configure":
                self.h.p["config"]["agentRules"] = "newer"
                raise core.Issue("CONFIG_CONFLICT")
            return call(action, **kw)

        with (
            patch.object(self.h, "call", side_effect=fail),
            self.assertRaisesRegex(core.Issue, "settings not written as requested"),
        ):
            core.setup(self.args)
        with self.assertRaisesRegex(core.Issue, "Managed fields changed"):
            self.restore()
        self.assertEqual(self.h.p["config"]["agentRules"], "newer")
        self.assertEqual(core.identity(self.h.live), self.selection)

    def test_restore_rechecks_selection_after_snapshot_before_switch(self):
        core.setup(self.args)
        setup = self.h.project("p")
        with (
            patch.object(core, "snapshot", side_effect=lambda *a: self.h.live.update(effort="max")),
            patch.object(self.h, "cli") as switch,
            self.assertRaisesRegex(core.Issue, "Chat changed"),
        ):
            self.restore()
        switch.assert_not_called()
        self.assertEqual(self.h.p, setup)
        self.assertEqual(self.h.live["effort"], "max")

    def test_pending_sync_does_not_authorize_other_managed_edits(self):
        core.setup(self.args)
        source = self.backup()
        with patch.object(self.h, "cli"):
            self.assertEqual(self.restore(source), 1)
        self.h.live.update(model=self.selection[1], effort=self.selection[2])
        config = self.h.p["config"]
        config["orchestrator"]["agentConfig"]["model"] = "opus"
        config["agentRules"] = "changed separately"
        with self.assertRaisesRegex(core.Issue, "Managed fields changed"):
            self.restore(source)
        self.assertEqual(config["agentRules"], "changed separately")

    def test_original_hash_is_legacy_metadata_not_restore_authority(self):
        core.setup(self.args)
        source = self.backup()
        record = json.loads(source.read_text())
        self.assertEqual(record["originalHash"], core.digest(self.original["config"]))
        self.h.p["config"]["agentRules"] = "changed"
        record["originalHash"] = core.digest(core.capture(self.h.p["config"]))
        source.write_text(json.dumps(record))
        with self.assertRaisesRegex(core.Issue, "Managed fields changed"):
            self.restore(source)

    def test_configure_does_not_mask_guard_assertions(self):
        with (
            patch.object(self.h, "call", side_effect=AssertionError("unexpected child")),
            self.assertRaisesRegex(AssertionError, "unexpected child"),
        ):
            core.write_config(self.h, self.original, self.desired)

    def test_backup_schema_checked_before_planning_restore(self):
        core.setup(self.args)
        source = self.backup()
        record = json.loads(source.read_text())
        invalid = {
            "project": 3,
            "rootHash": False,
            "expectedHash": [],
            "originalHash": None,
            "before": "settings",
            "oldSession": None,
            "targetSession": None,
            "managed": None,
            "applied": "settings",
        }
        self.assertEqual(set(record), set(invalid))
        cases = {f"missing {k}": {n: v for n, v in record.items() if n != k} for k in invalid}
        cases.update({f"invalid {k}": {**record, k: v} for k, v in invalid.items()})
        cases.update({
            "malformed digest": dict(record, expectedHash="partial"),
            "missing selection": dict(record, oldSession={"id": "p-1"}),
            "invalid target": dict(record, targetSession=["a", {}, "high"]),
            "invalid rules": dict(record, before={"agentRules": []}),
            "invalid switch": dict(record, before={"autoReview": 1}),
            "invalid role": dict(record, before={"worker": "codex"}),
            "invalid config": dict(record, before={"worker": {"agentConfig": False}}),
            "invalid model": dict(record, before={"worker": {"agentConfig": {"model": []}}}),
        })
        with (
            patch.object(core, "snapshot") as snapshot,
            patch.object(self.h, "cli") as switch,
            patch.object(core, "write_config") as write,
        ):
            for label, bad in cases.items():
                with self.subTest(label=label), self.assertRaisesRegex(
                    core.Issue, "Backup file is unreadable or incomplete"
                ):
                    source.write_text(json.dumps(bad))
                    self.restore(source)
            snapshot.assert_not_called()
            write.assert_not_called()
            switch.assert_not_called()


class SettingsTests(Case):
    """Setup follows config.json, and says so plainly when that loosens an approval."""

    def test_the_running_chat_is_switched_to_the_configured_coordinator(self):
        self.configure(Edit(roles={"orchestrator": {"model": "sonnet", "effort": "max"}}))
        self.assertEqual(core.setup(self.args), 0)
        self.assertEqual(core.identity(self.h.live), ("claude-code", "claude-sonnet-5-5", "max"))
        self.assertEqual(core.saved(self.h.p["config"], "orchestrator"), core.identity(self.h.live))

    def test_settings_changed_after_the_preview_are_refused(self):
        for role in core.ROLES:
            spec = self.h.p["config"].setdefault(role, {})
            spec.setdefault("agentConfig", {})["permissions"] = "bypass-permissions"
        self.original = self.h.project("p")
        for change in (
            Edit(roles={"worker": {"effort": "high"}}),
            # The project would end up the same, but not for the reason the user saw.
            Edit(roles={"worker": {"approval": "keep"}}),
        ):
            with self.subTest(change=change):
                self.args.apply = False
                core.setup(self.args)
                self.configure(change)
                self.args.apply = True
                with self.assertRaisesRegex(core.Issue, "new preview"):
                    core.setup(self.args)
                self.args = argparse.Namespace(project="p", action="setup", apply=True, align_idle=True)
        self.assert_original()
        self.assertEqual(written(core.ROOT), ["config.json"])

    def test_a_preview_explains_bypass_with_the_command_that_leaves_approvals_alone(self):
        def notes():
            return [line for line in self.preview() if "without asking" in line]

        meaning = "note: Bypass permissions lets agents act without asking you. "
        # A project's own setting beats the one for every project, so only naming it always works.
        command = "To leave approvals as they are: orchalyst config --project p"
        both = (
            meaning + "It is orchalyst's built-in default. " + command
            + " --worker --approval keep --orchestrator --approval keep"
        )
        self.assertEqual(notes(), [both])
        # The coordinator still gets it from the built-in default.
        self.configure(Edit(roles={"worker": {"approval": "bypass-permissions"}}))
        self.assertEqual(notes(), [both])
        self.configure(Edit(roles={"orchestrator": {"approval": "default"}}))
        self.assertEqual(notes(), [meaning + command + " --worker --approval keep"])
        self.configure(Edit(roles={"worker": {"approval": "keep"}}))
        self.assertEqual(notes(), [])
        self.configure(Edit(roles={"reviewer": {"approval": "bypass-permissions"}}), "p")
        self.assertEqual(notes(), [meaning + command + " --reviewer --approval keep"])
        self.h.p["config"]["reviewers"][0]["agentConfig"] = {"permissions": "bypass-permissions"}
        self.assertEqual(notes(), [])

    def test_the_preview_names_the_approval_in_effect_and_where_it_comes_from(self):
        def approvals():
            return [x for x in self.preview() if " approval " in x and not x.startswith("note")]

        config = self.h.p["config"]
        # What `ao project set-config --permission` saves.
        config.update(worker={}, agentConfig={"permissions": "default"})
        self.assertEqual(approvals(), [
            "orchestrator approval default (project-wide) -> bypass-permissions",
            "worker approval default (project-wide) -> bypass-permissions",
        ])
        # The mode stays the same, but from now on each role has its own.
        config["agentConfig"]["permissions"] = "bypass-permissions"
        self.assertEqual(approvals(), [
            "orchestrator approval bypass-permissions (project-wide) -> bypass-permissions",
            "worker approval bypass-permissions (project-wide) -> bypass-permissions",
        ])
        self.assertNotIn("without asking", self.output.getvalue())

    def test_a_worker_that_follows_the_orchestrator_onto_bypass_is_named(self):
        self.h.p["config"]["worker"] = {}
        self.configure(Edit(roles={"worker": {"approval": "keep"}}))
        lines = self.preview()
        self.assertIn("orchestrator approval unset -> bypass-permissions", lines)
        self.assertIn("worker approval unset -> bypass-permissions (from the orchestrator)", lines)
        (note,) = [line for line in lines if "without asking" in line]
        # Only the orchestrator's keep helps here. The worker has it already.
        self.assertIn("built-in default", note)
        self.assertTrue(note.endswith(" --worker --approval keep --orchestrator --approval keep"), note)
        self.output.truncate(self.output.seek(0))
        self.assertEqual(core.setup(self.args), 0)
        self.assertIn(
            " --worker --approval default --orchestrator --approval default, then run setup again.\n",
            self.output.getvalue(),
        )
        self.assertNotIn("permissions", self.h.p["config"]["worker"]["agentConfig"])
        self.assertEqual([x for x in self.preview() if "pproval" in x], [])

    def test_an_apply_that_turns_on_bypass_says_how_to_change_it(self):
        self.assertEqual(core.setup(self.args), 0)
        self.assertIn(
            "  note: Bypass permissions lets agents act without asking you. "
            "It is orchalyst's built-in default. To change it: orchalyst config --project p "
            "--worker --approval default --orchestrator --approval default, then run setup again.\n",
            self.output.getvalue(),
        )

    def test_setup_says_that_it_leaves_several_reviewers_alone(self):
        entries = [{"harness": "codex"}, {"harness": "claude-code"}]
        self.h.p["config"]["reviewers"] = copy.deepcopy(entries)
        note = "note: More than one reviewer. Setup leaves that list alone. Keep one to manage it."
        self.args.change = Edit(roles={"reviewer": {"effort": "high"}})
        for step in ("the first apply", "an apply without changes"):
            with self.subTest(step):
                self.assertIn(note, self.preview())
                self.output.truncate(self.output.seek(0))
                self.assertEqual(core.setup(self.args), 0)
                self.assertIn(f"  {note}\n", self.output.getvalue())
                self.assertEqual(self.h.p["config"]["reviewers"], entries)
        self.output.truncate(self.output.seek(0))
        self.assertEqual(self.restore(), 0)
        self.assertNotIn("More than one reviewer", self.output.getvalue())

    def test_several_reviewers_need_no_reviewer_that_this_host_offers(self):
        entries = [{"harness": "codex"}, {"harness": "claude-code"}]
        self.h.p["config"]["reviewers"] = copy.deepcopy(entries)
        before = self.h.project("p")["config"]
        self.args.change = Edit(roles={"reviewer": {"effort": "minimal"}})
        self.assertEqual(core.setup(self.args), 0)
        self.assertEqual(self.h.p["config"]["reviewers"], entries)
        for role in core.ROLES:
            self.assertEqual(self.h.p["config"][role], self.desired[role])
        first, record = self.backup(), self.record()
        self.assertEqual(sorted(record["targets"]), ["orchestrator", "worker"])
        # The next setup reads that record from its file, and a restore from a backup.
        self.args.change = Edit(roles={"worker": {"effort": "high"}})
        self.assertEqual(core.setup(self.args), 0)
        self.assertEqual(self.restore(self.newest()), 0)
        self.assertEqual(self.record(), record)
        self.assertEqual(self.restore(first), 0)
        self.assertIsNone(self.record())
        self.assertEqual(self.h.p["config"], before)


class OverrideTests(Case):
    """Setup with settings options: the project's override is previewed, then saved with it."""

    def saved(self):
        return settings.load(core.ROOT)["projects"].get("p")

    def test_a_preview_shows_the_override_and_saves_nothing(self):
        self.args.apply = False
        self.args.change = Edit(only="opus", roles={"worker": {"effort": "high"}})
        self.assertEqual(core.setup(self.args), 0)
        lines = [line.strip() for line in self.output.getvalue().splitlines()]
        start = lines.index("override worker agent codex -> claude-code")
        self.assertEqual(lines[start : start + 4], [
            "override worker agent codex -> claude-code",
            "override worker model astra -> opus",
            "override worker effort max -> high",
            "override workers by task -> only the configured worker",
        ])
        self.assertIn("worker unset/unset/unset -> claude-code/claude-opus-5-5/high", lines)
        self.assertTrue(self.args.changed)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])

    def test_the_override_is_saved_after_the_backup_and_before_the_first_write(self):
        steps = []

        def note(name, function):
            def call(*args, **kwargs):
                if args[0] != "project.get" and args[0] != "session.get":
                    steps.append(name)
                return function(*args, **kwargs)

            return call

        def apply():
            with (
                patch.object(core, "snapshot", side_effect=note("backup", core.snapshot)),
                patch.object(settings, "save", side_effect=note("override", settings.save)),
                patch.object(self.h, "call", side_effect=note("configure", self.h.call)),
                patch.object(self.h, "cli", side_effect=note("switch", self.h.cli)),
            ):
                self.assertEqual(core.setup(self.args), 0)

        self.args.change = Edit(roles={"worker": {"effort": "high"}})
        apply()
        self.assertEqual(steps, ["backup", "override", "configure", "switch"])
        self.assertEqual(self.saved(), {"worker": {"effort": "high"}})
        self.assertEqual(core.saved(self.h.p["config"], "worker")[2], "high")
        # A saved alias stays, so the chat's exact model has to be switched first.
        steps.clear()
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        self.h.p["config"]["orchestrator"]["agentConfig"]["model"] = "opus"
        self.h.live["model"] = "claude-opus-5-4"
        self.args.change = Edit(roles={"worker": {"effort": "xhigh"}})
        with patch.object(self.h, "catalog", return_value=(models, [])):
            apply()
        self.assertEqual(steps, ["backup", "override", "switch", "configure"])
        self.assertEqual(self.saved(), {"worker": {"effort": "xhigh"}})

    def test_a_failed_write_is_retried_with_the_saved_override(self):
        self.args.change = Edit(roles={"worker": {"effort": "high"}})
        call = self.h.call

        def fail(action, **kw):
            if action == "project.configure":
                raise core.Issue("CONFIG_CONFLICT")
            return call(action, **kw)

        with (
            patch.object(self.h, "call", side_effect=fail),
            self.assertRaisesRegex(core.Issue, "not written"),
        ):
            core.setup(self.args)
        self.assert_original()
        self.assertEqual(self.saved(), {"worker": {"effort": "high"}})
        self.args.change = None
        self.assertEqual(core.setup(self.args), 0)
        self.assertEqual(core.saved(self.h.p["config"], "worker")[2], "high")

    def test_a_chat_that_turns_busy_holds_back_the_override_too(self):
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        self.assertEqual(core.setup(self.args), 0)
        for order, model, change in (
            ("settings first", "claude-opus-5-5", {"effort": "high"}),
            ("switch first", "opus", {"effort": "high"}),
            ("switch only", "claude-opus-5-5", {"approval": "keep"}),
        ):
            self.h.p["config"]["orchestrator"]["agentConfig"]["model"] = model
            self.h.live.update(effort="high", status="idle")
            ready = self.h.project("p")
            self.args.change = Edit(roles={"worker": change})
            with (
                self.subTest(order),
                patch.object(self.h, "catalog", return_value=(models, [])),
                patch.object(core, "snapshot", side_effect=lambda *a: self.h.live.update(status="working")),
                patch.object(self.h, "cli") as switch,
            ):
                self.assertEqual(core.setup(self.args), 1)
                switch.assert_not_called()
                self.assertEqual(self.h.p, ready)
                self.assertIsNone(self.saved())

    def test_a_switch_that_fails_after_the_override_is_saved_says_what_is_not(self):
        """The override is in config.json by then, so "settings unchanged" would be wrong."""
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        self.assertEqual(core.setup(self.args), 0)
        ready = self.h.project("p")
        busy, queued = core.ChatBusy("Chat is busy."), None
        deferred, wait = "Idle chat deferred (busy).", "Wait for the chat switch before retrying."
        for model, change, switch, result in (
            ("claude-opus-5-5", {"effort": "high"}, busy, f"settings saved and verified. {deferred}"),
            ("claude-opus-5-5", {"approval": "keep"}, busy, f"Project settings unchanged. {deferred}"),
            # The switch comes first where it could change the saved model.
            ("opus", {"effort": "high"}, busy, f"Project settings not saved. {deferred}"),
            ("opus", {"effort": "high"}, queued, f"Project settings not saved. {wait}"),
        ):
            self.h.p = copy.deepcopy(ready)
            self.h.p["config"]["orchestrator"]["agentConfig"]["model"] = model
            self.h.live["effort"] = "high"
            (core.ROOT / "config.json").unlink(missing_ok=True)
            self.args.change = Edit(roles={"worker": change})
            self.output.truncate(self.output.seek(0))
            with (
                self.subTest(result),
                patch.object(self.h, "catalog", return_value=(models, [])),
                patch.object(self.h, "cli", side_effect=switch),
            ):
                self.assertEqual(core.setup(self.args), 1)
                self.assertEqual(self.saved(), {"worker": change})
                lines = self.output.getvalue().splitlines()
                saved = lines.index(f"  override saved in {core.ROOT / 'config.json'}")
                self.assertIn("  " + result, lines[saved:])
                for line in lines[saved:]:
                    self.assertNotRegex(line, "^  settings (unchanged|not saved)")

    def test_an_apply_that_waits_for_a_switch_saves_no_override(self):
        with patch.object(self.h, "cli"):
            self.assertEqual(core.setup(self.args), 1)
        self.args.change = Edit(roles={"worker": {"effort": "low"}})
        self.assertEqual(core.setup(self.args), 1)
        self.assertIn("Project settings not saved yet", self.output.getvalue())
        self.assertIsNone(self.saved())

    def test_a_refused_setup_saves_no_override(self):
        for change, reason in (
            (Edit(roles={"worker": {"model": "gpt-6.9-astra"}}), "worker: codex does not offer"),
            (Edit(roles={"reviewer": {"agent": "codex", "model": "opus"}}), "opus"),
        ):
            self.args.change = change
            with self.subTest(reason=reason), self.assertRaisesRegex(core.Issue, reason):
                core.setup(self.args)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [])

    def test_an_override_that_changes_nothing_in_the_project_is_still_saved(self):
        self.assertEqual(core.setup(self.args), 0)
        ready = self.h.project("p")
        backups = len(list(core.ROOT.glob("backups/*")))
        for change, layer, line in (
            (
                Edit(roles={"worker": {"approval": "keep"}}), {"worker": {"approval": "keep"}},
                "override worker approval bypass-permissions -> keep",
            ),
            (
                Edit(reset=("all",), roles={"worker": {"effort": "max"}}), {"worker": {"effort": "max"}},
                "override worker approval keep -> bypass-permissions",
            ),
            (Edit(reset=("all",)), None, "override with the same values"),
        ):
            with self.subTest(line=line):
                # The override explains the new record too, so that has no line of its own.
                shown = self.preview(change=change)
                self.assertEqual(shown[-2:], [line, "no changes to the project"])
                self.assertNotEqual(self.saved(), layer)
                self.args.change = change
                with patch.object(self.h, "cli") as switch:
                    self.assertEqual(core.setup(self.args), 0)
                switch.assert_not_called()
                self.assertTrue(self.args.changed)
                self.assertIn("  no changes to the project\n", self.output.getvalue())
                self.assertEqual(self.saved(), layer)
        self.assertEqual(self.h.p, ready)
        self.assertEqual(len(list(core.ROOT.glob("backups/*"))), backups)


class AppliedRecordTests(Case):
    """An apply records the settings now in force, once the project is known to hold them."""

    def test_the_record_holds_the_settings_and_the_exact_models(self):
        self.args.change = Edit(only="opus")
        self.assertEqual(core.setup(self.args), 0)
        roles = {"orchestrator": "xhigh", "worker": "max", "reviewer": "max"}
        targets = {
            name: {
                "agent": "claude-code", "model": "claude-opus-5-5", "effort": effort,
                "approval": "keep" if name == "reviewer" else "bypass-permissions",
            }
            for name, effort in roles.items()
        }
        self.assertEqual(self.record(), {
            "version": 1,
            "project": "p",
            "rootHash": core.digest(self.original["path"]),
            "policy": "1.1",
            "profile": "adaptive",
            "settings": settings.as_dict(settings.resolve(settings.load(core.ROOT), "p")),
            "targets": targets,
            "choices": {
                tier: [["claude-code", "claude-opus-5-5", ["max"]]] for tier in core.FAMILIES
            },
        })

    def test_the_record_names_the_profile_of_the_saved_instructions(self):
        for profile, rules in (
            ("adaptive", "Keep this."),
            ("inherit", "A spawn names no agent."),
            ("relay", "You are a relay, not a coordinator."),
        ):
            with self.subTest(profile):
                self.h.p["config"]["orchestratorRules"] = rules
                self.assertEqual(core.setup(self.args), 0)
                self.assertEqual(self.record()["profile"], profile)
                self.assertIn(f"orchalyst 1.1 / {profile}\n", self.h.p["config"]["orchestratorRules"])

    def test_an_apply_without_changes_repairs_the_record_only_when_needed(self):
        self.assertEqual(core.setup(self.args), 0)
        first = self.record()
        backups = len(list(core.ROOT.glob("backups/*")))
        with patch.object(settings, "save_applied") as save:
            self.assertEqual(core.setup(self.args), 0)
        save.assert_not_called()
        # A new Sonnet changes what workers may use, though not the project's own settings.
        models = catalog()
        models["sonnet"] = models["claude-sonnet-5-6"] = {**models["sonnet"], "id": "claude-sonnet-5-6"}
        used = "claude-haiku-5-5, claude-opus-5-5, claude-sonnet-5-{}, gpt-6.1-terra, gpt-6.2-sol, gpt-6.3-astra"
        for held, offered, line in (
            (None, catalog(), "added"),
            ({**first, "profile": "inherit"}, catalog(), "profile inherit -> adaptive"),
            ({**first, "rootHash": "0" * 64}, catalog(), "updated"),
            (first, models, f"worker models {used.format(5)} -> {used.format(6)}"),
        ):
            settings.save_applied(core.ROOT, "p", held)
            shown = ["  applied record " + line, "  no changes to the project"]
            with self.subTest(line), patch.object(self.h, "catalog", return_value=(offered, [])):
                # The preview says what an apply would do, so the app offers one.
                self.args.preview_id = None
                for self.args.apply in (False, True):
                    self.assertEqual(self.record(), held)
                    self.output.truncate(self.output.seek(0))
                    self.assertEqual(core.setup(self.args), 0)
                    self.assertEqual(self.output.getvalue().splitlines()[-2:], shown)
                    self.assertTrue(self.args.changed)
                self.args.apply, self.args.preview_id = False, None
                self.assertEqual(core.setup(self.args), 0)
                self.assertEqual(self.output.getvalue().splitlines()[-1], "  no settings changes")
                self.assertFalse(self.args.changed)
            standard = [model for _, model, _ in self.record()["choices"]["standard"]]
            self.assertEqual(standard, [offered["sol"]["id"], offered["sonnet"]["id"]])
        self.assertEqual(len(list(core.ROOT.glob("backups/*"))), backups)

    def flags(self, external=False):
        """What check and inventory flag, which has to be the same."""
        args = argparse.Namespace(
            project="p", worker=None, tier=None, requested_model=None, reviews=False, json=True
        )
        self.output.truncate(self.output.seek(0))
        with (
            patch.object(self.h, "external", external),
            patch.object(self.h, "get", return_value={"projects": [{"id": "p"}]}),
            patch.object(self.h, "sessions", return_value=[self.h.live]),
        ):
            code = core.check(args)
            listed = core.inventory_host(self.h)["projects"][0]["issues"]
        issues = json.loads(self.output.getvalue())["issues"]
        self.assertEqual((listed, code), (issues, int(bool(issues))))
        return issues

    def test_check_and_inventory_flag_a_record_that_setup_has_to_write_again(self):
        self.assertEqual(core.setup(self.args), 0)
        first, file = self.record(), settings.applied_file(core.ROOT, "p")
        ready = self.h.project("p")
        rules = ready["config"]["orchestratorRules"]
        old, mine = rules.replace(" 1.1 / ", " 1.0 / "), "Keep this."
        name = "The record of the applied settings is "
        damaged = f"{name}damaged. Remove {file}, then run setup again."
        unmanaged = ["Unmanaged. Run setup for this project."]
        for case, held, change, issues, elsewhere in (
            ("as setup left it", first, {}, [], []),
            ("missing", None, {}, [name + "missing. Run setup again."], []),
            ("moved", first, {"path": "/new"}, [name + "for another folder. Run setup again."], []),
            ("not JSON", "{", {}, [damaged], []),
            ("values setup never writes", {**first, "targets": {}}, {}, [damaged], []),
            # Rules of another version, or none, are flagged as such, and setup replaces both.
            ("older rules", None, {"rules": old}, ["Managed rules differ. Review setup."], []),
            ("no rules", "{", {"rules": mine}, unmanaged, unmanaged),
        ):
            self.h.p = copy.deepcopy(ready)
            self.h.p["path"] = change.get("path", ready["path"])
            self.h.p["config"]["orchestratorRules"] = change.get("rules", rules)
            file.unlink(missing_ok=True)
            if held is not None:
                file.write_text(held if isinstance(held, str) else json.dumps(held))
            with self.subTest(case):
                self.assertEqual(self.flags(), issues)
                self.assertEqual(self.flags(external=True), elsewhere)  # It keeps its own records.
                # Following the advice settles it.
                if damaged in issues or held == "{":
                    file.unlink()
                self.assertEqual(core.setup(self.args), 0)
                self.assertEqual(self.flags(), [])

    @unittest.skipUnless(SYMLINKS, "Creating symbolic links needs Developer Mode or elevation")
    def test_a_record_behind_a_link_is_flagged_with_the_reason(self):
        """Removing the file it names would not always help, so that is no advice here."""
        self.assertEqual(core.setup(self.args), 0)
        file = settings.applied_file(core.ROOT, "p")
        file.symlink_to(file.rename(file.with_suffix(".moved")))
        reason = f"Refusing a symbolic link in the path of {file}."
        name = "The record of the applied settings is "
        issue = f"{name}unreadable. {reason} Fix that, then run setup again."
        self.assertEqual(self.flags(), [issue])

    def test_settings_saved_without_the_chat_are_recorded(self):
        def busy(*args):
            raise core.ChatBusy("Chat is busy.")

        for name, chat in (
            ("busy from the start", {"status": "working"}),
            ("busy when switched", {"cli": busy}),
            ("switch pending", {"cli": lambda *args: None}),
        ):
            with self.subTest(name):
                self.h.p = copy.deepcopy(self.original)
                self.h.live["status"] = chat.get("status", "idle")
                settings.save_applied(core.ROOT, "p", None)
                with patch.object(self.h, "cli", side_effect=chat.get("cli")):
                    self.assertEqual(core.setup(self.args), 1)
                self.assertEqual(self.h.p["config"], self.desired)
                self.assertEqual(self.record()["targets"]["worker"]["model"], "gpt-6.3-astra")
        # With that switch still pending, an apply that leaves the chat alone is recorded too.
        self.args.align_idle = False
        self.args.change = Edit(roles={"worker": {"effort": "high"}})
        self.assertEqual(core.setup(self.args), 1)
        self.assertIn("record is unresolved", self.output.getvalue())
        self.assertEqual(self.record()["targets"]["worker"]["effort"], "high")

    def test_settings_that_were_not_saved_are_not_recorded(self):
        def edit(*args):
            Fixture.cli(self.h, *args)
            self.h.p["config"]["autoInjectCI"] = True

        call = self.h.call

        def fail(action, **kw):
            if action == "project.configure":
                raise core.Issue("CONFIG_CONFLICT")
            return call(action, **kw)

        for name, options in (
            ("the write failed", {"attribute": "call", "side_effect": fail}),
            ("the final check failed", {"attribute": "cli", "side_effect": edit}),
        ):
            with (
                self.subTest(name),
                patch.object(self.h, **options),
                self.assertRaises(core.Issue),
            ):
                core.setup(self.args)
            self.assertIsNone(self.record())
        # The saved alias stays, so the chat switches first and the settings wait for it.
        self.h.p = copy.deepcopy(self.original)
        self.h.p["config"]["orchestrator"] = {"agent": "claude-code", "agentConfig": {"model": "opus"}}
        self.h.live.update(model="claude-opus-5-4", effort="high")
        for marker in core.ROOT.glob("pending-*.json"):
            marker.unlink()
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        with (
            patch.object(self.h, "catalog", return_value=(models, [])),
            patch.object(self.h, "cli"),
        ):
            self.assertEqual(core.setup(self.args), 1)
        self.assertIn("settings not saved", self.output.getvalue())
        self.assertIsNone(self.record())

    def test_a_damaged_record_stops_setup_before_any_write(self):
        core.ROOT.mkdir()
        file = settings.applied_file(core.ROOT, "p")
        for content in ("{", '{"version": 1, "project": "other"}'):
            file.write_text(content, encoding="utf-8")
            with self.subTest(content), self.assertRaisesRegex(core.Issue, "applied-"):
                core.setup(self.args)
            self.assertEqual(file.read_text(encoding="utf-8"), content)
        self.assert_original()
        self.assertEqual(written(core.ROOT), [file.name])

    def test_a_restore_puts_back_the_record_its_backup_holds(self):
        self.assertEqual(core.setup(self.args), 0)
        first, backup = self.record(), self.backup()
        self.assertIsNone(json.loads(backup.read_text(encoding="utf-8"))["applied"])
        self.configure(Edit(roles={"worker": {"effort": "high"}}))
        self.assertEqual(core.setup(self.args), 0)
        self.assertNotEqual(self.record(), first)
        newest = max(core.ROOT.glob("backups/*.json"), key=lambda path: path.name)
        self.assertEqual(json.loads(newest.read_text(encoding="utf-8"))["applied"], first)
        self.assertEqual(self.restore(newest), 0)
        self.assertEqual(self.record(), first)
        self.assertEqual(self.restore(backup), 0)
        self.assertIsNone(self.record())

    def test_a_restore_without_changes_still_puts_the_record_back(self):
        self.assertEqual(core.setup(self.args), 0)
        self.h.p = copy.deepcopy(self.original)
        self.h.live.update(model=self.selection[1], effort=self.selection[2])
        self.assertIsNotNone(self.record())
        args = self.restoring(self.newest())
        self.assertEqual(core.setup(args), 0)
        self.assertTrue(args.changed)  # So the app offers to apply it.
        args.apply = True
        self.assertEqual(core.setup(args), 0)
        lines = self.output.getvalue().splitlines()
        self.assertEqual(lines.count("  applied record removed"), 2)
        self.assertEqual(lines.count("  no changes to the project"), 2)
        self.assertIsNone(self.record())
        args = self.restoring(self.newest())
        self.assertEqual(core.setup(args), 0)
        self.assertFalse(args.changed)
        self.assertEqual(self.output.getvalue().splitlines()[-1], "  no settings changes")

    def restoring(self, file):
        return argparse.Namespace(
            project="p", action="restore", backup=str(file), apply=False, align_idle=False
        )

    def record_lines(self, file):
        """What the preview of a restore says about the record."""
        shown = self.preview(**vars(self.restoring(file)))
        return [line for line in shown if line.startswith("applied record")]

    def test_a_restore_preview_shows_what_changes_in_the_record(self):
        opus, astra = "claude-code/claude-opus-5-5/max", "codex/gpt-6.3-astra/max"
        self.assertEqual(core.setup(self.args), 0)
        self.assertEqual(self.record_lines(self.newest()), ["applied record removed"])
        self.configure(Edit(only="opus"))
        self.assertNotIn("applied record", "\n".join(self.preview()))
        self.assertEqual(core.setup(self.args), 0)
        file = self.newest()
        self.assertEqual(self.record_lines(file), [
            f"applied record worker {opus} -> {astra}",
            "applied record mode only -> by-task",
            "applied record worker models claude-opus-5-5 -> claude-haiku-5-5, claude-opus-5-5, "
            "claude-sonnet-5-5, gpt-6.1-terra, gpt-6.2-sol, gpt-6.3-astra",
        ])
        # Anyone can edit a backup, so a value that no setup left there shows too.
        backup = json.loads(file.read_text(encoding="utf-8"))

        def edited(**parts):
            backup["applied"] = {**self.record(), **parts}
            file.write_text(json.dumps(backup), encoding="utf-8")
            return self.record_lines(file)

        targets = self.record()["targets"]
        targets["worker"]["approval"] = "auto"
        self.assertEqual(edited(targets=targets, profile="inherit"), [
            "applied record worker approval bypass-permissions -> auto",
            "applied record profile adaptive -> inherit",
        ])
        self.assertEqual(edited(policy="1.0"), ["applied record updated"])
        self.assertEqual(edited(), [])
        settings.save_applied(core.ROOT, "p", None)
        self.assertEqual(self.record_lines(file), [
            "applied record orchestrator unset -> claude-code/claude-opus-5-5/xhigh",
            "applied record orchestrator approval unset -> bypass-permissions",
            f"applied record worker unset -> {opus}",
            "applied record worker approval unset -> bypass-permissions",
            f"applied record reviewer unset -> {opus}",
            "applied record reviewer approval unset -> keep",
            "applied record mode unset -> only",
            "applied record worker models unset -> claude-opus-5-5",
            "applied record profile unset -> adaptive",
        ])

    def test_a_record_changed_after_the_restore_preview_is_refused(self):
        self.assertEqual(core.setup(self.args), 0)
        self.configure(Edit(roles={"worker": {"effort": "high"}}))
        self.assertEqual(core.setup(self.args), 0)
        file, held, ready = self.newest(), self.record(), self.h.project("p")
        backup, other = json.loads(file.read_text(encoding="utf-8")), self.record()
        other["targets"]["worker"]["approval"] = "auto"

        def edit_the_backup():
            file.write_text(json.dumps({**backup, "applied": other}), encoding="utf-8")

        def edit_the_record():
            settings.save_applied(core.ROOT, "p", other)

        for edit in (edit_the_backup, edit_the_record):
            with self.subTest(edit.__name__):
                file.write_text(json.dumps(backup), encoding="utf-8")
                settings.save_applied(core.ROOT, "p", held)
                args = self.restoring(file)
                self.assertEqual(core.setup(args), 0)
                edit()
                args.apply = True
                with self.assertRaisesRegex(core.Issue, "new preview"):
                    core.setup(args)
                self.assertEqual(self.h.p, ready)

    def test_a_backup_leaves_out_the_record_of_another_folder(self):
        self.assertEqual(core.setup(self.args), 0)
        self.h.p["path"] = "/elsewhere"  # The project moved, and its record names the old folder.
        moved = self.h.project("p")
        self.configure(Edit(roles={"worker": {"effort": "high"}}))
        self.assertEqual(core.setup(self.args), 0)
        self.assertIsNone(json.loads(self.newest().read_text(encoding="utf-8"))["applied"])
        self.assertEqual(self.restore(self.newest()), 0)
        self.assertEqual(self.h.p, moved)
        self.assertIsNone(self.record())


class EmptyProjectTests(unittest.TestCase):
    """The daemon shows a project without settings as {}, and adds empty sections to any other."""

    SECTIONS = {
        "agentConfig": {}, "attribution": {}, "containerReap": {}, "trackerIntake": {},
        "worker": {"agentConfig": {}}, "orchestrator": {"agentConfig": {}},
    }

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.file = stack.enter_context(temp_env()) / "fake-ao.json"
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        schema = Fixture().get()
        schema["body"]["properties"]["baseRevision"] = {}
        models = {agent: [] for agent in core.AGENTS.values()}
        for model in {m["id"]: m for m in catalog().values()}.values():
            models[model["agent"]].append(model)
        self.save({
            "projects": {"p": {"id": "p", "path": "/p", "config": {}, "configRevision": "0"}},
            "sessions": [],
            "models": models,
            "schema": schema,
        })

    def save(self, state):
        self.file.write_text(json.dumps(state), encoding="utf-8")

    def state(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def config(self):
        return self.state()["projects"]["p"]["config"]

    def apply(self, action="setup", **options):
        """Apply with the real host code and the synthetic ao. Returns what was printed."""
        self.output.seek(0)
        self.output.truncate()
        self.assertEqual(core.setup(argparse.Namespace(
            project="p", action=action, apply=True, align_idle=False, **options)), 0)
        return self.output.getvalue()

    def backups(self):
        return sorted(core.ROOT.glob("backups/*.json"))

    def test_setup_and_restore(self):
        self.assertIn("verified complete project config", self.apply())
        saved = self.config()
        self.assertEqual(saved["worker"]["agent"], "codex")
        self.assertLessEqual(self.SECTIONS.keys(), saved.keys())
        self.assertIsNotNone(settings.load_applied(core.ROOT, "p"))
        self.assertIn("no settings changes", self.apply())
        [backup] = self.backups()
        self.assertIn("verified complete project config", self.apply("restore", backup=str(backup)))
        self.assertEqual(self.config(), {})
        self.assertIsNone(settings.load_applied(core.ROOT, "p"))

    def test_a_setting_added_since_brings_the_sections_back(self):
        self.apply()
        applied = self.config()
        [backup] = self.backups()
        state = self.state()
        state["projects"]["p"]["config"]["defaultBranch"] = "main"
        self.save(state)
        self.apply("restore", backup=str(backup))
        restored = {**self.SECTIONS, "defaultBranch": "main"}
        self.assertEqual(self.config(), restored)
        self.assertIn("no settings changes", self.apply("restore", backup=str(backup)))
        # Each restore's own backup undoes it, whether or not the sections were there before.
        applied["defaultBranch"] = "main"
        for expected in (applied, restored, applied):
            self.apply("restore", backup=str(self.backups()[-1]))
            self.assertEqual(self.config(), expected)

    def test_a_backup_from_before_the_daemon_showed_the_sections(self):
        # An empty model is a setting of its own, so the restore must bring it back too.
        worker = {"agentConfig": {"model": ""}}
        state = self.state()
        state["projects"]["p"]["config"] = {"worker": worker, "reviewers": [{"harness": "codex"}]}
        self.save(state)
        self.apply()
        [backup] = self.backups()
        self.apply("restore", backup=str(backup))
        reviewers = [{"harness": "codex", "agentConfig": {}}]
        expected = {**self.SECTIONS, "worker": worker, "reviewers": reviewers}
        self.assertEqual(self.config(), expected)

    def test_a_mismatch_names_only_settings(self):
        empty = self.state()
        # The daemon drops a null, and another client saves right after orchalyst.
        dropped = copy.deepcopy(empty)
        dropped["projects"]["p"]["config"]["defaultBranch"] = None
        for name, state in (
            ("defaultBranch", dropped), ("autoInjectCI", {**empty, "driftAfterConfigure": True}),
        ):
            with self.subTest(name=name):
                self.save(state)
                with self.assertRaisesRegex(core.Issue, f"^Readback mismatch.*: {name}$"):
                    self.apply()
                self.assertIsNone(settings.load_applied(core.ROOT, "p"))

    def test_a_save_the_daemon_refuses_changes_nothing(self):
        # Another version can leave an agent behind that this daemon does not know.
        state = self.state()
        state["projects"]["p"]["config"] = {"reviewers": [{"harness": "new"}, {"harness": "codex"}]}
        self.save(state)
        with self.assertRaisesRegex(core.Issue, r"INVALID_PROJECT_CONFIG.*settings not written\.$"):
            self.apply()
        self.assertEqual(self.state(), state)
        self.assertIsNone(settings.load_applied(core.ROOT, "p"))


class BackupTests(Case):
    """Restoring backups made by this version, and those made by 1.0 for its six fields."""

    # What 1.0 managed, written out here so that a change to MANAGED cannot hide a break.
    SIX = (
        "orchestratorRules", "agentRules", "workersRequestReview", "autoReview", "worker",
        "orchestrator",
    )

    def six(self, config):
        return {key: config[key] for key in self.SIX if key in config}

    def set_up_by_1_0(self, chat=None, target=None):
        """Leave the project as 1.0 did, with the backup 1.0 wrote. Returns the backup."""
        config = self.h.p["config"]
        config.update(orchestratorRules="old O and 1.0 rules", agentRules="old A and 1.0 rules")
        del config["autoReview"], config["workersRequestReview"]
        config["worker"]["agent"] = "codex"
        config["worker"]["agentConfig"].update(model="gpt-6.3-astra", effort="max")
        config["orchestrator"] = {
            "agent": "claude-code", "agentConfig": {"model": "claude-opus-5-5", "effort": "high"},
        }
        file = core.ROOT / "backups/p-20260101T000000000000Z.json"
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps({
            "project": "p",
            "rootHash": core.digest(self.original["path"]),
            "before": self.six(self.original["config"]),
            "expectedHash": core.digest(self.six(config)),
            "originalHash": core.digest(self.original["config"]),
            "oldSession": chat,
            "targetSession": target,
        }), encoding="utf-8")
        return file

    def test_a_new_backup_lists_its_fields(self):
        self.assertEqual(core.setup(self.args), 0)
        backup = json.loads(self.newest().read_text(encoding="utf-8"))
        self.assertEqual(backup["managed"], [*self.SIX, "reviewers"])
        self.assertEqual(backup["before"]["reviewers"], [{"harness": "codex"}])

    def test_restore_puts_back_the_reviewer_but_never_changes_config_json(self):
        self.assertEqual(core.setup(self.args), 0)
        first = self.newest()
        ready = self.h.project("p")
        self.configure(Edit(roles={"worker": {"effort": "high"}, "reviewer": {"effort": "high"}}))
        self.assertEqual(core.setup(self.args), 0)
        self.assertNotEqual(self.h.p, ready)
        config = (core.ROOT / "config.json").read_bytes()
        with patch.object(settings, "load", side_effect=AssertionError("read config.json")):
            self.assertEqual(self.restore(self.newest()), 0)
            self.assertEqual(self.h.p, ready)
            self.assertEqual(self.restore(first), 0)
        self.assert_original()
        self.assertEqual((core.ROOT / "config.json").read_bytes(), config)
        self.assertIn("note: Restore never changes config.json", self.output.getvalue())

    def test_a_restore_that_brings_back_bypass_explains_it(self):
        self.h.p["config"]["worker"]["agentConfig"] = {"permissions": "bypass-permissions"}
        self.configure(Edit(roles={role: {"approval": "default"} for role in core.ROLES}))
        self.assertEqual(core.setup(self.args), 0)
        # The mode comes from the backup, and the settings have no say in a restore.
        note = (
            "  note: Bypass permissions lets agents act without asking you. To change it: "
            "orchalyst config --project p --worker --approval default, then run setup again.\n"
        )
        for apply in (False, True):
            with self.subTest(apply=apply):
                self.output.truncate(self.output.seek(0))
                self.assertEqual(self.restore(apply=apply), 0)
                self.assertIn(note, self.output.getvalue())
                self.assertIn("note: Restore never changes config.json", self.output.getvalue())
        self.output.truncate(self.output.seek(0))
        self.assertEqual(self.restore(), 0)
        self.assertNotIn("Bypass", self.output.getvalue())

    def test_a_restore_names_the_approval_it_returns_to(self):
        """The backup may hold no approval, and another one is then in effect."""
        bypass = {"agentConfig": {"permissions": "bypass-permissions"}}
        end = ", then run setup again."
        self.configure(Edit(roles={"worker": {"approval": "default"}}))
        for config, lines, roles in (
            (
                bypass,
                [
                    "orchestrator approval bypass-permissions -> bypass-permissions (project-wide)",
                    "worker approval default -> bypass-permissions (project-wide)",
                ],
                " --worker --approval default",
            ),
            (
                {"orchestrator": bypass},
                ["worker approval default -> bypass-permissions (from the orchestrator)"],
                " --worker --approval default",
            ),
        ):
            with self.subTest(config=config):
                self.h.p["config"] = copy.deepcopy(config)
                self.args.align_idle = False
                self.assertEqual(core.setup(self.args), 0)
                shown = self.preview(action="restore", backup=str(self.newest()))
                self.assertEqual([x for x in shown if " approval " in x], lines)
                (note,) = [x for x in shown if "without asking" in x]
                self.assertTrue(note.endswith("orchalyst config --project p" + roles + end), note)

    def test_a_changed_reviewer_stops_a_restore_that_covers_it(self):
        self.assertEqual(core.setup(self.args), 0)
        self.h.p["config"]["reviewers"][0]["agentConfig"]["effort"] = "low"
        with self.assertRaisesRegex(core.Issue, "Managed fields changed"):
            self.restore()

    def test_a_list_of_several_reviewers_can_change_before_a_restore(self):
        """Setup leaves such a list alone, so its backup does not cover it."""
        self.h.p["config"]["reviewers"] = [{"harness": "codex"}, {"harness": "claude-code"}]
        for wait in (False, True):
            with self.subTest(wait=wait):
                before = self.h.project("p")
                self.assertEqual(core.setup(self.args), 0)
                file = self.newest()
                backup = json.loads(file.read_text(encoding="utf-8"))
                self.assertEqual(backup["managed"], list(self.SIX))
                self.assertEqual(backup["before"], self.six(before["config"]))
                if wait:  # The switch back stays queued, and lands before the second try.
                    with patch.object(self.h, "cli") as switch:
                        self.assertEqual(self.restore(file), 1)
                    self.h.cli(*switch.call_args.args)
                for config in (self.h.p["config"], before["config"]):
                    config["reviewers"].append({"harness": "codex", "agentConfig": {"effort": "low"}})
                self.assertEqual(self.restore(file), 0)
                self.assertEqual(self.h.p, before)
                self.assertEqual(core.identity(self.h.live), self.selection)

    def test_a_1_0_backup_restores_its_six_fields_and_leaves_the_reviewer_alone(self):
        source = self.set_up_by_1_0()
        reviewers = [{"harness": "claude-code", "agentConfig": {"model": "claude-opus-5-4"}}]
        self.h.p["config"]["reviewers"] = reviewers
        ready = self.h.project("p")
        self.assertEqual(self.restore(source, align=False), 0)
        self.original["config"]["reviewers"] = reviewers
        self.assert_original()
        self.assertNotIn("reviewer ", self.output.getvalue())
        # Undoing that restore covers the same six fields.
        undo = json.loads(self.newest().read_text(encoding="utf-8"))
        self.assertEqual(undo["managed"], list(self.SIX))
        self.h.p["config"]["reviewers"] = [{"harness": "codex"}]
        self.assertEqual(self.restore(self.newest(), align=False), 0)
        self.assertEqual(self.six(self.h.p["config"]), self.six(ready["config"]))
        self.assertEqual(self.h.p["config"]["reviewers"], [{"harness": "codex"}])

    def test_a_1_0_backup_still_refuses_an_edit_to_its_own_fields(self):
        source = self.set_up_by_1_0()
        self.h.p["config"]["agentRules"] = "newer"
        with self.assertRaisesRegex(core.Issue, "Managed fields changed"):
            self.restore(source, align=False)
        self.assertEqual(self.h.p["config"]["agentRules"], "newer")

    def test_restoring_a_1_0_backup_removes_the_newer_record(self):
        source = self.set_up_by_1_0()
        self.assertEqual(core.setup(self.args), 0)
        record = self.record()
        self.assertIsNotNone(record)
        self.assertEqual(self.restore(self.newest()), 0)
        self.assertIsNone(self.record())
        settings.save_applied(core.ROOT, "p", record)
        self.assertEqual(self.restore(source, align=False), 0)
        self.assertIsNone(self.record())

    def test_a_switch_left_pending_by_1_0_still_proves_its_sync(self):
        old = list(self.selection)
        goal = ["claude-code", "opus", "max"]
        source = self.set_up_by_1_0({"id": "p-1", "selection": old}, goal)
        after = json.loads(source.read_text(encoding="utf-8"))["expectedHash"]
        # When the switch lands, the daemon also saves the chat's alias as the project's model.
        # The chat's model did not change, so only the record's proof explains that edit.
        landed = copy.deepcopy(self.h.p["config"])
        landed["orchestrator"]["agentConfig"]["model"] = "opus"
        marker = core.pending_path(self.h.p, self.h.live)
        core.write_private(marker, {
            "previous": core.digest(old),
            "target": core.digest(goal),
            "sync": core.digest([old, goal, self.six(landed), after]),
        })
        with patch.object(self.h, "cli") as switch:
            self.assertEqual(self.restore(source), 1)
        switch.assert_not_called()
        self.h.p["config"] = landed
        self.h.live["effort"] = "max"
        self.assertEqual(self.restore(source), 0)
        self.assert_original()
        self.assertFalse(marker.exists())

    def test_a_switch_left_pending_while_undoing_1_0_proves_its_sync(self):
        before, after = self.selection, ("claude-code", "claude-opus-5-5", "high")
        source = self.set_up_by_1_0({"id": "p-1", "selection": before}, after)
        self.h.live.update(model=after[1], effort=after[2])
        with patch.object(self.h, "cli") as switch:
            self.assertEqual(self.restore(source), 1)
        # It lands later, and the daemon then saves the chat's model as the project's too.
        self.h.cli(*switch.call_args.args)
        self.assertEqual(core.identity(self.h.live), before)
        self.assertEqual(self.restore(source), 0)
        self.assert_original()

    def test_new_fields_are_checked_before_a_restore_is_planned(self):
        self.assertEqual(core.setup(self.args), 0)
        source = self.newest()
        record = json.loads(source.read_text(encoding="utf-8"))
        before = record["before"]
        six = {key: value for key, value in before.items() if key != "reviewers"}
        applied = self.record()
        loose = copy.deepcopy(applied)
        loose["targets"]["worker"]["approval"] = "anything"
        cases = {
            "managed is not a list": dict(record, managed="worker"),
            "managed has an unknown field": dict(record, managed=[*record["managed"], "env"]),
            "managed holds an object": dict(record, managed=[{}]),
            "a saved field is not managed": dict(record, managed=list(self.SIX)),
            "no list, yet a reviewer": {k: v for k, v in record.items() if k not in ("managed", "applied")},
            "a list, yet no record": {k: v for k, v in record.items() if k != "applied"},
            "a record, yet no list": {k: v for k, v in record.items() if k != "managed"} | {"before": six},
            "a record of another project": dict(record, applied={"version": 1, "project": "q"}),
            "a record that is not one": dict(record, applied=[]),
            "a record of another folder": dict(record, applied={**applied, "rootHash": core.digest("/q")}),
            "a record with an unknown approval": dict(record, applied=loose),
            "reviewers is not a list": dict(record, before={**before, "reviewers": 5}),
            "a reviewer is not an object": dict(record, before={**before, "reviewers": ["codex"]}),
            "a reviewer without a name": dict(record, before={**before, "reviewers": [{"harness": 1}]}),
            "a reviewer's model": dict(
                record, before={**before, "reviewers": [{"agentConfig": {"model": 5}}]}
            ),
            "an approval": dict(
                record, before={**before, "worker": {"agentConfig": {"permissions": True}}}
            ),
        }
        ready = self.h.project("p")
        for label, bad in cases.items():
            with self.subTest(label), self.assertRaisesRegex(
                core.Issue, "Backup file is unreadable or incomplete"
            ):
                source.write_text(json.dumps(bad), encoding="utf-8")
                self.restore(source)
        self.assertEqual(self.h.p, ready)
        source.write_text(json.dumps(dict(record, applied=applied)), encoding="utf-8")
        self.assertEqual(self.restore(source), 0)
        self.assert_original()
        self.assertEqual(self.record(), applied)
