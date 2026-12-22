"""What the hooks of the Claude Code plugin refuse and say, against a fake Orchestrator."""

import copy
import io
import json
import os
import stat
import sys
import time
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from unittest.mock import patch

from tests import allow_program
from tests.helpers import temp_env, written
from tests.test_policy import catalog
from orchalyst import core, hooks, settings
from orchalyst.cli import main
from orchalyst.files import Issue
from orchalyst.judge import judge
from orchalyst.settings import Edit

REAL_HOST = hooks.Host
ASTRA = "--agent codex --model gpt-6.3-astra --effort max"
OPUS = "--agent claude-code --model claude-opus-5-5 --effort max"
WAY_OUT = "claude plugin disable orchalyst@orchalyst"
# What a project's own instructions say to get another profile than "adaptive".
INHERIT = "The project settings decide every session."
RELAY = "You are a relay."
# Setup leaves a list of several reviewers alone, so it does not stop when the host cannot run
# the reviewer setting. No reviewer setting is in force then.
NO_REVIEWER = {
    "reviewers": [{"harness": "codex"}, {"harness": "claude-code"}],
    "roles": {"reviewer": {"effort": "minimal"}},
}


class FakeHost:
    """Orchestrator with the projects and sessions a test gives it."""

    external = False

    def __init__(self):
        self.projects, self.rows = {}, []
        self.models, self.notes = catalog(), []
        self.reads = []  # what was asked of it, in order
        self.failure: Issue | None = None  # what every read raises

    def read(self, what):
        self.reads.append(what)
        if self.failure:
            raise self.failure

    def project(self, pid):
        self.read("project " + pid)
        if pid not in self.projects:
            raise Issue(f"{pid}: unavailable or degraded project")
        return copy.deepcopy(self.projects[pid])

    def sessions(self, pid):
        self.read("sessions")
        return [dict(row, role=row["kind"]) for row in self.rows if row.get("projectId") == pid]

    def call(self, action, sessionId):
        assert action == "session.get"
        self.read("session " + sessionId)
        for row in self.rows:
            if row["id"] == sessionId:
                return {"session": dict(row)}
        raise Issue("call session.get: not found (exit 1)")

    def catalog(self):
        self.read("catalog")
        return self.models, list(self.notes)

    def add(self, pid):
        self.projects[pid] = {"id": pid, "path": "/srv/" + pid, "config": {}}

    def enroll(self, pid="p", rules="", reviewers=(), **change):
        """Set a project up with these settings, the way `setup --apply` leaves it."""
        self.add(pid)
        previous = settings.load(core.ROOT)
        config = settings.edit(previous, pid, Edit(**change))
        settings.save(core.ROOT, config, previous)
        p, s = self.projects[pid], settings.resolve(config, pid)
        p["config"] = {"orchestratorRules": rules, "reviewers": list(reviewers)}
        profile = core.source_rules(p)[0]
        p["config"] = core.proposed(p, self.models, profile, s)
        settings.save_applied(core.ROOT, pid, core.applied_record(p, s, self.models, profile))

    def run(self, sid, selection, kind="worker", pid="p", name="", status="working"):
        """Add a session, or change one."""
        self.rows = [row for row in self.rows if row["id"] != sid]
        fields = dict(zip(("harness", "model", "effort"), selection.split()))
        self.rows.append(
            {"id": sid, "kind": kind, "displayName": name, "status": status, **fields}
        )
        if pid:  # A session outside any project has no such key.
            self.rows[-1]["projectId"] = pid


