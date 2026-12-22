"""Check Orchestrator policy. Run without arguments for the interactive menu.
Config saves a settings change at once, without touching a project. Setup and restore preview
changes unless you specify --apply."""

import argparse
import io
import os
import re
import sys
from dataclasses import replace
from typing import NoReturn

from . import __version__, core, hooks, settings
from .core import FAMILIES, Issue, check, emit, inventory, setup, valid_project
from .options import add_settings_options, read_change, write_change
from .text import clean, print_line

FAILURES = (Issue, OSError, ValueError, TypeError, KeyError, AttributeError)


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
    except FAILURES as exc:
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
    config = sub.add_parser(
        "config",
        help="Show or change what each role runs. A change is saved at once.",
        description="Show what each role runs, or save a change at once. A project changes only "
        "when you run setup, so config then names the ones that do not match yet or keep another "
        "value.",
    )
    config.add_argument(
        "--project", action="append", metavar="ID",
        help="Settings of this project only. Without it, your defaults for all projects.",
    )
    add_settings_options(config)
    for command in (ck, inv, config):
        command.add_argument("--json", action="store_true", help="Print results or errors as JSON.")
    for command in (ck, inv):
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
            "--apply", action="store_true",
            help="Save what the same command previews without it, and verify.",
        )
        if name == "setup":
            s.description = (
                "Set up one local project. Dry run by default. Settings options become this "
                "project's own settings. A preview saves none of them, so give them again with "
                "--apply."
            )
            add_settings_options(s)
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
        description="Record one exception for the Claude Code plugin, after the user asked for "
        "this model and confirmed it. It covers agent, model and effort, never a looser approval.",
    )
    permit.add_argument("project", help="Project ID on this host.")
    permit.add_argument("--agent", required=True, help="Agent of the session to start.")
    permit.add_argument("--model", required=True, help="Its exact model ID.")
    permit.add_argument("--effort", required=True, choices=settings.EFFORTS, help="Its effort.")
    permit.add_argument(
        "--reason",
        required=True,
        help="What the start is for, in a few words of your own. No quotes and no commands.",
    )
    reply = sub.add_parser(
        "answer",
        help="Note that the user put off the plugin's question about a project, or said no.",
        description="Later is quiet in this chat until something changes. Unmanaged is for a "
        "project that was never set up: it is left alone until you run setup for it.",
    )
    reply.add_argument("project", help="Project ID on this host.")
    reply.add_argument("answer", choices=("later", "unmanaged"), help="What the user said.")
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
    if args.action == "config" and args.project:
        if len(args.project) > 1:
            config.error("--project is given twice")
        args.project = args.project[0]
    everywhere = args.action == "config" and args.project is None
    if not everywhere and not (args.project and valid_project(args.project)):
        command.error("Provide a valid project ID.")
    if args.action == "config":
        return run_config(args, read_change(config, args))
    if args.action == "allow":
        for name in ("agent", "model"):
            if not re.fullmatch(settings.MODEL, getattr(args, name)):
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
    if args.action != "setup":
        return setup(args)
    args.change = read_change(command, args)
    status = setup(args)
    if args.change and args.changed and not args.apply:
        chat = " --align-idle" if args.align_idle else ""
        print_line(
            f"  To apply exactly this: orchalyst setup {args.project}{chat}",
            write_change(args.change), "--apply",
        )
    return status


def run_config(args, change: settings.Edit | None) -> int:
    """Show the settings, or save a change to them at once. No project is written."""
    pid = args.project
    previous = settings.load(core.ROOT)
    config = previous if change is None else settings.edit(previous, pid, change)
    old, new = (settings.as_dict(settings.resolve(c, pid)) for c in (previous, config))
    if config != previous:
        settings.save(core.ROOT, config, previous)
    if args.json:
        emit({**new, "project": pid})
        return 0
    print_line("orchalyst settings for", f"project {pid}" if pid else "all projects")
    if change is None:
        show_settings(new)
        if config["projects"] and not pid:
            print_line("  projects with their own settings:", ", ".join(sorted(config["projects"])))
        return 0
    lines = settings.changed_values(old, new)
    for line in lines:
        print_line("  " + line)
    if config == previous:
        print_line("  no settings changes")
    else:
        print_line("  saved" if lines else "  saved, with the same values")
    if not pid:
        name_own_settings(config, in_full(change, old, new))
    approvals = [
        role
        for role in ("worker", "orchestrator", "reviewer")
        if old[role]["approval"] != new[role]["approval"]
        or "approval" in change.roles.get(role, {})
    ]
    name_projects(config, pid, approvals)
    return 0


def show_settings(plain):
    rows = settings.overview(plain)
    width = max(len(value) for _, value, _ in rows)
    for label, value, origin in rows:
        print_line(f"  {label:12}  {value:{width}}  {origin}".rstrip())


