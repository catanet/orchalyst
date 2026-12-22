"""Answer the hooks of the Claude Code plugin, in the sessions Orchestrator started.

`start` runs before a tool call. It refuses one that would start, switch or fork a session
that the project's settings do not allow, or that would start Orchestrator's built-in reviewer.
Only what setup last applied is in force, never the current config, so a project that was not
set up is never refused anything.

`turn` runs on each new turn. It tells an orchestrator what it does not know yet, and says
nothing twice in one conversation.

Both keep their notes in the state folder: `chat-HASH.json` holds what a conversation was told,
`later-HASH.json` and `unmanaged-HASH.json` an answer of the user, and `allow-ID.json` one
exception, called `used-ID.json` once a start has used it.
"""

import json
import math
import os
import sys
import time
from collections.abc import Iterator

from . import core, settings
from .files import Issue, read_private, remove_private, replace_private
from .judge import Verdict, judge
from .settings import Role
from .starts import Start, read_command, read_tool
from .text import print_line

# Seconds to answer in. Claude Code runs the call when its hook takes too long, so these stay
# below the timeouts in hooks/hooks.json.
START_LIMIT = 30
TURN_LIMIT = 10
TEXT_LIMIT = 10_000  # characters Claude Code takes from a hook
EXCEPTION_LIFE = 3600
KEEP_NOTES = 30 * 86400
WAY_OUT = (
    "If this keeps happening, the user can turn the plugin off with "
    "`claude plugin disable orchalyst@orchalyst`, then restart the chat or start a new one."
)
ASK = "Load the orchalyst:settings skill to ask the user, once. Other work can go on meanwhile."
SEPARATELY = (
    "orchalyst cannot tell which settings apply to this {}: the same command changes what may run "
    "in {}. Run the change and the start as two separate commands."
)
PASS_ON = (
    'Pass this on to your parent: "orchalyst says: {} I only relay, so please ask the user, once."'
)


class Host(core.Host):
    """Orchestrator on this machine. All its answers together may take only so long."""

    def __init__(self, limit):
        super().__init__()
        self.until = time.monotonic() + limit

    def cli(self, *args, body=None):
        left = max(math.ceil(self.until - time.monotonic()), 0)
        data = None if body is None else json.dumps(body)
        return core.run([self.bin, *args], data, timeout=left, what=" ".join(args[:2]))


def run_hook(event: str) -> int:
    """Answer one event from standard input. Any exit code but 0 would be an error."""
    try:
        data = json.load(sys.stdin.buffer)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = {}
    if event == "start":
        text = start(data)
        answer = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": text,
        }
    else:
        text = turn(data)
        name = data.get("hook_event_name", "UserPromptSubmit")
        answer = {"hookEventName": name, "additionalContext": text}
    if text:
        core.emit({"hookSpecificOutput": answer})
    return 0


def this_chat() -> tuple[str, str]:
    """The session and the project of the chat this runs in. Empty outside Orchestrator."""
    return os.environ.get("AO_SESSION_ID", ""), os.environ.get("AO_PROJECT_ID", "")


def why(exc: Exception) -> str:
    return str(exc).rstrip(".") if isinstance(exc, Issue) else type(exc).__name__


def named(item: dict) -> str:
    """The agent, model and effort of a role, an exception or a session."""
    agent = item.get("agent") or item.get("harness")
    return " / ".join(x or "unset" for x in (agent, item.get("model"), item.get("effort")))


# Before a tool call


def start(data: dict) -> str:
    """Say why a tool call may not run. Empty when it may."""
    sid, here = this_chat()
    if not sid or not here:
        return ""
    try:
        reasons = refusals(read_starts(data), sid, here)
        return "\n".join(dict.fromkeys(reasons))[:TEXT_LIMIT]
    except Exception as exc:  # A bug must not let a start through.
        return unverified(here, exc)


def read_starts(data: dict) -> list[Start]:
    name, given = data["tool_name"], data["tool_input"]
    if name in ("Bash", "Monitor"):
        return read_command(given.get("command") or "")
    return read_tool(name, given)


