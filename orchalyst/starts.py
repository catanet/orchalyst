"""Say which sessions a shell command or a tool call would start, switch or fork.

A command can also change what these starts are judged by. Each change is a `Start` of its own, with
the kind "config" and only a project and a host.

The text is only read, never run or judged. A value that only the shell can fill in, such as
"$MODEL", is empty and listed in `unreadable`. Only a name keeps its readable beginning. The whole
"command" is unreadable when a variable holds a part of it, or when the text around it cannot be
followed. Starts made by other programs, by script files or over ssh are not seen.

`repeats` marks a start that may run more than once: in a loop, in a function unless that is called
just once, and behind xargs or any other program that may run it again.
"""

import json
import re
import shlex
from collections import Counter, defaultdict
from collections.abc import Container, Iterator
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import dropwhile, takewhile


@dataclass(frozen=True)
class Start:
    # "worker", "orchestrator", "switch", "fork", "subagent", "automation", "review" or "config"
    kind: str
    project: str = ""  # "" means the current project
    session: str = ""  # for switch, fork and review; "" means this session
    agent: str = ""  # "" means not given
    model: str = ""
    effort: str = ""
    approval: str = ""
    name: str = ""
    host: str = ""
    unreadable: tuple[str, ...] = ()  # fields whose value is not written out
    standalone: bool = False  # a worker that belongs to no project
    repeats: bool = False  # whether it may run more than once


_FIELDS = ("project", "session", "agent", "model", "effort", "approval", "name", "host")

# The commands of `ao` that matter: the kind, then the field of each argument.
# "restore", "task", "update", "setup" and "call" are settled later, from the options given.
_COMMANDS = {
    "spawn": ("worker",),
    "orchestrator spawn": ("orchestrator",),
    "session switch": ("switch", "session", "agent"),
    "session fork": ("fork", "session"),
    "session restore": ("restore", "session"),
    "subagent start": ("subagent", "brief"),
    "task start": ("task", "brief"),
    **dict.fromkeys(("automation create", "automations create"), ("automation",)),
    **dict.fromkeys(("automation update", "automations update"), ("update", "automation")),
    **dict.fromkeys(("review trigger", "review execute", "review restart"), ("review", "session")),
    **dict.fromkeys(("project set-config", "orchestrator set-config"), ("config", "project")),
    "call": ("call", "action"),
}
# Their options that take a value, and the field each one fills. The rest are switches.
_OPTIONS = {
    "project": "project",
    "orchestrator": "project",
    "session": "session",
    "agent": "agent",
    "harness": "agent",
    "model": "model",
    "effort": "effort",
    "permission": "approval",
    "name": "name",
    "host": "host",
    "from": "from",
    "input": "input",
    "kind": "kind",
    **dict.fromkeys(("account", "base", "branch", "claim-pr", "issue", "message", "mode"), ""),
    **dict.fromkeys(("org", "output", "prompt", "timeout", "tracker-provider"), ""),
    **dict.fromkeys(("cron", "dedupe-key", "filter", "hook-secret", "hook-signature-header"), ""),
    **dict.fromkeys(("pr", "rrule", "template-id", "timezone", "use-case"), ""),
    **dict.fromkeys(("agent-rules", "agent-rules-file", "canonical-repo-url", "config-json"), ""),
    **dict.fromkeys(("default-branch", "digest", "done-reports", "env", "orchestrator-agent"), ""),
    **dict.fromkeys(("orchestrator-rules", "orchestrator-rules-file", "paused", "post-create"), ""),
    **dict.fromkeys(("pre-remove", "reviewer", "reviewer-rules", "reviewer-rules-file"), ""),
    **dict.fromkeys(("session-prefix", "silent-workers", "symlink", "tracker-assignee"), ""),
    **dict.fromkeys(("tracker-label", "tracker-repo", "worker-agent"), ""),
}
# The same for `orchalyst`. None of its options fills a field.
_CHANGES = {
    "setup": ("setup", "project"),
    "restore": ("setup", "project", "backup"),
    "allow": ("config", "project"),
}
_CHANGE_OPTIONS: dict[str, str] = dict.fromkeys(
    ("agent", "approval", "effort", "model", "only", "prefer", "reason"), ""
)
_PROGRAMS = {"ao": (_COMMANDS, _OPTIONS), "orchalyst": (_CHANGES, _CHANGE_OPTIONS)}
_SHORT = {"h": "help", "m": "message", "p": "project"}
_ON = {"1", "t", "T", "true", "True", "TRUE"}  # the values that turn a switch on

