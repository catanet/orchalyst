"""The files of the Claude Code plugin, and its hooks run the way Claude Code runs them."""

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import allow_program, test_cli
from orchalyst import __version__, hooks, starts

ROOT = Path(__file__).resolve().parent.parent
SH = shutil.which("sh", path=os.defpath) or "sh"
TOOLS = [
    f"mcp__{server}__{tool}"
    for server in ("ao", "orchestrator")
    for tool in (*starts._TOOLS, "call")
]
# The shell runs "ao spawn" for each of these.
HIDDEN_STARTS = (
    r"ao spa\wn",
    "ao sp'aw'n",
    'ao sp"aw"n',
    "'a'o spawn",
    "'a''o' spawn",
    '"a"o spawn',
    '"a""o" spawn',
    "'a'\"o\" spawn",
    r"a\o spawn",
    "a''''''o spawn",
    'a""""""""o spawn',
    "V=spawn; ao $V",
)


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def handlers(event, value=""):
    """The hooks Claude Code runs for an event, given what it compares the matcher with."""
    found = []
    for group in load("hooks/hooks.json")["hooks"].get(event, []):
        matcher = group.get("matcher", "")
        if re.fullmatch(r"[\w\s,|-]*", matcher):  # a list of names, else a regular expression
            matches = not matcher or value in re.split(r"[|,]\s*", matcher)
        else:
            matches = re.search(matcher, value)
        found += group["hooks"] if matches else []
    return found


class FilesTests(unittest.TestCase):
    def test_the_plugin_has_the_version_of_the_command(self):
        """Claude Code offers an update only when the version in this file changes."""
        self.assertEqual(load(".claude-plugin/plugin.json")["version"], __version__)

    def test_the_marketplace_says_what_it_offers(self):
        """Claude Code shows this to users, and its strict validation fails without it."""
        self.assertTrue(load(".claude-plugin/marketplace.json").get("description"))

    def test_the_way_out_names_this_plugin(self):
        marketplace = load(".claude-plugin/marketplace.json")
        [entry] = marketplace["plugins"]
        self.assertEqual(entry["name"], load(".claude-plugin/plugin.json")["name"])
        self.assertEqual(entry["source"], "./")
        self.assertIn(f"disable {entry['name']}@{marketplace['name']}`", hooks.WAY_OUT)
        self.assertIn("restart the chat", hooks.WAY_OUT)  # A running one keeps its plugins.

    def test_every_tool_that_can_start_something_is_checked(self):
        for tool in ("Bash", "Monitor", *TOOLS):
            with self.subTest(tool):
                self.assertEqual(len(handlers("PreToolUse", tool)), 1)
        for tool in ("BashOutput", "mcp__x__Bash", "mcp__x__call", "mcp__ao__session_list"):
            with self.subTest(tool):
                self.assertEqual(handlers("PreToolUse", tool), [])

    def test_a_check_that_cannot_run_blocks_no_tool(self):
        """On Windows without Git Bash it would, unless hooks.json says to go on."""
        for tool in ("Bash", "Monitor", *TOOLS):
            [handler] = handlers("PreToolUse", tool)
            self.assertEqual(handler["onFailure"], "continue")

    def test_a_chat_that_starts_is_told_on_its_first_turn(self):
        self.assertEqual(len(handlers("SessionStart", "compact")), 1)
        for source in ("startup", "resume", "clear", "fork"):
            self.assertEqual(handlers("SessionStart", source), [])

    def test_a_hook_answers_before_claude_code_gives_up_on_it(self):
        """Claude Code runs the call of a hook that takes too long."""
        for event, value, limit in (
            ("PreToolUse", "Bash", hooks.START_LIMIT),
            ("UserPromptSubmit", "", hooks.TURN_LIMIT),
            ("SessionStart", "compact", hooks.TURN_LIMIT),
        ):
            with self.subTest(event):
                [handler] = handlers(event, value)
                self.assertGreaterEqual(handler["timeout"], 2 * limit)


