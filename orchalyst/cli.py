"""Check Orchestrator policy. Run without arguments for the interactive menu.
Setup and restore preview changes unless you specify --apply."""

import argparse
import io
import os
import re
import sys
from typing import NoReturn

from . import __version__, hooks
from .core import FAMILIES, Issue, check, emit, inventory, setup, valid_project
from .settings import EFFORTS, MODEL
from .text import clean, print_line


class UsageError(Exception):
    """Keep the command parser so text errors include the right synopsis."""


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message) -> NoReturn:
        raise UsageError(self, clean(message))


def main():
    args = sys.argv[1:]
    for stream in (sys.stdout, sys.stderr):
        # Before Python 3.15, Windows encodes redirected output with the ANSI code page.
        # Replace what it cannot encode rather than fail after printing part of a report.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    try:
        if sys.version_info < (3, 10):
            raise Issue("orchalyst requires Python 3.10 or later.")
        if not args:
            if (
                sys.stdin.isatty()
                and sys.stdout.isatty()
                and os.environ.get("TERM") != "dumb"
                and "CI" not in os.environ
            ):
                from .app.launcher import launch

                return launch()
            args = ["--help"]
        return run(args)
    except KeyboardInterrupt:
        return 130
    except UsageError as exc:
        parser, message = exc.args
        if "--json" in args:
            emit({"error": "usage_error", "message": message})
        else:
            parser.print_usage(sys.stderr)
            print_line(f"{parser.prog}: error:", message, file=sys.stderr)
        return 2
    except (Issue, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        message = str(exc) if isinstance(exc, Issue) else "Operation not verified."
        if "--json" in args:
            emit({"error": "runtime_error", "message": message})
        else:
            print_line("orchalyst:", message, file=sys.stderr)
        return 3


def run(args_in):
    parser = Parser(
        prog="orchalyst",
        description=__doc__,
        epilog="Exit codes: 0 OK; 1 flags, incomplete coverage, a deferred chat, or an apply "
        "waiting on a pending chat switch; 2 usage error; 3 runtime failure; 130 interrupted.",
    )
    parser.add_argument("--version", action="version", version=__version__, help="Show the version.")
    sub = parser.add_subparsers(dest="action", required=True)
    ck = sub.add_parser("check", help="Check the current or named project without changing it.")
    ck.add_argument(
        "project", nargs="?", default=os.getenv("AO_PROJECT_ID"),
        help="Project ID. Defaults to AO_PROJECT_ID in a project session.",
    )
    ck.add_argument("--worker", help="Worker session ID to check against --tier.")
    ck.add_argument(
        "--tier", choices=[*FAMILIES, "specialist", "default"],
        help="Declared task tier for the selected worker.",
    )
    ck.add_argument("--requested-model", help="Exact model ID required for a specialist worker.")
    inv = sub.add_parser(
        "inventory",
        help="Read local and running WSL projects. SSH requires explicit host selection.",
    )
    inv.add_argument("--local", action="store_true", help="Read only the current host.")
    inv.add_argument(
        "--ssh",
        action="append",
        metavar="LABEL=ALIAS",
        help="Open a read-only SSH connection to a configured alias. Repeat for more hosts.",
    )
    for command in (ck, inv):
        command.add_argument("--json", action="store_true", help="Print results or errors as JSON.")
        command.add_argument(
            "--reviews",
            action="store_true",
            help="Include latest native review metadata for PRs of non-terminated workers.",
        )
    for name, verb in (("setup", "Set up"), ("restore", "Restore")):
        s = sub.add_parser(name, help=verb + " one local project. Dry run by default.")
        s.add_argument("project", help="Project ID on this host.")
        if name == "restore":
            s.add_argument("backup", help="Path to a local backup file for this project.")
        s.add_argument(
            "--align-idle",
            action="store_true",
            help="Also align the current idle Chat coordinator. Never force.",
        )
        s.add_argument(
            "--apply", action="store_true", help="Save the previewed changes and verify."
        )
    clear = sub.add_parser(
        "clear-pending",
        help="Archive a stale switch record for the current chat. Dry run by default.",
        description="Only after confirming no switch is pending, archive the local record. "
        "This leaves the chat and project settings unchanged.",
    )
    clear.add_argument("project", help="Project ID on this host.")
    clear.add_argument("--apply", action="store_true", help="Move the record to a dated archive.")
    permit = sub.add_parser(
        "allow",
        help="Let one start use a model the project's settings refuse, within the hour.",
        description="Record one exception for the Claude Code plugin, after the owner asked for "
        "this model and confirmed it. It covers agent, model and effort, never a looser approval.",
    )
    permit.add_argument("project", help="Project ID on this host.")
    permit.add_argument("--agent", required=True, help="Agent of the session to start.")
    permit.add_argument("--model", required=True, help="Its exact model ID.")
    permit.add_argument("--effort", required=True, choices=EFFORTS, help="Its effort.")
    permit.add_argument("--reason", required=True, help="Why, in a few words. The owner sees it.")
    reply = sub.add_parser(
        "answer",
        help="Note that the owner put off the plugin's question about a project, or said no.",
        description="Later is quiet in this chat until something changes. Unmanaged is for a "
        "project that was never set up: it is left alone until you run setup for it.",
    )
    reply.add_argument("project", help="Project ID on this host.")
    reply.add_argument("answer", choices=("later", "unmanaged"), help="What the owner said.")
    hook = sub.add_parser(
        "hook", help="Answer a hook of the Claude Code plugin. Reads its input from standard input."
    )
    hook.add_argument("event", choices=("start", "turn"), help="What is about to happen.")
    args, extra = parser.parse_known_args(args_in)
    command = sub.choices[args.action]
    if extra:
        command.error("unrecognized arguments: " + " ".join(extra))
    if args.action == "inventory":
        if args.local and args.ssh:
            inv.error("--local and --ssh are mutually exclusive")
        for entry in args.ssh or []:
            label, sep, alias = entry.partition("=")
            if not label.strip() or (sep and not alias.strip()):
                inv.error("--ssh requires a nonempty label and alias")
        return inventory(args)
    if args.action == "hook":
        return hooks.run_hook(args.event)
    if not args.project or not valid_project(args.project):
        command.error("Provide a valid project ID.")
    if args.action == "allow":
        for name in ("agent", "model"):
            if not re.fullmatch(MODEL, getattr(args, name)):
                command.error(f"--{name} must be one name.")
        args.reason = clean(" ".join(args.reason.split()))
        if not args.reason:
            command.error("--reason must say why.")
        return hooks.allow(args)
    if args.action == "answer":
        return hooks.answer(args)
    if args.action == "check":
        if bool(args.worker) != bool(args.tier) or bool(args.requested_model) != (
            args.tier == "specialist"
        ):
            ck.error(
                "Supply both --worker and --tier. Only specialist requires --requested-model."
            )
        return check(args)
    return setup(args)