_TOOLS = {
    "session_spawn": "worker",
    "session_switch": "switch",
    "session_fork": "fork",
    "subagent_start": "subagent",
    "automation_create": "automation",
    "automation_update": "update",
    "review_trigger": "review",
}
_ACTIONS = {
    "session.spawn": "worker",
    "orchestrator.delegate": "worker",
    "orchestrator.spawn": "orchestrator",
    "project.orchestrator.ensure-chat": "orchestrator",
    "session.switch-agent": "switch",
    "chat.session.fresh": "switch",
    "session.restore": "restore",
    "session.fork": "fork",
    "automation.create": "automation",
    "automation.update": "update",
    "review.trigger": "review",
    **dict.fromkeys(("project.configure", "project.update"), "config"),
}
_FIRST_WORDS = {words.split()[0] for words in _COMMANDS}
# The input of tools and actions, and the field each key fills.
_KEYS = {
    "id": "project",
    "projectId": "project",
    "sessionId": "session",
    "parentSessionId": "session",
    "agent": "agent",
    "harness": "agent",
    "targetHarness": "agent",
    "model": "model",
    "effort": "effort",
    "approvalMode": "approval",
    "permissionMode": "approval",
    "displayName": "name",
    "title": "name",
    "kind": "kind",
}

# What the shell fills in stands between two NUL characters, which no command can hold: the
# name of a variable or nothing, after an "@" where any number of words can follow.
_HIDDEN = "\0\0"
_HIDDEN_WORDS = "\0@\0"
_MARK = re.compile("\0([^\0]*)\0")
_CURRENT = {"project": "\0AO_PROJECT_ID\0", "session": "\0AO_SESSION_ID\0"}

# Programs that only take text, or that run it on another machine.
_TEXT = {"awk", "cat", "echo", "egrep", "fgrep", "gh", "git", "grep", "man", "printf", "rg", "sed"}
_TEXT |= {"case", "for", "select", "set", "ssh", "tee", "type", "which"}
# Programs that run the command after them: the letters and long names of their options that have a
# value in the next word, and how many arguments of their own come first.
_RUNNERS = {
    **dict.fromkeys(("command", "nohup", "setsid", "trap"), ("", "", 0)),
    "env": ("Cu", "chdir unset", 0),
    "exec": ("a", "", 0),
    "flock": ("Ew", "conflict-exit-code timeout wait", 1),
    "nice": ("n", "adjustment", 0),
    "script": (
        "BEIOTmo",
        "echo log-in log-io log-out log-timing logging-format output-limit",
        1,
    ),
    "stdbuf": ("eio", "error input output", 0),
    "su": ("Ggsw", "group shell supp-group whitelist-environment", 1),
    "sudo": (
        "CDRTUghprtu",
        "chdir chroot close-from command-timeout group host other-user prompt role type user",
        0,
    ),
    "time": ("fo", "format output", 0),
    "timeout": ("ks", "kill-after signal", 1),
    "watch": ("nq", "equexit interval", 0),
    "xargs": (
        "EILPadns",
        "arg-file delimiter max-args max-chars max-procs process-slot-var",
        0,
    ),
}
# The runners that take a script as one word, which may begin with an assignment.
_SCRIPT_RUNNERS = {"flock", "script", "su", "trap", "watch"}
_ONCE = _RUNNERS.keys() - {"trap", "watch", "xargs"}  # those that run it a single time
_KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "coproc", "time"}
_SHELLS = {"bash", "dash", "ksh", "sh", "zsh"}
_STARTERS = _SHELLS | _PROGRAMS.keys() | {"eval"}
# The words that open a block of commands, and the one that closes it.
_BLOCKS = {"{": "}", "case": "esac", **dict.fromkeys(("for", "select", "until", "while"), "done")}
_LOOP = "a loop"  # stands where the name of a function can stand, which has no space
_SHELL_VALUE = re.compile(r"[-+]\w*[oO]|--(?:rcfile|init-file)")