def refusals(items: list[Start], sid: str, here: str) -> list[str]:
    """Judge the starts of one call. Its exceptions count as used only if all of it may run."""
    # Another machine has its own settings, so a start there is not checked. One that is not
    # written out could be this machine.
    items = [item for item in items if not item.host or "host" in item.unreadable]
    starts = [item for item in items if item.kind != "config"]
    if not starts:
        return []
    h, available, used, reasons = Host(START_LIMIT), exceptions("allow"), [], []
    for item in starts:
        verdict = check(h, item, sid, here, available, items)
        reasons.append(verdict.reason)
        # Each exception is for one start, also within one call.
        used += [e for e in available if e["id"] == verdict.exception]
        available = [e for e in available if e not in used]
    if not any(reasons):
        reasons = [spend(e) for e in used]
    return [reason for reason in reasons if reason]


def check(
    h, item: Start, sid: str, here: str, available: list[dict], items: list[Start]
) -> Verdict:
    """Judge one start by the settings in force where it belongs. Without any, it is allowed."""
    verdict, pid = Verdict(True), here
    try:
        for pid, session in places(h, item, sid, here):
            p = h.project(pid) if recorded(pid) else None
            applied = in_force(p) if p else None
            if not p or not applied:
                continue
            # A start is judged before its command runs, so by what holds before a change in it. No
            # change helps a review, nor a start that cannot be read.
            depends = item.kind != "review" and "command" not in item.unreadable
            if depends and any(changes(x, pid, here) for x in items):
                return Verdict(False, SEPARATELY.format(item.kind, pid))
            verdict = judge(item, applied, defaults(p), session, available)
            if not verdict.ok:
                break
    except Exception as exc:
        reason = unverified(pid, exc)
        return Verdict(not reason, reason)
    return verdict


def changes(item: Start, pid: str, here: str) -> bool:
    """Whether a command could change what may run in this project."""
    hidden = {"command", "project"}.intersection(item.unreadable)
    return item.kind == "config" and (bool(hidden) or (item.project or here) == pid)


def unverified(pid: str, exc: Exception) -> str:
    """Refuse what could not be checked, but only where settings may be in force."""
    if not recorded(pid):
        return ""
    return f"orchalyst could not check this start: {why(exc)}. {WAY_OUT}"


def places(h, item: Start, sid: str, here: str) -> Iterator[tuple[str, dict | None]]:
    """Each project whose settings decide on a start, with the session it acts on.

    One that hides where it belongs may belong to this project or to any that it names.
    """
    home = "session" if item.kind in ("switch", "fork", "subagent", "review") else "project"
    if {"command", "host", home}.intersection(item.unreadable):
        yield here, None
        if item.project:
            yield item.project, None
        if item.session:
            yield owner(h, item.session)
    elif item.kind in ("switch", "fork") or (item.kind in ("subagent", "review") and item.session):
        yield owner(h, item.session or sid)
    elif not item.standalone:
        yield item.project or here, None


def owner(h, sid: str) -> tuple[str, dict]:
    """The project of a session, and the session itself. It can be outside any project."""
    session = h.call("session.get", sessionId=sid)["session"]
    return session.get("projectId", ""), session


def recorded(pid: str) -> bool:
    """Whether setup left a record for this project, even one that cannot be read."""
    return os.path.lexists(settings.applied_file(core.ROOT, pid))


def in_force(p: dict) -> dict | None:
    """The settings last applied to a project. None if there are none."""
    applied = settings.load_applied(core.ROOT, p["id"])
    if applied is None or applied["rootHash"] != core.digest(p.get("path")):
        return None  # A record for another folder says nothing about this one.
    return applied


def defaults(p: dict) -> dict[str, Role]:
    """What a project saves for the roles a start can leave out."""
    c = p["config"]
    return {role: Role(*core.saved(c, role), core.approval(c, role)) for role in core.ROLES}


# One-time exceptions


