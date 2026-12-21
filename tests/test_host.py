"""Catalog, host boundaries and instruction files, using synthetic data only."""

import argparse
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import SYMLINKS, ssh_host, temp_env
from orchalyst import core
from orchalyst.settings import BUILT_IN
from tests.test_policy import Fixture


class CatalogTests(unittest.TestCase):
    def models(self, rows):
        host = ssh_host(ssh="demo")

        def fake(action, agent, catalogOnly):
            return {"agentId": agent, "models": rows if agent == "claude-code" else []}

        with patch.object(host, "call", side_effect=fake):
            return host.catalog()[0]

    def test_only_unsuffixed_models_in_either_order(self):
        base = {"id": "claude-opus-5-5", "efforts": ["xhigh"]}
        alias = {"id": "opus", "label": "Claude Opus 5.5"}
        for suffix in ("[1m]", "[thinking]"):
            variant = dict(base, id=base["id"] + suffix)
            later = dict(base, id="claude-opus-6" + suffix)
            for pair in ([variant, base], [base, variant]):
                with self.subTest(suffix=suffix, first=pair[0]["id"]):
                    models = self.models([*pair, later, alias])
                    target = core.targets(models, BUILT_IN)["orchestrator"]
                    self.assertEqual(target.model, base["id"])
                    self.assertEqual(models["opus"]["verifiedAlias"], "opus")
            self.assertNotIn("opus", self.models([variant, alias]))
            models = self.models([base, later, dict(alias, label="Opus 6")])
            self.assertNotIn("verifiedAlias", models["opus"])

    def test_disabled_hidden_and_wrong_agent_models(self):
        rows = [
            {"id": "claude-opus-6", "hidden": True},
            {"id": "claude-opus-7", "disabled": True},
            {"id": "gpt-6.3-astra"},
            {"id": "opus", "label": "Opus 5.5", "disabled": True},
            {"id": "claude-opus-5-5"},
        ]
        models = self.models(rows)
        self.assertEqual(set(models), {"opus", "claude-opus-5-5"})
        self.assertEqual(models["opus"]["id"], "claude-opus-5-5")
        self.assertNotIn("verifiedAlias", models["opus"])

    def test_every_offered_model_is_kept_by_its_exact_id(self):
        # A pin can name an older version, a variant or a model outside the known families.
        rows = [
            {"id": "claude-opus-5-4", "efforts": ["high"]},
            {"id": "claude-opus-5-5", "efforts": ["high", "max"]},
            {"id": "claude-opus-5-5[1m]", "efforts": ["max"]},
            {"id": "claude-fable-5-2", "efforts": ["max"]},
            {"id": "opus", "label": "Opus 5.5", "efforts": ["high"]},
            {"id": "sonnet", "label": "Sonnet 5.5"},
            {"id": "claude-opus-5-3", "hidden": True},
            {"id": "gpt-6.3-astra"},
            {"id": None},
            {},
        ]
        models = self.models(rows)
        self.assertEqual(
            {name: m["id"] for name, m in models.items()},
            {"opus": "claude-opus-5-5", **{row["id"]: row["id"] for row in rows[:4]}},
        )
        self.assertEqual(models["claude-opus-5-4"]["efforts"], ["high"])
        self.assertEqual(models["claude-fable-5-2"]["agent"], "claude-code")
        self.assertEqual(models["opus"]["efforts"], ["high", "max"])
        self.assertEqual(models["opus"]["verifiedAlias"], "opus")

    def test_grant_refusal_propagates(self):
        host = ssh_host(ssh="demo")
        with (
            patch.object(host, "call", side_effect=core.Issue("GRANT_REFUSED")),
            self.assertRaisesRegex(core.Issue, "GRANT_REFUSED"),
        ):
            host.catalog()


