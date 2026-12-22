"""Navigation and preview flow, independent of the terminal renderer."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from .. import core, settings


DATA_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError)
REVIEW_LABELS = {
    "autoReview": "Auto review PRs",
    "workersRequestReview": "Workers request a built-in review",
}
RULE_LABELS = {
    "orchestratorRules updated": "Orchestrator instructions: managed block updated",
    "agentRules updated": "Worker instructions: managed block updated",
}
# How the engine's explanation of a change to bypass-permissions starts.
BYPASS_NOTE = "note: Bypass permissions "
# Engine result lines after an apply, shown in its own words. Exit 1 can mean the
# settings were saved with the chat left alone, or withheld until a pending switch lands.
RESULT_LABELS = {"verified complete project config": "Project settings saved and verified."}
RESULT_PREFIXES = (
    "settings ",
    "Project settings ",
    "Chat switch pending",
    "no settings changes",
    "no changes to the project",
)
# Engine outcomes after which the project settings were not written.
NOT_SAVED = ("settings unchanged", "settings not saved", "Project settings not saved")
# A dismissed preview may still be running. Serialize stdout captures.
SETUP_OUTPUT = Lock()


class SetupFailure(Exception):
    """A setup or restore that stopped, with the lines the engine printed before that."""

    def __init__(self, cause: Exception, output: str):
        super().__init__(str(cause))
        self.cause = cause
        self.printed = [line.strip() for line in output.splitlines()]


@dataclass
class Entry:
    title: str
    hint: str
    action: str
    value: Any = None


@dataclass
class Page:
    title: str
    lines: list[tuple[str, str]] = field(default_factory=list)
    items: list[Entry] = field(default_factory=list)
    index: int = 0
    offset: int = -1
    can_open: bool = True
    name: str = ""
    source: Entry | None = None
    visible_rows: int = 1
    item_list: bool = False
    reviewed_rows: set[int] | None = None
    review_offset: int | None = None

    def line(self, text: str, style: str = ""):
        self.lines.append((text, style))

    def item(self, title: str, hint: str, action: str, value=None):
        self.items.append(Entry(title, hint, action, value))


def home() -> Page:
    page = Page("Home", name="home", item_list=True)
    page.item("Projects", "Check settings and active sessions", "projects")
    page.item("Model routing", "Available models and effort by task", "models")
    page.item("PR reviews", "Triggers, verdict delivery and activity", "reviews")
    page.item("Set up or update", "Preview a local project policy", "setup")
    page.item("Restore a backup", "Compare saved settings before restoring", "restore")
    page.item("Help", "Commands and keyboard shortcuts", "help")
    page.item("Quit", "Return to the shell", "quit")
    return page


def local_projects(action):
    page = Page("Choose a local project", item_list=True)
    rows = core.Host().get("project", "ls", "--json")["projects"] or []
    for p in rows:
        page.item(
            p["id"],
            p.get("kind", ""),
            "backups" if action == "restore" else "preview",
            (p["id"], None),
        )
    if not rows:
        page.line(
            "No registered projects here. Run this on the host that owns the project.", "warn"
        )
    return page


def backup_date(path: Path):
    tag = path.stem.rsplit("-", 1)[-1]
    stamp_format = "%Y%m%dT%H%M%SZ" if len(tag) == 16 else "%Y%m%dT%H%M%S%fZ"
    try:
        saved = datetime.strptime(tag, stamp_format).replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            saved = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            return "Unknown backup date"
    return saved.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def backups(pid):
    page = Page("Backups  /  " + pid, item_list=True)
    files = (path for directory in core.backup_dirs() for path in directory.glob("*.json"))
    for path in sorted(files, key=lambda p: p.name, reverse=True):
        if not path.is_symlink() and path.is_file() and path.name.rsplit("-", 1)[0] == pid:
            previous = path.parent.parent == core.LEGACY_ROOT
            hint = ("Earlier backup: " if previous else "") + path.name
            page.item(backup_date(path), hint, "preview", (pid, str(path)))
    if not page.items:
        page.line("No backups found for this project.", "warn")
    return page


def project_list(reviews=False):
    page = Page("PR reviews" if reviews else "Projects", item_list=True)
    rows = core.inventory_rows(argparse.Namespace(ssh=[], local=False, reviews=reviews))
    for row in rows:
        label = row["host"]
        host_warnings(page, row["warnings"], prefix=f"{label}  ")
        for p in row["projects"]:
            info = (
                f"{p['active_workers']} workers" if not reviews else f"{len(p['reviews'])} reviews"
            )
            state = f"{len(p['issues'])} flags" if p["issues"] else "OK"
            page.item(p["project"], f"{label} / {info} / {state}", "detail", (label, p, reviews))
    if not page.items and not any(row["warnings"] for row in rows):
        page.line("No registered projects found.", "muted")
    return page


def detail(label, p, reviews):
    page = Page(label + "  /  " + p["project"])
    if reviews:
        page.line("LATEST NATIVE RUN PER PR", "accent")
        page.line("Covers non-terminated workers. External bots are separate.", "muted")
        for run in p["reviews"]:
            page.line(
                f"#{run['pr']}  {run['worker']}    {run['source']} / {run['status']}",
                "warn" if run["pending"] else "strong",
            )
            page.line(
                "GitHub review ID recorded"
                if run["hasReviewId"]
                else "No GitHub review ID recorded",
                "muted",
            )
        if not p["reviews"]:
            page.line("No native review runs found.")
        page.line(
            "Private worker verdicts go to the project's orchestrator. A native review may post publicly.",
            "warn",
        )
    else:
        page.line("PROJECT DEFAULTS   /   " + p["profile"].upper(), "accent")
        for role, fields in p["defaults"].items():
            page.line(f"{role.title():14} {core.describe(fields)}")
        page.line("ORCHALYST SETTINGS", "accent")
        if label in ("local", "windows"):
            settings_lines(page, p["settings"])
        else:
            page.line("This host keeps its own settings. Run orchalyst there to see them.", "muted")
        page.line("ACTIVE COORDINATORS", "accent")
        for chat in p["sessions"]:
            page.line(f"{chat['id']}  {chat['status']}  {core.describe(chat['selection'])}")
        if not p["sessions"]:
            page.line("No active coordinator.", "muted")
        for note in p["notes"]:
            page.line(note, "muted")
    for problem in p["issues"]:
        page.line("! " + problem, "warn")
    if not p["issues"]:
        page.line("No project policy flags.", "good")
    return page


def settings_lines(page, plain):
    """Show each role's settings, and under a role what the owner changed and where."""
    for label, values, origin in settings.overview(plain):
        page.line(f"{label.title():14} {values}")
        if origin:
            page.line(f"{'':14} {origin}", "muted")