_ASSIGNMENT = re.compile(r"(\w+)(?:\[[^]]*\])?\+?=")
_MARKER = re.compile(r" (?:-\w*I ?|-i|--replace=?)(\S*)")
_GAP = re.compile(r"(?:[ \t]|\\\n|#.*)*")
_REDIRECTION = re.compile(r"(\d+|&|\{\w+\})?(<<<|<<-?|[<>]&|<>|>>|>\||[<>](?!\())")
_WORD_END = " \t\n;&|()<>"
_PLAIN = re.compile(r"""[^\s\\'"$`;&|()<>}]+""")
_SINGLE_QUOTED = re.compile(r"'([^']*)'")
_ESCAPED = re.compile(r"\$'([^'\\]*(?:\\.[^'\\]*)*)'", re.S)
_BACKTICKS = re.compile(r"`([^`\\]*(?:\\.[^`\\]*)*)`", re.S)
_VARIABLE = re.compile(r"\$(\w+|[@*#?!$-])", re.A)
_LIST = re.compile(r"(!?)(?:[@*]|(\w+)\[[@*]\])")
_ITEM = re.compile(r"(\w+)(?:\[[^]]*\])?")
_NAME = re.compile(r"[\w-]+")
_JSON_PART = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\0[^\0]*\0', re.S)
_MENTION = re.compile(r"""(?<![\w.-])ao(?:\.exe)?['"]?(?=((?:(?:[ \t]|\\\n)+[\w.-]+){1,2}))""")


def read_command(text: str) -> list[Start]:
    """The starts and changes in a shell command, in the order the text gives them."""
    return _Reader(len(text)).script(text.replace("\0", ""))


def read_tool(name: str, data: object) -> list[Start]:
    """The start that a call of one of Orchestrator's MCP tools makes, if any."""
    server, _, tool = name.rpartition("__")
    if server not in ("mcp__ao", "mcp__orchestrator"):
        return []
    kind = _TOOLS.get(tool, "")
    if tool == "call":
        call = data if isinstance(data, dict) else {}
        kind, data = _ACTIONS.get(str(call.get("action")), ""), call.get("input") or {}
    if kind == "config":  # A call does one thing, so nothing starts after the change.
        return []
    values = _read_input(kind, data)
    return _start(kind, values or {}, unclear=values is None)