def allow(args) -> int:
    """Record the user's yes to one start that the settings in force do not allow."""
    if settings.load_applied(core.ROOT, args.project) is None:
        raise Issue(f"No settings are in force for {args.project}, so it needs no exception.")
    item = {
        "version": 1,
        "project": args.project,
        "agent": args.agent,
        "model": args.model,
        "effort": args.effort,
        "reason": args.reason[:200],
        "session": this_chat()[0],
        "expires": time.time() + EXCEPTION_LIFE,
    }
    replace_private(core.ROOT / f"allow-{os.urandom(8).hex()}.json", item)
    print_line(f"{args.project}: one start of {named(item)} is allowed until {until(item)}.")
    return 0


def until(item: dict) -> str:
    return time.strftime("%H:%M", time.localtime(item["expires"]))


def exceptions(kind: str) -> list[dict]:
    """The one-time exceptions on file, open ones ("allow") or used ones ("used")."""
    found = []
    for file in sorted(core.ROOT.glob(kind + "-*.json")):
        try:
            item = read_private(file) or {}
        except Issue:
            continue  # What cannot be read allows nothing.
        texts = ("project", "agent", "model", "effort", "reason", "session")
        if all(isinstance(item.get(key), str) for key in texts) and isinstance(
            item.get("expires"), (int, float)
        ):
            name = file.stem.partition("-")[2]
            found.append({**item, "id": name, "used": kind == "used"})
    return found


def spend(item: dict) -> str:
    """Mark an exception used, just before its start runs. Say why if that is not possible."""
    file = core.ROOT / f"allow-{item['id']}.json"
    try:
        # Only one of several starts at once can rename it.
        file.rename(file.with_name(f"used-{item['id']}.json"))
    except OSError:
        return unverified(item["project"], Issue("its one-time exception was just used"))
    return ""


# On each turn


class Chat:
    """One conversation and the notes about it, so that nothing is said twice.

    An Orchestrator session can hold several: clearing the chat begins a new one, and other
    plugins run short ones of their own in the background.
    """

    def __init__(self, sid: str, conversation: str):
        self.file = core.ROOT / f"chat-{core.digest([sid, conversation])}.json"
        try:
            notes = read_private(self.file)
        except Issue:
            notes = None  # Replaced when the notes are saved.
        self.new = notes is None
        self.notes = {
            "version": 1,
            "kind": "",
            "settings": "",
            "told": [],
            "asked": None,
            "problem": "",
            **(notes or {}),
        }
        self.said: list[str] = []

    def save(self):
        replace_private(self.file, self.notes)
        if self.new:
            forget()


def forget():
    """Remove what chats that ended long ago left behind."""
    for kind in ("chat", "later", "allow", "used"):
        for file in core.ROOT.glob(kind + "-*.json"):
            try:
                if file.lstat().st_mtime < time.time() - KEEP_NOTES:
                    file.unlink()
            except OSError:
                pass  # Another chat removed it first.


def turn(data: dict) -> str:
    """Say what an orchestrator does not know yet. Empty when there is nothing."""
    sid, pid = this_chat()
    if not sid or not pid:
        return ""
    chat, problem = Chat(sid, str(data.get("session_id"))), ""
    if chat.notes["kind"] not in ("", "orchestrator"):
        return ""
    try:
        brief(chat, sid, pid, compacted=data.get("source") == "compact")
    except Exception as exc:  # A bug must not hold up a turn.
        problem = f"orchalyst could not check {pid} for this turn: {why(exc)}."
        if problem != chat.notes["problem"]:
            chat.said.append(problem)
    chat.notes["problem"] = problem
    try:
        chat.save()
    except Exception as exc:
        # Without its notes a chat would be told everything again on every turn.
        return f"orchalyst could not check {pid} for this turn: {why(exc)}."
    return "\n\n".join(chat.said)[:TEXT_LIMIT]