def model_page():
    page = Page("Model routing")
    s = settings.resolve(settings.load(core.ROOT))
    models, missing = core.Host().catalog()
    warnings, unused = core.gaps(models, missing, core.usable(s, "adaptive"))
    host_warnings(page, warnings)
    page.line("SETTINGS FOR ALL PROJECTS", "accent")
    plain = settings.as_dict(s)
    current = core.targets(models, s)
    for role, target in current.items():
        plain[role]["model"] = target.model
    settings_lines(page, plain)
    for role in settings.ALL_ROLES:
        if role not in current:
            page.line(core.unavailable(s, role) + ".", "warn")
    choices = {tier: core.routes(models, tier, s) for tier in core.FAMILIES}
    if s.mode == "only":
        choices = {"every task": choices["complex"]}
    for label, options in choices.items():
        page.line(label.upper(), "accent")
        for _, mid, levels in options:
            page.line(f"{mid}   {' / '.join(levels)}")
        if not options:
            page.line("No verified model available. Ask before delegating.", "warn")
    for note in unused:
        page.line(note, "muted")
    page.line(
        "A project's own settings and restrictions come first. Specialists require an explicit request.",
        "muted",
    )
    return page


def error_remedy(message):
    if "Orchestrator CLI not found" in message:
        return "Install Orchestrator or add the directory containing ao to PATH."
    if ": not running (exit " in message:
        return "Start Orchestrator on this host, then retry."
    if message.startswith(
        ("Backup file is unreadable or incomplete", "Choose a backup from this host.")
    ):
        return "Choose a readable backup from Restore a backup on this host."
    return ""


def host_warnings(page, messages, *, prefix=""):
    for message in messages:
        page.line(prefix + message, "warn")
    for remedy in dict.fromkeys(map(error_remedy, messages)):
        if remedy:
            page.line(remedy, "muted")