class HostTests(unittest.TestCase):
    @unittest.skipUnless(SYMLINKS, "Creating symbolic links needs Developer Mode or elevation")
    def test_windows_ao_lookup(self):
        with temp_env() as home, patch.object(core, "WIN", True):
            cwd = home / "working"
            cwd.mkdir()
            link = home / "alias"
            link.symlink_to(cwd, target_is_directory=True)
            fixed = home / "Program Files/agent-orchestrator/resources/daemon"
            user = home / ".local/bin"
            path = home / "absolute"
            relative = cwd / "relative"
            for directory in (user, fixed, path, relative):
                directory.mkdir(parents=True)
            for directory in (cwd, relative, user, fixed, path):
                (directory / "ao.exe").touch()
            previous = Path.cwd()
            os.chdir(cwd)
            try:
                os.environ["ProgramFiles"] = str(home / "Program Files")
                os.environ["PATH"] = os.pathsep.join(
                    ["", ".", "relative", str(cwd), str(link), str(path)]
                )
                with patch("shutil.which", return_value=str(cwd / "ao.exe")):
                    self.assertEqual(core.local_ao(), str(user / "ao.exe"))
                    (user / "ao.exe").unlink()
                    self.assertEqual(core.local_ao(), str(fixed / "ao.exe"))
                    (fixed / "ao.exe").unlink()
                    self.assertEqual(core.local_ao(), str(path / "ao.exe"))
                    (cwd / "ao.exe").unlink()
                    (cwd / "ao.exe").symlink_to(path / "ao.exe")
                    self.assertEqual(core.local_ao(), str(path / "ao.exe"))
                    (cwd / "ao.exe").unlink()
                    (cwd / "ao.exe").touch()
                    (path / "ao.exe").unlink()
                    (path / "ao.exe").symlink_to(cwd / "ao.exe")
                    with self.assertRaisesRegex(core.Issue, "CLI not found"):
                        core.local_ao()
            finally:
                os.chdir(previous)

    def test_empty_ssh_is_never_local(self):
        with patch.object(core, "local_ao") as lookup:
            with self.assertRaisesRegex(core.Issue, "host alias"):
                core.Host(ssh="")
            lookup.assert_not_called()

    def test_inventory_does_not_substitute_label_for_explicit_empty_alias(self):
        args = argparse.Namespace(local=False, ssh=["demo="], reviews=False)
        with patch.object(core, "WIN", False), patch.object(core, "inventory_host") as visit:
            rows = core.inventory_rows(args)
        visit.assert_called_once()
        self.assertEqual(rows[-1]["host"], "ssh:demo")
        self.assertIn("host alias", rows[-1]["warnings"][0])

    def test_ssh_argv_and_read_only_actions(self):
        h = ssh_host(ssh="box")
        with patch.object(core, "run", return_value="{}") as run:
            h.call("project.get", id="p")
            run.assert_called_once_with(
                [
                    "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                    "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes",
                    "-o", "ForwardAgent=no", "-o", "ConnectTimeout=6", "box",
                    "~/.local/bin/ao call project.get --input -",
                ],
                '{"id": "p"}', what="call project.get",
            )
            for args in (
                ("project", "set-config"), ("call", "project.configure"),
                ("session", "switch"), ("actions", "show"), ("call", "unknown"),
            ):
                with self.subTest(args=args), self.assertRaisesRegex(core.Issue, "read-only"):
                    h.cli(*args)
            self.assertEqual(run.call_count, 1)

    def test_wsl_argv_and_inventory(self):
        with (
            temp_env() as home,
            patch.object(core, "WIN", True),
            patch.object(core, "local_ao", return_value="fake"),
            patch.object(core, "run", side_effect=[
                '{"projects":[]}', "docker-desktop\nDemo\n", "/home/demo", '{"projects":[]}',
            ]) as run,
        ):
            wsl = home / "System32/wsl.exe"
            wsl.parent.mkdir()
            wsl.touch()
            os.environ["PATH"] = str(wsl.parent)
            rows = core.inventory_rows(argparse.Namespace(local=False, ssh=None, reviews=False))
            self.assertEqual([x["host"] for x in rows], ["windows", "wsl:Demo"])
            self.assertEqual(run.call_args_list[1].args[0], [str(wsl), "--list", "--running", "--quiet"])
            prefix = [str(wsl), "-d", "Demo", "--exec"]
            self.assertEqual(run.call_args_list[2].args[0], prefix + ["sh", "-c", "echo ~"])
            self.assertEqual(
                run.call_args_list[3].args[0],
                prefix + ["/home/demo/.local/bin/ao", "project", "ls", "--json"],
            )
            with (
                patch.object(core, "run", return_value="~"),
                self.assertRaisesRegex(core.Issue, "Cannot locate WSL user home"),
            ):
                core.Host(wsl="Demo")

    def test_windows_path_entries_may_be_quoted(self):
        # Windows lets a quoted PATH entry name a folder, even one whose name holds the separator.
        with temp_env() as home, patch.object(core, "WIN", True):
            sep = os.pathsep
            for name in ("OpenSSH", "Open" + sep + "SSH"):
                with self.subTest(folder=name):
                    folder = home / name
                    folder.mkdir()
                    (folder / "ssh.exe").touch()
                    for entry in ('"' + str(folder) + '"', str(home / "none") + sep + '"' + str(folder) + '"'):
                        os.environ["PATH"] = entry
                        self.assertEqual(core.find_program(("ssh.exe",)), str(folder / "ssh.exe"))
                    (folder / "ssh.exe").unlink()
            plain = home / "plain"
            plain.mkdir()
            (plain / "ssh.exe").touch()
            os.environ["PATH"] = str(plain)
            self.assertEqual(core.find_program(("ssh.exe",)), str(plain / "ssh.exe"))
            # An unmatched quote hides no later entry.
            os.environ["PATH"] = '"' + str(home / "none") + sep + str(plain)
            self.assertEqual(core.find_program(("ssh.exe",)), str(plain / "ssh.exe"))
            # Extended-length and device paths are not supported, as in the launcher.
            for prefix in ("\\\\?\\", "\\\\.\\", "//?/", "//./"):
                with self.subTest(prefix=prefix):
                    os.environ["PATH"] = prefix + str(plain)
                    self.assertIsNone(core.find_program(("ssh.exe",)))

    def test_windows_programs_never_come_from_the_working_directory(self):
        # Windows process creation searches the working directory before PATH.
        args = argparse.Namespace(local=False, ssh=None, reviews=False)
        with temp_env() as home, patch.object(core, "WIN", True):
            cwd, system = home / "working", home / "System32"
            for directory in (cwd, system):
                directory.mkdir()
            for name in ("ssh.exe", "wsl.exe"):
                (cwd / name).touch()
            previous = Path.cwd()
            os.chdir(cwd)
            try:
                os.environ["PATH"] = os.pathsep.join(["", ".", str(cwd), str(system)])
                with (
                    patch.object(core, "run", return_value='{"projects":[]}') as run,
                    patch.object(core, "local_ao", return_value="fake"),
                ):
                    with self.assertRaisesRegex(core.Issue, "^SSH client not found$"):
                        core.Host(ssh="demo")
                    rows = core.inventory_rows(args)
                    self.assertEqual([row["host"] for row in rows], ["windows"])
                    self.assertEqual([call.args[0][1:] for call in run.call_args_list], [["project", "ls", "--json"]])
                for name in ("ssh.exe", "wsl.exe"):
                    (system / name).touch()
                with patch.object(core, "run", return_value="/home/demo") as run:
                    self.assertEqual(core.Host(ssh="demo").prefix[0], str(system / "ssh.exe"))
                    self.assertEqual(core.Host(wsl="Demo").prefix[0], str(system / "wsl.exe"))
                run.assert_called_once_with(
                    [str(system / "wsl.exe"), "-d", "Demo", "--exec", "sh", "-c", "echo ~"],
                    what="WSL user home",
                )
            finally:
                os.chdir(previous)

    def test_incomplete_sessions_do_not_drop_a_host(self):
        h = Fixture()
        rows = [
            {"id": "missing-project", "role": "worker"},
            {"id": "missing-role", "projectId": "p"},
            {"id": "p-2", "projectId": "p", "role": "worker"},
        ]
        with (
            patch.object(h, "get", return_value={"projects": [{"id": "p"}]}),
            patch.object(h, "sessions", return_value=rows),
            patch.object(h, "name", "test", create=True),
        ):
            result = core.inventory_host(h)
        self.assertEqual(result["projects"][0]["active_workers"], 1)
        self.assertEqual(result["warnings"], [])
        # The summary names the newest version of each family, not every offered model.
        self.assertEqual(result["catalog"].keys(), core.AGENTS.keys())

    def test_timeouts_are_redacted(self):
        with (
            patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 18)),
            self.assertRaisesRegex(core.Issue, "^command: TimeoutExpired$"),
        ):
            core.run(["fake"])