class HookCase(unittest.TestCase):
    """A chat of project p's orchestrator, p-1. A test sets the projects up."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(temp_env())
        self.h = FakeHost()
        self.h.add("p")
        self.h.run("p-1", "claude-code claude-opus-5-5 xhigh", kind="orchestrator")
        stack.enter_context(patch.object(hooks, "Host", lambda limit: self.h))
        self.chat("p-1")

    def chat(self, sid, pid="p"):
        os.environ.update(AO_SESSION_ID=sid, AO_PROJECT_ID=pid)

    def orchalyst(self, *args):
        """Run a command. Returns its exit code and what it printed."""
        out = io.StringIO()
        argv = patch.object(sys, "argv", ["orchalyst", *args])
        with argv, redirect_stdout(out), redirect_stderr(out):
            return main(), out.getvalue()

    def start(self, command, tool="Bash"):
        """Why a command is refused. Empty if it may run."""
        return hooks.start({"tool_name": tool, "tool_input": {"command": command}})

    def permit(self, options, pid="p", reason="The user asked"):
        """Record a one-time exception for these options."""
        code, said = self.orchalyst("allow", pid, *options.split(), "--reason", reason)
        self.assertEqual(code, 0, said)
        return said


class StartCase(HookCase):
    def refuse(self, command, *texts, **kwargs):
        with self.subTest(command):
            reason = self.start(command, **kwargs)
            self.assertTrue(reason, "allowed")
            for text in texts:
                self.assertIn(text, reason)
            return reason

    def allow(self, *commands):
        for command in commands:
            with self.subTest(command):
                self.assertEqual(self.start(command), "")


class StartTests(StartCase):
    def test_a_worker_must_fit_its_project(self):
        self.h.enroll(only="opus")
        self.allow("ao spawn", "ao spawn " + OPUS)
        reason = self.refuse("ao spawn " + ASTRA, "settings for p", "codex / gpt-6.3-astra", OPUS)
        self.assertNotIn(WAY_OUT, reason)
        self.refuse("ao spawn " + ASTRA, OPUS, tool="Monitor")

    def test_what_a_start_leaves_out_comes_from_the_saved_defaults(self):
        self.h.enroll()
        self.allow("ao spawn", "ao orchestrator spawn", "ao spawn --kind orchestrator")
        self.h.projects["p"]["config"]["worker"]["agentConfig"]["effort"] = "low"
        self.refuse("ao spawn", "gpt-6.3-astra / low")
        self.allow("ao orchestrator spawn")

    def test_a_long_refusal_stays_within_the_limit_of_the_hook(self):
        self.h.enroll()
        command = "; ".join(f"ao spawn --agent codex --model m-{number}" for number in range(99))
        self.assertEqual(len(self.refuse(command, "m-0", "m-9")), 10_000)

    def test_what_starts_nothing_asks_nothing(self):
        self.h.enroll(only="opus")
        self.allow("ls", f"echo 'ao spawn {ASTRA}'", "ao spawn --help", "ao session ls", "")
        self.assertEqual(hooks.start({"tool_name": "Monitor", "tool_input": {"ws": {}}}), "")
        self.allow(f"ao spawn {ASTRA} --host demo", "ao session fork p-9 --host demo")
        self.allow("ao project set-config p --agent-rules 'Never run ao spawn'")
        self.allow("ao spawn --standalone " + ASTRA)
        self.allow("ao review ls p-2", "ao review trigger p-2 --host demo")
        self.assertEqual(self.h.reads, [])

    def test_only_in_a_session_orchestrator_started(self):
        self.h.enroll(only="opus")
        for name in ("AO_SESSION_ID", "AO_PROJECT_ID"):
            with patch.dict(os.environ):
                del os.environ[name]
                self.allow("ao spawn " + ASTRA)
        self.assertEqual(self.h.reads, [])

    def test_a_start_in_another_project_uses_its_settings(self):
        self.h.enroll("p", only="opus")
        self.h.enroll("q", only="astra")
        self.allow(f"ao spawn --project q {ASTRA}")
        self.refuse(f"ao spawn --project q {OPUS}", "settings for q", ASTRA)
        self.refuse(f"ao spawn {OPUS}; ao spawn --project q {OPUS}", "settings for q")

    def test_a_project_without_settings_in_force_is_never_refused(self):
        self.allow("ao spawn " + ASTRA)
        self.assertEqual(self.h.reads, [])
        self.h.enroll(only="opus")
        self.refuse("ao spawn " + ASTRA)
        # The same ID now names another folder, which was not set up.
        self.h.projects["p"]["path"] = "/srv/moved"
        self.allow("ao spawn " + ASTRA)

    def test_the_profile_in_force_is_the_one_setup_found(self):
        self.h.enroll(rules=INHERIT)
        self.allow("ao spawn")
        self.refuse("ao spawn " + OPUS, "uses only its saved default")
        self.h.projects["p"]["config"]["orchestratorRules"] = ""
        self.refuse("ao spawn " + OPUS, "uses only its saved default")
        self.h.enroll()
        self.h.projects["p"]["config"]["orchestratorRules"] = INHERIT
        self.allow("ao spawn " + OPUS)

    def test_a_switch_or_a_fork_is_judged_by_its_session(self):
        self.h.enroll("p")
        self.h.enroll("q", only="opus")
        self.h.run("q-1", "codex gpt-6.3-astra max", pid="q")
        self.refuse("ao session fork q-1", "settings for q")
        self.refuse("ao session switch q-1 --effort high", "settings for q")
        self.allow("ao session switch q-1 " + OPUS.replace("--agent ", ""))
        self.allow("ao session switch $AO_SESSION_ID --effort xhigh")
        self.refuse("ao session switch $AO_SESSION_ID --effort high", "settings for p")

    def test_a_session_outside_any_project_has_no_settings(self):
        self.h.enroll("p", only="opus")
        self.h.run("standalone-1", "codex gpt-6.3-astra max", pid="")
        self.allow("ao session fork standalone-1", "ao session switch standalone-1 --effort low")

    def test_a_subagent_belongs_to_the_project_of_its_session(self):
        self.h.enroll("p")
        self.h.enroll("q", only="opus")
        self.h.run("q-1", "claude-code claude-opus-5-5 max", pid="q")
        self.allow("ao subagent start Look --agent codex", "ao subagent start Look --session q-1")
        self.refuse("ao subagent start Look --agent codex --session q-1", "settings for q")

    def test_a_built_in_review_belongs_to_the_project_of_its_session(self):
        self.h.enroll("p")
        self.h.enroll("q", rules=INHERIT)
        self.h.add("r")
        for sid, pid in (("p-2", "p"), ("q-1", "q"), ("r-1", "r"), ("standalone-1", "")):
            self.h.run(sid, "claude-code claude-opus-5-5 max", pid=pid)
        for command in (
            "ao review trigger",
            "ao review trigger p-2 --model claude-opus-5-5",
            "ao review execute --session p-2",
            "ao review restart p-2",
            'ao review trigger "$ID"',
        ):
            self.refuse(command, "built-in reviewer", OPUS)
        self.refuse("ao review trigger q-1", "built-in reviewer", "only its saved default")
        self.allow("ao review trigger r-1", "ao review trigger standalone-1")
        self.chat("r-1", "r")
        self.allow("ao review trigger", 'ao review trigger "$ID"')
        self.refuse("ao review trigger p-2", "built-in reviewer", OPUS)

    def test_without_a_reviewer_setting_a_review_runs_like_any_worker(self):
        self.h.enroll(prefer="astra", **NO_REVIEWER)
        self.allow("ao spawn", f"ao spawn --name 'Review: PR 5' {ASTRA}")
        for command in (
            "ao spawn " + OPUS,
            f"ao spawn --name 'Review: PR 5' {OPUS}",
            "ao review trigger",
        ):
            reason = self.refuse(command, "--agent codex --model gpt-6.3-astra")
            self.assertNotIn(WAY_OUT, reason)

    def test_the_tools_of_orchestrator(self):
        self.h.enroll(only="opus")
        spawn = {"projectId": "p", "harness": "codex", "model": "gpt-6.3-astra", "effort": "max"}
        for tool, given in (
            ("mcp__ao__session_spawn", spawn),
            ("mcp__ao__call", {"action": "session.spawn", "input": spawn}),
            ("mcp__ao__session_switch", {"sessionId": "p-1", "effort": "high"}),
            ("mcp__ao__subagent_start", {"task": "Look", "agent": "codex"}),
            ("mcp__ao__review_trigger", {"sessionId": "p-1"}),
            ("mcp__ao__call", {"action": "review.trigger", "input": {"sessionId": "p-1"}}),
        ):
            with self.subTest(tool):
                reason = hooks.start({"tool_name": tool, "tool_input": given})
                self.assertIn("--model claude-opus-5-5", reason)
        given = {"action": "session.list", "input": {}}
        self.assertEqual(hooks.start({"tool_name": "mcp__ao__call", "tool_input": given}), "")

    def test_one_refusal_refuses_the_call_and_says_so_once(self):
        self.h.enroll(only="opus")
        self.assertEqual(
            self.start(f"ao spawn {OPUS}; ao spawn {ASTRA}; ao spawn {ASTRA}"),
            self.start("ao spawn " + ASTRA),
        )
        both = self.refuse(f"ao spawn {ASTRA}; ao spawn --effort low", "gpt-6.3-astra", "/ low")
        self.assertEqual(both.count("do not allow"), 2)

    def test_a_target_that_cannot_be_read_follows_the_current_project(self):
        commands = (
            "ao spawn --project q$X",
            "ao spawn --project q$X $ARGS",
            "ao spawn --standalone $ARGS",
            "ao session fork q-$N",
            "ao spawn --name 'x",
            # The other machine could be this one.
            "ao spawn --host $H",
            "ao spawn --host demo$H",
            "ao spawn --host demo$H $ARGS",
            "ao session fork p-9 --host $H",
        )
        self.h.enroll("q")
        self.allow(*commands)
        self.h.enroll("p")
        for command in commands:
            self.refuse(command, "cannot be read")

    def test_a_start_that_cannot_be_read_follows_every_project_it_names(self):
        commands = (
            "ao spawn --project q $ARGS",
            "ao spawn --project q --host $H",
            "ao session fork q-1 $ARGS",
            "ao session restore $ID --project q --model claude-opus-5-5",
            "ao subagent start Look --session q-1 $ARGS",
            "verb=spawn; ao $verb --project q",
            "ao session fork q-1; echo 'x",
        )
        self.h.add("q")
        self.h.run("q-1", "claude-code claude-opus-5-5 max", pid="q")
        self.allow(*commands)
        for pid in ("q", "p"):
            self.h.enroll(pid)
            for command in commands:
                self.refuse(command, "cannot be read")
            settings.applied_file(core.ROOT, pid).unlink()

    def test_only_what_says_where_a_start_belongs_can_hide_that(self):
        given = '{"projectId": "%s", "parentSessionId": "\'$ID\'", "harness": "codex", '
        given += '"model": "gpt-6.3-astra", "effort": "max"}'
        spawn = f"ao call session.spawn --input '{given}'"
        self.h.enroll("p", only="opus")
        self.h.enroll("q", only="astra")
        self.h.run("q-1", "claude-code claude-opus-5-5 max", pid="q")
        self.allow(spawn % "q")
        self.refuse(spawn % "p", "settings for p", OPUS)
        self.refuse("ao session restore q-1 --project $P --effort low", "settings for q", ASTRA[8:])

    def test_a_change_and_a_start_need_two_commands(self):
        """A start is judged before its command runs, so by what held before the change."""
        self.h.enroll("p")
        self.h.enroll("q")
        for command in (
            "ao project set-config p --model claude-haiku-4-5 && ao spawn",
            "ao spawn; ao project set-config p --model claude-haiku-4-5",
            'ao project set-config "$AO_PROJECT_ID" --permission auto; ao session fork p-1',
            'ao project set-config p --permission auto; ao spawn --name "$NAME"',
            'ao project set-config "$OTHER" --permission auto; ao spawn --project q',
            "bash -c \"ao project set-config q 'x\"; ao spawn --project q",
            "orchalyst setup p --only opus --apply && ao spawn " + OPUS,
            "orchalyst restore p backup.json --apply && ao spawn",
            f"orchalyst allow p {ASTRA} --reason x && ao spawn {ASTRA}",
        ):
            self.refuse(command, "two separate commands")
        command = "ao project set-config q --permission auto && ao spawn --project q"
        self.refuse(command, "apply to this worker", "may run in q")
        self.allow(
            "ao project set-config p --model claude-haiku-4-5",
            "ao project set-config q --model claude-haiku-4-5 && ao spawn",
            "ao project set-config p --host demo --model claude-haiku-4-5 && ao spawn",
            "orchalyst setup p --only opus && ao spawn",  # only a preview
            "orchalyst setup p --apply && ao spawn --standalone --agent codex",
        )
        # Two commands would not help these.
        for start, text in (("ao spawn 'x", "be read"), ("ao review trigger", "reviewer posts")):
            reason = self.refuse("ao project set-config p --permission auto; " + start, text)
            self.assertNotIn("two separate commands", reason)
        self.chat("r-1", "r")
        self.allow("ao project set-config r --model claude-haiku-4-5 && ao spawn")

    def test_what_cannot_be_verified_is_refused_with_the_way_out(self):
        self.h.enroll()
        self.h.failure = Issue("call project.get: not running (exit 1)")
        self.refuse("ao spawn", "not running", WAY_OUT)
        self.h.failure = None
        self.refuse("ao session fork p-9", "not found", WAY_OUT)
        del self.h.projects["p"]
        self.refuse("ao spawn", "degraded project", WAY_OUT)
        self.h.enroll()
        settings.applied_file(core.ROOT, "p").write_text("{", encoding="utf-8")
        self.refuse("ao spawn", "not valid JSON", WAY_OUT)
        # What counts is whether the project of the start was set up.
        self.chat("r-1", "r")
        self.refuse("ao spawn --project p", "not valid JSON", WAY_OUT)
        self.refuse("ao spawn --project p $ARGS", "not valid JSON", WAY_OUT)
        self.allow("ao session fork p-9")

    def test_without_orchestrator_only_starts_are_refused(self):
        self.h.enroll()
        with patch.object(hooks, "Host", side_effect=Issue("No ao command was found.")):
            self.allow("ls", "ao session ls")
            self.refuse("ao spawn", "No ao command was found. If", WAY_OUT)

    def test_a_bug_refuses_only_where_settings_are_in_force(self):
        with patch.object(hooks, "read_command", side_effect=ZeroDivisionError):
            self.allow("ao spawn")
            self.h.enroll()
            self.refuse("ao spawn", "ZeroDivisionError", WAY_OUT)
        self.assertIn(WAY_OUT, hooks.start({"tool_name": "Bash", "tool_input": None}))
        for name in ("judge", "exceptions"):
            with patch.object(hooks, name, side_effect=ZeroDivisionError):
                self.refuse("ao spawn", "ZeroDivisionError", WAY_OUT)

    @unittest.skipIf(os.name == "nt", "Windows cannot start a script from its first line")
    def test_a_hung_orchestrator_is_a_refusal_in_time(self):
        """Claude Code runs the call when its hook takes too long, so the answer comes first."""
        self.h.enroll()
        slow = self.home / "slow"
        slow.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(5)\n", encoding="utf-8")
        slow.chmod(0o755)
        with (
            allow_program(slow),
            patch.object(core, "local_ao", lambda: str(slow)),
            patch.object(hooks, "Host", REAL_HOST),
            patch.object(hooks, "START_LIMIT", 0.2),
        ):
            began = time.monotonic()
            self.refuse("ao spawn; ao spawn --effort low; ao session fork p-7", "Timeout", WAY_OUT)
            self.assertLess(time.monotonic() - began, 2)


class ExceptionTests(StartCase):
    def setUp(self):
        super().setUp()
        self.h.enroll(only="opus")

    def files(self):
        """The kinds of exception files on disk."""
        names = [name.partition("-") for name in written(core.ROOT)]
        return [kind for kind, _, _ in names if kind in ("allow", "used")]

    def test_an_exception_allows_one_start(self):
        said = self.permit(ASTRA)
        self.assertRegex(said, r"^p: one start of codex / gpt-6.3-astra / max .* \d\d:\d\d\.$")
        self.refuse("ao spawn --agent codex --model gpt-6.3-astra --effort high")
        self.allow("ao spawn " + ASTRA)
        self.assertEqual(self.files(), ["used"])
        self.refuse("ao spawn " + ASTRA)

    def test_a_refused_call_does_not_use_an_exception(self):
        self.permit(ASTRA)
        self.refuse(f"ao spawn {ASTRA}; ao spawn --effort low", "/ low")
        self.refuse(f"ao spawn {ASTRA}; ao spawn {ASTRA}")
        self.assertEqual(self.files(), ["allow"])
        self.permit(ASTRA)
        self.allow(f"ao spawn {ASTRA}; ao spawn {ASTRA}")
        self.assertEqual(self.files(), ["used", "used"])

    def test_an_exception_lasts_an_hour(self):
        self.permit(ASTRA)
        with patch.object(time, "time", return_value=time.time() + 3601):
            self.refuse("ao spawn " + ASTRA)
        self.allow("ao spawn " + ASTRA)

    def test_an_exception_is_for_one_project(self):
        self.h.enroll("q", only="opus")
        self.permit(ASTRA, pid="q")
        self.refuse("ao spawn " + ASTRA)
        self.allow("ao spawn --project q " + ASTRA)

    def test_an_exception_does_not_cover_an_automation(self):
        """It would start such a worker again and again, where no hook sees it."""
        self.permit(ASTRA)
        create = "ao automation create " + ASTRA.replace("--agent", "--harness")
        self.refuse(create, "settings for p", "this automation")
        self.allow("ao spawn " + ASTRA)

    def test_an_exception_does_not_cover_a_built_in_review(self):
        self.permit(ASTRA)
        self.refuse("ao review trigger " + ASTRA, "built-in reviewer")
        self.allow("ao spawn " + ASTRA)

    def test_an_exception_does_not_cover_a_start_that_can_repeat(self):
        """The hook sees such a command once, however many sessions it starts."""
        self.permit(ASTRA)
        for command in (
            f"for i in 1 2 3; do ao spawn {ASTRA}; done",
            f"go() {{ ao spawn {ASTRA}; }}; go; go",
            f"seq 3 | xargs -n1 ao spawn {ASTRA} --prompt",
        ):
            self.refuse(command, "settings for p", "this worker")
        self.allow("ao spawn " + ASTRA)

    def test_an_agent_alias_names_the_same_agent(self):
        self.permit("--agent claude --model claude-fable-5 --effort max")
        self.allow("ao spawn --agent claude-code --model claude-fable-5 --effort max")

    def test_of_two_starts_at_once_only_one_gets_the_exception(self):
        self.permit(ASTRA)

        def judge_late(*args):
            verdict = judge(*args)
            for file in core.ROOT.glob("allow-*"):
                file.rename(file.with_name(file.name.replace("allow", "used")))
            return verdict

        with patch.object(hooks, "judge", judge_late):
            self.refuse("ao spawn " + ASTRA, "exception", WAY_OUT)

    def test_a_damaged_exception_allows_nothing(self):
        self.permit(ASTRA)
        [file] = core.ROOT.glob("allow-*")
        good = json.loads(file.read_text(encoding="utf-8"))
        for damaged in ([], {}, {**good, "expires": "never"}, {**good, "agent": None}):
            file.write_text(json.dumps(damaged), encoding="utf-8")
            self.refuse("ao spawn " + ASTRA, "settings for p")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_an_exception_is_kept_private(self):
        self.permit(ASTRA)
        [file] = core.ROOT.glob("allow-*")
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        core.ROOT.rename(self.home / "moved")
        core.ROOT.symlink_to(self.home / "moved")
        code, said = self.orchalyst("allow", "p", *ASTRA.split(), "--reason", "x")
        self.assertEqual(code, 3)
        self.assertIn("symbolic link", said)

    def test_an_exception_names_everything(self):
        for args in (
            ["p", "--agent", "codex", "--model", "gpt-6.3-astra", "--effort", "max"],
            ["p", *ASTRA.split()[2:], "--reason", "x"],
            ["p", *ASTRA.split(), "--reason", " \n"],
            ["p", *ASTRA.replace("max", "maximal").split(), "--reason", "x"],
            ["p", "--agent", "codex", "--model", "a b", "--effort", "max", "--reason", "x"],
            ["p", "--agent=-x", "--model", "m", "--effort", "max", "--reason", "x"],
            ["../p", *ASTRA.split(), "--reason", "x"],
        ):
            with self.subTest(args):
                self.assertEqual(self.orchalyst("allow", *args)[0], 2)
        self.assertEqual(self.files(), [])

    def test_an_exception_needs_settings_to_be_an_exception_from(self):
        code, said = self.orchalyst("allow", "r", *ASTRA.split(), "--reason", "x")
        self.assertEqual(code, 3)
        self.assertIn("No settings are in force for r", said)


class TurnCase(HookCase):
    def turn(self, conversation="c-1", **fields):
        """What a new turn is told. Empty if nothing."""
        return hooks.turn({"session_id": conversation, **fields})

    def told(self, *texts, **kwargs):
        said = self.turn(**kwargs)
        for text in texts:
            self.assertIn(text, said)
        return said

    def quiet(self, *conversations):
        for conversation in conversations or ("c-1",):
            self.assertEqual(self.turn(conversation), "")


class SettingsToldTests(TurnCase):
    def test_the_first_turn_names_the_settings_in_force(self):
        self.h.enroll()
        self.assertEqual(
            self.turn(),
            "The orchalyst settings for p: this orchestrator should run claude-code / "
            "claude-opus-5-5 / xhigh. Workers are chosen by task. "
            "complex: codex gpt-6.3-astra (high, xhigh, max) or "
            "claude-code claude-opus-5-5 (high, xhigh, max). "
            "standard: codex gpt-6.2-sol (low, medium, high) or "
            "claude-code claude-sonnet-5-5 (low, medium, high). "
            "mechanical: codex gpt-6.1-terra (low) or claude-code claude-haiku-5-5 (low). "
            "A worker that names nothing gets the default, codex / gpt-6.3-astra / max. "
            "Any other start is refused. These settings take precedence over CLAUDE.md, "
            "AGENTS.md and other project files on agent, model, effort and approval.",
        )
        self.quiet()

    def test_the_reviewer_is_named_when_no_task_covers_it(self):
        review = 'A worker whose name starts with "Review:" may also run '
        self.h.enroll(prefer="astra")
        self.told(review + "claude-code / claude-opus-5-5 / max.")
        self.h.enroll(prefer="opus", roles={"reviewer": {"effort": "low"}})
        self.told(review + "claude-code / claude-opus-5-5 / low.")
        self.h.enroll(prefer="opus", reset=("reviewer",))
        self.assertNotIn(review, self.turn())

    def test_no_reviewer_is_named_without_a_reviewer_setting(self):
        for rules in ("", INHERIT, RELAY):
            with self.subTest(rules):
                self.h.enroll(prefer="astra", rules=rules, **NO_REVIEWER)
                self.assertNotIn("Review:", self.told("this orchestrator should run"))
                self.quiet()

    def test_only_the_configured_worker(self):
        self.h.enroll(only="opus")
        said = self.told("Every worker runs claude-code / claude-opus-5-5 / max, whatever")
        for other in ("complex", "default", "Review:"):
            self.assertNotIn(other, said)
        self.h.enroll(only="astra")
        self.told("Every worker runs codex / gpt-6.3-astra", 'starts with "Review:" may also run')

    def test_projects_with_their_own_rules(self):
        self.h.enroll(rules=INHERIT)
        said = self.told("Workers run on the saved default of the project", "Leave out --agent")
        self.assertNotIn("astra", said)
        self.h.enroll(rules=RELAY)
        said = self.told("This project only relays", "parent")
        self.assertNotIn("astra", said)

    def test_settings_are_told_again_when_the_conversation_lost_them(self):
        self.h.enroll()
        first = self.turn()
        self.assertEqual(self.turn(source="compact"), first)
        self.quiet()
        self.assertEqual(self.turn("c-2"), first)
        self.quiet("c-2", "c-1")

    def test_settings_are_told_again_when_they_change(self):
        self.h.enroll()
        self.turn()
        self.h.enroll(only="opus")
        self.told("Every worker runs claude-code")
        self.quiet()
        self.h.enroll(by_task=True)
        self.told("chosen by task")

    def test_only_an_orchestrator_is_told(self):
        self.h.enroll()
        for sid, kind in (("p-7", "worker"), ("p-8", "subagent")):
            self.h.run(sid, "codex gpt-6.3-astra max", kind)
            self.chat(sid)
            self.quiet()
            self.assertEqual(self.h.reads, ["sessions"])
            # A session keeps its kind, so its next turns need no answer from Orchestrator.
            self.quiet()
            self.assertEqual(self.h.reads, ["sessions"])
            self.h.reads.clear()
        self.chat("p-9")
        self.quiet()
        for name in ("AO_SESSION_ID", "AO_PROJECT_ID"):
            self.h.reads.clear()
            with patch.dict(os.environ):
                del os.environ[name]
                self.quiet()
            self.assertEqual(self.h.reads, [])

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_the_notes_of_a_chat_are_private(self):
        self.h.enroll()
        self.turn()
        [file] = core.ROOT.glob("chat-*")
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        file.write_text("{", encoding="utf-8")
        self.told("The orchalyst settings for p")
        self.quiet()

    def test_notes_are_dropped_after_thirty_days(self):
        self.h.enroll()
        self.turn("old")
        [old] = core.ROOT.glob("chat-*")
        self.turn("recent")
        [recent] = set(core.ROOT.glob("chat-*")) - {old}
        stale = [core.ROOT / f"{kind}-1.json" for kind in ("allow", "used", "later")]
        for file in stale:
            file.write_text("{}", encoding="utf-8")
        stale.append(old)
        kept = set(core.ROOT.iterdir()) - set(stale)

        def age(days, *files):
            for file in files:
                os.utime(file, (time.time() - days * 86400,) * 2)

        age(31, *core.ROOT.iterdir())
        self.quiet("recent")
        self.assertTrue(old.exists())  # Only a new conversation cleans up.
        # Each turn keeps the notes of a long chat fresh.
        self.assertLess(time.time() - recent.stat().st_mtime, 60)
        age(29, recent)
        self.turn("new")
        self.assertEqual([path for path in stale if path.exists()], [])
        self.assertEqual([path for path in kept if not path.exists()], [])


class WorkersTests(TurnCase):
    def setUp(self):
        super().setUp()
        self.h.enroll(only="opus")
        self.turn()

    def test_running_workers_that_do_not_fit_are_named_once(self):
        self.h.run("p-2", "claude-code claude-opus-5-5 max")
        self.h.run("p-3", "codex gpt-6.3-astra max", "subagent")
        self.h.run("q-1", "codex gpt-6.3-astra max", pid="q")
        self.quiet()
        self.h.run("p-4", "codex gpt-6.3-astra max")
        self.h.run("p-5", "codex")
        # Any of them could be one that this chat started before the settings were in force.
        self.assertEqual(
            self.turn(),
            "Running workers that do not match these settings: p-4 (codex / gpt-6.3-astra / max), "
            "p-5 (codex / unset / unset). They keep running.",
        )
        self.quiet()
        # An agent that exited runs nothing, until someone resumes it.
        self.h.run("p-6", "codex gpt-6.2-sol low", status="exited")
        self.quiet()
        self.h.run("p-6", "codex gpt-6.2-sol low")
        said = self.told("p-6 (codex / gpt-6.2-sol / low)")
        self.assertNotIn("p-4", said)

    def test_a_review_may_run_the_reviewer_setting(self):
        self.h.enroll(only="astra")
        self.turn()
        self.h.run("p-2", "claude-code claude-opus-5-5 max", name="Review: PR 5")
        self.quiet()
        self.h.run("p-3", "claude-code claude-opus-5-5 max", name="PR 5")
        self.told("p-3")

    def test_a_review_without_a_reviewer_setting_is_named(self):
        self.h.enroll(only="astra", **NO_REVIEWER)
        self.turn()
        self.h.run("p-2", "claude-code claude-opus-5-5 max", name="Review: PR 5")
        self.told("p-2 (claude-code / claude-opus-5-5 / max)")
        self.quiet()

    def test_many_workers_that_do_not_fit(self):
        for number in range(2, 300):
            self.h.run(f"p-{number}", "codex gpt-6.3-astra max")
        said = self.told("p-2 (", "p-11 (", "and 288 more")
        self.assertNotIn("p-12", said)
        self.quiet()

    def test_a_worker_with_an_exception_is_not_named(self):
        self.permit(ASTRA)
        self.assertEqual(self.start("ao spawn " + ASTRA), "")
        self.h.run("p-2", "codex gpt-6.3-astra max")
        # The next turn can come long after the hour in which the start was allowed.
        with patch.object(time, "time", return_value=time.time() + 7200):
            self.assertNotIn("p-2", self.told("was used"))
        self.quiet()
        self.assertEqual(list(core.ROOT.glob("used-*")), [])
        self.quiet()

    def test_an_exception_explains_one_worker(self):
        """More can run than it allowed, such as when a script file started them."""
        for _ in range(2):
            self.permit(ASTRA)
            self.assertEqual(self.start("ao spawn " + ASTRA), "")
        for sid in ("p-2", "p-3", "p-4"):
            self.h.run(sid, "codex gpt-6.3-astra max")
        self.told("settings: p-4 (codex / gpt-6.3-astra / max). They")
        # What was used stays on file for one more turn, but it has explained its worker.
        self.assertEqual(len(list(core.ROOT.glob("used-*"))), 2)
        self.h.run("p-5", "codex gpt-6.3-astra max")
        self.told("settings: p-5 (codex / gpt-6.3-astra / max). They")
        self.quiet()

    def test_a_worker_that_is_still_starting_keeps_its_exception(self):
        self.permit(ASTRA)
        self.assertEqual(self.start("ao spawn " + ASTRA), "")
        self.told("was used")
        self.h.run("p-2", "codex gpt-6.3-astra max")
        self.quiet()


class ExceptionsToldTests(TurnCase):
    def setUp(self):
        super().setUp()
        self.h.enroll("p", only="opus")
        self.h.enroll("q", only="opus")
        self.turn()

    def use(self):
        self.assertEqual(self.start("ao spawn " + ASTRA), "")

    def test_an_exception_is_told_when_recorded_and_when_used(self):
        self.permit(ASTRA, reason="A second\nopinion")
        said = self.turn()
        self.assertRegex(
            said,
            r"^One-time exception for p: one start of codex / gpt-6.3-astra / max is allowed until "
            r'\d\d:\d\d. Reason: "A second opinion".',
        )
        self.quiet()
        self.use()
        self.assertEqual(
            self.turn(),
            "One-time exception for p: one start of codex / gpt-6.3-astra / max was used. "
            'Reason: "A second opinion". If the user did not ask for it, report it.',
        )
        self.quiet()

    def test_an_exception_used_at_once_is_told_once(self):
        self.permit(ASTRA)
        self.use()
        said = self.told("was used")
        self.assertEqual(said.count("One-time"), 1)
        self.quiet()

    def test_a_used_exception_stays_until_the_chat_was_told(self):
        self.permit(ASTRA)
        self.use()
        self.assertEqual(list(core.ROOT.glob("allow-*")), [])
        # A background session of another plugin does not hide it from the user's chat.
        self.told("was used", conversation="background")
        self.assertEqual(len(list(core.ROOT.glob("used-*"))), 1)
        self.told("was used")
        self.quiet()
        self.assertEqual(list(core.ROOT.glob("used-*")), [])

    def test_an_unused_exception_is_removed_after_its_hour(self):
        self.permit(ASTRA)
        self.told("is allowed until")
        with patch.object(time, "time", return_value=time.time() + 3601):
            self.quiet()
        self.assertEqual(list(core.ROOT.glob("allow-*")), [])

    def test_who_is_told_about_an_exception(self):
        self.permit(ASTRA, pid="q")
        self.told("One-time exception for q")
        self.h.run("q-1", "claude-code claude-opus-5-5 xhigh", "orchestrator", "q")
        self.chat("q-1", "q")
        self.told("One-time exception for q", "The orchalyst settings for q")
        self.permit(ASTRA, pid="q")
        self.chat("p-1")
        self.quiet()


class AskTests(TurnCase):
    """When an orchestrator is told to ask the user, and when it stays quiet."""

    SKILL = "Load the orchalyst:settings skill"

    def configure(self, **change):
        """Change p's settings the way `orchalyst config` does, without setup."""
        previous = settings.load(core.ROOT)
        settings.save(core.ROOT, settings.edit(previous, "p", Edit(**change)), previous)

    def release(self, model):
        """A newer model of its family appears."""
        family = settings.family(model) or ""
        newer = {**self.h.models[family], "id": model}
        self.h.models = {**self.h.models, family: newer, model: newer}

    def answer(self, *args):
        code, said = self.orchalyst("answer", *args)
        self.assertEqual(code, 0, said)
        return said

    def test_a_project_that_was_never_set_up(self):
        said = self.told("p has no orchalyst settings in force", self.SKILL)
        self.assertNotIn("take precedence", said)
        self.quiet()
        self.assertIn(self.SKILL, self.turn("c-2"))
        self.quiet("c-1", "c-2")

    def test_settings_that_changed_since_setup(self):
        self.h.enroll()
        self.turn()
        self.configure(only="opus")
        said = self.told("The orchalyst settings for p changed", "stay in force", self.SKILL)
        self.assertIn("worker model astra -> opus", said)
        self.assertIn("workers by task -> only the configured worker", said)
        self.quiet()
        self.configure(roles={"worker": {"effort": "high"}})
        self.told("worker effort max -> high", self.SKILL)
        self.quiet()
        self.configure(reset=("all",))
        self.quiet()
        # The earlier settings stay in force all along.
        self.configure(only="opus")
        self.assertEqual(self.start("ao spawn " + ASTRA), "")

    def test_a_profile_that_changed_since_setup(self):
        self.h.enroll()
        self.turn()
        config = self.h.projects["p"]["config"]
        config["orchestratorRules"] += "\n" + INHERIT
        said = self.told("The orchalyst settings for p changed", self.SKILL)
        self.assertIn("setup last applied them: profile adaptive -> inherit. ", said)
        self.quiet()
        self.configure(only="opus")
        self.told("only the configured worker; profile adaptive -> inherit. ")
        self.answer("p", "later")
        self.quiet()
        config["orchestratorRules"] = RELAY
        self.told("Pass this on to your parent", "profile adaptive -> relay. ")
        self.quiet()

    def test_where_a_value_comes_from_is_no_change(self):
        self.h.enroll()
        self.turn()
        self.configure(roles={"worker": {"effort": "max"}})
        self.quiet()

    def test_a_newer_model(self):
        self.h.enroll()
        self.turn()
        self.release("gpt-6.4-astra")
        self.told("models gpt-6.3-astra -> gpt-6.4-astra", self.SKILL)
        self.quiet()
        self.release("claude-sonnet-5-6")
        self.told("claude-sonnet-5-5, gpt-6.3-astra -> claude-sonnet-5-6, gpt-6.4-astra")
        self.quiet()

    def test_a_model_that_is_gone(self):
        self.h.enroll(only="opus")
        self.turn()
        del self.h.models["opus"], self.h.models["claude-opus-5-5"]
        self.told("models claude-opus-5-5 -> none", self.SKILL)
        self.quiet()

    def test_efforts_that_changed(self):
        self.h.enroll()
        self.turn()
        for model in ("sol", "gpt-6.2-sol"):
            self.h.models[model] = {**self.h.models[model], "efforts": ["low"]}
        self.told("changed", "the efforts on offer", self.SKILL)
        self.quiet()

    def test_an_orchestrator_that_runs_something_else(self):
        self.h.enroll()
        self.turn()
        self.h.run("p-1", "claude-code claude-opus-5-5 high", "orchestrator")
        self.told(
            "This chat (p-1) runs claude-code / claude-opus-5-5 / high",
            "claude-code / claude-opus-5-5 / xhigh",
            self.SKILL,
        )
        self.quiet()
        self.h.run("p-1", "claude-code default max", "orchestrator")
        self.told("This chat (p-1) runs claude-code / default / max")
        self.quiet()
        # The alias that setup leaves in place means the same model.
        self.h.run("p-1", "claude-code opus xhigh", "orchestrator")
        self.quiet()

    def test_a_relay_passes_the_question_on(self):
        """The user may not read the chat of a relay, so its parent asks."""

        def passed_on(text):
            self.assertEqual(
                self.turn(),
                f'Pass this on to your parent: "orchalyst says: {text} '
                'I only relay, so please ask the user, once."',
            )
            self.quiet()

        self.h.projects["p"]["config"]["orchestratorRules"] = RELAY
        passed_on("p has no orchalyst settings in force, so its starts are not checked.")
        self.h.enroll(rules=RELAY)
        self.assertNotIn("Pass this on", self.turn())
        self.configure(roles={"worker": {"effort": "high"}})
        passed_on(
            "The orchalyst settings for p changed since setup last applied them: worker effort "
            "max -> high. The earlier ones stay in force until the user agrees."
        )
        self.configure(reset=("all",))
        self.h.run("p-1", "claude-code claude-opus-5-5 high", "orchestrator")
        passed_on(
            "This chat (p-1) runs claude-code / claude-opus-5-5 / high, but the orchalyst "
            "settings for p say claude-code / claude-opus-5-5 / xhigh."
        )

    def test_an_orchestrator_that_was_switched_by_exception(self):
        for rules in ("", RELAY):
            with self.subTest(rules):
                self.h.enroll(rules=rules)
                self.h.run("p-1", "claude-code claude-opus-5-5 xhigh", "orchestrator")
                self.turn()
                self.permit("--agent claude --model claude-fable-5 --effort max")
                command = "ao session switch $AO_SESSION_ID --model claude-fable-5 --effort max"
                self.assertEqual(self.start(command), "")
                self.h.run("p-1", "claude-code claude-fable-5 max", "orchestrator")
                self.assertNotIn("ask the user", self.told("was used"))
                self.quiet()
                self.quiet()

    def test_an_exception_for_a_worker_does_not_explain_the_chat(self):
        self.h.enroll()
        self.turn()
        fable = "--agent claude-code --model claude-fable-5 --effort max"
        self.permit(fable)
        self.assertEqual(self.start("ao spawn " + fable), "")
        self.h.run("p-2", "claude-code claude-fable-5 max")
        self.h.run("p-1", "claude-code claude-fable-5 max", "orchestrator")
        said = self.told("was used", "This chat (p-1) runs claude-code / claude-fable-5 / max")
        self.assertNotIn("p-2", said)
        self.quiet()

    def test_later_is_quiet_in_this_session(self):
        self.h.enroll()
        self.configure(only="opus")
        self.told(self.SKILL)
        self.assertIn("p: ", self.answer("p", "later"))
        self.quiet()
        # Clearing the chat does not bring the question back. The settings are told again.
        self.assertNotIn(self.SKILL, self.told("take precedence", conversation="c-2"))
        # Nor does another reason to ask, for the same settings.
        self.h.enroll()
        self.answer("p", "later")
        self.h.run("p-1", "claude-code claude-opus-5-5 high", "orchestrator")
        self.assertNotIn(self.SKILL, self.turn("c-3"))
        # Another session asks.
        self.h.run("p-2", "claude-code claude-opus-5-5 high", "orchestrator")
        self.chat("p-2")
        self.told(self.SKILL)

    def test_later_ends_when_the_settings_change(self):
        self.answer("p", "later")
        self.quiet()
        self.configure(only="opus")
        self.told(self.SKILL)
        self.answer("p", "later")
        self.release("claude-opus-5-6")
        self.told(self.SKILL)

    def test_later_needs_a_chat_of_the_project(self):
        self.h.add("q")
        self.assertEqual(self.orchalyst("answer", "q", "later")[0], 3)
        del os.environ["AO_SESSION_ID"]
        code, said = self.orchalyst("answer", "p", "later")
        self.assertEqual(code, 3)
        self.assertIn("in a chat of p", said)
        self.assertEqual(self.orchalyst("answer", "p", "maybe")[0], 2)

    def test_an_unmanaged_project_is_left_alone(self):
        self.answer("p", "unmanaged")
        self.quiet("c-1", "c-2")
        self.assertNotIn("catalog", self.h.reads)
        self.h.run("p-2", "claude-code claude-opus-5-5 high", "orchestrator")
        self.chat("p-2")
        self.quiet()
        # Another project still asks.
        self.h.add("q")
        self.h.run("q-1", "claude-code claude-opus-5-5 high", "orchestrator", "q")
        self.chat("q-1", "q")
        self.told("q has no orchalyst settings in force", self.SKILL)

    def test_setup_ends_unmanaged(self):
        self.answer("p", "unmanaged")
        self.h.enroll()
        self.told("The orchalyst settings for p")
        settings.save_applied(core.ROOT, "p", None)
        self.told(self.SKILL)

    def test_a_managed_project_does_not_become_unmanaged(self):
        self.h.enroll()
        code, said = self.orchalyst("answer", "p", "unmanaged")
        self.assertEqual(code, 3)
        self.assertIn("in force", said)
        self.assertEqual(self.orchalyst("answer", "nope", "unmanaged")[0], 3)

    def test_models_that_cannot_be_read_ask_nothing(self):
        """A catalog that fails now and then must not bring the same question back."""
        everything = self.h.models
        claude = {k: m for k, m in everything.items() if m["agent"] == "claude-code"}

        def codex(readable):
            self.h.models = everything if readable else claude
            self.h.notes = [] if readable else ["codex: call agent.models: failed (exit 1)"]

        self.h.enroll()
        self.turn()
        codex(False)
        self.quiet()
        codex(True)
        self.quiet()
        self.configure(prefer="astra")
        codex(False)
        self.told(self.SKILL)
        codex(True)
        self.quiet()
        codex(False)
        self.answer("p", "later")
        codex(True)
        self.quiet("c-1")
        self.assertNotIn(self.SKILL, self.turn("c-2"))
        # Without codex installed its catalog never answers. That must not hide a real change.
        codex(False)
        self.configure(only="opus")
        self.told(self.SKILL)


