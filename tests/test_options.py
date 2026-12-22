"""Settings options: the role each field belongs to, short names and usage errors."""

import shlex
import unittest

import tests  # noqa: F401 - installs the suite guard before application code loads
from orchalyst import cli, options
from orchalyst.settings import Edit


def parse(text):
    parser = cli.Parser(prog="orchalyst config")
    options.add_settings_options(parser)
    return options.read_change(parser, parser.parse_args(shlex.split(text)))


class OptionTests(unittest.TestCase):
    def test_no_option_is_no_change(self):
        self.assertIsNone(parse(""))

    def test_fields_follow_their_role(self):
        change = parse("--worker --agent claude-code --effort max --reviewer --effort high")
        self.assertEqual(
            change,
            Edit(
                roles={
                    "worker": {"agent": "claude-code", "effort": "max"},
                    "reviewer": {"effort": "high"},
                }
            ),
        )

    def test_a_role_lasts_until_the_next_one(self):
        change = parse(
            "--only astra --orchestrator --model=claude-opus-5-6 --approval keep "
            "--worker --effort low --orchestrator --effort high"
        )
        self.assertEqual(
            change,
            Edit(
                roles={
                    "orchestrator": {
                        "model": "claude-opus-5-6", "approval": "keep", "effort": "high",
                    },
                    "worker": {"effort": "low"},
                },
                only="astra",
            ),
        )

    def test_only_prefer_and_by_task_end_the_role_before_them(self):
        roles = {"orchestrator": {"effort": "high"}, "worker": {"approval": "default"}}
        for option, change in (
            ("--only opus", Edit(roles=roles, only="opus")),
            ("--prefer opus", Edit(roles=roles, prefer="opus")),
            ("--by-task", Edit(roles=roles, by_task=True)),
        ):
            with self.subTest(option=option):
                start = f"--orchestrator --effort high {option}"
                # Meant for the workers, which would otherwise stay on Bypass.
                with self.assertRaises(cli.UsageError) as refused:
                    parse(start + " --approval default")
                self.assertEqual(
                    refused.exception.args[1],
                    f"--approval after {option.split()[0]} needs its own role: "
                    "--orchestrator, --worker or --reviewer",
                )
                self.assertEqual(parse(start + " --worker --approval default"), change)

    def test_short_names(self):
        for text, fields in (
            (
                "--approval bypass --effort extra-high",
                {"approval": "bypass-permissions", "effort": "xhigh"},
            ),
            (
                "--approval bypass-permissions --effort xhigh",
                {"approval": "bypass-permissions", "effort": "xhigh"},
            ),
            (
                "--approval accept-edits --effort minimal",
                {"approval": "accept-edits", "effort": "minimal"},
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse("--worker " + text), Edit(roles={"worker": fields}))

    def test_worker_choice(self):
        for text, change in (
            ("--only opus", Edit(only="opus")),
            ("--only claude-opus-5-6", Edit(only="claude-opus-5-6")),
            ("--prefer astra", Edit(prefer="astra")),
            ("--prefer Opus", Edit(prefer="opus")),
            ("--by-task", Edit(by_task=True)),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse(text), change)

    def test_reset_belongs_to_the_role_before_it_or_to_everything(self):
        for text, change in (
            ("--reset", Edit(reset=("all",))),
            ("--worker --reset", Edit(reset=("worker",))),
            ("--worker --reset --reviewer --reset", Edit(reset=("worker", "reviewer"))),
            (
                "--worker --reset --reviewer --effort high",
                Edit(roles={"reviewer": {"effort": "high"}}, reset=("worker",)),
            ),
            ("--reset --only opus", Edit(only="opus", reset=("all",))),
            ("--worker --reset --only opus", Edit(only="opus", reset=("worker",))),
            ("--by-task --worker --reset", Edit(by_task=True, reset=("worker",))),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse(text), change)

    def test_usage_errors(self):
        for text, reason in (
            ("--effort high", "--effort needs a role before it"),
            ("--only opus --agent codex", "--agent after --only needs its own role"),
            ("--worker", "--worker needs"),
            ("--worker --reviewer --effort high", "--worker needs"),
            ("--reviewer --only opus", "--reviewer needs"),
            ("--worker --effort high --effort high", "--effort is given twice for --worker"),
            (
                "--worker --model opus --reviewer --effort low --worker --model astra",
                "--model is given twice for --worker",
            ),
            ("--worker --agent gemini", "--agent: invalid choice: 'gemini'"),
            ("--worker --effort highest", "--effort: invalid choice: 'highest'"),
            ("--worker --approval yolo", "--approval: invalid choice: 'yolo'"),
            ("--prefer sonnet", "--prefer: invalid choice: 'sonnet'"),
            ("--only ''", "--only: expected a model"),
            ("--worker --model ''", "--model: expected a model"),
            ("--only", "--only: expected one argument"),
            ("--only opus --prefer opus", "--only, --prefer and --by-task"),
            ("--prefer astra --by-task", "--only, --prefer and --by-task"),
            ("--by-task --only opus", "--only, --prefer and --by-task"),
            ("--only opus --only astra", "--only, --prefer and --by-task"),
            ("--worker --reset --effort high", "--reset cannot be combined"),
            (
                "--worker --effort high --reviewer --reset --worker --reset",
                "--reset cannot be combined with other fields for --worker",
            ),
            ("--reset --reset", "--reset is given twice"),
            ("--worker --reset --reset", "--reset is given twice for --worker"),
            # Without a role it clears every role, which a misplaced one must not do.
            ("--reset --worker --effort high", "--reset without a role"),
            ("--reset --worker --reset", "--reset without a role"),
            ("--only opus --reset", "--reset after --only needs its own role"),
            ("--prefer astra --reset", "--reset after --prefer needs its own role"),
            ("--by-task --reset", "--reset after --by-task needs its own role"),
            ("--orchestrator --only opus --reset", "--reset after --only needs its own role"),
            (
                "--worker --effort high --by-task --reset",
                "--reset after --by-task needs its own role",
            ),
        ):
            with self.subTest(text=text):
                with self.assertRaises(cli.UsageError) as refused:
                    parse(text)
                self.assertIn(reason, refused.exception.args[1])

    def test_options_that_contradict_each_other(self):
        unknown = "Cannot tell which agent runs mystery. Name it with --agent."
        for text, reason in (
            ("--worker --agent codex --model opus", "worker: codex does not run opus."),
            ("--only opus --worker --agent codex", "worker: codex does not run opus."),
            (
                "--only opus --worker --model astra",
                "--only opus and the worker model astra differ.",
            ),
            ("--reviewer --model mystery", unknown),
            ("--only mystery", unknown),
            (
                "--orchestrator --agent codex --model 'two words'",
                "orchestrator.model must be a family or an exact model ID.",
            ),
        ):
            with self.subTest(text=text):
                with self.assertRaises(cli.UsageError) as refused:
                    parse(text)
                self.assertEqual(refused.exception.args[1], reason)

    def test_a_change_written_as_options_reads_as_the_same_change(self):
        for text, written in (
            (
                "--worker --approval bypass --orchestrator --effort extra-high",
                "--worker --approval bypass-permissions --orchestrator --effort xhigh",
            ),
            # What chooses the worker comes first, since a role ends there.
            ("--worker --effort high --only opus", "--only opus --worker --effort high"),
            (
                "--reviewer --approval keep --prefer astra --worker --reset",
                "--worker --reset --prefer astra --reviewer --approval keep",
            ),
            (
                "--worker --model astra --by-task --reviewer --reset --orchestrator --reset",
                "--reviewer --reset --orchestrator --reset --by-task --worker --model astra",
            ),
            ("--reset", "--reset"),
            ("--reset --only opus", "--reset --only opus"),
            # A shell could take the brackets for a file name pattern.
            (
                "--worker --agent claude-code --model 'claude-opus-5-6[1m]'",
                '--worker --agent claude-code --model "claude-opus-5-6[1m]"',
            ),
            (
                "--only 'claude-opus-5-6[1m]' --worker --agent claude-code",
                '--only "claude-opus-5-6[1m]" --worker --agent claude-code',
            ),
        ):
            with self.subTest(text=text):
                change = parse(text)
                assert change
                self.assertEqual(options.write_change(change), written)
                self.assertEqual(parse(written), change)

    def test_a_preferred_line_may_come_with_another_worker(self):
        self.assertEqual(
            parse("--prefer opus --worker --model astra"),
            Edit(roles={"worker": {"model": "astra"}}, prefer="opus"),
        )


if __name__ == "__main__":
    unittest.main()