@unittest.skipIf(os.name == "nt", "The launcher is a POSIX shell script")
class PluginCase(unittest.TestCase):
    """The chat of p-1, the orchestrator of project p, with a synthetic ao."""

    def setUp(self):
        self.cli = test_cli.CliTests()
        self.cli.setUp()
        self.addCleanup(self.cli.doCleanups)
        self.home = self.cli.home
        plugin = self.home / "a plugin"
        plugin.symlink_to(ROOT)
        self.env = {
            **os.environ,
            "PATH": os.environ["PATH"] + os.pathsep + os.defpath,
            "PYTHONPATH": str(ROOT),
            "AO_SESSION_ID": "p-1",
            "AO_PROJECT_ID": "p",
            "CLAUDE_CODE_SESSION_ID": "c-1",
            "CLAUDE_PLUGIN_ROOT": str(plugin),
            "CLAUDE_PLUGIN_DATA": str(self.home / "plugin data"),
        }

    def install(self, script, folder=".local/bin"):
        """Put an orchalyst command in place that notes how it was called."""
        command = self.home / folder / "orchalyst"
        command.parent.mkdir(parents=True, exist_ok=True)
        command.write_text(f'#!/bin/sh\necho "$@" >>"$HOME/called"\n{script}\n', encoding="utf-8")
        command.chmod(0o700)

    def called(self):
        """How orchalyst was called since the last time this was asked."""
        log = self.home / "called"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines

    def run_hook(self, handler, raw):
        with allow_program(SH):
            return subprocess.run(
                [SH, "-c", handler["command"]],
                input=raw,
                env=self.env,
                capture_output=True,
                timeout=handler["timeout"],
                check=False,
            )

    def fire(self, event, value="", raw=None, **data):
        """Run the hooks of an event. Returns what they print."""
        given = {
            "session_id": self.env["CLAUDE_CODE_SESSION_ID"],
            # A real session has these paths, which hold "ao" too.
            "transcript_path": "/home/x/.claude/projects/-home-x--ao-data-worktrees-p/c-1.jsonl",
            "cwd": "/home/x/.ao/data/worktrees/p/p-1",
            "permission_mode": "default",
            "hook_event_name": event,
            **data,
        }
        if raw is None:
            raw = json.dumps(given, ensure_ascii=False, separators=(",", ":")).encode()
        said = ""
        for handler in handlers(event, value):
            done = self.run_hook(handler, raw)
            self.assertEqual((done.returncode, done.stderr), (0, b""))
            said += done.stdout.decode()
        return said

    def use(self, tool, raw=None, **given):
        """Call a tool. Returns why it is refused, or nothing."""
        said = self.fire("PreToolUse", tool, raw, tool_name=tool, tool_input=given)
        if not said:
            return ""
        answer = json.loads(said)["hookSpecificOutput"]
        reason = answer.pop("permissionDecisionReason")
        self.assertEqual(answer, {"hookEventName": "PreToolUse", "permissionDecision": "deny"})
        return reason

    def bash(self, command):
        return self.use("Bash", command=command, description="Do it")

    def turn(self, event="UserPromptSubmit", value="", **data):
        """Begin a turn. Returns what it is told."""
        said = self.fire(event, value, **data)
        if not said:
            return ""
        answer = json.loads(said)["hookSpecificOutput"]
        self.assertEqual(answer["hookEventName"], event)
        return answer["additionalContext"]