def own_values(config, project):
    """The values a project sets itself, each under its name."""
    layer = config["projects"].get(project, {})
    values = {
        f"{role} {key}": layer[role][key]
        for role in settings.ALL_ROLES
        for key in settings.FIELDS
        if key in layer.get(role, {})
    }
    if "mode" in layer:
        plain = settings.as_dict(settings.resolve(config, project))
        values["workers"] = settings.overview(plain)[-1][1]
    return values


def in_full(change, old, new):
    """The change with the agent and model that came along with it in the defaults."""
    roles = {role: dict(fields) for role, fields in change.roles.items()}
    before, after = ([plain["worker"][key] for key in ("agent", "model")] for plain in (old, new))
    # Without --only or --prefer, the worker they chose is gone too. A reset drops any by itself.
    if change.by_task and before != after and not {"all", "worker"} & set(change.reset):
        roles.setdefault("worker", {}).setdefault("agent", after[0])
    for role, fields in roles.items():
        if "agent" in fields:
            fields["model"] = new[role]["model"]
    return replace(change, roles=roles)


def name_own_settings(config, change):
    """Name each project that a change to the defaults does not reach, as it has its own values."""
    for project in sorted(config["projects"]):
        own = own_values(config, project)
        after = own_values(settings.edit(config, project, change), project)
        kept = [f"{name} {value}" for name, value in own.items() if after.get(name) != value]
        if kept:
            print_line(f"  {project} keeps its own settings:", "; ".join(kept))
            print_command("To do the same there", project, change)


def print_command(label, project, change):
    """Print the command for one project. An ID that needs quoting gets none."""
    if valid_project(project):
        print_line(f"    {label}: orchalyst config --project {project}", write_change(change))


def name_projects(config, pid, approvals):
    """Name the enrolled projects that do not follow the settings yet, or cannot be checked.

    `approvals` holds the roles whose approval was just set. The save stands either way.
    """
    try:
        h = core.Host()
        listed = [row["id"] for row in h.get("project", "ls", "--json")["projects"] or []]
        models, notes = h.catalog()
    except FAILURES as exc:
        print_line("  projects not checked:", reason(exc))
        return
    why = not_offered(models, notes, settings.resolve(config, pid))
    unchecked = {why: []} if why else {}
    for project in [pid] if pid else listed:
        try:
            if project not in listed:
                raise Issue("not registered on this host")
            p = h.project(project)
            if pid or core.rule_parts(p["config"].get("orchestratorRules", ""))[1]:
                compare_project(p, settings.resolve(config, project), models, notes, approvals)
        except FAILURES as exc:
            unchecked.setdefault(reason(exc), []).append(project)
    for why, projects in unchecked.items():
        names = ", ".join(map(str, projects))
        print_line(f"  {names} not checked:" if projects else "  note:", why)


def compare_project(p, s, models, notes, approvals):
    """Say where a project does not get an approval just set, and whether setup would change it."""
    pid = p["id"]
    several = len(p["config"].get("reviewers") or []) > 1
    if several and "reviewer" in approvals:
        approvals = [role for role in approvals if role != "reviewer"]
        print_line(f"  {pid} has more than one reviewer, and setup leaves that list alone")
    # A worker without an approval of its own follows its orchestrator, which setup may change.
    goals = {role: getattr(s, role) for role in settings.ALL_ROLES}
    on_bypass = [
        role
        for role in approvals
        if goals[role].approval == "keep"
        and core.approval(p["config"], role) == core.BYPASS
        and core.approval_in_effect(p["config"], role, goals)[0] == core.BYPASS
    ]
    if on_bypass:
        print_line(
            f"  {pid} stays on bypass-permissions for the {' and '.join(on_bypass)}, "
            "since keep leaves it alone"
        )
        default = settings.Edit(roles={role: {"approval": "default"} for role in on_bypass})
        print_command("To change it", pid, default)
    why = not_offered(models, notes, s, core.ROLES if several else settings.ALL_ROLES)
    if why:
        raise Issue(why)
    mode, _ = core.source_rules(p)
    if core.proposed(p, models, mode, s) != p["config"]:
        print_line(f"  {pid} does not match yet. Run: orchalyst setup {pid}")


def not_offered(models, notes, s, roles=settings.ALL_ROLES):
    """Which of these roles this host cannot run, and why. Empty if it can run them all."""
    offered = core.targets(models, s)
    reasons = []
    for role in roles:
        if role not in offered:
            # A catalog that could not be read says nothing about what its agent offers.
            agent = getattr(s, role).agent
            failed = [note for note in notes if note.startswith(agent + ": ")]
            reasons += failed or [core.unavailable(s, role)]
    return "; ".join(dict.fromkeys(reasons))


def reason(exc):
    return str(exc) if isinstance(exc, Issue) else type(exc).__name__