class _Reader:
    """Find the starts in shell text, in the scripts that it runs and in its variables."""

    def __init__(self, size: int) -> None:
        self.left = 2 * size + 1_000_000  # how many characters it may still read
        self.functions: set[str] = set()
        # The texts that a variable gets. "@x" is the whole array x, "@" are all arguments.
        self.given: defaultdict[str, dict[str, None]] = defaultdict(dict)

    def script(self, text: str, tail: "_Command | None" = None) -> list[Start]:
        """The starts in a script, whose last command goes on with `tail`."""
        commands: list[_Command] = []
        starts: list[Start] = []
        clear = False
        self.left -= len(text) + 100
        try:
            if self.left >= 0:
                _Shell(text, commands).commands()
                clear = True
        except (_Unclear, RecursionError):
            pass  # the shell still runs what stands before that place
        try:
            starts = self.starts(commands, tail, text)
        except RecursionError:
            clear = False
        if clear and self.left >= 0:
            return starts
        for words in {mention[1]: None for mention in _MENTION.finditer(text)}:
            starts += self.ao(_Command(["ao", *words.replace("\\\n", " ").split()]), 0)
        return _one_per_target(starts)

    def starts(
        self, commands: "list[_Command]", tail: "_Command | None", text: str
    ) -> list[Start]:
        if tail:
            last = commands.pop() if commands else _Command([])
            tail.words[:0] = last.words
            tail.stdin = last.stdin if tail.stdin is None else tail.stdin
            tail.source = last.source or tail.source
            commands.append(tail)
        for command in commands:
            if command.words[:1] == ["function"]:
                self.functions.update(command.words[1:2])
        for command in commands:
            self.learn(command)
        once = _run_once(commands, text)
        starts: list[Start] = []
        for command in commands:
            found = self.command(command)
            if command.within and command.within not in once:
                found = [replace(start, repeats=True) for start in found]
            starts += found
        return starts

    def learn(self, command: "_Command") -> None:
        """Note what a command gives to variables, arrays, aliases and functions."""
        words = list(dropwhile(_KEYWORDS.__contains__, command.words))
        if command.array:
            self.given[command.array].update(dict.fromkeys(command.words))
            self.given["@" + command.array][shlex.join(command.words)] = None
        elif words[:1] == ["for"] and words[2:3] == ["in"]:
            for word in words[3:]:  # of a whole array, the variable gets one item at a time
                self.given[words[1]][word.replace("\0@", "\0")] = None
        elif words[:2] == ["set", "--"]:
            self.call(words[2:])
        else:
            kind = "alias " if words[:1] == ["alias"] else ""
            program, unknown = "", False
            for word in words:
                if given := _ASSIGNMENT.match(word):
                    self.given[kind + given[1]][word[given.end() :]] = None
                elif (program := _program(word)) in _TEXT | _STARTERS:
                    break
                elif program in ("env", "read", "unset"):
                    unknown = True
                elif unknown and word.isidentifier():
                    self.given[word][_HIDDEN] = None
            if self.functions.issuperset(words[:1]) and program not in _STARTERS:
                self.call(words[1:])

    def call(self, words: list[str]) -> None:
        """Note the arguments that a function gets."""
        self.given["@"][shlex.join(words)] = None
        for number, word in enumerate(words, 1):
            self.given[str(number)][word] = None

    def follow(self, words: list[str], held: list[int], command: "_Command") -> list[Start]:
        """Read a command again with each text that a variable in these words gets."""
        starts: list[Start] = []
        for at, name in ((at, name) for at in held for name in _MARK.findall(words[at])):
            texts = self.given.pop(name, {})  # it is not followed inside itself
            for text in texts:
                self.left -= 10 * len(words)
                if self.left < 0:
                    break
                if isinstance(words[at], _Quoted) and name[:1] != "@":
                    word = shlex.quote(words[at].replace(f"\0{name}\0", text))
                else:  # the shell splits the text, not what stands around it
                    parts = words[at].split(f"\0{name}\0")
                    word = text.join(part and shlex.quote(part) for part in parts)
                tail = _Command(words[at + 1 :], command.stdin, command.source)
                starts += self.script(f"{shlex.join(words[:at])} {word}", tail)
            if texts:
                self.given[name] = texts
        return _one_per_target(starts)

    def command(self, command: "_Command") -> list[Start]:
        """The starts that one command makes, whatever runs it."""
        words = [] if command.array else command.words
        held: list[int] = []  # where a variable may hold the program or go on with it
        runner, own = "", 0  # how many of its own arguments are still to come
        value = False  # whether a word belongs to the option before it
        for at, word in enumerate(words):
            program = _program(word)
            if own >= 0 and "\0" in program:
                held.append(at)
            if value or word.startswith("-"):
                value = not value and _takes_next(runner, word)
                continue
            if runner and re.search(r"\s", word) and (program or runner in _SCRIPT_RUNNERS):
                if starts := self.script(word):
                    return starts
            if own > 0:
                own -= 1
                continue
            if program in _TEXT:
                break
            if program == "ao":
                return self.ao(command, at)
            # A folder can have the same name, so one of the commands has to follow.
            if program == "orchalyst" and _CHANGES.keys() & set(words[at + 1 : at + 2]):
                return self.ao(command, at, program)
            if program == "eval":
                return self.script(" ".join(words[at + 1 :]))
            if program in _SHELLS:
                return self.shell(command, at)
            if own < 0:  # a program that is not known took over
                continue
            if program in _RUNNERS:
                runner, own = program, _RUNNERS[program][2]
            elif not program or program in _KEYWORDS:
                continue
            elif _MARK.fullmatch(program):
                first = next(_arguments(words, at + 1, {}), None)
                if first is not None and words[first] in _FIRST_WORDS and self.may_be_ao(program):
                    return self.ao(command, at)
                # Reading it again with a known text also settles the words after it.
                runner, own = "", -1 if self.given.get(program[1:-1]) else 0
            elif not runner and f"alias {word}" in self.given:
                words = [*words[:at], f"\0alias {word}\0", *words[at + 1 :]]
                held.append(at)
                own = -1
            else:
                runner, own = "", -1
            if program not in _ONCE:
                command.within = _LOOP  # it may run what follows more than once
        return self.follow(words, held, command)

    def may_be_ao(self, mark: str) -> bool:
        """Whether a variable can be the name of the program and nothing more."""
        programs = map(_program, self.given.get(mark[1:-1], {}))
        return all(program == "ao" or _MARK.fullmatch(program) for program in programs)

    def shell(self, command: "_Command", at: int) -> list[Start]:
        words = _fed(command.words, at)
        at = 1
        while at < len(words) and words[at][:1] in ("-", "+"):
            at += 2 if _SHELL_VALUE.fullmatch(words[at]) else 1
        letters = "".join(word for word in words[1:at] if re.fullmatch(r"-\w+", word))
        if "c" in letters:
            return self.script("".join(words[at : at + 1]))
        if "s" in letters or at >= len(words):
            return self.script(_stdin(command))
        return []

    def ao(self, command: "_Command", at: int, program: str = "ao") -> list[Start]:
        """Read the words after `ao`, or after `orchalyst`, the way its command line does."""
        commands, options = _PROGRAMS[program]
        words = _fed(command.words, at)
        values: dict[str, str] = {}
        places = list(_arguments(words, 1, values, options))
        arguments = [words[place] for place in places]
        if any(values.get(option) in _ON for option in ("help", "dry-run", "check")):
            return []
        unclear = any("\0" in option for option in values)
        skipped = len(list(takewhile(lambda word: "\0" in word, arguments)))
        unclear |= skipped > 0
        verb = arguments[skipped : skipped + 2]
        size = 1 if verb and verb[0] in commands else 2
        spec = commands.get(" ".join(verb[:size]))
        if not spec or verb[0] == "call" and "\0" in "".join(verb[1:]):
            held = places[: skipped + 2] if verb and verb[0] in _FIRST_WORDS else places[:skipped]
            return self.follow(words, held, command)
        kind, *fields = spec
        if "from" in values:  # switches every session of an agent
            fields = ["agent"]
            values["session"] = _HIDDEN
        arguments = arguments[skipped + size :]
        values.update(zip(fields, arguments))
        unclear |= any(name[:1] == "@" for word in arguments for name in _MARK.findall(word))
        unclear |= any("\0" in word for word in arguments[len(fields) :])
        if kind == "call":
            kind = _ACTIONS.get(values.get("action", ""), "")
            text = values.get("input", "{}")
            given = _read_input(kind, _read_json(_stdin(command) if text == "-" else text))
            unclear |= given is None
            values = {"host": values.get("host", ""), **(given or {})}
        return _start(kind, values, unclear, self.given)


