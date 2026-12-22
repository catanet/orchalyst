"""Turn the settings options of a command into one Edit.

Their order matters: a field belongs to the role named before it, so one command can set
several roles. --only, --prefer and --by-task choose the worker and end that role.
"""

import argparse

from .files import Issue
from .settings import ALL_ROLES, APPROVALS, EFFORTS, LINES, MAIN_FAMILY, Edit, edit


class Step(argparse.Action):
    """Keep each option with its value in the order given."""

    def __call__(self, parser, namespace, values, option_string=None):
        steps = getattr(namespace, self.dest) or []
        setattr(namespace, self.dest, [*steps, (self.option_strings[0], values)])


def model_name(text):
    if not text:
        raise argparse.ArgumentTypeError("expected a model")
    return text


def add_settings_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group(
        "settings",
        "Name a role, then its fields, as in --worker --agent codex --effort high. "
        "A field left out keeps its value.",
    )

    def add(option, text, **kwargs):
        group.add_argument(option, action=Step, dest="steps", help=text, **kwargs)

    for role in ALL_ROLES:
        add("--" + role, f"The fields after this belong to the {role}.", nargs=0)
    add(
        "--agent", "The agent to run. A new one starts on its main model, opus or astra.",
        choices=tuple(MAIN_FAMILY),
    )
    add(
        "--model", "A family, such as opus, follows its newest version. An exact ID pins one.",
        metavar="MODEL", type=model_name,
    )
    add(
        "--effort", "Reasoning effort. extra-high also means xhigh.",
        choices=EFFORTS, type=lambda text: "xhigh" if text == "extra-high" else text,
    )
    add(
        "--approval", "Permission mode. bypass is short for bypass-permissions, and keep "
        "leaves the project's own mode alone.",
        choices=APPROVALS, type=lambda text: "bypass-permissions" if text == "bypass" else text,
    )
    add(
        "--reset", "Drop what was set for the role before it, or for every role without one. For "
        "the worker, that includes --only and --prefer. With a project, only its own settings go. "
        "Without one, only your defaults do.",
        nargs=0,
    )
    add("--only", "Run every worker on this model.", metavar="MODEL", type=model_name)
    add(
        "--prefer", "Pick workers by task within one line: Opus, Sonnet and Haiku, or Astra, Sol "
        "and Terra.",
        choices=tuple(LINES), type=str.lower,
    )
    add("--by-task", "Pick workers by task, with no preference.", nargs=0)


def read_change(parser: argparse.ArgumentParser, args) -> Edit | None:
    """The change the options describe, or None without any. A contradiction is a usage error."""
    if not args.steps:
        return None
    given: dict[str, dict[str, str]] = {}
    modes = []
    role = "all"
    for option, value in args.steps:
        name = option[2:]
        if name in ALL_ROLES:
            role = name
            given.setdefault(role, {})
        elif name in ("only", "prefer", "by-task"):
            modes.append((name, value))
            role = "all"
        elif role == "all" and (modes or name != "reset"):
            problem = "needs a role before it"
            if modes:
                problem = f"after --{modes[-1][0]} needs its own role"
            parser.error(f"{option} {problem}: --orchestrator, --worker or --reviewer")
        elif name in given.setdefault(role, {}):
            parser.error(f"{option} is given twice" + ("" if role == "all" else f" for --{role}"))
        else:
            given[role][name] = value
    if len(modes) > 1:
        parser.error("--only, --prefer and --by-task are mutually exclusive")
    if "all" in given and len(given) > 1:
        parser.error("--reset without a role clears them all. Name a role before it to reset one")
    for role, fields in given.items():
        if not fields:
            parser.error(
                f"--{role} needs --agent, --model, --effort, --approval or --reset after it"
            )
        if "reset" in fields and len(fields) > 1:
            parser.error(f"--reset cannot be combined with other fields for --{role}")
    mode = dict(modes)
    change = Edit(
        roles={role: fields for role, fields in given.items() if "reset" not in fields},
        only=mode.get("only", ""),
        prefer=mode.get("prefer", ""),
        by_task="by-task" in mode,
        reset=tuple(role for role, fields in given.items() if "reset" in fields),
    )
    try:
        # With nothing saved, only the options themselves can be at fault.
        edit({"version": 1, "defaults": {}, "projects": {}}, None, change)
    except Issue as exc:
        parser.error(str(exc).removeprefix("defaults."))
    return change


def write_change(change: Edit) -> str:
    """The options that read_change() turns into this change, ready for a shell."""
    words = []
    for role in change.reset:
        words += ["--reset"] if role == "all" else [f"--{role}", "--reset"]
    if change.only:
        words += ["--only", change.only]
    if change.prefer:
        words += ["--prefer", change.prefer]
    if change.by_task:
        words.append("--by-task")
    for role, fields in change.roles.items():
        words.append(f"--{role}")
        for name, value in fields.items():
            words += [f"--{name}", value]
    # Only a model can need quotes, for its brackets. Double ones work in cmd too.
    return " ".join(f'"{word}"' if "[" in word else word for word in words)