def error_page(exc, item):
    page = Page("Unable to complete")
    printed = []
    if isinstance(exc, SetupFailure):
        printed = exc.printed
        exc = exc.cause
    message = (
        str(exc)
        if isinstance(exc, core.Issue)
        else type(exc).__name__ + " — operation not verified"
    )
    if item.action in ("preview", "toggle") and item.value[1]:
        if isinstance(exc, (OSError, UnicodeError, json.JSONDecodeError)):
            message = "Backup file is unreadable or incomplete"
    page.line(message, "warn")
    remedy = error_remedy(message)
    if remedy:
        page.line(remedy, "muted")
    for line in printed:
        if line.startswith("note: ") and not planned_setting(line):
            page.line(line.removeprefix("note: "), "warn")
    if item.action == "apply":
        backup = next((line for line in printed if line.startswith("backup ")), "")
        if backup:
            page.line("Backup written: " + backup.removeprefix("backup "), "warn")
        else:
            page.line(
                "If a backup was written, find it under Restore a backup or in ~/.orchalyst/backups.",
                "muted",
            )
        page.line("Check current settings before retrying or restoring.", "muted")
    page.item("Back", "Return to the previous screen", "back")
    return page


def setup_output(args, buf, *, on_start=None):
    with SETUP_OUTPUT:
        if on_start is not None:
            on_start()
        try:
            with contextlib.redirect_stdout(buf):
                return core.setup(args)
        except (core.Issue, *DATA_ERRORS) as exc:
            raise SetupFailure(exc, buf.getvalue()) from exc


def change_line(line: str) -> tuple[str, str]:
    key, _, value = line.partition(" = ")
    if key in REVIEW_LABELS and value in ("True", "False"):
        if value == "True":
            return f"WARNING: {REVIEW_LABELS[key]}: on", "warn"
        return f"{REVIEW_LABELS[key]}: off", ""
    before, _, after = line.partition(" approval ")[2].partition(" -> ")
    # Where a mode comes from can follow it, as in "auto (project-wide)".
    if after.partition(" ")[0] == core.BYPASS != before.partition(" ")[0]:
        return "WARNING: " + line, "warn"
    if line.startswith(BYPASS_NOTE):
        return line.removeprefix("note: "), "warn"
    if line.startswith("idle chat "):
        return "Switch " + line, "warn"
    return RULE_LABELS.get(line, line), ""


def planned_setting(line: str) -> bool:
    """Match the engine's planned rows: role settings, managed keys, the record, the Bypass note."""
    if line.startswith((BYPASS_NOTE, "applied record ")):
        return True
    head, _, rest = line.partition(" ")
    if head in settings.ALL_ROLES:
        return " -> " in rest
    return head in core.MANAGED and (rest == "updated" or rest.startswith("= "))


def receipt_line(pid: str, line: str, incomplete: bool) -> tuple[str, str] | None:
    """Show an applied line in UI terms, keeping the engine's own result wording."""
    if line.startswith(pid + " ") and line.endswith(" APPLY"):
        return None
    if line.startswith("backup "):
        return "Backup written: " + line.removeprefix("backup "), "muted"
    note = line.startswith("note: ")
    line = line.removeprefix("note: ")
    if line.startswith("deferred "):
        sid, _, reason = line.removeprefix("deferred ").partition(" ")
        return f"Chat {sid} not switched: {reason}", "warn"
    if line in RESULT_LABELS or line.startswith(RESULT_PREFIXES):
        text = RESULT_LABELS.get(line, line[:1].upper() + line[1:])
        return text, "warn" if incomplete else ""
    if note:
        return line, "warn"
    return change_line(line)


def preview(pid, backup=None, align=False):
    args = argparse.Namespace(
        project=pid,
        action="restore" if backup else "setup",
        backup=backup,
        align_idle=align,
        apply=False,
    )
    buf = io.StringIO()
    setup_output(args, buf)
    page = Page("Preview  /  " + pid)
    change_lines = []
    if backup:
        change_lines.append(("Restore from backup: " + backup_date(Path(backup)), "strong"))
        page.lines.extend(change_lines)
    header = pid + " "
    operation = False
    for line in buf.getvalue().splitlines():
        line = line.strip()
        if line.startswith(header) and line.endswith(" DRY RUN"):
            page.line("Policy profile: " + line[len(header):-len(" DRY RUN")], "muted")
            operation = True
            continue
        display_line = change_line(line)
        page.lines.append(display_line)
        if operation:
            change_lines.append(display_line)
    if not backup:
        page.line(
            "Setup adds private review rules, disables both native review triggers and sets role defaults.",
            "muted",
        )
    page.item("Go back", "Leave settings unchanged", "back")
    page.item(
        "Align idle chat: " + ("on" if align else "off"),
        "Toggle and refresh preview",
        "toggle",
        (pid, backup, not align),
    )
    if args.changed:
        page.item(
            "Continue to confirmation", "Review before applying", "confirm", (args, change_lines)
        )
    return page


