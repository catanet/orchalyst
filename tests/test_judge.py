"""Whether a start fits the settings last applied to its project."""

import functools
import itertools
import json
import re
import time
import unittest
from dataclasses import replace
from typing import Any

import tests  # noqa: F401 - installs the suite guard before anything else
from orchalyst import core
from orchalyst.judge import Verdict, judge
from orchalyst.settings import FIELDS, Role
from orchalyst.starts import Start, read_command
from tests.test_policy import catalog, configured

ONLY_OPUS = {"mode": "only", "worker": {"agent": "claude-code", "model": "opus"}}
ASTRA = "--agent codex --model gpt-6.3-astra --effort max"
OPUS = "--agent claude-code --model claude-opus-5-5 --effort max"
SOL = "--agent codex --model gpt-6.2-sol --effort max"
NOVA = {"agent": "codex", "model": "gpt-7-nova"}  # which the host does not offer
SOL_ONCE: dict[str, Any] = {
    "id": "e1",
    "project": "p",
    "agent": "codex",
    "model": "gpt-6.2-sol",
    "effort": "max",
    "expires": time.time() + 3600,
}
COMMANDS = {
    "worker": "ao spawn",
    "orchestrator": "ao spawn --kind orchestrator",
    "switch": "ao session switch p-7",
    "subagent": "ao subagent start Look",
    "automation": "ao automation create",
}
# One choice in a refusal: the options up to an effort, that effort and the others.
CHOICE = re.compile(
    r"((?:--agent |--harness )?[\w-]+ --model \S+ (?:--permission \S+ )?--effort )(\w+)"
    r"(?: \(or ([\w, ]+)\))?"
)


def applied(profile: Any = "adaptive", pid: Any = "p", **settings):
    """The record of an apply with these settings, as read from its file."""
    project = {"id": pid, "path": "/srv/p"}
    record = core.applied_record(project, configured(**settings), catalog(), profile)
    return json.loads(json.dumps(record))


def defaults(record, **changed):
    """The defaults that apply saved in the project, with some values changed since."""
    roles = {role: Role(**record["targets"][role]) for role in ("orchestrator", "worker")}
    return {role: replace(value, **changed.get(role, {})) for role, value in roles.items()}


def running(selection="codex gpt-6.3-astra max", kind="worker", name="Fix it"):
    """A session as Orchestrator describes it."""
    values = dict(zip(("harness", "model", "effort"), selection.split()))
    return {"id": "p-7", "projectId": "p", "kind": kind, "displayName": name, **values}


@functools.cache
def the_start(command):
    """The only start in a command."""
    [start] = read_command(command)
    return start


