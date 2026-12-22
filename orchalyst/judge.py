"""Decide whether a start fits the settings last applied to its project.

`applied` is the record setup keeps, with the project's `profile`. A later change of the settings
counts only once it is applied. `saved` holds the project's own defaults, "" where it has none.
`session` is the one a switch or fork acts on, as Orchestrator describes it. An exception has an
`id`, `project`, `agent`, `model` and `effort`, `expires` in seconds since the epoch, and `used`
once a start has used it.
"""

import time
from dataclasses import asdict, dataclass, replace
from itertools import groupby

from .settings import ALL_ROLES, FIELDS, Role, parse_model
from .starts import Start

REVIEW = "Review:"  # how the name of a worker that reviews starts

# How much an approval mode allows. Any other, "" and "keep" included, could allow everything.
_APPROVALS: dict[str | None, int] = {"default": 0, "accept-edits": 1, "auto": 2}
_NEW = ("worker", "orchestrator")  # starts that take what they leave out from the saved defaults
_WRITE_OUT = "Write every value out in the command itself."
_ONE_START = " A one-time exception covers one start, not an automation, since its runs repeat."
_ONE_COMMAND = "A one-time exception covers one start. Write this start as a single command."
_PRIVATELY = (
    "Orchestrator's built-in reviewer posts on the PR under the user's account, so it stays off "
    "here. If you are a worker, tell your orchestrator that the work is ready for review. If you "
    "only relay for another project, ask your parent. If you coordinate this project, start a "
    f"private review worker: a worker whose name starts with '{REVIEW}'."
)
_LEADS = {
    "worker": "Use ",
    "orchestrator": "Use ",
    "switch": "Switch it to ",
    "fork": "Start a new worker instead, with ",
    "subagent": "Leave out --agent, --model, --effort and --permission, or use ",
    "automation": "In the ao automation command, use ",  # The matching tool takes no effort.
}


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str = ""  # what to do instead, for the orchestrator
    exception: str = ""  # the ID of the exception this start uses


@dataclass(frozen=True)
class _Choice:
    """Something a start may run, with this approval or a stricter one."""

    use: str  # the task it is for
    agent: str
    models: tuple[str, ...]  # the exact ID, then an alias that stands for it
    efforts: tuple[str, ...]
    approval: str
    exception: str = ""

    def fits(self, asked: dict) -> bool:
        """Whether it has every value asked for, the approval aside."""
        return (
            asked.get("agent", self.agent) == self.agent
            and asked.get("model", self.models[0]) in self.models
            and asked.get("effort", self.efforts[0]) in self.efforts
        )

    def permits(self, asked: dict) -> bool:
        looser = "approval" in asked and _looser(asked["approval"], self.approval)
        return self.fits(asked) and not looser