class LauncherTests(PluginCase):
    """hooks/launch.sh with a stand-in for orchalyst."""

    def test_the_input_and_the_answer_pass_unchanged(self):
        self.install('cat >"$HOME/input"; printf %s \'{"a": "b\\nc %s"}\'')
        command = "ao spawn --name 'é \\n \\\\ %s $(touch x) `id`'\n" + "x" * 1_000_000
        for event, value, data in (
            ("PreToolUse", "Bash", {"tool_name": "Bash", "tool_input": {"command": command}}),
            ("UserPromptSubmit", "", {"prompt": command}),
        ):
            with self.subTest(event):
                self.assertEqual(self.fire(event, value, **data), '{"a": "b\\nc %s"}\n')
                given = json.loads((self.home / "input").read_text(encoding="utf-8"))
                self.assertEqual({key: given[key] for key in data}, data)
        self.assertEqual(self.called(), ["hook start", "hook turn"])

    def test_ordinary_commands_do_not_start_orchalyst(self):
        self.install("exit 1")
        for command in (
            "ls",
            "npm start",
            "git switch main",
            "git -C ~/.ao/data/worktrees/p/p-2 restore .",
            "ao session ls",
            "ao send --session p-2 --message Go",
            "cd a\\ b && echo 'data' \"$HOME\" `id` to",
        ):
            with self.subTest(command):
                self.assertEqual(self.bash(command), "")
                self.assertEqual(self.called(), [])

    def test_the_folders_of_windows_do_not_start_orchalyst(self):
        """There every input holds backslashes, and the folder of Orchestrator."""
        self.install("exit 1")
        folders = {
            "transcript_path": r"C:\Users\x\.claude\projects\C--Users-x--ao-data-p\c-1.jsonl",
            "cwd": r"C:\Users\x\.ao\data\worktrees\p\p-1",
        }
        for command in ("npm start", "git commit -m 'Fix it'"):
            with self.subTest(command):
                given = {"tool_name": "Bash", "tool_input": {"command": command}}
                self.assertEqual(self.fire("PreToolUse", "Bash", **folders, **given), "")
                self.assertEqual(self.called(), [])

    def test_every_start_reaches_orchalyst(self):
        self.install("exit 0")
        for command in (
            *(f"ao {name}" for name, (kind, *_) in starts._COMMANDS.items() if kind != "config"),
            '"ao" spawn',
            "'/opt/bin/ao' spawn",
            "ao.exe spawn",
            "ao \\\n  spawn",
            "ao\tspawn",
            "$AO spawn",
            '"${AO}" spawn',
            "cd ~/.ao/data && ao spawn",
            *HIDDEN_STARTS,
            "ao $V",
            "ao `verb`",
        ):
            for tool in ("Bash", "Monitor"):
                with self.subTest(command, tool=tool):
                    self.use(tool, command=command)
                    self.assertEqual(self.called(), ["hook start"])
        for tool in TOOLS:
            with self.subTest(tool):
                self.use(tool, sessionId="p-2")
                self.assertEqual(self.called(), ["hook start"])

    def test_nothing_runs_outside_orchestrator(self):
        self.install("exit 1")
        for name in ("AO_SESSION_ID", "AO_PROJECT_ID"):
            for value in (None, ""):
                with self.subTest(name, value=value):
                    env, self.env = self.env, {**self.env, name: value}
                    if value is None:
                        del self.env[name]
                    self.assertEqual(self.bash("ao spawn " + "x" * 200_000), "")
                    self.assertEqual(self.fire("UserPromptSubmit", prompt="Go on"), "")
                    self.env = env
        self.assertEqual(self.called(), [])

    def test_the_input_is_always_read(self):
        """Claude Code shows an error for a hook that ends before it took all of its input."""
        [handler] = handlers("PreToolUse", "Bash")
        for sid in ("", "p-1"):
            with (
                self.subTest(sid),
                allow_program(SH),
                subprocess.Popen(
                    [SH, "-c", handler["command"]],
                    stdin=subprocess.PIPE,
                    env={**self.env, "AO_SESSION_ID": sid},
                ) as hook,
            ):
                assert hook.stdin
                hook.stdin.write(b"x" * 1_000_000)  # fails once the other end is closed

    def test_a_launcher_that_is_gone_or_broken_blocks_nothing(self):
        """An update can remove it under a running chat. sh then exits with 2, which would block."""
        broken = self.home / "broken/hooks/launch.sh"
        broken.parent.mkdir(parents=True)
        broken.write_text("if true; then\n", encoding="utf-8")
        for root in ("gone", "broken"):
            self.env["CLAUDE_PLUGIN_ROOT"] = str(self.home / root)
            for event, value in (
                ("PreToolUse", "Bash"),
                ("UserPromptSubmit", ""),
                ("SessionStart", "compact"),
            ):
                with self.subTest(root, event=event):
                    [handler] = handlers(event, value)
                    done = self.run_hook(handler, b"{}")
                    self.assertEqual((done.returncode, done.stdout), (0, b""))

    def test_a_command_on_the_path_comes_first(self):
        self.install("echo home")
        self.assertEqual(self.fire("UserPromptSubmit"), "home\n")
        self.install("echo path", "bin")
        self.assertEqual(self.fire("UserPromptSubmit"), "path\n")

    def test_a_missing_command_is_said_once_per_chat(self):
        self.assertEqual(self.bash("ao spawn"), "")
        self.assertEqual(
            self.fire("UserPromptSubmit"),
            "The orchalyst plugin checks nothing in this chat: no orchalyst command was found on "
            "PATH or in ~/.local/bin. It needs orchalyst 1.1 or later. Let the user know.\n",
        )
        self.assertEqual(self.fire("UserPromptSubmit"), "")
        self.assertEqual(self.fire("SessionStart", "compact", source="compact"), "")
        self.env["CLAUDE_CODE_SESSION_ID"] = "c-2"
        self.assertIn("checks nothing", self.fire("UserPromptSubmit"))
        # It works from the turn after the command was installed.
        self.install("echo fine")
        self.assertEqual(self.fire("UserPromptSubmit"), "fine\n")

    def test_an_older_command_is_said_once_per_chat(self):
        """orchalyst 1.0 answers a command it does not know with exit code 2, which would block."""
        self.install('[ "$1" = --version ] && echo 1.0.2 && exit; echo usage; echo no >&2; exit 2')
        self.assertEqual(self.bash("ao spawn"), "")
        self.assertIn(
            "checks nothing in this chat: orchalyst 1.0.2 did not answer. It needs orchalyst 1.1",
            self.fire("UserPromptSubmit"),
        )
        self.assertEqual(self.fire("UserPromptSubmit"), "")

    def test_a_command_that_fails_blocks_nothing(self):
        for code in (1, 2, 3, 130):
            with self.subTest(code):
                self.install(f"echo half; echo no >&2; exit {code}")
                self.env["CLAUDE_CODE_SESSION_ID"] = f"c-{code}"
                self.assertEqual(self.bash("ao spawn"), "")
                said = self.fire("UserPromptSubmit")
                self.assertIn("orchalyst of an unknown version did not answer", said)
                self.assertNotIn("half", said)

    def test_what_is_wrong_is_said_every_time_when_that_cannot_be_noted(self):
        (self.home / "plugin data").write_text("in the way", encoding="utf-8")
        for data in (self.env["CLAUDE_PLUGIN_DATA"], None):
            if data is None:
                del self.env["CLAUDE_PLUGIN_DATA"]
            for _ in range(2):
                self.assertIn("checks nothing", self.fire("UserPromptSubmit"))