def brief(chat: Chat, sid: str, pid: str, compacted: bool):
    """Collect what is new to this chat, if an orchestrator runs it."""
    h = Host(TURN_LIMIT)
    sessions = h.sessions(pid)
    me = next((s for s in sessions if s["id"] == sid), None)
    if me is None:
        return
    chat.notes["kind"] = me["role"]
    if me["role"] != "orchestrator":
        return
    p = h.project(pid)
    applied, unmanaged = in_force(p), unmanaged_file(pid)
    if applied is None:
        if read_private(unmanaged) is None:
            text = f"{pid} has no orchalyst settings in force, so its starts are not checked."
            tell_question(chat, sid, today(h, p), "new", text)
        return
    remove_private(unmanaged)  # Setup ended it.
    state = core.digest(applied)
    if compacted or chat.notes["settings"] != state:
        chat.said.append(settings_text(applied))
        chat.notes["settings"] = state
    used, told = exceptions("used"), chat.notes["told"]

    def runs(session):
        """Judge what a session runs, as a switch that changes nothing."""
        item = Start("switch", session=session["id"])
        # A used exception explains one session, the one it started. Any other is a misfit.
        left = [{**e, "used": f"explained {e['id']}" in told, "expires": math.inf} for e in used]
        verdict = judge(item, applied, defaults(p), session, left)
        if verdict.exception:
            told.append(f"explained {verdict.exception}")
        return verdict

    # An agent that exited keeps its session. It is told about once someone resumes it.
    running = [s for s in sessions if s["role"] == "worker" and s.get("status") != "exited"]
    tell_workers(chat, running, runs)
    tell_exceptions(chat, sid, pid)
    now, mine = today(h, p), runs(me)
    if not same(applied, now):
        text = f"The orchalyst settings for {pid} changed since setup last applied them: "
        text += f"{difference(applied, now)}. "
        text += "The earlier ones stay in force until the user agrees."
        tell_question(chat, sid, now, "changed", text)
    elif not mine.ok or mine.exception:
        text = f"This chat ({sid}) runs {named(me)}, but the orchalyst settings for {pid} say "
        text += named(applied["targets"]["orchestrator"]) + "."
        tell_question(chat, sid, now, "chat " + named(me), "" if mine.ok else text)


def settings_text(applied: dict) -> str:
    """The settings in force, in one short paragraph."""
    roles, profile = applied["targets"], applied["profile"]
    worker, reviewer = named(roles["worker"]), roles.get("reviewer")
    text = f"The orchalyst settings for {applied['project']}: this orchestrator should run "
    text += named(roles["orchestrator"]) + ". "
    if profile == "relay":
        text += "This project only relays, so its parent starts the workers. "
        text += "A start in any project is checked against the settings of that project. "
    elif profile == "inherit":
        text += "Workers run on the saved default of the project. Leave out --agent, --model, "
        text += "--effort and --permission. Any other start is refused. "
    else:
        allowed = {worker}
        if applied["settings"]["mode"] == "only":
            text += f"Every worker runs {worker}, whatever the task. "
        else:
            text += "Workers are chosen by task. "
            for tier, options in applied["choices"].items():
                each = []
                for agent, model, efforts in options:
                    each.append(f"{agent} {model} ({', '.join(efforts)})")
                    allowed.update(f"{agent} / {model} / {effort}" for effort in efforts)
                text += f"{tier}: {' or '.join(each) or 'no model'}. "
            text += f"A worker that names nothing gets the default, {worker}. "
        # A project with several reviewers can have no reviewer setting in force.
        if reviewer and named(reviewer) not in allowed:
            text += f'A worker whose name starts with "Review:" may also run {named(reviewer)}. '
        text += "Any other start is refused. "
    return text + (
        "These settings take precedence over CLAUDE.md, AGENTS.md and other project files on "
        "agent, model, effort and approval."
    )


def tell_workers(chat: Chat, workers: list[dict], runs):
    """Name each running worker that fits nothing allowed, whoever started it."""
    told, misfits = chat.notes["told"], []
    for worker in workers:
        key = "worker " + worker["id"]
        verdict = None if key in told else runs(worker)
        if not verdict or (verdict.ok and not verdict.exception):
            continue
        told.append(key)
        if not verdict.ok:
            misfits.append(f"{worker['id']} ({named(worker)})")
    if misfits:
        rest = f" and {len(misfits) - 10} more" if len(misfits) > 10 else ""
        chat.said.append(
            f"Running workers that do not match these settings: {', '.join(misfits[:10])}{rest}. "
            "They keep running."
        )