def judge(
    start: Start,
    applied: dict,
    saved: dict[str, Role],
    session: dict | None,
    exceptions: list[dict],
) -> Verdict:
    """Say whether a start may go ahead and, if not, what to run instead.

    Orchestrator's built-in reviewer is refused, with or without an exception. An exception covers
    one start, so mark it used before judging the next one. It never covers a start that may
    repeat, nor an automation, whose runs repeat.
    """
    # Another machine has its own settings, a worker without a project none.
    elsewhere = start.host and "host" not in start.unreadable
    outside = start.standalone and "command" not in start.unreadable
    if elsewhere or outside:
        return Verdict(True)
    if start.kind == "review":
        choices = _choices(applied, saved, "worker", REVIEW)
        reviewer = [choice for choice in choices if choice.use == "review"]
        options = _instead("worker", "worker", {}, reviewer or choices, applied, saved)
        return Verdict(False, f"{_PRIVATELY} {options}")

    given = {field: getattr(start, field) for field in FIELDS if getattr(start, field)}
    # None is a value that is given but cannot be read, so it fits nothing.
    given |= dict.fromkeys(field for field in FIELDS if field in start.unreadable)
    if "agent" in given:
        given["agent"] = _agent(given["agent"])
    if unknown := _unknown(start, session, bool(given)):
        settings = f"orchalyst cannot tell which settings apply to this {start.kind}"
        return Verdict(False, f"{settings}: its {unknown} cannot be read. {_WRITE_OUT}")

    role, name, asked = start.kind, start.name, {}
    if role == "automation":  # Its runs take nothing from the defaults of the project.
        role, asked = "worker", dict.fromkeys(FIELDS[:3], "")
    elif role in _NEW:
        asked = asdict(saved[role])
    elif session and role != "subagent":
        if role == "switch":
            role, name = session["kind"], session.get("displayName") or ""
        else:  # An orchestrator cannot be forked, and a fork gets a name of its own.
            role, name = "worker", ""
        runs = (session.get(key) or "" for key in ("harness", "model", "effort"))
        asked = dict(zip(FIELDS, runs))  # Its approval is not reported, so only a new one counts.
    if asked and given.get("agent", asked["agent"]) != asked["agent"]:
        asked |= {"model": "", "effort": ""}  # Another agent starts on its own defaults.
    asked |= given

    choices = _choices(applied, saved, role, name)
    excepted, note, instead = _excepted(applied, exceptions, choices[0].approval), "", ""
    if start.kind == "automation":
        note = _ONE_START if any(choice.fits(asked) for choice in excepted) else ""
        excepted = []
    elif start.repeats:
        instead = _ONE_COMMAND if any(choice.permits(asked) for choice in excepted) else ""
        excepted = []
    for choice in choices + excepted:
        if choice.permits(asked):
            return Verdict(True, exception=choice.exception)

    # The approval is at fault only where everything else fits.
    fitting = [c for c in choices if c.fits(asked)] or [c for c in excepted if c.fits(asked)]
    problem = _problem(asked, FIELDS if fitting else FIELDS[:3]) + note
    if any(choice.permits(asked) for choice in _choices(applied, saved, role, REVIEW)):
        problem += f' Only a worker whose name starts with "{REVIEW}", written out, may use that.'
    if "effort" in asked:
        fitting = [replace(choice, efforts=(asked["effort"],)) for choice in fitting]
    instead = instead or _instead(start.kind, role, asked, fitting or choices, applied, saved)
    settings = f"The orchalyst settings for {applied['project']}"
    return Verdict(False, f"{settings} do not allow this {start.kind}: {problem} {instead}")


def _agent(name: str | None) -> str | None:
    """Orchestrator takes `claude` for Claude Code."""
    return "claude-code" if name == "claude" else name


def _looser(approval: str | None, limit: str) -> bool:
    """Whether an approval mode could allow more than the limit does."""
    return _APPROVALS.get(approval, 3) > _APPROVALS.get(limit, 3)


def _unknown(start: Start, session: dict | None, given: bool) -> str:
    """The first part of a start that hides which settings apply to it, if any."""
    parts = ["command", "kind"]
    if start.kind != "subagent" or given:  # Without values it runs like its chat, anywhere.
        parts += ["host", "session" if start.kind in ("switch", "fork", "subagent") else "project"]
    hidden = [part for part in parts if part in start.unreadable]
    if start.kind in ("switch", "fork") and session is None:
        hidden.append("session")
    return hidden[0] if hidden else ""