def retries(start, reason):
    """The starts of an orchestrator that does what a refusal says, to the letter."""
    if start.kind in ("worker", "automation") and "Only a worker whose name" in reason:
        hidden = tuple(field for field in start.unreadable if field != "name")
        yield replace(start, name="Review: it", unreadable=hidden)
    if "Write this start as a single command." in reason:
        start = replace(start, repeats=False)
        yield start
    if "a worker whose name starts with 'Review:'" in reason:
        start = Start("worker", name="Review: it")
    elif start.kind in ("switch", "fork") and "Start a" in reason:
        start = Start("worker")
    bare = replace(start, agent="", model="", effort="", approval="", unreadable=())
    if default := re.search(r"name exactly that in the ao automation command: (.+)\.$", reason):
        named = ("" if value.startswith("no ") else value for value in default[1].split(" / "))
        yield replace(bare, **dict(zip(FIELDS, named)))
    if "out --agent, --model" in reason:
        named = re.search(r"and with --permission ([\w-]+)", reason)
        yield replace(bare, approval=named[1] if named else "")
    for options, first, others in CHOICE.findall(reason):
        for effort in (first, *filter(None, others.split(", "))):
            pasted = the_start(f"{COMMANDS[start.kind]} {options}{effort}")
            values = {field: getattr(pasted, field) for field in FIELDS if getattr(pasted, field)}
            yield replace(bare, **values)
            hidden = tuple(field for field in start.unreadable if field not in values)
            yield replace(start, **values, unreadable=hidden)


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.use(applied())

    def use(self, record, session=None, exceptions=(), **changed):
        """Judge what follows with these facts."""
        self.record, self.session, self.exceptions = record, session, list(exceptions)
        self.saved = defaults(record, **changed)

    def judge(self, start):
        return judge(start, self.record, self.saved, self.session, self.exceptions)

    def allow(self, *commands, exception=""):
        for command in commands:
            with self.subTest(command):
                verdict = self.judge(the_start(command))
                self.assertEqual(verdict, Verdict(True, exception=exception))

    def refuse(self, command, *texts):
        """Expect a refusal with these texts. Where it says what to run, that must pass."""
        with self.subTest(command):
            start = the_start(command)
            verdict = self.judge(start)
            self.assertEqual((verdict.ok, verdict.exception), (False, ""))
            for text in texts:
                self.assertIn(text, verdict.reason)
            followed = list(retries(start, verdict.reason))
            self.assertEqual(not followed, "cannot tell which" in verdict.reason, verdict.reason)
            for retry in followed:
                self.assertTrue(self.judge(retry).ok, (verdict.reason, retry))

    def test_a_worker_takes_what_it_leaves_out_from_the_saved_default(self):
        self.allow("ao spawn", "ao spawn --effort high", "ao spawn --agent codex --effort xhigh")
        self.refuse("ao spawn --effort low", "this worker: codex / gpt-6.3-astra / low. Use one of")
        # A default changed since the last apply is what would run, not what is allowed.
        self.use(applied(), worker={"model": "gpt-6.2-sol"})
        self.refuse("ao spawn", "this worker: codex / gpt-6.2-sol / max.")
        self.allow("ao spawn --effort high", "ao spawn --model gpt-6.3-astra")
        self.use(applied(), worker={"agent": "", "model": "", "effort": ""})
        self.refuse("ao spawn", "no agent / no model / no effort")

    def test_another_agent_needs_its_own_model_and_effort(self):
        self.refuse("ao spawn --agent claude-code", "claude-code / no model / no effort")
        self.refuse("ao spawn --agent claude-code --effort max", "claude-code / no model / max")
        self.refuse(
            "ao spawn --agent claude-code --model claude-opus-5-5",
            "claude-code / claude-opus-5-5 / no effort",
        )
        self.refuse("ao spawn --model claude-opus-5-5", "codex / claude-opus-5-5 / max")
        self.allow("ao spawn " + OPUS)

    def test_claude_is_short_for_claude_code(self):
        self.allow("ao spawn --agent claude --model claude-opus-5-5 --effort high")
        self.use(applied(**ONLY_OPUS))
        self.allow("ao spawn --agent claude")

    def test_only_mode_allows_the_configured_worker(self):
        self.use(applied(**ONLY_OPUS))
        self.allow("ao spawn", "ao spawn " + OPUS)
        for options in (ASTRA, "--model claude-sonnet-5-5", "--model opus", "--effort high"):
            self.refuse("ao spawn " + options, f". Use {OPUS}.")

    def test_by_task_allows_every_tier(self):
        self.allow(
            "ao spawn --agent codex --model gpt-6.3-astra --effort high",
            "ao spawn --agent claude-code --model claude-opus-5-5 --effort xhigh",
            "ao spawn --agent codex --model gpt-6.2-sol --effort low",
            "ao spawn --agent claude-code --model claude-sonnet-5-5 --effort high",
            "ao spawn --agent codex --model gpt-6.1-terra --effort low",
        )
        self.refuse("ao spawn " + SOL)
        self.refuse("ao spawn --agent codex --model gpt-6.1-terra --effort high")
        self.refuse("ao spawn --agent claude-code --model claude-fable-5 --effort max")
        self.use(applied(prefer="opus", worker={"agent": "claude-code", "model": "opus"}))
        self.allow("ao spawn --agent claude-code --model claude-haiku-5-5 --effort low")
        self.refuse("ao spawn " + ASTRA)

    def test_the_configured_worker_suits_any_task(self):
        self.use(applied(worker={"effort": "low"}))
        self.allow("ao spawn", "ao spawn --agent codex --model gpt-6.3-astra --effort low")
        self.refuse(
            "ao spawn --effort medium",
            "\n  any task: --agent codex --model gpt-6.3-astra --effort low",
        )

    def test_a_review_may_use_the_reviewer_setting(self):
        rule = 'Only a worker whose name starts with "Review:", written out, may use that. Use '
        self.use(applied(mode="only"))
        self.allow(
            "ao spawn --name 'Review: PR 5'",
            "ao spawn --name 'Review: PR 5' " + OPUS,
            'ao spawn --name "Review: $PR" ' + OPUS,
        )
        self.refuse("ao spawn --name 'PR 5' " + OPUS, "/ claude-opus-5-5 / max. " + rule)
        for name in ('"$NAME"', "'Review PR 5'", "'review: PR 5'", "'A Review: PR 5'"):
            self.refuse(f"ao spawn --name {name} {OPUS}", rule)
        self.refuse(
            "ao spawn --name 'Review: PR 5' --effort high",
            f"Use one of these, by task:\n  any task: {ASTRA}\n  review: {OPUS}",
        )
        self.use(applied())
        self.allow('ao spawn --name "$NAME" ' + OPUS)

    def test_a_review_without_a_reviewer_setting_is_like_other_work(self):
        self.use(applied(reviewer=NOVA))
        self.assertNotIn("reviewer", self.record["targets"])
        self.allow("ao spawn --name 'Review: PR 5'", "ao spawn --name 'Review: PR 5' " + OPUS)
        self.refuse("ao spawn --name 'Review: PR 5' " + SOL, "/ max. Use one of these, by task:")
        self.use(applied(mode="only", reviewer=NOVA))
        self.allow("ao spawn --name 'Review: PR 5'")
        for name in ("'Review: PR 5'", "'PR 5'"):
            self.refuse(f"ao spawn --name {name} {OPUS}", f"/ claude-opus-5-5 / max. Use {ASTRA}.")

    def test_a_project_that_inherits_allows_only_its_saved_default(self):
        sol = {"model": "gpt-6.2-sol", "effort": "medium"}
        self.use(applied("inherit"), running(), worker=sol)
        self.allow(
            "ao spawn",
            "ao spawn --agent codex --model gpt-6.2-sol --effort medium",
            "ao session switch p-7 --model gpt-6.2-sol --effort medium",
        )
        for command in (
            "ao spawn --effort high",
            "ao spawn --name 'Review: PR 5' " + OPUS,
            "ao session switch p-7 --effort high",
            "ao session fork p-7",
        ):
            self.refuse(
                command,
                "This project uses only its saved default. "
                "Start a worker without --agent, --model, --effort and --permission.",
            )
        self.refuse("ao subagent start Look " + OPUS, "\n  any task: --agent codex --model gpt-6.2")
        self.use(applied("relay"), worker=sol)
        self.allow("ao spawn --effort high")

    def test_a_record_without_a_profile_does_not_inherit(self):
        record = applied()
        del record["profile"]
        self.use(record, worker={"model": "gpt-6.2-sol", "effort": "medium"})
        self.allow("ao spawn --effort high", "ao spawn " + OPUS)

    def test_a_project_that_inherits_may_have_no_default(self):
        blank = {"agent": "", "model": "", "effort": ""}
        self.use(applied("inherit"), running(kind="subagent"), worker=blank)
        self.allow("ao spawn")
        self.refuse("ao spawn --effort high")
        only = "claude-code --model claude-opus-5-5 --effort xhigh."
        self.refuse("ao subagent start Look " + SOL, "--permission, or use --agent " + only)
        self.refuse("ao session switch p-7 --effort high", "Switch it to " + only)

    def test_an_orchestrator_equals_its_target(self):
        self.allow(
            "ao spawn --kind orchestrator",
            "ao spawn --kind orchestrator --agent claude --model claude-opus-5-5 --effort xhigh",
        )
        self.refuse(
            "ao spawn --kind orchestrator --effort max",
            "this orchestrator: claude-code / claude-opus-5-5 / max. "
            "Use --agent claude-code --model claude-opus-5-5 --effort xhigh.",
        )
        self.refuse("ao spawn --kind orchestrator " + ASTRA)

    def test_an_orchestrator_may_keep_the_opus_alias(self):
        # Setup accepts it as the exact model, so projects and running chats still have it.
        alias = {"model": "opus"}
        self.use(applied(), running("claude-code opus high", "orchestrator"), orchestrator=alias)
        self.allow("ao spawn --kind orchestrator", "ao session switch p-7 --effort xhigh")
        self.refuse("ao spawn --agent claude-code --model opus --effort max")
        # It means the newest Opus, so it cannot stand for a pinned one.
        for role in ("orchestrator", "reviewer"):
            self.use(applied(**{role: {"model": "claude-opus-5-5"}}), orchestrator=alias)
            self.refuse("ao spawn --kind orchestrator", "claude-code / opus / xhigh")
        self.use(applied(orchestrator={"model": "sonnet"}))
        self.refuse("ao spawn --kind orchestrator --model opus")

    def test_a_switch_is_judged_by_what_the_session_would_run(self):
        self.use(applied(), running("codex gpt-6.2-sol medium"))
        self.allow(
            "ao session switch p-7 --effort high",
            "ao session switch p-7 codex --model gpt-6.3-astra --effort max",
            "ao session switch p-7 claude --model claude-opus-5-5 --effort max",
        )
        self.refuse(
            "ao session switch p-7 --effort max",
            "this switch: codex / gpt-6.2-sol / max. Switch it to one of these, by task:\n"
            "  complex: codex --model gpt-6.3-astra --effort high (or xhigh, max), or claude-code",
        )
        self.use(applied(**ONLY_OPUS), running())
        self.refuse(
            "ao session switch p-7 claude-code --model claude-opus-5-5",
            "claude-code / claude-opus-5-5 / no effort. "
            "Switch it to claude-code --model claude-opus-5-5 --effort max.",
        )

    def test_a_switch_follows_the_role_of_its_session(self):
        self.use(applied(**ONLY_OPUS), running("claude-code claude-opus-5-5 max", "orchestrator"))
        self.allow("ao session switch $AO_SESSION_ID --effort xhigh")
        self.refuse("ao session switch $AO_SESSION_ID --effort max", "--effort xhigh.")
        opus = "ao session switch p-7 claude --model claude-opus-5-5 --effort "
        self.use(applied(mode="only"), running(name="Review: PR 5"))
        self.allow(opus + "max")
        self.session = running(name="Fix it")
        self.refuse(opus + "max", 'Only a worker whose name starts with "Review:"')
        self.session = running(kind="subagent", name="Review: PR 5")
        self.allow(opus + "xhigh")
        self.refuse(opus + "max")

    def test_a_fork_keeps_what_its_session_runs(self):
        self.use(applied(), running("codex gpt-6.2-sol medium"))
        self.allow("ao session fork p-7")
        self.session = running("codex gpt-6.2-sol max")
        self.refuse(
            "ao session fork p-7",
            "this fork: codex / gpt-6.2-sol / max. "
            "Start a new worker instead, with one of these, by task:\n  complex: --agent codex",
        )
        self.session = {"id": "p-7", "kind": "worker", "model": None}
        self.refuse("ao session fork p-7", "no agent / no model / no effort")

    def test_a_fork_is_a_worker_and_no_review(self):
        instead = f"Start a new worker instead, with {ASTRA}."
        self.use(applied(mode="only"), running("claude-code claude-opus-5-5 xhigh", "subagent"))
        self.refuse("ao session fork p-7", "/ claude-opus-5-5 / xhigh. " + instead)
        self.session = running("claude-code claude-opus-5-5 max", name="Review: PR 5")
        for options in ("", " --name 'Review: PR 6'"):  # Orchestrator names a fork by itself.
            self.refuse("ao session fork p-7" + options, "written out, may use that. " + instead)
        self.session = running("codex gpt-6.3-astra max", name="Review: PR 5")
        self.allow("ao session fork p-7")

    def test_a_subagent_counts_only_what_is_given(self):
        self.allow(
            "ao subagent start Look",
            "ao subagent start Look --agent codex",
            "ao subagent start Look --effort xhigh",
            "ao subagent start Look --agent claude --model claude-sonnet-5-5",
            "ao subagent start Look --agent claude --model claude-opus-5-5 --effort xhigh",
        )
        self.refuse(
            "ao subagent start Look " + SOL,
            "this subagent: codex / gpt-6.2-sol / max. Leave out --agent, --model, --effort and "
            "--permission, or use one of these, by task:\n  complex: --agent codex",
            "\n  orchestrator: --agent claude-code --model claude-opus-5-5 --effort xhigh",
        )
        self.refuse("ao subagent start Look --model claude-fable-5", "subagent: claude-fable-5. ")
        # One choice has to match everything given.
        self.use(applied(**ONLY_OPUS))
        self.allow("ao subagent start Look --effort xhigh")
        self.refuse("ao subagent start Look --agent codex --effort xhigh", "codex / xhigh. ")
        self.use(applied(mode="only"))
        self.refuse("ao subagent start Look --name 'Review: PR 5' " + OPUS)

    def test_an_automation_has_to_name_all_three_values(self):
        self.allow(
            "ao automation create --project p --harness codex --model gpt-6.3-astra --effort max",
            "ao automation update a-1 --harness claude --model claude-sonnet-5-5 --effort low",
        )
        # A run takes nothing from the project, so what is saved there does not count.
        self.refuse(
            "ao automation create --project p",
            "this automation: no agent / no model / no effort. In the ao automation command, use "
            "one of these, by task:\n  complex: --harness codex --model gpt-6.3-astra --effort h",
        )
        self.refuse("ao automation create --effort max", "no agent / no model / max. ")
        self.refuse("ao automation update a-1 --model haiku", "no agent / haiku / no effort. ")
        self.refuse("ao automation create --model $M", "its model cannot be read.")
        self.refuse("ao automation create --project $P", "its project cannot be read.")
        self.use(applied(**ONLY_OPUS))
        self.refuse(
            "ao automation create --harness codex --model gpt-6.3-astra --effort max",
            "command, use --harness claude-code --model claude-opus-5-5 --effort max.",
        )

    def test_an_automation_fits_like_a_worker(self):
        nightly = "ao automation create --harness claude --model claude-opus-5-5 --effort "
        self.use(applied(mode="only"))
        self.allow(nightly + "max --name 'Review: open PRs'")
        self.refuse(nightly + "max --name Nightly", "Only a worker whose name starts with")
        self.refuse(nightly + "xhigh --kind orchestrator")
        # It has no option for the approval, so one that became looser is not its fault.
        record = applied(worker={"approval": "auto"})
        self.use(record, worker={"approval": "bypass-permissions"})
        self.allow(nightly + "max")
        self.refuse("ao automation create", "--model gpt-6.3-astra --effort high")

    def test_an_exception_does_not_cover_an_automation(self):
        note = "A one-time exception covers one start, not an automation, since its runs repeat. "
        nightly = "ao automation create --harness codex --model gpt-6.2-sol --effort "
        start = the_start(nightly + "max")
        for record in (applied(**ONLY_OPUS), applied("inherit")):
            self.use(record)
            plain = self.judge(start).reason
            for change in ({"project": "q"}, {"effort": "high"}, {"expires": 0}, {"used": True}):
                self.exceptions = [{**SOL_ONCE, **change}]
                self.assertEqual(self.judge(start).reason, plain)
            self.exceptions = [SOL_ONCE]
            self.refuse(nightly + "max", "this automation: codex / gpt-6.2-sol / max. " + note)
            self.assertEqual(self.judge(start).reason.replace(note, ""), plain)
        self.use(applied(), exceptions=[{**SOL_ONCE, "effort": "high"}])
        self.allow(nightly + "high")

    def test_an_automation_in_a_project_that_inherits(self):
        create = "ao automation create --project p "
        self.use(applied("inherit"), worker={"model": "gpt-6.2-sol", "effort": "medium"})
        self.allow(create + "--harness codex --model gpt-6.2-sol --effort medium")
        self.refuse(
            create,
            "This project uses only its saved default, so name exactly that in the ao automation "
            "command: codex / gpt-6.2-sol / medium.",
        )
        self.use(applied("inherit"), worker={"model": "gpt-6.2-sol", "effort": ""})
        self.allow(create + "--harness codex --model gpt-6.2-sol")
        self.refuse(create + "--effort max", "command: codex / gpt-6.2-sol / no effort.")

    def test_the_built_in_reviewer_is_refused(self):
        reason = (
            "Orchestrator's built-in reviewer posts on the PR under the user's account, so it "
            "stays off here. If you are a worker, tell your orchestrator that the work is ready "
            "for review. If you only relay for another project, ask your parent. If you "
            "coordinate this project, start a private review worker: a worker whose name starts "
            "with 'Review:'. "
        )
        auto, bypass = {"approval": "auto"}, {"approval": "bypass-permissions"}
        default = (
            "This project uses only its saved default. Start a worker without --agent, --model, "
            "--effort and --permission."
        )
        tiers = self.judge(the_start("ao spawn " + SOL)).reason.split(" / max. ")[1]
        for record, saved, options in (
            (applied(), {}, f"Use {OPUS}."),
            (applied(mode="only"), {}, f"Use {OPUS}."),
            (applied(reviewer={"effort": "low"}), {}, f"Use {OPUS.replace('max', 'low')}."),
            (applied(worker=auto), bypass, f"Use {OPUS.replace('--e', '--permission auto --e')}."),
            (applied("inherit"), {}, default),
            (applied(reviewer=NOVA), {}, tiers),
            (applied(mode="only", reviewer=NOVA), {}, f"Use {ASTRA}."),
            (applied("inherit", reviewer=NOVA), {}, default),
        ):
            # Not even an exception for what the reviewer would run covers it.
            self.use(record, exceptions=[SOL_ONCE], worker=saved)
            for command in (
                "ao review trigger",
                "ao review trigger p-7 " + SOL,
                "ao review trigger --agent $A --model x --effort $E $MORE",
                'ao review trigger "$ID" --host "$HOST"',
            ):
                self.refuse(command)
                self.assertEqual(self.judge(the_start(command)).reason, reason + options)

    def test_a_worker_without_a_project_is_not_checked(self):
        self.allow("ao spawn --standalone " + SOL, "ao spawn --standalone --model $M")
        self.refuse("ao spawn --standalone --project p " + SOL)
        self.refuse("ao spawn --standalone $OPTIONS", "its command cannot be read.")

    def test_another_machine_is_not_checked(self):
        self.use(applied(**ONLY_OPUS), running("codex gpt-6.2-sol max"))
        self.allow(
            "ao spawn --host demo --project $P $OPTIONS",
            "ao session fork p-7 --host demo",
            'ao session switch "$ID" codex --host demo',
            "ao subagent start Look --agent codex --host demo",
            "ao review trigger p-7 --host demo",
        )

    def test_a_hidden_value_has_to_be_written_out(self):
        self.refuse(
            'ao spawn --model "$M"',
            "The orchalyst settings for p do not allow this worker: its model cannot be read. "
            "Write every value out in the command itself. Use one of these, by task:",
        )
        self.refuse('ao spawn --model $M --effort "max$E"', "its model and effort cannot be read.")
        self.refuse('ao subagent start Look --agent "$A"', "its agent cannot be read.")
        self.session = running()
        self.refuse("ao session switch p-7 --model $M", "its model cannot be read.")
        self.allow(
            'ao spawn --name "$NAME" --prompt "$(cat brief.md)"',
            'ao subagent start "$BRIEF" --session "$ID" --host "$HOST"',
        )
        self.use(applied("inherit"), worker={"model": ""})
        self.refuse("ao spawn --model $M", "its model cannot be read.")

    def test_a_start_is_refused_when_its_settings_are_unknown(self):
        self.session = running()
        for command, field in (
            ("ao spawn --project $P", "project"),
            ("ao spawn --kind $K", "kind"),
            ("ao spawn --project p $OPTIONS", "command"),
            ("ao spawn --name 'x", "command"),
            ("ao session switch $ID codex", "session"),
            ("ao session switch --from claude codex", "session"),
            ("ao session fork $ID", "session"),
            ("ao subagent start Look --session $ID --agent codex", "session"),
            ("ao subagent start Look $OPTIONS", "command"),
            ('ao spawn --host "$HOST"', "host"),  # It may name this machine.
            ('ao spawn --host "demo$X"', "host"),
            ("ao session switch p-7 codex --host $HOST", "host"),
            ("ao session fork p-7 --host $HOST", "host"),
            ("ao subagent start Look --agent codex --host $HOST", "host"),
        ):
            self.refuse(
                command,
                "orchalyst cannot tell which settings apply to this ",
                f": its {field} cannot be read. Write every value out in the command itself.",
            )
        self.session = None
        self.refuse("ao session fork p-7", "its session cannot be read.")
        self.refuse("ao session switch p-7 claude --effort max", "its session cannot be read.")
        # A session of another machine is not found here, but its host is what is missing.
        self.refuse("ao session switch p-7 claude --host $HOST", "its host cannot be read.")

    def test_missing_facts_never_pass_for_a_fit(self):
        self.saved = {}
        for command in ("ao spawn", "ao spawn " + OPUS, "ao spawn --kind orchestrator"):
            with self.subTest(command), self.assertRaises(KeyError):
                self.judge(the_start(command))

    def test_an_approval_may_be_stricter_but_not_looser(self):
        self.use(applied(worker={"approval": "auto"}))
        self.allow(
            "ao spawn",
            "ao spawn --permission default",
            "ao spawn --permission accept-edits",
            "ao spawn --permission auto " + OPUS,
        )
        self.refuse(
            "ao spawn --permission bypass-permissions",
            "this worker: codex / gpt-6.3-astra / max / bypass-permissions. "
            "Use --agent codex --model gpt-6.3-astra --permission auto --effort max.",
        )
        self.refuse("ao spawn --permission $B", "its approval cannot be read.")
        self.refuse('ao spawn --permission "default$B"', "its approval cannot be read.")
        self.refuse("ao spawn --permission yolo", "/ max / yolo. Use")
        self.use(applied(worker={"approval": "default"}))
        self.refuse("ao spawn --permission accept-edits", "--permission default --effort max.")
        self.use(applied(worker={"approval": "accept-edits"}))
        self.refuse("ao spawn --permission auto", "--permission accept-edits --effort max.")
        self.refuse(
            "ao spawn --permission bypass-permissions --effort low",
            "this worker: codex / gpt-6.3-astra / low. Use",
            "\n  complex: --agent codex --model gpt-6.3-astra --permission accept-edits --effort h",
        )

    def test_a_saved_approval_that_became_looser(self):
        for approval in ("bypass-permissions", ""):
            for profile in ("adaptive", "inherit"):
                record = applied(profile, worker={"approval": "auto"})
                self.use(record, running("codex gpt-6.2-sol max"), worker={"approval": approval})
                self.allow("ao spawn --permission auto")
                # A retry that names no approval would take the saved one again.
                shown = f"/ max / {approval or 'no approval'}. "
                self.refuse("ao spawn", shown, "--permission auto")
                self.refuse("ao spawn --effort low --permission default", "--permission auto")
                self.refuse("ao session fork p-7", "--permission auto")
                if profile == "inherit":  # The advice is to start a new worker here too.
                    self.refuse("ao session switch p-7 --effort high", "with --permission auto.")

    def test_an_approval_that_cannot_be_too_loose(self):
        for approval in ("bypass-permissions", "keep"):
            role, unset = {"approval": approval}, {"approval": ""}
            record = applied(worker=role, orchestrator=role)
            self.use(record, running(), worker=unset, orchestrator=unset)
            self.allow(
                "ao spawn",
                "ao spawn --permission bypass-permissions",
                "ao spawn --permission $B",
                "ao spawn --kind orchestrator --permission bypass-permissions",
                "ao session switch p-7 --permission bypass-permissions",
                "ao subagent start Look --permission bypass-permissions",
            )

    def test_the_approval_of_a_running_session_is_unknown(self):
        self.use(applied(worker={"approval": "auto"}), running())
        self.allow(
            "ao session fork p-7",
            "ao session switch p-7 --effort high",
            "ao session switch p-7 --permission accept-edits",
        )
        self.refuse(
            "ao session switch p-7 --permission bypass-permissions",
            "this switch: codex / gpt-6.3-astra / max / bypass-permissions. "
            "Switch it to codex --model gpt-6.3-astra --permission auto --effort max.",
        )

    def test_each_choice_has_its_own_approval(self):
        bypass = {"approval": "bypass-permissions"}
        self.use(applied(worker={"approval": "auto"}, reviewer=bypass))
        self.allow(
            "ao subagent start Look --permission bypass-permissions",
            "ao spawn --name 'Review: PR 5' --permission bypass-permissions " + OPUS,
        )
        self.refuse(
            "ao subagent start Look --agent codex --permission bypass-permissions",
            "this subagent: codex / bypass-permissions. ",
        )
        self.refuse(
            "ao spawn --name 'PR 5' --permission bypass-permissions " + OPUS,
            'Only a worker whose name starts with "Review:"',
        )

    def test_a_reviewer_without_an_approval_has_the_limit_of_a_worker(self):
        review = f"ao spawn --name 'Review: PR 5' {OPUS} --permission "
        for mode in ("by-task", "only"):
            self.use(applied(mode=mode, worker={"approval": "auto"}))
            self.allow(review + "auto")
            self.refuse(
                review + "bypass-permissions",
                "claude-code / claude-opus-5-5 / max / bypass-permissions. "
                "Use --agent claude-code --model claude-opus-5-5 --permission auto --effort max.",
            )
        self.use(applied(mode="only", worker={"approval": "keep"}))
        self.allow(review + "bypass-permissions")

    def test_an_exception_allows_a_start(self):
        self.use(applied(**ONLY_OPUS), running("codex gpt-6.2-sol max"), [SOL_ONCE])
        self.allow(
            "ao spawn " + SOL,
            "ao spawn --kind orchestrator " + SOL,
            "ao session switch p-7 --force",
            "ao session fork p-7",
            "ao subagent start Look --agent codex --model gpt-6.2-sol",
            exception="e1",
        )
        for change in (
            {"project": "q"},
            {"agent": "claude-code"},
            {"model": "gpt-6.3-astra"},
            {"effort": "high"},
            {"expires": time.time() - 1},
            {"used": True},
        ):
            self.exceptions = [{**SOL_ONCE, **change}]
            self.refuse("ao spawn " + SOL)
        self.exceptions = [{**SOL_ONCE, "used": True}, {**SOL_ONCE, "id": "e2"}]
        self.allow("ao spawn " + SOL, exception="e2")
        self.exceptions = [{**SOL_ONCE, "agent": "claude", "model": "claude-fable-5"}]
        self.allow("ao spawn --agent claude --model claude-fable-5 --effort max", exception="e1")
        # A start that fits the settings uses none.
        self.use(applied(), exceptions=[{**SOL_ONCE, "effort": "high"}])
        self.allow("ao spawn --agent codex --model gpt-6.2-sol --effort high")

    def test_an_exception_does_not_cover_a_start_that_may_repeat(self):
        self.use(applied(**ONLY_OPUS), running("codex gpt-6.2-sol max"))
        for command in (
            f"for i in 1 2; do ao spawn {SOL}; done",
            f"ls | xargs -n1 ao spawn --kind orchestrator {SOL} --prompt",
            "for i in 1 2; do ao session switch p-7 --force; done",
            "for i in 1 2; do ao session fork p-7; done",
        ):
            start = the_start(command)
            self.exceptions = []
            plain = self.judge(start).reason
            for change in ({"project": "q"}, {"effort": "high"}, {"expires": 0}, {"used": True}):
                self.exceptions = [{**SOL_ONCE, **change}]
                self.assertEqual(self.judge(start).reason, plain)
            self.exceptions = [SOL_ONCE]
            self.refuse(command)
            self.assertEqual(
                self.judge(start).reason,
                f"The orchalyst settings for p do not allow this {start.kind}: codex / gpt-6.2-sol "
                "/ max. A one-time exception covers one start. Write this start as a single "
                "command.",
            )
        # What the settings allow may repeat, and an automation has a reason of its own.
        self.allow(f"for i in 1 2; do ao spawn {OPUS}; done")
        create = "ao automation create --harness codex --model gpt-6.2-sol --effort max"
        self.refuse(f"for i in 1 2; do {create}; done", "not an automation, since its runs repeat.")

    def test_an_exception_does_not_excuse_a_looser_approval(self):
        # Two of them allow two starts. A refusal still names their values once.
        twice = [SOL_ONCE, {**SOL_ONCE, "id": "e2"}]
        self.use(applied(worker={"approval": "auto"}), exceptions=twice)
        self.allow(f"ao spawn {SOL} --permission auto", exception="e1")
        self.allow(f"ao spawn --kind orchestrator {SOL}", exception="e1")
        self.refuse(f"ao subagent start Look {SOL} --permission bypass-permissions")
        self.refuse(
            f"ao spawn {SOL} --permission bypass-permissions",
            "Use --agent codex --model gpt-6.2-sol --permission auto --effort max.",
        )
        # A single command would not pass here either.
        loop = the_start(f"for i in 1 2; do ao spawn {SOL} --permission bypass-permissions; done")
        self.assertNotIn("single command", self.judge(loop).reason)

    def test_a_refusal_has_one_line_per_tier(self):
        self.use(applied(pid="q"))
        self.assertEqual(
            self.judge(the_start("ao spawn --project q --model gpt-6.2-sol")).reason,
            "The orchalyst settings for q do not allow this worker: codex / gpt-6.2-sol / max. "
            "Use one of these, by task:\n"
            "  complex: --agent codex --model gpt-6.3-astra --effort high (or xhigh, max), "
            "or --agent claude-code --model claude-opus-5-5 --effort high (or xhigh, max)\n"
            "  standard: --agent codex --model gpt-6.2-sol --effort low (or medium, high), "
            "or --agent claude-code --model claude-sonnet-5-5 --effort low (or medium, high)\n"
            "  mechanical: --agent codex --model gpt-6.1-terra --effort low, "
            "or --agent claude-code --model claude-haiku-5-5 --effort low",
        )
        # Values that suit a tier and a review are named once, for the tier.
        self.use(applied(prefer="opus", reviewer={"model": "haiku", "effort": "low"}))
        self.refuse(
            "ao spawn --name 'Review: PR 5' --effort low",
            "\n  mechanical: --agent claude-code --model claude-haiku-5-5 --effort low\n"
            f"  any task: {ASTRA}",
        )

    def test_following_any_refusal_passes(self):
        records = [
            applied(profile, **settings, **approvals)
            for profile in ("adaptive", "inherit")
            for settings in ({}, {"prefer": "opus"}, {"mode": "only"})
            for approvals in ({}, {"worker": {"approval": "auto"}})
        ]
        records += [applied(reviewer=NOVA), applied(mode="only", reviewer=NOVA)]
        changes = (
            {},
            {"model": "gpt-6.2-sol", "approval": ""},
            {"agent": "claude-code", "model": "", "effort": "low", "approval": "default"},
        )
        options = itertools.product(
            ("", "--agent codex", "--agent claude-code", "--agent $A"),
            ("", "--model gpt-6.2-sol", "--model claude-opus-5-5"),
            ("", "--effort max", "--effort $E"),
            ("", "--permission default", "--permission bypass-permissions", "--permission $B"),
        )
        kinds = [*COMMANDS.values(), "ao spawn --name 'Review: PR 5'"]
        starts = [
            the_start(f"{kind} {' '.join(o)}")
            for o in options
            for kind in kinds
            if not o[3] or kind != COMMANDS["automation"]  # which has no --permission
        ]
        starts += [the_start("ao session fork p-7"), the_start("ao review trigger")]
        chat = running("claude-code opus high", "orchestrator")
        facts = zip(changes, (running(), chat, running(kind="subagent")))
        refused = 0
        for record, (change, session) in itertools.product(records, facts):
            self.use(record, session, worker=change)
            followed = {}
            for start in starts:
                verdict = self.judge(start)
                if not verdict.ok:
                    refused += 1
                    advice = dict.fromkeys(retries(start, verdict.reason), (start, verdict.reason))
                    self.assertTrue(advice, (start, verdict))
                    followed.update(advice)
            for retry, source in followed.items():
                self.assertTrue(self.judge(retry).ok, (record, self.saved, session, source, retry))
        self.assertGreater(refused, 10_000)


if __name__ == "__main__":
    unittest.main()