def confirm(args, change_lines):
    page = Page("Confirm  /  " + args.project, reviewed_rows=set(), review_offset=0)
    question = "Save these changes on this host?"
    # The engine backs up only a project it changes, and its preview says when it changes none.
    if ("no changes to the project", "") not in change_lines:
        question += " A private backup will be created."
    page.line(question, "warn")
    page.lines.extend(change_lines)
    page.item("Cancel", "Return to preview", "back")
    page.item("Apply " + args.action, "Write local settings", "apply", args)
    return page


def apply(args, *, on_start=None):
    buf = io.StringIO()
    operation = argparse.Namespace(**{**vars(args), "apply": True})
    result = setup_output(operation, buf, on_start=on_start)
    status = "Saved" if result == 0 else "Incomplete"
    page = Page(status + "  /  " + args.project)
    lines = [line.strip() for line in buf.getvalue().splitlines() if line.strip()]
    # The engine prints its plan before writing. Show planned settings as applied only
    # when the outcome did not withhold them, and the planned switch only as it ended.
    withheld = result != 0 and any(line.startswith(NOT_SAVED) for line in lines)
    switched = any(line.startswith("verified idle chat ") for line in lines)
    pending = any(line.removeprefix("note: ").startswith("Chat switch pending") for line in lines)
    deferred = omitted = False
    for line in lines:
        if withheld and planned_setting(line):
            if not omitted:
                page.line("Proposed changes not applied. Project settings are unchanged.", "warn")
            omitted = True
            continue
        if line.startswith("idle chat ") and not switched:
            if pending:
                page.line("Switch pending: " + line, "warn")
            continue
        shown = receipt_line(args.project, line, result != 0)
        if shown is not None:
            page.lines.append(shown)
            deferred = deferred or line.startswith("deferred ")
    if result != 0 and deferred:
        page.line("Apply again once the chat is idle on the target agent, or switch it yourself.", "muted")
    if not withheld:
        page.line("Existing conversations may need an idle refresh for new rules.", "muted")
    page.item("Return home", "Check projects to verify", "home")
    return page


def help_page():
    page = Page("Help")
    for cmd, info in [
        ("orchalyst inventory", "Check this host and, on Windows, running WSL hosts."),
        (
            "orchalyst check PROJECT --reviews",
            "Inspect one project and its latest native PR runs.",
        ),
        (
            "orchalyst config",
            "Show or change what each role runs. Add --project ID for one project.",
        ),
        ("orchalyst setup PROJECT", "Preview enrollment. Add --apply to write."),
        ("orchalyst restore PROJECT BACKUP", "Preview a rollback. Use a backup from this host."),
        ("orchalyst --help", "List commands. Each accepts --help."),
    ]:
        page.line(cmd, "accent")
        page.line(info)
    page.line(
        "Use ↑/↓ or j/k to move. PgUp/PgDn move by a page in lists and scroll text.",
        "muted",
    )
    page.line(
        "Enter opens the selection. Esc or Backspace goes back. Esc cancels a pending read.",
        "muted",
    )
    page.line(
        "Ctrl+R refreshes lists, model routing and previews. Press q to quit.",
        "muted",
    )
    return page


def open_page(item: Entry, *, on_apply_start=None):
    a, v = item.action, item.value
    if a == "projects":
        return project_list()
    if a == "reviews":
        return project_list(True)
    if a == "models":
        return model_page()
    if a == "detail":
        return detail(*v)
    if a in ("setup", "restore"):
        return local_projects(a)
    if a == "backups":
        return backups(v[0])
    if a in ("preview", "toggle"):
        return preview(*v)
    if a == "confirm":
        return confirm(*v)
    if a == "apply":
        return apply(v, on_start=on_apply_start)
    if a == "help":
        return help_page()
    raise ValueError("Unknown screen")


def host_label():
    if os.environ.get("WSL_DISTRO_NAME"):
        return os.environ["WSL_DISTRO_NAME"]
    # platform.node() starts "cmd /c ver" on Windows before Python 3.12.
    try:
        return socket.gethostname() or "Local"
    except OSError:
        return "Local"