def tell_exceptions(chat: Chat, sid: str, pid: str):
    """Report the exceptions for this project, and those this chat recorded for another one."""
    told = chat.notes["told"]
    for item in exceptions("allow") + exceptions("used"):
        if pid != item["project"] and sid != item["session"]:
            continue
        kind = "used" if item["used"] else "allow"
        key = f"{kind} {item['id']}"
        if key not in told:
            told.append(key)
            state = "was used" if item["used"] else f"is allowed until {until(item)}"
            chat.said.append(
                f"One-time exception for {item['project']}: one start of {named(item)} {state}. "
                f'Reason: "{item["reason"]}". If the user did not ask for it, report it.'
            )
        elif item["used"] or item["expires"] < time.time():
            # Only on a later turn, so a background conversation cannot hide it from this one.
            remove_private(core.ROOT / f"{kind}-{item['id']}.json")


# Asking the user


def tell_question(chat: Chat, sid: str, now: dict, reason: str, text: str):
    """Say that the user has something to decide: once, and not after they said later."""
    asked, later = chat.notes["asked"], read_private(later_file(sid))
    if later and same(later, now):
        return
    if asked and asked["reason"] == reason and same(asked, now):
        return
    chat.notes["asked"] = {**now, "reason": reason}
    if text and now["profile"] == "relay":
        chat.said.append(PASS_ON.format(text))  # The user may not read the chat of a relay.
    elif text:
        chat.said.append(f"{text} {ASK}")


def today(h, p: dict) -> dict:
    """The record setup would leave now, and the agents whose models could not be read."""
    s = settings.resolve(settings.load(core.ROOT), p["id"])
    models, notes = h.catalog()
    failed = {note.partition(":")[0] for note in notes}
    unread = sorted(failed.intersection(settings.MAIN_FAMILY))
    return {**core.applied_record(p, s, models, core.source_rules(p)[0]), "unread": unread}


def same(one: dict, other: dict) -> bool:
    """Whether two records allow the same. An agent that one could not read does not count."""
    unread = {*one.get("unread", ()), *other.get("unread", ())}

    def allowed(record):
        return (
            record["profile"],
            {key: value for key, value in record["settings"].items() if key != "sources"},
            {k: role for k, role in record["targets"].items() if role["agent"] not in unread},
            [[c for c in options if c[0] not in unread] for options in record["choices"].values()],
        )

    return allowed(one) == allowed(other)


def difference(applied: dict, now: dict) -> str:
    """What changed since setup, as `value before -> after`."""
    lines = settings.changed_values(applied["settings"], now["settings"])
    if applied["profile"] != now["profile"]:
        lines.append(f"profile {applied['profile']} -> {now['profile']}")
    if lines:
        return "; ".join(lines)
    before, after = (
        {role["model"] for role in record["targets"].values()}
        | {model for options in record["choices"].values() for _, model, _ in options}
        for record in (applied, now)
    )
    if before == after:
        return "the efforts on offer"
    gone, new = (", ".join(sorted(x)) or "none" for x in (before - after, after - before))
    return f"models {gone} -> {new}"


def answer(args) -> int:
    """Remember that the user put the question off, or does not want this project managed."""
    pid, (sid, here) = args.project, this_chat()
    h = Host(START_LIMIT)
    p = h.project(pid)
    if args.answer == "unmanaged":
        if in_force(p):
            raise Issue(f"{pid} has settings in force, so it stays managed.")
        replace_private(unmanaged_file(pid), {"version": 1, "project": pid})
        print_line(f"{pid}: left alone from now on, until you run setup for it.")
        return 0
    if not sid or here != pid:
        raise Issue(f"Run this in a chat of {pid}.")
    replace_private(later_file(sid), {**today(h, p), "session": sid})
    print_line(f"{pid}: not asked again in this chat until the settings or models change.")
    return 0


def later_file(sid: str):
    return core.ROOT / f"later-{core.digest(sid)}.json"


def unmanaged_file(pid: str):
    return core.ROOT / f"unmanaged-{core.digest(pid)}.json"