def _program(word: str) -> str:
    """The name of the program that a word names. An assignment names none."""
    if _ASSIGNMENT.match(word):
        return ""
    return word.replace("\\", "/").rpartition("/")[2].removesuffix(".exe")


def _takes_next(runner: str, option: str) -> bool:
    """Whether an option of a runner has its value in the next word. Long names can be cut."""
    letters, names, _ = _RUNNERS.get(runner, ("", "", 0))
    if option.startswith("--") and option != "--":
        return any(name.startswith(option[2:]) for name in names.split())
    return bool(letters and re.fullmatch(f"-[^{letters}]*[{letters}]", option))


def _fed(words: list[str], at: int) -> list[str]:
    """The words from `at` on, with what find or xargs puts into them hidden."""
    before, rest = words[:at], words[at:]
    programs = [_program(word) for word in before]
    if "find" in programs:
        end = rest.index(";") if ";" in rest else len(rest)
        return [word.replace("{}", _HIDDEN) for word in rest[:end]]
    if "xargs" in programs:
        marker = _MARKER.search(" ".join(before))
        if not marker:
            return [*rest, _HIDDEN_WORDS]
        return [word.replace(marker[1] or "{}", _HIDDEN) for word in rest]
    return rest


def _arguments(
    words: list[str], at: int, values: dict[str, str], options: dict[str, str] = _OPTIONS
) -> Iterator[int]:
    """Where the arguments stand from `at` on. What the options give goes into `values`."""
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            yield from range(at, len(words))
            return
        if word == "-" or not word.startswith("-"):
            yield at - 1
            continue
        option, given, value = word[2:].partition("=")
        if word[1] != "-":
            option, given = _SHORT.get(word[1], word[1]), word[2:]
            value = given.removeprefix("=")
        if option not in options:
            values[option] = value or "true"
        elif given:
            values[options[option]] = value
        else:
            values[options[option]] = "".join(words[at : at + 1])
            at += 1


def _stdin(command: "_Command") -> str:
    """What a command reads, as far as the text shows it."""
    while command.stdin is None and command.source:
        command = command.source
        if command.redirected:
            return _HIDDEN
        words = dropwhile(lambda word: word in _KEYWORDS or not _program(word), command.words)
        program = _program(next(words, ""))
        words = list(words)
        rest = list(dropwhile(lambda word: word.startswith("-"), words))
        if program == "echo":
            text = " ".join(rest)
            options = "".join(words[: len(words) - len(rest)])
            return text.replace("\\n", "\n") if "e" in options else text
        if program == "printf" and rest:
            text = rest[0].replace("\\n", "\n")
            if "%" not in text.replace("%s", ""):
                return "".join(text.replace("%s", value) for value in rest[1:] or [""])
        if program != "tee" and (program != "cat" or rest):
            return _HIDDEN
    return command.stdin or _HIDDEN