def _choices(applied: dict, saved: dict[str, Role], role: str, name: str) -> list[_Choice]:
    """What the settings allow a session with this role and name."""
    targets, choices = applied["targets"], []
    approval = targets["worker"]["approval"]
    if role != "orchestrator" and applied.get("profile") == "inherit":
        default = {**asdict(saved["worker"]), "approval": approval}
        if role == "worker" or all(default.values()):
            choices.append(_choice("any task", default))
    elif role != "orchestrator":
        if applied["settings"]["mode"] == "by-task":
            choices += [
                _Choice(tier, agent, (model,), tuple(efforts), approval)
                for tier, options in applied["choices"].items()
                for agent, model, efforts in options
            ]
        if not any(choice.fits(targets["worker"]) for choice in choices):
            choices.append(_choice("any task", targets["worker"]))
        # A reviewer that the host does not offer has no target.
        if role == "worker" and name.startswith(REVIEW) and "reviewer" in targets:
            reviewer = dict(targets["reviewer"])
            if reviewer["approval"] == "keep":
                reviewer["approval"] = approval  # It sets no limit, so the one for workers holds.
            choices.append(_choice("review", reviewer))
    if role != "worker":
        models = [applied["settings"][key]["model"] for key in ALL_ROLES]
        # Setup leaves the alias in place, unless a role holds Opus to one version.
        pinned = any(parse_model(model)[0] == "opus" for model in models)
        aliases = ("opus",) if models[0] == "opus" and not pinned else ()
        choices.append(_choice("orchestrator", targets["orchestrator"], *aliases))
    return choices


def _choice(use: str, values: dict, *aliases: str, exception: str = "") -> _Choice:
    agent, models, efforts = values["agent"], (values["model"], *aliases), (values["effort"],)
    return _Choice(use, agent, models, efforts, values["approval"], exception)


def _excepted(applied: dict, exceptions: list[dict], approval: str) -> list[_Choice]:
    """What the unused exceptions for this project allow, never with a looser approval."""
    return [
        _choice(
            "exception",
            {**entry, "agent": _agent(entry["agent"]), "approval": approval},
            exception=entry["id"],
        )
        for entry in exceptions
        if entry["project"] == applied["project"]
        and entry["expires"] > time.time()
        and not entry.get("used")
    ]


def _problem(asked: dict, fields: tuple[str, ...]) -> str:
    """The values asked for, or which of them cannot be read."""
    shown = [field for field in fields if field in asked]
    if hidden := [field for field in shown if asked[field] is None]:
        return f"its {' and '.join(hidden)} cannot be read. {_WRITE_OUT}"
    return " / ".join(asked[field] or f"no {field}" for field in shown) + "."


def _instead(
    kind: str,
    role: str,
    asked: dict,
    choices: list[_Choice],
    applied: dict,
    saved: dict[str, Role],
) -> str:
    """What passes, as options to paste."""
    inherits = role == "worker" and applied.get("profile") == "inherit"
    if inherits and kind == "automation":
        default = _problem(asdict(saved[role]), FIELDS[:3])
        only = "This project uses only its saved default"
        return f"{only}, so name exactly that in the ao automation command: {default}"

    # A retry may keep the approval asked for. If it names none, a new start takes the saved one.
    approvals = [asked["approval"]] if "approval" in asked else []
    if inherits or kind in (*_NEW, "fork"):
        approvals.append(saved[role].approval)

    if inherits:
        without, limit = "--agent, --model, --effort and --permission", choices[0].approval
        if any(_looser(approval, limit) for approval in approvals):
            without = f"--agent, --model and --effort, and with --permission {limit}"
        return f"This project uses only its saved default. Start a worker without {without}."

    offers: dict[str, str] = {}  # each set of options, with the first task it is for
    for choice in choices:
        offers.setdefault(_options(choice, kind, approvals), choice.use)
    if len(offers) == 1:
        return f"{_LEADS[kind]}{[*offers][0]}."
    lines = [f"\n  {use}: " + ", or ".join(group) for use, group in groupby(offers, key=offers.get)]
    return f"{_LEADS[kind]}one of these, by task:{''.join(lines)}"


def _options(choice: _Choice, kind: str, approvals: list[str | None]) -> str:
    """One choice, with its approval where one of these would be too loose for it."""
    option = {"switch": "", "automation": "--harness "}.get(kind, "--agent ")
    looser = any(_looser(approval, choice.approval) for approval in approvals)
    approval = f" --permission {choice.approval}" if looser else ""
    first, *others = choice.efforts
    more = f" (or {', '.join(others)})" if others else ""
    return f"{option}{choice.agent} --model {choice.models[0]}{approval} --effort {first}{more}"
