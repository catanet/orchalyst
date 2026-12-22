"""Exercise the CLI in process, with only the synthetic ao on PATH."""

import copy
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.helpers import FAKE_AO, HOSTILE, temp_env, written
from orchalyst import cli, core, settings
from tests.test_policy import Fixture, catalog


def revision(config):
    """The synthetic daemon derives each revision from the stored content, as the real one does."""
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]


class NextTurn(Fixture):
    """Simulate a daemon that syncs even an effort-only switch on the next turn."""

    pending = None

    def cli(self, *args):
        assert args[:3] == ("session", "switch", "p-1")
        assert "--force" not in args and self.pending is None
        self.pending = args

    def next_turn(self):
        args = self.pending
        assert args
        self.pending = None
        model = args[args.index("--model") + 1] if "--model" in args else self.live["model"]
        self.live.update(model=model, effort=args[args.index("--effort") + 1])
        role = self.p["config"].setdefault("orchestrator", {"agent": "claude-code"})
        role.setdefault("agentConfig", {})["model"] = model



class Snapshots(NextTurn):
    """Return a separate copy for each session read, as the daemon's JSON responses are."""

    def call(self, action, **kw):
        result = super().call(action, **kw)
        return copy.deepcopy(result) if action == "session.get" else result

class CliCase(unittest.TestCase):
    """One synthetic project, and the commands run in process against it."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(temp_env())
        self.file = self.home / "fake-ao.json"
        h = Fixture()
        # The daemon only ever stores and returns a normalized config.
        h.p["config"].update(
            agentConfig={},
            attribution={},
            containerReap={},
            trackerIntake={},
            orchestrator={"agentConfig": {}},
            reviewers=[{"harness": "codex", "agentConfig": {}}],
        )
        h.p["configRevision"] = revision(h.p["config"])
        schema = h.get()
        schema["body"]["properties"]["baseRevision"] = {}
        self.state = {
            "projects": {"p": h.p},
            "sessions": [h.live],
            "models": {
                agent: [m for m in catalog().values() if m["agent"] == agent]
                for agent in ("codex", "claude-code")
            },
            "schema": schema,
        }
        self.save()

    def save(self):
        self.file.write_text(json.dumps(self.state), encoding="utf-8")

    def calls(self):
        log = self.home / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def invoke(self, expected, *args):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "argv", ["orchalyst", *args]),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                status = cli.main()
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, expected, (args, out.getvalue(), err.getvalue()))
        return out.getvalue(), err.getvalue()

    def assert_error(self, out, err, code):
        self.assertEqual(err, "")
        self.assertTrue(out.isascii())
        value = json.loads(out)
        self.assertEqual(set(value), {"error", "message"})
        self.assertEqual(value["error"], code)
        self.assertTrue(value["message"])


class CliTests(CliCase):
    def test_isolation(self):
        self.assertFalse(any(k.startswith("AO_") for k in os.environ))
        self.assertEqual(Path.home(), self.home)
        self.assertEqual(core.ROOT, self.home / ".orchalyst")
        self.assertEqual(core.LEGACY_ROOT, self.home / ".orch-policy")
        self.assertEqual(core.local_ao(), str(FAKE_AO))
        for program in ("ao", "wsl.exe", "ssh", "/other/ao", sys.executable):
            with self.subTest(program=program), self.assertRaisesRegex(AssertionError, "subprocess"):
                subprocess.run([program, "--version"], check=False)
        with patch.dict(os.environ, {"AO_PROJECT_ID": "foreign", "EXTRA": "secret"}), temp_env():
            self.assertNotIn("AO_PROJECT_ID", os.environ)
            self.assertNotIn("EXTRA", os.environ)
            self.assertNotEqual(core.ROOT.parent, self.home)

    def test_text_output_survives_a_legacy_code_page(self):
        # Before Python 3.15, Windows encodes redirected output with the ANSI code page.
        name = "caf\u00e9-\U0001f680"
        self.state["sessions"][0]["id"] = name
        self.state["projects"][name] = {"id": name, "config": {}}
        self.save()
        for args in (("check", "p"), ("inventory", "--local")):
            with self.subTest(args=args):
                out, err = (io.TextIOWrapper(io.BytesIO(), encoding="cp1252") for _ in range(2))
                with (
                    patch.object(sys, "argv", ["orchalyst", *args]),
                    patch.object(sys, "stdout", out),
                    patch.object(sys, "stderr", err),
                ):
                    self.assertEqual(cli.main(), 1)
                out.flush()
                err.flush()
                self.assertIn("caf\u00e9-?", out.buffer.getvalue().decode("cp1252"))
                self.assertEqual(err.buffer.getvalue(), b"")
        # Errors go to stderr, which the same code page encodes.
        err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with (
            patch.object(sys, "argv", ["orchalyst", "check", "p", "--" + name]),
            redirect_stdout(io.StringIO()),
            patch.object(sys, "stderr", err),
        ):
            self.assertEqual(cli.main(), 2)
        err.flush()
        self.assertIn("unrecognized arguments: --caf\u00e9-?", err.buffer.getvalue().decode("cp1252"))

    def test_text_sanitizes_ids_and_review_data_but_json_preserves_them(self):
        self.state["sessions"].append(
            dict(id=HOSTILE, projectId="p", kind="worker", prs=[{"state": "open"}])
        )
        self.state["reviews"] = [
            {"prNumber": 1, "latestRun": {"triggerSource": HOSTILE, "status": "running"}}
        ]
        self.state["projects"][HOSTILE] = {"id": HOSTILE, "config": {}}
        self.save()
        for args in (("check", "p"), ("inventory", "--local")):
            with self.subTest(args=args):
                out, err = self.invoke(1, *args, "--reviews")
                self.assertEqual(err, "")
                self.assertIn("demo]0;title[2J31mend", out)
                self.assertTrue(out.replace("\n", "").isprintable(), repr(out))
                raw, err = self.invoke(1, *args, "--json", "--reviews")
                self.assertEqual(err, "")
                self.assertTrue(raw.isascii())
                self.assertIn(json.dumps(HOSTILE)[1:-1], raw)
                data = json.loads(raw)
                if args[0] == "inventory":
                    self.assertEqual(data[0]["projects"][1]["project"], HOSTILE)
                else:
                    self.assertEqual(data["reviews"][0]["source"], HOSTILE)

    def test_setup_and_restore_text(self):
        self.state["projects"]["p"]["config"]["worker"]["agentConfig"]["model"] = HOSTILE
        self.state["sessions"][0]["id"] = HOSTILE
        self.save()
        out, err = self.invoke(0, "setup", "p", "--align-idle", "--apply")
        self.assertEqual(err, "")
        self.assertTrue(out.replace("\n", "").isprintable())
        self.assertIn("demo]0;title[2J31mend", out)
        backup = next(core.ROOT.glob("backups/*"))
        out, err = self.invoke(0, "restore", "p", str(backup), "--align-idle", "--apply")
        self.assertEqual(err, "")
        self.assertTrue(out.replace("\n", "").isprintable())
        self.assertIn("demo]0;title[2J31mend", out)

    def test_end_to_end_preview_apply_check_and_restore(self):
        before = self.file.read_bytes()
        self.invoke(1, "check", "p")
        out, err = self.invoke(0, "setup", "p", "--align-idle")
        self.assertIn("DRY RUN", out)
        self.assertEqual(err, "")
        self.assertFalse(core.ROOT.exists())
        self.assertEqual(self.file.read_bytes(), before)
        self.invoke(0, "setup", "p", "--align-idle", "--apply")
        set_up = json.loads(self.file.read_bytes())["projects"]["p"]
        self.assertNotEqual(set_up["configRevision"], json.loads(before)["projects"]["p"]["configRevision"])
        backup = next(core.ROOT.glob("backups/*"))
        calls = self.calls()
        self.assertLess(
            calls.index(["call", "project.configure", "--input", "-"]),
            next(i for i, args in enumerate(calls) if args[:2] == ["session", "switch"]),
        )
        with patch.dict(os.environ, {"AO_PROJECT_ID": "p"}):
            result, err = self.invoke(0, "check", "--json")
        self.assertEqual(err, "")
        self.assertEqual(json.loads(result)["issues"], [])
        result, err = self.invoke(0, "inventory", "--local", "--json")
        self.assertEqual(err, "")
        self.assertEqual(json.loads(result)[0]["projects"][0]["project"], "p")
        saved = self.file.read_bytes()
        prior = len(self.calls())
        self.invoke(0, "restore", "p", str(backup), "--align-idle")
        self.assertEqual(self.file.read_bytes(), saved)
        self.invoke(0, "restore", "p", str(backup), "--align-idle", "--apply")
        # Identical content gets its revision back, so the restore returns the whole state.
        after = json.loads(self.file.read_bytes())
        self.assertNotEqual(after["projects"]["p"]["configRevision"], set_up["configRevision"])
        self.assertEqual(after, json.loads(before))
        self.assertNotIn(["call", "agent.models", "--input", "-"], self.calls()[prior:])

    def test_synthetic_daemon_replaces_normalizes_and_syncs_like_the_real_one(self):
        h = core.Host()
        project = h.project("p")
        config = {k: v for k, v in project["config"].items() if k != "reviewers"}
        config.update(autoReview=False, worker={"agent": "codex"})
        echo = h.call(
            "project.configure", id="p", baseRevision=project["configRevision"], config=config
        )
        saved = h.project("p")
        self.assertEqual(echo["project"], saved)
        self.assertNotEqual(saved["configRevision"], project["configRevision"])
        self.assertEqual(saved["configRevision"], revision(saved["config"]))
        h.call("project.configure", id="p", baseRevision=saved["configRevision"], config=config)
        self.assertEqual(h.project("p"), saved)
        self.assertNotIn("reviewers", saved["config"])
        self.assertNotIn("autoReview", saved["config"])
        self.assertEqual(saved["config"]["worker"], {"agent": "codex", "agentConfig": {}})
        h.cli("session", "switch", "p-1", "--model", "claude-haiku-5-5", "--effort", "low")
        self.assertEqual(
            h.project("p")["config"]["orchestrator"],
            {"agent": "claude-code", "agentConfig": {"model": "claude-haiku-5-5"}},
        )

    def test_concurrent_save_is_refused_with_the_daemon_reason(self):
        expected = copy.deepcopy(self.state)
        config = expected["projects"]["p"]["config"]
        config["autoInjectCI"] = not config["autoInjectCI"]
        expected["projects"]["p"]["configRevision"] = revision(config)
        self.state["raceConfigure"] = True
        self.save()
        out, err = self.invoke(3, "setup", "p", "--apply")
        self.assertIn("backup", out)
        self.assertEqual(
            err,
            "orchalyst: call project.configure: PROJECT_CONFIG_CHANGED (exit 1). "
            "Project settings not written as requested. Inspect the readback and backup.\n",
        )
        configures = [c for c in self.calls() if c[:2] == ["call", "project.configure"]]
        self.assertEqual(len(configures), 1)
        # Only the other client's edit landed: no partial or retried write.
        self.assertEqual(json.loads(self.file.read_bytes()), expected)

    def test_readback_is_a_fresh_read_not_the_echo(self):
        sessions = copy.deepcopy(self.state["sessions"])
        self.state["driftAfterConfigure"] = True
        self.save()
        out, err = self.invoke(3, "setup", "p", "--align-idle", "--apply")
        self.assertIn("backup", out)
        self.assertNotIn("verified", out)
        self.assertEqual(
            err, "orchalyst: Readback mismatch. Inspect backup before retry: autoInjectCI\n"
        )
        self.assertNotIn("session", [c[0] for c in self.calls()])
        # The whole state: the saved echo plus only the other client's edit, chat untouched.
        state = json.loads(self.file.read_bytes())
        echo = state["echo"]
        config = dict(echo["config"], autoInjectCI=not echo["config"]["autoInjectCI"])
        expected = {k: v for k, v in self.state.items() if k != "driftAfterConfigure"}
        expected.update(
            projects={"p": dict(echo, config=config, configRevision=revision(config))},
            sessions=sessions,
            echo=echo,
        )
        self.assertEqual(state, expected)

    def test_switch_first_accepts_unchanged_defaults_when_the_switch_syncs_nothing(self):
        # A saved, verified alias and a full-ID chat: setup and restore each need a save and
        # switch first, and the effort-only switch leaves the saved defaults alone.
        self.state["models"]["claude-code"].append({"id": "opus", "label": "Opus 5.5"})
        project = self.state["projects"]["p"]
        project["config"]["orchestrator"] = {
            "agent": "claude-code", "agentConfig": {"model": "opus", "effort": "high"},
        }
        project["configRevision"] = revision(project["config"])
        self.state["sessions"][0].update(model="claude-opus-5-5", effort="high")
        self.save()
        before = json.loads(self.file.read_bytes())
        for args in (("setup", "p"), ("restore", "p", "BACKUP")):
            with self.subTest(command=args[0]):
                if args[0] == "restore":
                    args = ("restore", "p", str(next(core.ROOT.glob("backups/*"))))
                prior = len(self.calls())
                out, err = self.invoke(0, *args, "--align-idle", "--apply")
                self.assertEqual(err, "")
                self.assertIn("verified complete project config", out)
                calls = self.calls()[prior:]
                switch = next(i for i, c in enumerate(calls) if c[:2] == ["session", "switch"])
                self.assertNotIn("--model", calls[switch])
                self.assertLess(switch, calls.index(["call", "project.configure", "--input", "-"]))
                saved = json.loads(self.file.read_bytes())["projects"]["p"]["config"]
                self.assertEqual(saved["orchestrator"]["agentConfig"]["model"], "opus")
        self.assertEqual(json.loads(self.file.read_bytes()), before)

    def test_a_save_the_daemon_stores_differently_fails_closed(self):
        # A stored config the daemon would normalize on save, such as one from an older build.
        self.state["projects"]["p"]["config"]["trackerIntake"] = {"enabled": False}
        self.save()
        out, err = self.invoke(3, "setup", "p", "--apply")
        self.assertIn("backup", out)
        self.assertNotIn("verified", out)
        self.assertEqual(
            err, "orchalyst: Readback mismatch. Inspect backup before retry: trackerIntake\n"
        )

    def test_usage_errors_show_the_command_synopsis(self):
        for args in (
            ("check",), ("check", "bad/id"), ("check", "p", "--worker", "w"),
            ("check", "p", "--tier", "complex"),
            ("check", "p", "--tier", "specialist", "--worker", "w"),
            ("check", "p", "--requested-model", "m"),
            ("setup", "/"), ("restore", "p"), ("setup", "p", "--unknown"),
            ("clear-pending",), ("clear-pending", "p", "--align-idle"),
            # An empty ID, such as an unset variable, must not mean all projects.
            *(("config", "--only", "opus", "--project", value) for value in ("", "bad/id")),
            ("config", "p"), ("config", "--worker"), ("config", "--effort", "high"),
            ("setup", "p", "--effort", "high"), ("setup", "p", "--only", "opus", "--by-task"),
            ("config", "--worker", "--agent", "codex", "--model", "opus"),
            # Only one of the two would change.
            *(("config", "--only", "opus", "--project", "p", "--project", x) for x in "pq"),
            ("setup", "p", "--only", "opus", "--worker", "--model", "astra"),
            ("inventory", "--local", "--ssh", "box"),
            *(("inventory", "--ssh", value) for value in ("", "=", "a=", "=a", " ", "a= ")),
        ):
            with self.subTest(args=args):
                out, err = self.invoke(2, *args)
                self.assertEqual(out, "")
                self.assertIn(f"usage: orchalyst {args[0]} ", err)
                self.assertIn(f"orchalyst {args[0]}: error:", err)
        self.assertFalse((self.home / "calls.jsonl").exists())
        self.assertFalse(core.ROOT.exists())

    def test_json_usage_errors(self):
        for args in (
            ("check",), ("check", "p", "--tier", "bogus"), ("inventory", "--ssh", "x="),
            ("inventory", "--local", "--ssh", "x"), ("unknown",), ("check", "--bogus"),
            ("config", "--project", ""), ("config", "--effort", "high"),
            ("config", "--worker", "--agent", "codex", "--model", "opus"),
        ):
            with self.subTest(args=args):
                out, err = self.invoke(2, *args, "--json")
                self.assert_error(out, err, "usage_error")

    def test_runtime_failures_and_stderr_hygiene(self):
        self.state["failure"] = "not running. secret payload " + HOSTILE
        self.save()
        for args in (("check", "p"), ("inventory", "--local"), ("setup", "p"), ("restore", "p", "x")):
            with self.subTest(args=args):
                out, err = self.invoke(3, *args)
                self.assertEqual(out, "")
                self.assertIn("not running", err)
                self.assertNotIn("secret", err)
                self.assertTrue(err.rstrip().isprintable())
                if args[0] in ("check", "inventory"):
                    out, err = self.invoke(3, *args, "--json")
                    self.assert_error(out, err, "runtime_error")
                    self.assertNotIn("secret", out)
        self.assertFalse(core.ROOT.exists())

    def test_missing_cli_and_invalid_response(self):
        for args in (("inventory", "--local"), ("check", "p")):
            with self.subTest(args=args), patch.dict(os.environ, {"PATH": ""}):
                out, err = self.invoke(3, *args, "--json")
                self.assert_error(out, err, "runtime_error")
                self.assertIn("CLI not found", out)
        self.state["invalid"] = True
        self.save()
        out, err = self.invoke(3, "check", "p", "--json")
        self.assert_error(out, err, "runtime_error")
        self.assertIn("Invalid response", out)

    def test_partial_inventory_keeps_readable_hosts(self):
        self.state["projects"].clear()
        self.save()
        out, err = self.invoke(1, "inventory", "--ssh", "demo=invalid!", "--json")
        self.assertEqual(err, "")
        local, remote = json.loads(out)
        self.assertEqual(local["warnings"], [])
        self.assertEqual(remote["host"], "ssh:demo")
        self.assertTrue(remote["warnings"])

    def test_inventory_flags_changed_rules_here_and_on_another_host(self):
        """The settings kept there can explain other models, but no other rules on reviews."""
        h = Fixture()
        h.live.update(model="claude-opus-5-5", effort="xhigh")
        native = "Never use the built-in PR reviewer"
        differ = "  ! Managed rules differ. Review setup."
        private = "  ! Private orchestrator review instructions missing or changed."
        relay = "You are a relay, not a coordinator."
        for own, profile, ban, flag in (
            ("", "adaptive", native, private),
            ("A spawn names no agent.", "inherit", native, private),
            (relay, "relay", "Never launch or publish PR reviews", differ),
        ):
            h.p["config"]["orchestratorRules"] = own
            with patch.object(core, "Host", return_value=h):
                self.invoke(0, "setup", "p", "--prefer", "opus", "--apply")
            rules = h.p["config"]["orchestratorRules"]
            older = rules.replace(f" {core.POLICY_VERSION} / ", " 1.0 / ")
            changed = rules.replace(ban, ban.replace("Never", "Always"))
            missing = "\n".join(x for x in rules.split("\n") if ban not in x)
            for case, text, here, there in (
                ("as saved", rules, [], []),
                # Setup updates an older block here. The same rules are right on another host.
                ("written by 1.0", older, [differ], []),
                ("reversed", changed, [differ], [flag]),
                ("right only above it", core.review_policy(True) + changed, [differ], [flag]),
                ("missing", missing, [differ], [flag]),
            ):
                h.p["config"]["orchestratorRules"] = text
                for external, flags in ((False, here), (True, there)):
                    with (
                        self.subTest(profile=profile, rules=case, external=external),
                        patch.object(core, "Host", return_value=h),
                        patch.object(h, "external", external),
                        patch.object(h, "get", return_value={"projects": [{"id": "p"}]}),
                        patch.object(h, "sessions", return_value=[h.live]),
                    ):
                        out, _ = self.invoke(len(flags), "inventory", "--local")
                        self.assertEqual(
                            [x for x in out.splitlines() if x.startswith(("p [", "  ! "))],
                            [f"p [{profile}] {'REVIEW' if flags else 'OK'}", *flags],
                        )

    def test_errors_are_one_line_and_do_not_leak_exception_data(self):
        out, err = self.invoke(2, "check", "p", "--" + HOSTILE)
        self.assertTrue(err.replace("\n", "").isprintable())
        with patch.object(cli, "check", side_effect=core.Issue(HOSTILE)):
            out, err = self.invoke(3, "check", "p")
            self.assertEqual(err, "orchalyst: demo]0;title[2J31mend\n")
        with patch.object(cli, "check", side_effect=ValueError("private")):
            out, err = self.invoke(3, "check", "p", "--json")
            self.assert_error(out, err, "runtime_error")
            self.assertNotIn("private", out)

    def test_command_help(self):
        overview, _ = self.invoke(0, "--help")
        self.assertIn("Set up one local project", overview)
        self.assertIn("Show or change what each role runs", overview)
        # Keep in step with the README's exit code table.
        self.assertIn(
            "Exit codes: 0 OK; 1 flags, incomplete coverage, a deferred chat, or an apply "
            "waiting on a pending chat switch; 2 usage error; 3 runtime failure; 130 interrupted.",
            " ".join(overview.split()),
        )
        for action, terms in (
            ("check", ("AO_PROJECT_ID", "Worker session", "tier", "specialist", "JSON")),
            ("inventory", ("current host", "SSH", "JSON", "review")),
            (
                "config",
                (
                    "all projects", "save a change at once", "--worker --agent codex", "JSON",
                    "With a project, only its own settings go. Without one, only your defaults do.",
                ),
            ),
            (
                "setup",
                ("Project ID", "idle", "Save", "--worker --agent codex", "again with --apply"),
            ),
            ("restore", ("Project ID", "backup file", "idle", "Save")),
        ):
            with self.subTest(action=action):
                out, err = self.invoke(0, action, "--help")
                self.assertEqual(err, "")
                for term in terms:
                    self.assertIn(term, " ".join(out.split()))

    def test_setup_refusals_do_not_submit_or_snapshot(self):
        cases = (
            ("unsupported", "Unsupported project keys"),
            ("env", "custom environment"),
            ("revision", "Missing config revision"),
            ("mode", "provider-specific mode"),
            ("catalog", "orchestrator: claude-code does not offer opus at xhigh"),
            ("multiple", "Multiple coordinators"),
        )
        for field, reason in cases:
            with self.subTest(field=field):
                state = json.loads(json.dumps(self.state))
                project = state["projects"]["p"]
                config = project["config"]
                if field == "unsupported":
                    config["unknown"] = "private"
                elif field == "env":
                    config["env"] = {"SECRET": "private"}
                    state["schema"]["body"]["properties"]["config"]["properties"]["env"] = {}
                elif field == "revision":
                    project.pop("configRevision")
                elif field == "mode":
                    config["worker"] = {"agent": "other", "agentConfig": {"mode": "private"}}
                elif field == "catalog":
                    state["models"]["claude-code"] = []
                else:
                    state["sessions"].append(dict(state["sessions"][0], id="p-2"))
                self.file.write_text(json.dumps(state), encoding="utf-8")
                out, err = self.invoke(3, "setup", "p", "--align-idle", "--apply")
                self.assertIn(reason, err)
                self.assertNotIn("private", out + err)
                self.assertEqual(written(core.ROOT), [])
        for call in self.calls():
            self.assertNotIn(call[:2], (["call", "project.configure"], ["session", "switch"]))

    def test_host_labels_and_notes_are_clean(self):
        desktop = self.home / ".ao"
        desktop.mkdir()
        labels = desktop / "remotes.json"
        labels.write_text(json.dumps({"remotes": [{"label": HOSTILE}]}))
        self.state["models"]["claude-code"] = []
        self.save()
        out, err = self.invoke(1, "inventory")
        self.assertIn("desktop:demo]0;title[2J31mend (unverified)", out)
        self.assertIn("  - p-1: not compared", out)
        self.assertTrue(out.replace("\n", "").isprintable())
        self.assertEqual(err, "")
        labels.write_text("{")
        out, _ = self.invoke(1, "inventory")
        self.assertIn("Cannot read desktop host labels", out)

    def test_fallbacks_and_worker_check(self):
        self.state["models"]["claude-code"] = []
        self.state["models"]["codex"] = self.state["models"]["codex"][:1]
        self.save()
        out, err = self.invoke(1, "check", "p")
        self.assertIn("no verified choice", out)
        self.assertIn("fallback to gpt-6.3-astra", out)
        self.assertEqual(err, "")
        out, _ = self.invoke(1, "check", "p", "--worker", "unknown", "--tier", "standard")
        self.assertIn("Worker not found", out)

    def test_setup_profiles_and_deferred_alignment(self):
        self.state["sessions"][0]["status"] = "working"
        self.save()
        root = self.home / "project"
        root.mkdir()
        for rule, expected in (
            ("You are a relay.", "Relay-only project"),
            ("A spawn names no agent.", "requires inherited choices"),
        ):
            (root / "AGENTS.md").write_text(rule)
            out, err = self.invoke(1, "setup", "p", "--align-idle")
            self.assertIn(expected, out)
            self.assertIn("AGENTS.md restricts delegation", out)
            self.assertIn("deferred", out)
            self.assertEqual(err, "")
        self.assertFalse(core.ROOT.exists())

    def assert_pending(self, *args):
        out, err = self.invoke(1, *args)
        self.assertEqual(err, "")
        self.assertIn("Chat switch pending or unconfirmed", out)
        self.assertIn("orchalyst check p --json", out)
        self.assertNotIn("verified complete", out)
        self.assertNotIn("verified idle chat", out)
        return out

    def test_pending_switch_reports_saved_and_withheld_settings(self):
        h = NextTurn()
        withheld = "  Project settings not saved yet. Waiting for the chat switch to become visible."
        with patch.object(core, "Host", return_value=h):
            setup = ("setup", "p", "--align-idle", "--apply")
            out = self.assert_pending(*setup)
            self.assertIn("settings saved and verified.", out)
            self.assertNotIn("settings not saved", out)

            source = next(core.ROOT.glob("backups/*.json"))
            restore = ("restore", "p", str(source), "--apply")
            out = self.assert_pending(*restore, "--align-idle")
            self.assertIn(withheld, out.splitlines())
            self.assertNotIn("settings saved", out)

            out = self.assert_pending(*restore)
            self.assertIn("Project settings saved and checked.", out)
            self.assertNotIn("settings not saved", out)
            out = self.assert_pending(*setup)
            self.assertIn(withheld, out.splitlines())
            self.assertNotIn("settings saved", out)

    def test_pending_restore_waits_for_sync_and_retries_with_same_backup(self):
        h = NextTurn()
        original = h.project("p")
        with patch.object(core, "Host", return_value=h):
            with patch.object(h, "cli", side_effect=lambda *a: Fixture.cli(h, *a)):
                self.invoke(0, "setup", "p", "--align-idle", "--apply")
            saved = h.project("p")
            source = next(core.ROOT.glob("backups/*.json"))
            args = ("restore", "p", str(source), "--align-idle")
            with patch.object(h, "call", wraps=h.call) as call:
                out = self.assert_pending(*args, "--apply")
                self.assertIn("settings not saved", out)
                self.assertNotIn("project.configure", [c.args[0] for c in call.call_args_list])
            self.assertEqual(h.p, saved)
            h.next_turn()
            self.assertEqual(core.saved(h.p["config"], "orchestrator")[1], "opus")
            out, _ = self.invoke(0, "clear-pending", "p", "--apply")
            self.assertIn("Keeping the record for verification", out)
            self.assertTrue(list(core.ROOT.glob("pending-*.json")))
            h.p["config"]["autoInjectCI"] = True
            self.invoke(0, *args)
            self.invoke(0, *args, "--apply")
            original["config"]["autoInjectCI"] = True
            self.assertEqual(h.p, original)
            self.assertIsNone(h.pending)

    def test_early_restore_cannot_race_pending_setup(self):
        h = NextTurn()
        original = h.project("p")
        with patch.object(core, "Host", return_value=h):
            out = self.assert_pending("setup", "p", "--align-idle", "--apply")
            self.assertIn("settings saved", out)
            setup = h.project("p")
            source = next(core.ROOT.glob("backups/*.json"))
            args = ("restore", "p", str(source), "--align-idle", "--apply")
            self.assert_pending(*args)
            self.assertEqual(h.p, setup)
            self.assertEqual(len(list(core.ROOT.glob("backups/*.json"))), 1)
            h.next_turn()
            self.assertEqual(h.p, setup)
            self.assert_pending(*args)
            h.next_turn()
            self.invoke(0, *args)
            self.assertEqual(h.p, original)

    def test_pending_previews_show_the_plan_without_writing(self):
        h = NextTurn()
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            state = marker.read_bytes()
            saved = h.project("p")
            for args in (("setup", "p"), ("restore", "p", str(source))):
                out, err = self.invoke(0, *args, "--align-idle")
                self.assertEqual(err, "")
                self.assertIn("DRY RUN", out)
                self.assertIn("pending or unconfirmed", out)
                self.assertIn("orchalyst clear-pending p --apply", out)
                self.assertEqual(marker.read_bytes(), state)
                self.assertEqual(h.p, saved)
            self.assertEqual(list(core.ROOT.glob("backups/*")), [source])

    def test_dropped_switch_allows_settings_only_rollback(self):
        h = NextTurn()
        original = h.project("p")
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            h.pending = None  # The daemon dropped the request.
            with patch.object(h, "cli") as switch:
                for _ in range(3):
                    out = self.assert_pending("restore", "p", str(source), "--apply")
                    self.assertIn("settings only", out)
                    self.assertIn("could still change the saved model", out)
                    self.assertEqual(h.p, original)
                switch.assert_not_called()
            self.assert_pending("restore", "p", str(source), "--align-idle", "--apply")

    def test_manual_return_with_no_turn_evidence_has_a_logged_way_out(self):
        h = NextTurn()
        old = core.identity(h.live)
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            h.next_turn()
            h.live.update(model=old[1], effort=old[2])
            marker = next(core.ROOT.glob("pending-*.json"))
            state = marker.read_bytes()
            saved = h.project("p")
            out = self.assert_pending("setup", "p", "--align-idle", "--apply")
            self.assertIn("orchalyst clear-pending p --apply", out)
            with patch.object(h, "cli") as switch:
                out, _ = self.invoke(0, "clear-pending", "p")
                self.assertIn("DRY RUN", out)
                self.assertIn("confirm", out)
                self.assertEqual(marker.read_bytes(), state)
                out, _ = self.invoke(0, "clear-pending", "p", "--apply")
                self.assertIn("Archived", out)
                self.assertFalse(marker.exists())
                archived = next(core.ROOT.glob("cleared-*.json"))
                self.assertEqual(archived.read_bytes(), state)
                self.assertIn(str(archived), out)
                self.assertEqual(h.p, saved)
                self.assertEqual(core.identity(h.live), old)
                switch.assert_not_called()
            self.assert_pending("setup", "p", "--align-idle", "--apply")

    def test_completed_turn_allows_manual_return_to_original_selection(self):
        h = NextTurn()
        h.live["lastCompletedTurnId"] = "turn-1"
        old = core.identity(h.live)
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            h.live["lastActivity"] = "later"
            self.assert_pending("restore", "p", str(source), "--align-idle", "--apply")
            h.next_turn()
            h.live.update(model=old[1], effort=old[2], lastCompletedTurnId="turn-2")
            out, _ = self.invoke(0, "restore", "p", str(source), "--align-idle", "--apply")
            self.assertIn("completed a turn", out)
            self.assertFalse(marker.exists())
            self.assertIsNone(h.pending)
            self.assertEqual(core.identity(h.live), old)

    def test_turn_before_submission_cannot_clear_a_queued_switch(self):
        h = Snapshots()
        h.live["lastCompletedTurnId"] = "turn-1"
        old = core.identity(h.live)
        queue = h.cli

        def turn_then_queue(*args):
            # The record on disk at submission protects by selection alone.
            (marker,) = core.ROOT.glob("pending-*.json")
            submitted = json.loads(marker.read_text(encoding="utf-8"))
            self.assertFalse({"turn", core.TURN_AFTER_SWITCH} & submitted.keys())
            # A user turn completes after the eligibility read, before the switch is submitted.
            h.live["lastCompletedTurnId"] = "turn-2"
            queue(*args)

        with patch.object(core, "Host", return_value=h):
            with patch.object(h, "cli", side_effect=turn_then_queue):
                self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            record = json.loads(marker.read_text(encoding="utf-8"))
            self.assertEqual(record[core.TURN_AFTER_SWITCH], core.completed_turn(h.live))
            self.assertNotIn("turn", record)
            saved = copy.deepcopy(h.p)
            out = self.assert_pending("restore", "p", str(source), "--align-idle", "--apply")
            self.assertNotIn("completed a turn", out)
            self.assertEqual(h.p, saved)
            self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), record)
            self.assertEqual(core.identity(h.live), old)
            h.next_turn()
            h.live["lastCompletedTurnId"] = "turn-3"
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(core.reconcile_pending(record, h.live), (False, record["sync"]))
            self.assertIn("the switch landed", out.getvalue())

    def test_a_turn_recorded_by_an_earlier_build_never_clears_protection(self):
        h = Snapshots()
        h.live["lastCompletedTurnId"] = "turn-1"
        old = core.identity(h.live)
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            # The earlier build stored the turn read before submission under "turn".
            current = json.loads(marker.read_text(encoding="utf-8"))
            legacy = {k: v for k, v in current.items() if k != core.TURN_AFTER_SWITCH}
            legacy["turn"] = core.completed_turn({"lastCompletedTurnId": "turn-1"})
            marker.write_text(json.dumps(legacy), encoding="utf-8")
            # Another turn completes, but the queued switch has not landed yet.
            h.live["lastCompletedTurnId"] = "turn-2"
            saved = copy.deepcopy(h.p)
            out = self.assert_pending("restore", "p", str(source), "--align-idle", "--apply")
            self.assertNotIn("completed a turn", out)
            self.assertEqual(h.p, saved)
            self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), legacy)
            self.assertEqual(core.identity(h.live), old)
            h.next_turn()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(core.reconcile_pending(legacy, h.live), (False, legacy["sync"]))

    def test_unknown_switch_outcome_keeps_selection_only_protection(self):
        h = Snapshots()
        h.live["lastCompletedTurnId"] = "turn-1"
        timeout = subprocess.TimeoutExpired("ao", 5)
        with patch.object(core, "Host", return_value=h), patch.object(h, "cli", side_effect=timeout):
            _, err = self.invoke(3, "setup", "p", "--align-idle", "--apply")
        self.assertIn("Switch outcome unknown", err)
        record = json.loads(next(core.ROOT.glob("pending-*.json")).read_text(encoding="utf-8"))
        self.assertFalse({"turn", core.TURN_AFTER_SWITCH} & record.keys())
        h.live["lastCompletedTurnId"] = "turn-2"
        self.assertEqual(core.reconcile_pending(record, h.live), (True, None))

    def test_changed_selection_reconciles_but_never_overrides_the_new_chat(self):
        h = NextTurn()
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            h.next_turn()
            h.live["effort"] = "max"
            args = ("restore", "p", str(source))
            _, err = self.invoke(3, *args, "--align-idle", "--apply")
            self.assertIn("Chat has since changed", err)
            out, _ = self.invoke(0, *args, "--apply")
            self.assertIn("selection changed", out)
            self.assertFalse(marker.exists())
            self.assertEqual(h.live["effort"], "max")

    def test_unchanged_apply_clears_landed_record_but_preview_does_not(self):
        h = NextTurn()
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            marker = next(core.ROOT.glob("pending-*.json"))
            h.next_turn()
            out, _ = self.invoke(0, "setup", "p", "--align-idle")
            self.assertIn("switch landed", out)
            self.assertTrue(marker.exists())
            out, _ = self.invoke(0, "setup", "p", "--align-idle", "--apply")
            self.assertIn("no settings changes", out)
            self.assertFalse(marker.exists())

    def test_ended_chat_and_replacement_do_not_inherit_pending_switch(self):
        h = NextTurn()
        original = h.project("p")
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            h.live["isTerminated"] = True
            out, _ = self.invoke(0, "setup", "p", "--align-idle")
            self.assertIn("No active chat", out)
            h.live.update(id="p-2", isTerminated=False)
            out, _ = self.invoke(0, "setup", "p", "--align-idle")
            self.assertNotIn("pending or unconfirmed", out)
            self.invoke(0, "restore", "p", str(source), "--align-idle", "--apply")
            self.assertEqual(h.p, original)
            self.assertTrue(marker.exists())

    def test_invalid_pending_records_have_a_remedy_and_do_not_block_previews(self):
        h = NextTurn()
        original = h.project("p")
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            args = ("restore", "p", str(source))
            for bad in ('{"previous": "', '{"previous": "x", "sync": "y"}', '[]'):
                with self.subTest(bad=bad):
                    marker.write_text(bad)
                    for command in (("setup", "p"), args):
                        out, _ = self.invoke(0, *command, "--align-idle")
                        self.assertIn("DRY RUN", out)
                        self.assertIn(str(marker), out)
                        _, err = self.invoke(3, *command, "--align-idle", "--apply")
                        self.assertIn(str(marker), err)
                        self.assertIn("no switch is pending", err)
                        self.assertNotIn("Operation not verified", err)
                    self.assertEqual(marker.read_text(), bad)
            out, _ = self.invoke(1, *args, "--apply")
            self.assertIn(str(marker), out)
            self.assertEqual(h.p, original)
            self.assertTrue(marker.exists())
            self.invoke(0, "clear-pending", "p", "--apply")
            self.assertFalse(marker.exists())

    @unittest.skipIf(os.name == "nt", "Symlinks require privileges on Windows")
    def test_redirected_pending_record_is_never_followed(self):
        h = NextTurn()
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            marker = next(core.ROOT.glob("pending-*.json"))
            state = marker.read_bytes()
            elsewhere = marker.rename(self.home / "elsewhere.json")
            marker.symlink_to(elsewhere)
            out, _ = self.invoke(0, "setup", "p", "--align-idle")
            self.assertIn(str(marker), out)
            for args in (("setup", "p", "--align-idle"), ("clear-pending", "p")):
                _, err = self.invoke(3, *args, "--apply")
                self.assertIn("symlink", err)
                self.assertIn(str(marker), err)
            self.assertTrue(marker.is_symlink())
            self.assertEqual(elsewhere.read_bytes(), state)

    def test_switch_queued_before_timeout_cannot_race_a_verified_restore(self):
        h = NextTurn()
        original = h.project("p")
        old = core.identity(h.live)
        submit = h.cli

        def timeout(*args):
            marker = next(core.ROOT.glob("pending-*.json"))
            self.assertEqual(json.loads(marker.read_text())["previous"], core.digest(old))
            submit(*args)
            raise core.Issue("session switch: TimeoutExpired")

        with patch.object(core, "Host", return_value=h):
            with patch.object(h, "cli", side_effect=timeout):
                _, err = self.invoke(3, "setup", "p", "--align-idle", "--apply")
                self.assertIn("TimeoutExpired", err)
                self.assertIn("orchalyst check p", err)
            saved = h.project("p")
            source = next(core.ROOT.glob("backups/*.json"))
            args = ("restore", "p", str(source), "--align-idle", "--apply")
            self.assert_pending(*args)
            self.assertEqual(h.p, saved)
            h.next_turn()
            self.assert_pending(*args)
            h.next_turn()
            self.invoke(0, *args)
            self.assertEqual(h.p, original)
            self.assertEqual(core.identity(h.live), old)
            self.assertFalse(list(core.ROOT.glob("pending-*.json")))

    def test_settings_only_rollback_can_be_rechecked_after_sync(self):
        h = NextTurn()
        original = h.project("p")
        with patch.object(core, "Host", return_value=h):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            args = ("restore", "p", str(source))
            self.assert_pending(*args, "--apply")
            self.assertEqual(h.p, original)
            h.next_turn()
            self.assertNotEqual(h.p, original)
            self.assert_pending(*args, "--align-idle", "--apply")
            h.next_turn()
            self.invoke(0, *args, "--align-idle", "--apply")
            self.assertEqual(h.p, original)

    def test_clear_pending_is_local_and_scoped_to_the_current_chat(self):
        h = NextTurn()
        with patch.object(core, "Host", return_value=h):
            out, _ = self.invoke(0, "clear-pending", "p", "--apply")
            self.assertIn("No pending record", out)
            self.assertEqual(written(core.ROOT), [])
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            marker = next(core.ROOT.glob("pending-*.json"))
            h.live["id"] = "p-2"
            self.invoke(0, "clear-pending", "p", "--apply")
            h.live["isTerminated"] = True
            self.invoke(0, "clear-pending", "p", "--apply")
            with patch.object(h, "external", True):
                _, err = self.invoke(3, "clear-pending", "p", "--apply")
                self.assertIn("local only", err)
            self.assertTrue(marker.exists())

    def test_inaccessible_pending_path_does_not_hide_the_preview(self):
        h = NextTurn()
        with patch.object(core, "Host", return_value=h):
            marker = core.pending_path(h.p, h.live)
            marker.mkdir(parents=True)
            out, _ = self.invoke(0, "setup", "p", "--align-idle")
            self.assertIn("DRY RUN", out)
            self.assertIn(str(marker), out)
            _, err = self.invoke(3, "setup", "p", "--align-idle", "--apply")
            self.assertIn("regular file", err)
            self.assertTrue(marker.is_dir())

    def test_pending_effort_only_alias_switch_waits_for_sync(self):
        h = NextTurn()
        original = h.project("p")
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        with (
            patch.object(core, "Host", return_value=h),
            patch.object(h, "catalog", return_value=(models, [])),
        ):
            out = self.assert_pending("setup", "p", "--align-idle", "--apply")
            self.assertIn("settings not saved", out)
            self.assertEqual(h.pending, ("session", "switch", "p-1", "--effort", "xhigh"))
            self.assertEqual(h.p, original)
            h.next_turn()
            self.invoke(0, "setup", "p", "--align-idle", "--apply")
            self.assertEqual(core.saved(h.p["config"], "orchestrator"), core.identity(h.live))
            self.assertIsNone(h.pending)

    def test_busy_after_configure_is_a_deferral(self):
        h = Fixture()
        call = h.call

        def busy(action, **kw):
            result = call(action, **kw)
            if action == "project.configure":
                h.live["status"] = "working"
            return result

        with (
            patch.object(core, "Host", return_value=h),
            patch.object(h, "call", side_effect=busy),
            patch.object(h, "cli") as switch,
        ):
            out, err = self.invoke(1, "setup", "p", "--align-idle", "--apply")
            self.assertEqual(err, "")
            self.assertIn("settings saved and verified. Idle chat deferred (busy).", out)
            self.assertNotIn("settings not saved", out)
            self.assertNotIn("verified complete", out)
            self.assertIn(core.START, h.p["config"]["agentRules"])
            switch.assert_not_called()

    def test_no_option_abbreviations(self):
        for args in (("check", "p", "--js"), ("inventory", "--js"), ("setup", "p", "--app")):
            out, err = self.invoke(2, *args)
            self.assertEqual(out, "")
            self.assertIn("unrecognized arguments", err)
        self.assertFalse((self.home / "calls.jsonl").exists())

    def test_json_usage_message_is_clean(self):
        out, err = self.invoke(2, "check", "p", "--" + HOSTILE, "--json")
        self.assert_error(out, err, "usage_error")
        self.assertEqual(json.loads(out)["message"], "unrecognized arguments: --demo]0;title[2J31mend")

    def test_effort_only_sync_can_be_rolled_back_from_its_original_backup(self):
        h = NextTurn()
        original = h.project("p")
        models = catalog()
        models["opus"]["verifiedAlias"] = "opus"
        with (
            patch.object(core, "Host", return_value=h),
            patch.object(h, "catalog", return_value=(models, [])),
        ):
            self.assert_pending("setup", "p", "--align-idle", "--apply")
            source = next(core.ROOT.glob("backups/*.json"))
            marker = next(core.ROOT.glob("pending-*.json"))
            if os.name == "posix":
                self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
            state = marker.read_bytes()
            h.next_turn()
            args = ("restore", "p", str(source), "--align-idle")
            self.invoke(0, *args)
            self.assertEqual(marker.read_bytes(), state)
            with patch.object(h, "cli", side_effect=core.ChatBusy("busy")):
                out, _ = self.invoke(1, *args, "--apply")
                self.assertIn("chat deferred", out)
            self.assertEqual(marker.read_bytes(), state)
            self.assert_pending(*args, "--apply")
            h.next_turn()
            self.invoke(0, *args, "--apply")
            self.assertFalse(marker.exists())
            self.assertEqual(h.p, original)

    def test_switch_command_busy_after_verify(self):
        h = Fixture()
        refusal = subprocess.CompletedProcess(["fake"], 1, stderr=b"busy: private")

        def switch(*args):
            with patch.object(subprocess, "run", return_value=refusal):
                core.run(["fake", *args], what="session switch")

        with patch.object(core, "Host", return_value=h), patch.object(h, "cli", side_effect=switch):
            out, err = self.invoke(1, "setup", "p", "--align-idle", "--apply")
        self.assertIn("settings saved and verified", out)
        self.assertIn("chat deferred", out)
        self.assertNotIn("private", out + err)
        self.assertFalse(list(core.ROOT.glob("pending-*.json")))

    def test_incomplete_backup_has_a_remedy_and_exits_three(self):
        h = Fixture()
        source = core.ROOT / "backups" / "p-incomplete.json"
        source.parent.mkdir(parents=True)
        with patch.object(core, "Host", return_value=h), patch.object(core, "snapshot") as snapshot:
            for content in ("{}", "[]", '{"project":"p"}', '{"project":"p'):
                with self.subTest(content=content):
                    source.write_text(content)
                    out, err = self.invoke(3, "restore", "p", str(source), "--apply")
                    self.assertEqual(out, "")
                    self.assertEqual(
                        err,
                        "orchalyst: Backup file is unreadable or incomplete. "
                        "Choose another backup for this project.\n",
                    )
            snapshot.assert_not_called()


class ConfigTests(CliCase):
    """orchalyst config: show the settings, save a change and name the projects it leaves behind."""

    def stored(self):
        return json.loads((core.ROOT / "config.json").read_text(encoding="utf-8"))

    def test_shows_the_built_in_settings_without_reading_a_project(self):
        out, err = self.invoke(0, "config")
        self.assertEqual(
            out.splitlines(),
            [
                "orchalyst settings for all projects",
                "  orchestrator  claude-code / opus / xhigh / bypass-permissions",
                "  worker        codex / astra / max / bypass-permissions",
                "  reviewer      claude-code / opus / max / keep",
                "  workers       by task",
            ],
        )
        self.assertEqual(err, "")
        self.assertEqual(self.calls(), [])
        self.assertFalse(core.ROOT.exists())

    def test_names_what_is_not_built_in(self):
        self.invoke(0, "config", "--only", "opus")
        out, _ = self.invoke(0, "config")
        self.assertEqual(
            out.splitlines(),
            [
                "orchalyst settings for all projects",
                "  orchestrator  claude-code / opus / xhigh / bypass-permissions",
                "  worker        claude-code / opus / max / bypass-permissions    "
                "agent, model: your defaults",
                "  reviewer      claude-code / opus / max / keep",
                "  workers       only the configured worker                       your defaults",
            ],
        )
        self.invoke(
            0, "config", "--project", "p", "--prefer", "astra", "--reviewer", "--effort", "high"
        )
        self.invoke(0, "config", "--reviewer", "--approval", "auto", "--effort", "low")
        out, _ = self.invoke(0, "config", "--project", "p")
        self.assertEqual(
            out.splitlines(),
            [
                "orchalyst settings for project p",
                "  orchestrator  claude-code / opus / xhigh / bypass-permissions",
                "  worker        codex / astra / max / bypass-permissions         "
                "agent, model: this project",
                "  reviewer      claude-code / opus / high / auto                 "
                "effort: this project; approval: your defaults",
                "  workers       by task, prefer astra                            this project",
            ],
        )

    def test_the_plain_command_lists_the_projects_with_their_own_settings(self):
        self.invoke(0, "config", "--project", "p", "--worker", "--effort", "low")
        out, _ = self.invoke(0, "config", "--project", "dmeo", "--only", "opus")
        self.assertEqual(
            out.splitlines()[-2:], ["  saved", "  dmeo not checked: not registered on this host"]
        )
        prior = len(self.calls())
        out, _ = self.invoke(0, "config")
        self.assertEqual(out.splitlines()[-1], "  projects with their own settings: dmeo, p")
        out, _ = self.invoke(0, "config", "--project", "p")
        self.assertNotIn("dmeo", out)
        self.assertEqual(len(self.calls()), prior)
        self.invoke(0, "config", "--project", "dmeo", "--reset")
        out, _ = self.invoke(0, "config")
        self.assertEqual(out.splitlines()[-1], "  projects with their own settings: p")

    def test_a_change_is_saved_at_once_as_old_and_new(self):
        out, err = self.invoke(0, "config", "--only", "opus", "--reviewer", "--effort", "high")
        self.assertEqual(err, "")
        self.assertEqual(
            out.splitlines()[:6],
            [
                "orchalyst settings for all projects",
                "  worker agent codex -> claude-code",
                "  worker model astra -> opus",
                "  reviewer effort max -> high",
                "  workers by task -> only the configured worker",
                "  saved",
            ],
        )
        self.assertEqual(
            self.stored(),
            {
                "version": 1,
                "defaults": {
                    "worker": {"agent": "claude-code", "model": "opus"},
                    "reviewer": {"effort": "high"},
                    "mode": "only",
                    "prefer": "",
                },
                "projects": {},
            },
        )
        out, _ = self.invoke(0, "config", "--project", "p", "--worker", "--effort", "low")
        self.assertEqual(
            out.splitlines()[:3],
            ["orchalyst settings for project p", "  worker effort max -> low", "  saved"],
        )
        self.assertEqual(self.stored()["projects"], {"p": {"worker": {"effort": "low"}}})
        out, _ = self.invoke(0, "config", "--project", "p", "--worker", "--reset")
        self.assertIn("  worker effort low -> max", out.splitlines())
        self.assertEqual(self.stored()["projects"], {})

    def test_the_same_value_again_changes_nothing(self):
        self.invoke(0, "config", "--worker", "--effort", "high")
        before = (core.ROOT / "config.json").stat()
        out, err = self.invoke(0, "config", "--worker", "--effort", "high")
        self.assertIn("  no settings changes", out.splitlines())
        self.assertNotIn("saved", out)
        self.assertEqual(err, "")
        after = (core.ROOT / "config.json").stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_setting_the_current_value_is_still_saved(self):
        # The project keeps Max even if the owner later lowers it for all projects.
        out, _ = self.invoke(0, "config", "--project", "p", "--worker", "--effort", "max")
        self.assertIn("  saved, with the same values", out.splitlines())
        self.assertEqual(self.stored()["projects"], {"p": {"worker": {"effort": "max"}}})

    def test_going_back_shows_the_worker_that_returns(self):
        astra_again = ["  worker agent claude-code -> codex", "  worker model opus -> astra"]
        only_ends = "  workers only the configured worker -> by task"
        prefer_ends = "  workers by task, prefer opus -> by task"
        for first, back, shown in (
            ("--only opus", "--by-task", [*astra_again, only_ends, "  saved"]),
            ("--prefer opus", "--by-task", [*astra_again, prefer_ends, "  saved"]),
            ("--only opus", "--worker --reset", [*astra_again, only_ends, "  saved"]),
            # Neither --only nor --prefer chose this worker, so --by-task keeps it.
            ("--worker --model opus", "--by-task", ["  saved, with the same values"]),
        ):
            with self.subTest(first=first, back=back):
                self.invoke(0, "config", "--reset")
                self.invoke(0, "config", *first.split())
                out, _ = self.invoke(0, "config", *back.split())
                self.assertEqual(out.splitlines()[1:], shown)

    def test_a_reset_meant_for_only_does_not_bring_bypass_back(self):
        off = ("--approval", "default")
        self.invoke(0, "config", "--orchestrator", *off, "--worker", *off)
        self.invoke(0, "config", "--only", "opus")
        before = self.stored()
        out, err = self.invoke(2, "config", "--only", "opus", "--reset")
        self.assertEqual(out, "")
        self.assertIn(
            "--reset after --only needs its own role: --orchestrator, --worker or --reviewer", err
        )
        self.assertEqual(self.stored(), before)

    def test_json_prints_the_resolved_settings_and_the_project(self):
        out, err = self.invoke(0, "config", "--json")
        self.assertEqual(err, "")
        value = json.loads(out)
        self.assertIsNone(value["project"])
        self.assertEqual(
            value["worker"],
            {
                "agent": "codex", "model": "astra", "effort": "max",
                "approval": "bypass-permissions",
            },
        )
        self.assertEqual((value["mode"], value["sources"]["mode"]), ("by-task", "built-in"))
        self.assertFalse(core.ROOT.exists())
        out, err = self.invoke(0, "config", "--project", "p", "--only", "opus", "--json")
        self.assertEqual(err, "")
        value = json.loads(out)
        self.assertEqual(
            set(value),
            {"project", "orchestrator", "worker", "reviewer", "mode", "prefer", "sources"},
        )
        self.assertEqual((value["project"], value["mode"]), ("p", "only"))
        self.assertEqual(value["sources"]["worker.model"], "project")
        self.assertEqual(self.stored()["projects"]["p"]["mode"], "only")

    def test_a_damaged_file_is_reported_and_kept(self):
        file = core.ROOT / "config.json"
        core.ROOT.mkdir()
        file.write_text('{"version": 1, "defaults": {"worker": {"efort": "high"}}}')
        damaged = file.read_bytes()
        for args in ((), ("--only", "opus"), ("--reset",)):
            with self.subTest(args=args):
                out, err = self.invoke(3, "config", *args)
                self.assertEqual(out, "")
                self.assertIn('"efort"', err)
                self.assertIn(str(file), err)
                out, err = self.invoke(3, "config", *args, "--json")
                self.assert_error(out, err, "runtime_error")
        self.assertEqual(file.read_bytes(), damaged)
        self.assertEqual(self.calls(), [])

    def test_a_change_names_the_enrolled_projects_that_do_not_match_yet(self):
        self.invoke(0, "setup", "p", "--apply")
        self.state = json.loads(self.file.read_bytes())
        self.state["projects"]["never-set-up"] = {"id": "never-set-up", "config": {}}
        self.save()
        before = self.file.read_bytes()
        prior = len(self.calls())
        out, err = self.invoke(0, "config", "--only", "opus")
        self.assertEqual(err, "")
        self.assertEqual(
            out.splitlines()[-2:],
            ["  saved", "  p does not match yet. Run: orchalyst setup p"],
        )
        self.assertEqual(self.file.read_bytes(), before)
        for call in self.calls()[prior:]:
            self.assertNotIn(call[:2], (["call", "project.configure"], ["session", "switch"]))
        self.invoke(0, "setup", "p", "--apply")
        out, _ = self.invoke(0, "config", "--only", "opus")
        self.assertEqual(out.splitlines()[1:], ["  no settings changes"])

    def test_a_projects_own_settings_shield_it_from_the_defaults(self):
        out, _ = self.invoke(0, "config", "--project", "p", "--only", "astra")
        # A named project is reported even before its first setup.
        self.assertIn("  p does not match yet. Run: orchalyst setup p", out.splitlines())
        self.invoke(0, "setup", "p", "--apply")
        out, _ = self.invoke(0, "config", "--only", "opus")
        self.assertIn("  worker model astra -> opus", out.splitlines())
        self.assertNotIn("orchalyst setup", out)

    def test_a_change_names_the_projects_whose_own_settings_stand_in_its_way(self):
        bypass = "--worker --approval bypass --orchestrator --approval bypass"
        off = "--worker --approval default --orchestrator --approval default"
        self.invoke(0, "setup", "p", *bypass.split(), "--apply")
        self.invoke(0, "config", "--project", "q", "--reviewer", "--effort", "low")
        shown = [
            "  p keeps its own settings: orchestrator approval bypass-permissions; "
            "worker approval bypass-permissions",
            "    To do the same there: orchalyst config --project p " + off,
        ]
        out, _ = self.invoke(0, "config", *off.split())
        self.assertEqual(out.splitlines()[3:], ["  saved", *shown])
        out, _ = self.invoke(0, "config", *off.split())
        self.assertEqual(out.splitlines()[1:], ["  no settings changes", *shown])
        out, _ = self.invoke(0, "config", "--worker", "--approval", "keep")
        self.assertIn("  p keeps its own settings: worker approval bypass-permissions", out)
        self.assertNotIn("stays on", out)
        self.invoke(0, *shown[1].partition(": orchalyst ")[2].split())
        out, _ = self.invoke(0, "config", *off.split())
        self.assertNotIn("keeps", out)
        out, _ = self.invoke(0, "config", "--project", "p", "--reviewer", "--effort", "high")
        self.assertNotIn("keeps", out)

    def test_only_the_values_a_change_would_replace_are_named(self):
        codex = "worker agent codex; worker model astra"
        for own, change, kept in (
            ("--only astra", "--only opus", codex),
            ("--only astra", "--by-task", codex + "; workers only the configured worker"),
            ("--prefer astra", "--by-task", codex + "; workers by task, prefer astra"),
            ("--worker --model sonnet", "--only opus", "worker model sonnet"),
            ("--worker --model sonnet --effort low", "--worker --effort high", "worker effort low"),
            ("--worker --model sonnet", "--by-task", ""),
            ("--worker --effort low", "--only opus", ""),
            ("--worker --effort high", "--worker --effort high", ""),
            ("--worker --effort low", "--worker --reset", "worker effort low"),
            ("--worker --effort low", "--reviewer --reset", ""),
            # The same as the built-in value, but the project still does not follow the defaults.
            ("--worker --approval bypass", "--reset", "worker approval bypass-permissions"),
        ):
            with self.subTest(own=own, change=change):
                # The settings file alone tells, so this works without Orchestrator.
                with patch.dict(os.environ, {"PATH": ""}):
                    self.invoke(0, "config", "--reset")
                    self.invoke(0, "config", "--project", "p", "--reset")
                    self.invoke(0, "config", "--project", "p", *own.split())
                    out, _ = self.invoke(0, "config", *change.split())
                named = [line for line in out.splitlines() if "own settings" in line]
                self.assertEqual(named, [f"  p keeps its own settings: {kept}"] if kept else [])
                again = f"    To do the same there: orchalyst config --project p {change}"
                self.assertEqual(again in out.splitlines(), bool(kept))

    def test_a_value_that_came_along_with_a_change_is_named_too(self):
        for defaults, own, change, kept, again in (
            (
                # A new agent starts on its main model.
                "--orchestrator --effort high", "--orchestrator --model sol",
                "--orchestrator --agent codex",
                "orchestrator model sol", "--orchestrator --agent codex --model astra",
            ),
            (
                # The defaults have this agent already, so they keep its model.
                "--worker --model sol", "--worker --model opus",
                "--worker --agent codex",
                "worker agent claude-code; worker model opus",
                "--worker --agent codex --model sol",
            ),
            (
                # The worker that --only chose goes with it.
                "--only opus", "--worker --model sonnet",
                "--by-task --worker --effort high",
                "worker agent claude-code; worker model sonnet",
                "--by-task --worker --effort high --agent codex --model astra",
            ),
            *(
                # A reset drops the worker by itself, and takes no field beside it.
                (
                    "--only opus", "--worker --model sonnet", reset + " --by-task",
                    "worker agent claude-code; worker model sonnet", reset + " --by-task",
                )
                for reset in ("--reset", "--worker --reset")
            ),
        ):
            with self.subTest(change=change), patch.dict(os.environ, {"PATH": ""}):
                self.invoke(0, "config", *defaults.split())
                self.invoke(0, "config", "--project", "p", *own.split())
                out, _ = self.invoke(0, "config", *change.split())
                self.assertIn(f"  p keeps its own settings: {kept}", out.splitlines())
                self.assertIn(
                    f"    To do the same there: orchalyst config --project p {again}",
                    out.splitlines(),
                )
                self.invoke(0, "config", "--project", "p", *again.split())
                same = [
                    json.loads(self.invoke(0, "config", *project, "--json")[0])
                    for project in ((), ("--project", "p"))
                ]
                for role in settings.ALL_ROLES:
                    self.assertEqual(same[0][role], same[1][role])
                for project in ((), ("--project", "p")):
                    self.invoke(0, "config", *project, "--reset")

    def test_no_command_is_printed_for_an_id_a_shell_could_misread(self):
        layer = {"worker": {"effort": "low"}}
        by_hand = {"version": 1, "defaults": {}, "projects": {HOSTILE: layer, "x;id": layer}}
        settings.save(core.ROOT, by_hand, settings.load(core.ROOT))
        out, _ = self.invoke(0, "config")
        self.assertEqual(
            out.splitlines()[-1],
            "  projects with their own settings: demo]0;title[2J31mend, x;id",
        )
        out, _ = self.invoke(0, "config", "--reset")
        self.assertIn("  demo]0;title[2J31mend keeps its own settings: worker effort low", out)
        self.assertIn("  x;id keeps its own settings: worker effort low", out.splitlines())
        self.assertNotIn("To do the same", out)
        self.assertTrue(out.replace("\n", "").isprintable())

    def test_a_change_to_keep_names_the_projects_that_stay_on_bypass(self):
        self.invoke(0, "setup", "p", "--apply")
        self.state = json.loads(self.file.read_bytes())
        # On Bypass by hand and never set up here, so it follows no settings.
        by_hand = {"agentConfig": {"permissions": "bypass-permissions"}}
        self.state["projects"]["q"] = {"id": "q", "config": {"worker": by_hand}}
        self.save()
        keep = "--worker --approval keep --orchestrator --approval keep"
        stays = [
            "  p stays on bypass-permissions for the worker and orchestrator, since keep "
            "leaves it alone",
            "    To change it: orchalyst config --project p --worker --approval default "
            "--orchestrator --approval default",
        ]
        out, _ = self.invoke(0, "config", *keep.split())
        self.assertEqual(out.splitlines()[3:], ["  saved", *stays])
        out, _ = self.invoke(0, "config", *keep.split())
        self.assertEqual(out.splitlines()[1:], ["  no settings changes", *stays])
        out, _ = self.invoke(0, "config", "--reviewer", "--effort", "high")
        self.assertNotIn("stays on", out)
        # Its own keep holds it there too, whatever the defaults say.
        self.invoke(0, "config", "--project", "p", *keep.split())
        out, _ = self.invoke(0, "config", *keep.replace("keep", "default").split())
        self.assertIn(
            "  p keeps its own settings: orchestrator approval keep; worker approval keep",
            out.splitlines(),
        )
        self.assertEqual(out.splitlines()[-3:-1], stays)
        self.invoke(0, *stays[1].partition(": orchalyst ")[2].split())
        out, _ = self.invoke(0, "setup", "p")
        for role in ("worker", "orchestrator"):
            self.assertIn(f"  {role} approval bypass-permissions -> default", out.splitlines())

    def test_keep_names_a_role_that_stays_on_bypass_without_an_approval_of_its_own(self):
        def on(mode):
            return {"agentConfig": {"permissions": mode}}

        for config, orchestrator, named in (
            (on("bypass-permissions"), "keep", "worker and orchestrator"),  # For the whole project.
            # A worker without an approval of its own follows its orchestrator.
            ({"orchestrator": on("bypass-permissions")}, "keep", "worker and orchestrator"),
            ({"orchestrator": on("bypass-permissions")}, "bypass", "worker"),
            ({"orchestrator": on("bypass-permissions")}, "default", ""),
            ({"orchestrator": on("auto")}, "bypass", ""),
        ):
            with self.subTest(config=config, orchestrator=orchestrator):
                self.state["projects"]["p"]["config"] = config
                self.save()
                worker = "--worker --approval keep"
                both = f"{worker} --orchestrator --approval {orchestrator}"
                # The orchestrator's approval still counts if another command set it before.
                for options, roles in ((both, named), (worker, named and "worker")):
                    out, _ = self.invoke(0, "config", "--project", "p", *options.split())
                    found = re.findall("p stays on bypass-permissions for the (.+), since", out)
                    self.assertEqual(found, [roles] if roles else [])
                # Setup says the same: it moves the worker only where config does not name it.
                out, _ = self.invoke(0, "setup", "p")
                self.assertEqual("  worker approval " in out, not named)

    def test_keep_is_no_news_for_a_project_on_another_mode(self):
        keep = "--worker --approval keep --orchestrator --approval keep".split()
        self.invoke(0, "setup", "p", *keep, "--apply")
        out, _ = self.invoke(0, "config", *keep)
        self.assertEqual(out.splitlines()[3:], ["  saved"])

    def test_no_approval_reaches_a_list_of_reviewers(self):
        self.invoke(0, "setup", "p", "--apply")
        self.state = json.loads(self.file.read_bytes())
        entry = {"harness": "codex", "agentConfig": {"permissions": "bypass-permissions"}}
        self.state["projects"]["p"]["config"]["reviewers"] = [entry, entry]
        self.save()
        for approval in ("keep", "default"):
            with self.subTest(approval=approval):
                out, _ = self.invoke(0, "config", "--reviewer", "--approval", approval)
                self.assertNotIn("To change it", out)
                self.assertEqual(
                    out.splitlines()[-1],
                    "  p has more than one reviewer, and setup leaves that list alone",
                )
        out, _ = self.invoke(0, "config", "--worker", "--approval", "keep")
        self.assertNotIn("reviewer", out)

    def test_several_reviewers_are_compared_without_one_the_host_offers(self):
        self.invoke(0, "setup", "p", "--apply")
        self.state = json.loads(self.file.read_bytes())
        self.state["projects"]["p"]["config"]["reviewers"] = [{"harness": "codex"}] * 2
        self.save()
        missing = "  note: reviewer: claude-code does not offer opus at none"
        out, _ = self.invoke(0, "config", "--reviewer", "--effort", "none")
        differs = "  p does not match yet. Run: orchalyst setup p"
        self.assertEqual(out.splitlines()[-3:], ["  saved", differs, missing])
        self.invoke(0, "setup", "p", "--apply")
        out, _ = self.invoke(0, "config", "--worker", "--effort", "high")
        self.assertEqual(out.splitlines()[-3:], ["  saved", differs, missing])
        # A model that setup does need still keeps the project from being compared.
        out, _ = self.invoke(0, "config", "--worker", "--model", "gpt-9.9-astra")
        self.assertEqual(
            out.splitlines()[-1],
            "  p not checked: worker: codex does not offer gpt-9.9-astra at high",
        )

    def test_a_reset_can_leave_a_project_on_bypass_too(self):
        self.invoke(0, "setup", "p", "--reviewer", "--approval", "bypass", "--apply")
        out, _ = self.invoke(0, "config", "--project", "p", "--reviewer", "--reset")
        self.assertIn("  reviewer approval bypass-permissions -> keep", out.splitlines())
        self.assertIn("  p stays on bypass-permissions for the reviewer, since keep", out)

    def test_an_unreachable_orchestrator_leaves_the_save_standing(self):
        for effort, change, reason in (
            ("low", {"failure": "not running. secret"}, "project ls: not running (exit 1)"),
            ("high", {"failure": "", "invalid": True}, "Invalid response for project ls"),
            ("medium", {"invalid": False, "projects": {"p": {"secret": 1}}}, "KeyError"),
        ):
            with self.subTest(reason=reason):
                self.state.update(change)
                self.save()
                out, err = self.invoke(0, "config", "--worker", "--effort", effort)
                self.assertEqual(err, "")
                self.assertEqual(
                    out.splitlines()[-2:], ["  saved", "  projects not checked: " + reason]
                )
                self.assertEqual(self.stored()["defaults"], {"worker": {"effort": effort}})
                out, _ = self.invoke(0, "config", "--project", "p", "--reset")
                self.assertEqual(out.splitlines()[2:], ["  projects not checked: " + reason])
        with patch.dict(os.environ, {"PATH": ""}):
            out, _ = self.invoke(0, "config", "--worker", "--reset")
        self.assertIn("  projects not checked: Orchestrator CLI not found", out.splitlines())
        self.assertEqual(self.stored()["defaults"], {})

    def test_one_unreadable_project_does_not_hide_the_others(self):
        self.invoke(0, "setup", "p", "--apply")
        self.state = json.loads(self.file.read_bytes())
        config = self.state["projects"]["p"]["config"]
        self.state["projects"] = {
            HOSTILE: {"id": HOSTILE, "config": {"orchestratorRules": core.START}},
            # An ID that a shell could misread must never end up in a command to run.
            "x;id": {"id": "x;id", "config": config},
            "5": {"id": 5, "config": config},
            "shape": {"id": "shape", "config": {**config, "worker": []}},
            **self.state["projects"],
        }
        self.save()
        out, _ = self.invoke(0, "config", "--worker", "--approval", "keep")
        self.assertIn("  x;id stays on bypass-permissions for the worker, since keep", out)
        self.assertNotIn("--project x;id", out)
        out, _ = self.invoke(0, "config", "--only", "opus")
        self.assertIn("  demo]0;title[2J31mend not checked: Ambiguous policy markers", out)
        self.assertIn("  x;id not checked: Project id needs manual quoting", out.splitlines())
        self.assertIn("  5 not checked: ", out)
        self.assertIn("  shape not checked: AttributeError", out.splitlines())
        self.assertIn("  p does not match yet. Run: orchalyst setup p", out.splitlines())
        self.assertTrue(out.replace("\n", "").isprintable())

    def test_a_model_or_effort_that_is_not_offered_is_saved_and_reported(self):
        for change, missing in (
            ("--reviewer --effort none", "reviewer: claude-code does not offer opus at none"),
            # A pinned version stands for its family in every role.
            (
                "--only claude-opus-5-9",
                "orchestrator: claude-code does not offer claude-opus-5-9 at xhigh; "
                "worker: claude-code does not offer claude-opus-5-9 at max; "
                "reviewer: claude-code does not offer claude-opus-5-9 at max",
            ),
        ):
            for project in ((), ("--project", "new")):
                with self.subTest(change=change, project=project):
                    out, _ = self.invoke(0, "config", *project, *change.split())
                    self.assertIn("  saved", out.splitlines())
                    self.assertIn("  note: " + missing, out.splitlines())
                    self.invoke(0, "config", *project, "--reset")
        # With projects to compare, the reason is given once, for all of them.
        self.invoke(0, "setup", "p", "--apply")
        self.state = json.loads(self.file.read_bytes())
        self.state["projects"]["q"] = {**self.state["projects"]["p"], "id": "q"}
        self.save()
        out, _ = self.invoke(0, "config", "--worker", "--model", "gpt-9.9-astra")
        self.assertEqual(
            out.splitlines()[-2:],
            ["  saved", "  p, q not checked: worker: codex does not offer gpt-9.9-astra at max"],
        )

    def test_an_unreadable_catalog_is_not_taken_for_a_missing_model(self):
        self.state["models"].pop("codex")
        self.save()
        failed = "codex: call agent.models: failed (exit 1)"
        out, _ = self.invoke(0, "config", "--reviewer", "--agent", "codex")
        self.assertEqual(out.splitlines()[-2:], ["  saved", "  note: " + failed])
        self.invoke(0, "config", "--reviewer", "--reset")
        # Only a role that runs on Codex needs its catalog.
        out, _ = self.invoke(0, "config", "--only", "opus")
        self.assertEqual(out.splitlines()[-1], "  saved")
        self.invoke(0, "setup", "p", "--apply")
        out, _ = self.invoke(0, "config", "--by-task")
        self.assertEqual(out.splitlines()[-2:], ["  saved", "  p not checked: " + failed])
        # The approval can be compared without any catalog.
        out, _ = self.invoke(0, "config", "--worker", "--approval", "keep")
        self.assertIn("  p stays on bypass-permissions for the worker, since keep", out)

    def test_the_command_in_the_bypass_note_works_as_printed(self):
        out, _ = self.invoke(0, "setup", "p")
        self.assertIn("  worker approval auto -> bypass-permissions", out.splitlines())
        keep = re.search(r"To leave approvals as they are: orchalyst (config .*)", out)
        out, _ = self.invoke(0, "setup", "p", "--apply")
        change = re.search(r"To change it: orchalyst (config .*), then run setup again\.", out)
        assert keep and change, out
        self.invoke(0, *change[1].split())
        out, _ = self.invoke(0, "setup", "p", "--apply")
        self.assertIn("  worker approval bypass-permissions -> default", out.splitlines())
        self.invoke(0, *keep[1].split())
        out, _ = self.invoke(0, "setup", "p")
        self.assertIn("  no changes to the project", out.splitlines())

    def test_setup_previews_then_saves_the_same_options(self):
        options = ("--only", "opus", "--worker", "--effort", "high")
        before = self.file.read_bytes()
        out, _ = self.invoke(0, "setup", "p", *options)
        self.assertIn("DRY RUN", out)
        self.assertIn("claude-code/claude-opus-5-5/high", out)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertFalse(core.ROOT.exists())
        self.invoke(0, "setup", "p", *options, "--apply")
        self.assertEqual(
            self.stored(),
            {
                "version": 1,
                "defaults": {},
                "projects": {
                    "p": {
                        "worker": {"agent": "claude-code", "model": "opus", "effort": "high"},
                        "mode": "only",
                        "prefer": "",
                    }
                },
            },
        )
        worker = json.loads(self.file.read_bytes())["projects"]["p"]["config"]["worker"]
        self.assertEqual(worker["agent"], "claude-code")
        self.assertEqual(worker["agentConfig"]["model"], "claude-opus-5-5")
        self.assertEqual(worker["agentConfig"]["effort"], "high")

    def test_a_preview_with_options_ends_with_the_command_that_applies_it(self):
        off = "--worker --approval default --orchestrator --approval default"
        for options in (off, f"--align-idle {off}"):
            with self.subTest(options=options):
                out, _ = self.invoke(0, "setup", "p", *options.split())
                self.assertEqual(
                    out.splitlines()[-1],
                    f"  To apply exactly this: orchalyst setup p {options} --apply",
                )
        out, _ = self.invoke(0, *shlex.split(out.rpartition(": orchalyst ")[2]))
        self.assertNotIn("To apply", out)
        state = json.loads(self.file.read_bytes())
        for role in ("worker", "orchestrator"):
            self.assertEqual(core.approval(state["projects"]["p"]["config"], role), "default")
        self.assertEqual(state["sessions"][0]["effort"], "xhigh")
        # The project now has these settings, so there is nothing left to apply.
        for args in (off.split(), ()):
            self.assertNotIn("To apply", self.invoke(0, "setup", "p", *args)[0])
        # Pinning the value it already has is a change that --apply alone would miss.
        out, _ = self.invoke(0, "setup", "p", "--reviewer", "--effort", "max")
        self.assertIn("setup p --reviewer --effort max --apply", out.splitlines()[-1])

    def test_a_preview_that_defers_the_chat_still_says_how_to_apply_the_rest(self):
        self.state["sessions"][0]["status"] = "working"
        self.save()
        out, _ = self.invoke(1, "setup", "p", "--only", "Opus", "--align-idle")
        self.assertIn("deferred", out)
        self.assertEqual(
            out.splitlines()[-1],
            "  To apply exactly this: orchalyst setup p --align-idle --only Opus --apply",
        )

    def test_only_config_and_setup_take_the_settings_options(self):
        for command in (
            ("check", "p"), ("inventory", "--local"), ("restore", "p", "backup"),
            ("clear-pending", "p"),
        ):
            for options in (("--only", "opus"), ("--by-task",), ("--reset",), ("--reviewer",)):
                with self.subTest(command=command[0], options=options):
                    _, err = self.invoke(2, *command, *options)
                    self.assertIn("unrecognized arguments: " + " ".join(options), err)
        self.assertEqual(self.calls(), [])

    def test_check_still_takes_a_worker_session(self):
        self.state["sessions"].append(
            {
                "id": "p-2", "projectId": "p", "kind": "worker", "autoReviewEnabled": False,
                "harness": "codex", "model": "gpt-6.2-sol", "effort": "medium",
            }
        )
        self.save()
        out, _ = self.invoke(1, "check", "p", "--worker", "p-2", "--tier", "standard")
        self.assertNotIn("p-2", out)
        out, _ = self.invoke(1, "check", "p", "--worker", "p-2", "--tier", "mechanical")
        self.assertIn("p-2: codex/gpt-6.2-sol/medium does not match mechanical", out)
        _, err = self.invoke(2, "check", "p", "--worker")
        self.assertIn("argument --worker: expected one argument", err)