def _read_json(text: str) -> object:
    """Read JSON in which a value that only the shell can fill in is a hidden text."""
    text = _JSON_PART.sub(lambda part: part[0] if part[0][0] == '"' else f'"{_HIDDEN}"', text)
    try:
        return json.loads(text, strict=False)
    except (ValueError, RecursionError):
        return None


def _read_input(kind: str, data: object) -> dict[str, str] | None:
    """The fields that the input of a tool or an action fills. None if it is no mapping."""
    if not isinstance(data, dict):
        return None
    if kind == "review" and (config := data.get("agentConfig")):  # has its model and effort
        hidden = dict.fromkeys(("model", "effort"), _HIDDEN)
        data = {**data, **(config if isinstance(config, dict) else hidden)}
    return {
        _KEYS[key]: value if isinstance(value, str) else _HIDDEN
        for key, value in data.items()
        if key in _KEYS and value is not None
    }


def _start(
    kind: str, values: dict[str, str], unclear: bool, changed: Container[str] = ()
) -> list[Start]:
    """The start of this kind, if it is one. `changed` holds the variables that the text sets."""
    if kind == "restore":
        kind = "switch" if unclear or values.get("model") or values.get("effort") else ""
    elif kind == "update":  # the automation keeps what is not given
        kind = "automation" if unclear or values.keys() & {"agent", "model", "effort"} else ""
    elif kind == "task":
        kind = "worker" if unclear or values.get("worker") in _ON else ""
    elif kind == "setup":  # without "--apply" it only shows what would change
        kind = "config" if unclear or values.get("apply") in _ON else ""
    if not kind:
        return []
    if kind == "automation":
        values["kind"] = ""  # This one is for the sessions it will start.
    elif values.get("kind") in ("orchestrator", "subagent"):
        kind = values["kind"]
    standalone = values.get("standalone") in _ON and not values.get("project")
    fields = ("project", "host") if kind == "config" else _FIELDS
    home = "session" if kind in ("switch", "fork", "subagent", "review") else "project"
    for field, current in _CURRENT.items():
        if values.get(field) in (None, "", current):
            unknown = field == home and current[1:-1] in changed and not standalone
            values[field] = _HIDDEN if unknown else ""
    hidden = tuple(field for field in ("kind", *fields) if "\0" in values.get(field, ""))
    for field in hidden:  # The beginning of an ID would name something else.
        values[field] = values[field].split("\0")[0] if field == "name" else ""
    start = Start(
        kind,
        **{field: values[field] for field in fields if field in values},
        unreadable=("command",) if unclear else hidden,
        standalone=standalone,
        repeats=False,  # what stands around it decides that later
    )
    return [start]


def _one_per_target(starts: list[Start]) -> list[Start]:
    """One start for each kind and target among these, with nothing else about it known."""
    targets = dict.fromkeys((start.kind, start.project, start.session) for start in starts)
    return [Start(*target, unreadable=("command",), repeats=True) for target in targets]


def _run_once(commands: "list[_Command]", text: str) -> set[str]:
    """The functions that nothing names but one call, outside of any loop or function."""
    names = Counter(_NAME.findall(text))
    calls = [command.words for command in commands if not command.within and not command.array]
    called = (next(dropwhile(_KEYWORDS.__contains__, words), "") for words in calls)
    return {name for name in called if names[name] == 2}  # the definition has it too


class _Unclear(Exception):
    """The text ends inside a quote or a group, or closes a group it did not open."""


class _Quoted(str):
    """A word in double quotes. The shell does not split a variable in it."""


@dataclass
class _Command:
    words: list[str]
    stdin: str | None = None  # what a heredoc or a redirection gives it
    source: "_Command | None" = None  # what is piped into it
    redirected: bool = False  # its output goes to a file
    array: str = ""  # the array that gets these words, which are no command then
    within: str = ""  # the function whose body it is in, or _LOOP