class InstructionTests(unittest.TestCase):
    @unittest.skipUnless(SYMLINKS, "Creating symbolic links needs Developer Mode or elevation")
    def test_rules_from_files_and_external_symlinks(self):
        with temp_env() as home:
            root = home / "project"
            root.mkdir()
            p = {"config": {}, "path": str(root)}
            shared = home / "outside"
            shared.write_text("You are a relay.")
            (root / "CLAUDE.md").symlink_to(shared)
            mode, notes = core.source_rules(p)
            self.assertEqual(mode, "adaptive")
            self.assertIn("CLAUDE.md points outside the project", str(notes))
            (root / "AGENTS.md").write_text("A spawn names no agent.")
            self.assertEqual(core.source_rules(p)[0], "inherit")
            (root / "HOW-WE-WORK.md").write_text(
                "You are a relay. Mechanical: A. Implementation: B. Reasoning: C."
            )
            mode, notes = core.source_rules(p)
            self.assertEqual(mode, "relay")
            self.assertIn(
                "HOW-WE-WORK.md has role-specific model choices. "
                "The orchalyst settings take precedence on agent, model, effort and approval.",
                notes,
            )
            p["config"]["orchestratorRulesFile"] = "../outside"
            with self.assertRaisesRegex(core.Issue, "orchestratorRulesFile"):
                core.source_rules(p)
            p["config"].clear()
            (root / "AGENTS.md").write_bytes(b"x" * 2_000_001)
            with self.assertRaisesRegex(core.Issue, "too large"):
                core.source_rules(p)