class PluginTests(PluginCase):
    """All the way: hooks.json, the launcher and the real command, in a project set up for it."""

    def setUp(self):
        super().setUp()
        self.install('exec python3 -m orchalyst "$@"')
        self.cli.invoke(0, "setup", "p", "--align-idle", "--apply")

    def test_a_refused_start_passes_with_the_values_it_names(self):
        wrong = {"harness": "codex", "model": "gpt-6.1-terra", "effort": "max"}
        reason = self.bash("ao spawn --agent codex --model gpt-6.1-terra --effort max")
        self.assertIn("The orchalyst settings for p do not allow this worker", reason)
        self.assertEqual(self.use("mcp__ao__session_spawn", **wrong), reason)
        options = re.search(r"--agent \S+ --model \S+ .*?--effort \w+", reason)
        assert options
        self.assertEqual(self.bash("ao spawn " + options[0]), "")

    def test_a_start_that_the_shell_puts_together_is_refused(self):
        for command in HIDDEN_STARTS:
            with self.subTest(command):
                self.assertTrue(self.bash(command + " --agent codex --model gpt-6.1-terra"))

    def test_a_new_chat_is_told_the_settings_once(self):
        told = self.turn(prompt="Go on")
        self.assertRegex(told, "^The orchalyst settings for p: this orchestrator should run claude")
        self.assertNotIn("Load the", told)  # What setup just applied leaves nothing to ask.
        self.assertEqual(self.turn(prompt="Go on"), "")
        self.assertEqual(self.turn("SessionStart", "compact", source="compact"), told)
        self.assertEqual(self.turn(prompt="Go on"), "")

    def test_a_project_that_was_never_set_up(self):
        self.cli.state["projects"]["q"] = {"id": "q", "path": "/srv/q", "config": {}}
        self.cli.state["sessions"].append({"id": "q-1", "projectId": "q", "kind": "orchestrator"})
        self.cli.save()
        self.env.update(AO_SESSION_ID="q-1", AO_PROJECT_ID="q")
        self.assertIn("Load the orchalyst:settings skill", self.turn(prompt="Go on"))
        self.assertEqual(self.bash("ao spawn --agent codex --model gpt-6.1-terra --effort max"), "")

    def test_an_unreachable_orchestrator_refuses_starts_but_no_turn(self):
        self.cli.state["failure"] = "the daemon is not running"
        self.cli.save()
        said = self.turn(prompt="Go on")
        self.assertRegex(said, r"\Aorchalyst could not check p for this turn: .*not running.*\Z")
        self.assertEqual(self.turn(prompt="Go on"), "")
        self.assertIn(hooks.WAY_OUT, self.bash("ao spawn"))
        self.assertEqual(self.bash("ao session ls | grep start"), "")

    def test_a_brief_that_mentions_a_start_is_not_refused(self):
        mention = "Run `ao spawn --agent codex --model gpt-6.1-terra --effort max`.\n"
        self.assertEqual(self.bash(f"ao send --session p-2 --message '{mention * 2000}'"), "")
        self.assertEqual(self.bash(f"cat >brief.md <<'END'\n{mention * 2000}END"), "")
        self.assertEqual(self.called(), ["hook start"] * 2)
        self.assertIn("do not allow", self.bash(f"cat <<'END'\n{mention}END\n{mention[5:-3]}"))

    def test_input_that_makes_no_sense_blocks_nothing_but_a_start(self):
        for raw in (b"", b"[]", b'{"tool_input":{"command":"ao spawn"', b'"\xff ao spawn"'):
            with self.subTest(raw):
                reason = self.use("Bash", raw)
                self.assertEqual(hooks.WAY_OUT in reason, b"spawn" in raw)
                self.turn(raw=raw)


if __name__ == "__main__":
    unittest.main()