class _Shell:
    """Split shell text into its commands, with those nested in its words before them."""

    def __init__(self, text: str, found: list[_Command], within: str = "") -> None:
        self.text, self.at, self.found = text, 0, found
        self.within = within  # the function around this place, or _LOOP
        self.blocks: list[tuple[str, str]] = []  # what ends each open block, and what is around it
        self.substituted = False  # whether it reads the commands of a "$(...)" or "<(...)"
        self.heredocs: list[tuple[_Command, str, bool]] = []

    @property
    def char(self) -> str:
        return self.text[self.at : self.at + 1]

    def take(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
        """Move past `pattern` if it comes next."""
        match = pattern.match(self.text, self.at)
        if match:
            self.at = match.end()
        return match

    def need(self, pattern: re.Pattern[str]) -> str:
        match = self.take(pattern)
        if not match:
            raise _Unclear
        return match[1]

    def close(self, char: str) -> None:
        if self.char != char:
            raise _Unclear
        self.at += 1

    def commands(self, end: str = "", array: str = "") -> list[_Command]:
        """Read commands up to `end`, or to the end of the text. Gives those outside of words."""
        command, cases, first = _Command([], array=array), 0, True
        commands: list[_Command] = []
        outside, self.blocks = (self.within, self.blocks), []
        while True:
            self.take(_GAP)
            if redirection := self.take(_REDIRECTION):
                self.redirect(command, redirection)
                continue
            char = self.char
            if char and char not in "\n;&|()":
                words = command.words
                word = self.span(_WORD_END)
                first = not words or first and words[-1] in _KEYWORDS
                words.append(_Quoted(word) if char == '"' else word)
                if first and not array:  # nothing but keywords stands before it
                    self.block(word)
                if words[-3::2] == ["case", "in"] and _KEYWORDS.issuperset(words[-4:-3]):
                    command, cases = _Command([]), cases + 1
                elif cases and words == ["esac"]:
                    command, cases = _Command([]), cases - 1
                elif word == "function" and _KEYWORDS.issuperset(words[:-1]):
                    words[:-1] = []
                elif words[0] == "function" and word == "{":
                    self.add(command)
                    self.block(word)
                    command = _Command([])
                continue
            self.at += 1
            words = command.words
            if char == "(" and self.char == ")" and _KEYWORDS.issuperset(words[:-1]):
                words[:-1] = ["function"]
            # The "in" of a "case" can stand on a later line, and so can the words of an array.
            case = words[-2:-1] == ["case"] and _KEYWORDS.issuperset(words[-3:-2])
            if char == "\n" and (array or case):
                continue
            if words:
                self.add(command)
                commands.append(command)
            if char == "|":
                command = _Command([], source=command)
            elif command.words:
                command = _Command([])
            if char == "\n":
                self.read_heredocs()
            elif char == "(":
                if not self.arithmetic():
                    commands += self.commands(")")
            elif char == end and not cases:
                self.within, self.blocks = outside
                return commands
            elif not char or char == ")" and not cases:
                raise _Unclear

    def add(self, command: _Command) -> None:
        command.within = self.within
        self.found.append(command)
        if command.words[0] == "function":  # what follows is its body
            self.blocks.append(("{", self.within))
            self.within = "".join(command.words[1:2])

    def block(self, word: str) -> None:
        """Note where a loop, a function or another block begins or ends, if this word does that."""
        around = self.within
        if self.blocks and self.blocks[-1][0] == word:
            around = self.blocks.pop()[1]
        if end := _BLOCKS.get(word):
            self.blocks.append((end, around))
            if end == "done":
                self.within = _LOOP
        else:
            self.within = around

    def redirect(self, command: _Command, redirection: re.Match[str]) -> None:
        self.take(_GAP)
        start, (end, operator) = self.at, redirection.groups()
        target = self.span(_WORD_END)
        end = end or ("0" if operator[0] == "<" else "1")
        # A text given to any descriptor can be the input, as in "3<<EOF <&3".
        if operator in ("<<", "<<-"):
            self.heredocs.append((command, self.text[start : self.at], operator == "<<-"))
        elif operator == "<<<":
            command.stdin = target
        elif end == "0" and operator != "<&":
            command.stdin = _HIDDEN
        elif end in "&1" and (operator[1:], target) != ("&", "1"):
            command.redirected = True

    def substitution(self) -> list[_Command]:
        """Read the commands up to the end of a "$(...)" or "<(...)"."""
        before, self.substituted = self.substituted, True
        commands = self.commands(")")
        self.substituted = before
        return commands

    def read_heredocs(self) -> None:
        """Read the bodies that follow the line of their commands."""
        for command, word, indented in self.heredocs:
            delimiter = re.sub(r"[\\'\"]", "", word)
            tabs = r"\t*" if indented else ""
            # In a "$(...)", the line that ends the body may also close that.
            rest = r"(?=.*\)|$)" if self.substituted else "$"
            last = re.compile(f"^{tabs}{re.escape(delimiter)}{rest}", re.M)
            match = last.search(self.text, self.at)
            body = self.text[self.at : match.start() if match else None]
            self.at = match.end() if match else len(self.text)
            if indented:
                body = re.sub(r"^\t+", "", body, flags=re.M)
            if word == delimiter:  # without quotes, the shell expands the body
                body = _Shell(body, self.found, command.within).span("", quoted=True)
            command.stdin = body
        self.heredocs.clear()

    def arithmetic(self) -> bool:
        """Read the rest of `((...))`. Two groups, as in `((a) | b)`, are not arithmetic."""
        start, end = self.at, self.pairs.get(self.at)
        if not end or not self.text.startswith(")", end):
            return False
        self.at = end + 1
        _Shell(self.text[start:end], self.found, self.within).span("", quoted=True)
        return True

    @cached_property
    def pairs(self) -> dict[int, int]:
        """Where each opening parenthesis is closed, quotes aside."""
        opened: list[int] = []
        pairs: dict[int, int] = {}
        for paren in re.finditer(r"[()]", self.text):
            if paren[0] == "(":
                opened.append(paren.start())
            elif opened:
                pairs[opened.pop()] = paren.end()
        return pairs

    def span(self, end: str, quoted: bool = False) -> str:
        """Read up to an unquoted character of `end`, or to the end of the text."""
        parts: list[str] = []
        while char := self.char:
            if plain := self.take(_PLAIN):
                parts.append(plain[0])
            elif char in end:
                if char in "<>" and self.text.startswith("(", self.at + 1):
                    self.at += 2
                    self.substitution()
                elif char == "(" and (array := _ASSIGNMENT.fullmatch("".join(parts))):
                    self.at += 1
                    self.commands(")", array=array[1])
                else:
                    break
                parts.append(_HIDDEN)
            elif char == "\\":
                escaped = self.text[self.at + 1 : self.at + 2]
                self.at += 2
                if quoted and escaped not in "$`\\\n" + end:
                    parts.append(char)
                if escaped != "\n":
                    parts.append(escaped)
            elif char == "$":
                whole = quoted or bool(_ASSIGNMENT.match("".join(parts[:1])))
                parts.append(self.expansion(quoted, whole))
            elif char == "`":
                script = re.sub(r"\\([$`\\])", r"\1", self.need(_BACKTICKS))
                _Shell(script, self.found, self.within).commands()
                parts.append(_HIDDEN)
            elif char == "'" and not quoted:
                parts.append(self.need(_SINGLE_QUOTED))
            elif char == '"' and not quoted:
                self.at += 1
                parts.append(self.span('"', quoted=True))
                self.close('"')
            else:
                self.at += 1
                parts.append(char)
        return "".join(parts)

    def expansion(self, quoted: bool, whole: bool) -> str:
        """Read what starts with `$`. Its value is hidden, the commands in it are not.

        What a single `cat` or `echo` prints is known. It must stay `whole`, not become words.
        """
        if name := self.take(_VARIABLE):
            return f"\0{name[1].replace('*', '@')}\0"
        following = self.text[self.at + 1 : self.at + 2]
        if following == "'" and not quoted:
            known = {"n": "\n", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
            known.update(dict.fromkeys("01234567xuU", _HIDDEN))  # the number of a character
            text = self.need(_ESCAPED)
            return re.sub(r"\\(.)", lambda c: known.get(c[1], c[0]), text, flags=re.S)
        self.at += 1
        if following == "(":
            self.at += 1
            commands = [] if self.arithmetic() else self.substitution()
            if whole and len(commands) == 1:
                return _stdin(_Command([], source=commands[0])).rstrip("\n")
            return _HIDDEN
        if following == "{":
            self.at += 1
            start = self.at
            self.span("}")
            name = self.text[start : self.at]
            self.close("}")
            if words := _LIST.match(name):
                return f"\0@{words[1]}{words[2] or ''}\0"
            item = _ITEM.fullmatch(name)
            return f"\0{item[1]}\0" if item else _HIDDEN
        return "" if following == '"' and not quoted else "$"