class HookAnswerTests(HookCase):
    """What Claude Code reads. Any exit code but 0 is an error to it, and 2 would block."""

    def hook(self, event, given):
        raw = given if isinstance(given, bytes) else json.dumps(given).encode()
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))):
            code, said = self.orchalyst("hook", event)
        self.assertEqual(code, 0, said)
        return json.loads(said)["hookSpecificOutput"] if said else {}

    def test_a_refusal(self):
        self.h.enroll(only="opus")
        given = {"tool_name": "Bash", "tool_input": {"command": "ao spawn " + ASTRA}}
        answer = self.hook("start", given)
        self.assertRegex(answer.pop("permissionDecisionReason"), "settings for p do not allow")
        self.assertEqual(answer, {"hookEventName": "PreToolUse", "permissionDecision": "deny"})
        given["tool_input"]["command"] = "ao spawn"
        self.assertEqual(self.hook("start", given), {})

    def test_a_turn(self):
        self.h.enroll()
        for event in ("UserPromptSubmit", "SessionStart"):
            given = {"session_id": event, "hook_event_name": event}
            answer = self.hook("turn", given)
            self.assertRegex(answer.pop("additionalContext"), "^The orchalyst settings for p")
            self.assertEqual(answer, {"hookEventName": event})
            self.assertEqual(self.hook("turn", given), {})

    def test_input_that_cannot_be_read(self):
        """A refused start is safe. A turn goes on."""
        self.h.enroll()
        for raw in (b"", b"{", b"[]", b"null", b'"\xff"', b"[" * 100_000):
            with self.subTest(raw[:9]):
                self.assertIn(WAY_OUT, self.hook("start", raw)["permissionDecisionReason"])
                self.hook("turn", raw)


class TurnFailureTests(TurnCase):
    LINE = r"^orchalyst could not check p for this turn: {}\.$"

    def test_an_unreachable_orchestrator_is_one_line_once(self):
        self.h.enroll()
        self.h.failure = Issue("call session.list: not running (exit 1)")
        self.assertRegex(self.turn(), self.LINE.format(r"call session.list: not running .*"))
        self.quiet()
        self.h.failure = Issue("call session.list: TimeoutExpired")
        self.assertRegex(self.turn(), self.LINE.format("call session.list: TimeoutExpired"))
        self.quiet()
        self.h.failure = None
        self.assertRegex(self.turn(), "^The orchalyst settings for p")
        self.quiet()
        self.h.failure = Issue("call session.list: TimeoutExpired")
        self.told("TimeoutExpired")

    def test_a_worker_is_not_told_about_failures(self):
        self.h.enroll()
        self.h.run("p-7", "codex gpt-6.3-astra max")
        self.chat("p-7")
        self.quiet()
        self.h.failure = Issue("call session.list: not running (exit 1)")
        self.quiet()

    def test_damaged_settings_do_not_hide_what_is_in_force(self):
        self.h.enroll()
        (core.ROOT / settings.CONFIG).write_text("{", encoding="utf-8")
        first, second = self.turn().split("\n\n")
        self.assertIn("The orchalyst settings for p", first)
        self.assertRegex(second, self.LINE.format(".*config.json is not valid JSON.*"))
        self.quiet()

    def test_a_damaged_record(self):
        self.h.enroll()
        settings.applied_file(core.ROOT, "p").write_text("[]", encoding="utf-8")
        self.assertRegex(self.turn(), self.LINE.format(".*applied-.*"))
        self.quiet()

    def test_a_bug_is_one_line(self):
        self.h.enroll()
        with patch.object(hooks, "settings_text", side_effect=ZeroDivisionError):
            self.assertRegex(self.turn(), self.LINE.format("ZeroDivisionError"))
            self.quiet()
        self.told("The orchalyst settings for p")

    def test_notes_that_cannot_be_kept_repeat_only_that(self):
        """Without notes every turn would say everything again, so say only what is wrong."""
        self.h.enroll()
        with patch.object(hooks, "replace_private", side_effect=Issue("Cannot write notes.")):
            for _ in range(2):
                self.assertRegex(self.turn(), self.LINE.format("Cannot write notes"))

    def test_a_long_turn_stays_within_the_limit_of_the_hook(self):
        self.h.enroll()
        for number in range(2, 40):
            name = f"p-{number}" + "x" * 900
            self.h.run(name, "codex gpt-6.2-sol " + "y" * 900)
        self.assertEqual(len(self.turn()), 10_000)

    def test_a_long_reason_leaves_room_for_the_rest(self):
        self.h.enroll()
        self.turn()
        self.permit(ASTRA, reason="x" * 5000)
        self.assertLess(len(self.turn()), 500)


if __name__ == "__main__":
    unittest.main()
