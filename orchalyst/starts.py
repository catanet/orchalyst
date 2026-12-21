"""Say which sessions a shell command or a tool call would start, switch or fork.

The text is only read: never run, expanded or judged. A value that only the shell can fill
in, such as "$MODEL", is listed in `unreadable` and keeps its readable beginning. The whole
"command" is unreadable when its options are not written out, or when the text around it
cannot be followed. Starts made by other programs, by script files or over ssh are not seen.
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property


@dataclass(frozen=True)
class Start:
    kind: str  # "worker", "orchestrator", "switch", "fork" or "subagent"
    project: str = ""  # "" means the current project
    session: str = ""  # for switch and fork; "" means this session
    agent: str = ""  # "" means not given
    model: str = ""
    effort: str = ""
    approval: str = ""
    name: str = ""
    host: str = ""
    unreadable: tuple[str, ...] = ()  # fields whose value is not written out


_FIELDS = ("project", "session", "agent", "model", "effort", "approval", "name", "host")

# The commands of `ao` that can start something: the kind, then the field of each argument.
# "restore", "task" and "call" are settled later, from the options given.
_COMMANDS = {
    "spawn": ("worker",),
    "orchestrator spawn": ("orchestrator",),
    "session switch": ("switch", "session", "agent"),
    "session fork": ("fork", "session"),
    "session restore": ("restore", "session"),
    "subagent start": ("subagent", "brief"),
    "task start": ("task", "brief"),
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
}
_SHORT = {"h": "help", "m": "message", "p": "project"}

_TOOLS = {
    "session_spawn": "worker",
    "session_switch": "switch",
    "session_fork": "fork",
    "subagent_start": "subagent",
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
}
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

# What the shell fills in stands between two NUL characters, which no command can hold:
# the name of a variable, "@" where any number of words can follow, or nothing.
_HIDDEN = "\0\0"
_HIDDEN_WORDS = "\0@\0"
_ONLY_HIDDEN = re.compile("\0[^\0]*\0")
_CURRENT = {"project": "\0AO_PROJECT_ID\0", "session": "\0AO_SESSION_ID\0"}

# Programs that run the command after them: the letters of their options that take a value,
# and how many arguments of their own come first.
_WRAPPERS = {
    "command": ("", 0),
    "env": ("Cu", 0),
    "exec": ("a", 0),
    "flock": ("Ew", 1),
    "function": ("", 1),
    "nice": ("n", 0),
    "nohup": ("", 0),
    "setsid": ("", 0),
    "stdbuf": ("eio", 0),
    "sudo": ("gu", 0),
    "time": ("fo", 0),
    "timeout": ("ks", 1),
    "xargs": ("EILPadns", 0),
}
_KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "coproc", "time"}
_SHELLS = {"bash", "dash", "ksh", "sh", "zsh"}

_ASSIGNMENT = re.compile(r"\w+\+?=")
_GAP = re.compile(r"(?:[ \t]|\\\n|#.*)*")
_REDIRECTION = re.compile(r"(?:\d+|&)?(<<<|<<-?|[<>]&|<>|>>|>\||[<>](?!\())")
_WORD_END = " \t\n;&|()<>"
_PLAIN = re.compile(r"""[^\s\\'"$`;&|()<>}]+""")
_SINGLE_QUOTED = re.compile(r"'([^']*)'")
_ESCAPED = re.compile(r"\$'([^'\\]*(?:\\.[^'\\]*)*)'", re.S)
_BACKTICKS = re.compile(r"`([^`\\]*(?:\\.[^`\\]*)*)`", re.S)
_VARIABLE = re.compile(r"\$(\w+|[@*#?!$-])", re.A)
_LIST = re.compile(r"!?(?:[@*]|\w+\[[@*]\])")
_MENTION = re.compile(r"""(?<![\w.-])ao(?:\.exe)?['"]?(?=((?:(?:[ \t]|\\\n)+[\w.-]+){1,2}))""")


def read_command(text: str) -> list[Start]:
    """The starts in a shell command, in the order the text gives them."""
    return _read_script(text.replace("\0", ""))


def read_tool(name: str, data: dict) -> list[Start]:
    """The start that a call of one of Orchestrator's MCP tools makes, if any."""
    server, _, tool = name.rpartition("__")
    if server not in ("mcp__ao", "mcp__orchestrator"):
        return []
    kind = _TOOLS.get(tool, "")
    if tool == "call":
        kind, data = _ACTIONS.get(str(data.get("action")), ""), data.get("input") or {}
    values = _read_input(data)
    start = _start(kind, values or {}, unclear=values is None)
    return [start] if start else []


def _read_script(text: str) -> list[Start]:
    commands: list[_Command] = []
    try:
        _Shell(text, commands).commands()
        return [start for command in commands for start in _read_shell_command(command)]
    except (_Unclear, RecursionError):
        for mention in _MENTION.finditer(text):
            words = mention[1].replace("\\\n", " ").split()
            if start := _read_ao(words, _Command([])):
                return [Start(start.kind, unreadable=("command",))]
        return []


def _read_shell_command(command: "_Command") -> Iterator[Start]:
    words = _unwrap(command.words)
    program = _program(words)
    if program == "ao" or _ONLY_HIDDEN.fullmatch(program):
        if start := _read_ao(words[1:], command):
            yield start
    elif program == "eval":
        yield from _read_script(" ".join(words[1:]))
    elif program in _SHELLS:
        rest = _after_options(words[1:], "Oo")
        options = words[1 : len(words) - len(rest)]
        letters = "".join(word for word in options if re.fullmatch(r"-\w+", word))
        if "c" in letters:
            yield from _read_script("".join(rest[:1]))
        elif "s" in letters or not rest:
            yield from _read_script(_stdin(command))


def _unwrap(words: list[str]) -> list[str]:
    """Drop the keywords, assignments and wrappers in front of a program."""
    while words:
        program = _program(words)
        if program in _WRAPPERS:
            valued, arguments = _WRAPPERS[program]
            rest = _after_options(words[1:], valued)[arguments:]
            if program == "xargs":
                # It adds words nobody wrote out: in place of a marker, or at the end.
                options = " ".join(words[: len(words) - len(rest)])
                marker = re.search(r" -\w*I ?(\S+)", options)
                if marker:
                    rest = [word.replace(marker[1], _HIDDEN) for word in rest]
                else:
                    rest.append(_HIDDEN_WORDS)
            words = rest
        elif words[0] in _KEYWORDS or _ASSIGNMENT.match(words[0]):
            words = words[1:]
        else:
            break
    return words


def _program(words: list[str]) -> str:
    return re.split(r"[\\/]", words[0])[-1].removesuffix(".exe") if words else ""


def _after_options(words: list[str], valued: str) -> list[str]:
    while words and words[0].startswith("-"):
        letters = re.fullmatch(r"-\w*(\w)", words[0])
        words = words[2 if letters and letters[1] in valued else 1 :]
    return words


def _stdin(command: "_Command") -> str:
    """What a command reads, as far as the text shows it."""
    if command.stdin is not None or not command.source:
        return command.stdin or _HIDDEN
    words = _unwrap(command.source.words)
    rest = _after_options(words[1:], "")
    if _program(words) == "cat" and not rest:
        return _stdin(command.source)
    return " ".join(rest) if _program(words) == "echo" else _HIDDEN


def _read_ao(words: list[str], command: "_Command") -> Start | None:
    """Read the words after `ao` the way its command line does."""
    values: dict[str, str] = {}
    arguments: list[str] = []
    rest = iter(words)
    for word in rest:
        if word == "--":
            arguments += rest
        elif word == "-" or not word.startswith("-"):
            arguments.append(word)
        else:
            option, given, value = word[2:].partition("=")
            if word[1] != "-":
                option, given = _SHORT.get(word[1], word[1]), word[2:]
                value = given.removeprefix("=")
            if option in _OPTIONS:
                values[_OPTIONS[option]] = value if given else next(rest, "")
            else:
                values[option] = value or "true"
    if any(values.get(option, "false") != "false" for option in ("help", "dry-run", "check")):
        return None
    unclear = any("\0" in option for option in values)
    while arguments and "\0" in arguments[0]:
        del arguments[0]
        unclear = True
    for size in (1, 2):
        if spec := _COMMANDS.get(" ".join(arguments[:size])):
            break
    else:
        return None
    kind, *fields = spec
    if "from" in values:  # switches every session of an agent
        fields = ["agent"]
        values["session"] = _HIDDEN
    arguments = arguments[size:]
    values.update(zip(fields, arguments))
    unclear |= any(_HIDDEN_WORDS in word for word in arguments)
    unclear |= any("\0" in word for word in arguments[len(fields) :])
    if kind == "call":
        kind = _ACTIONS.get(values.get("action", ""), "")
        text = values.get("input", "{}")
        try:
            data = json.loads(_stdin(command) if text == "-" else text, strict=False)
        except (ValueError, RecursionError):
            data = None
        given = _read_input(data)
        unclear |= given is None
        values = {"host": values.get("host", ""), **(given or {})}
    return _start(kind, values, unclear)


def _read_input(data: object) -> dict[str, str] | None:
    """The fields that the input of a tool or an action fills. None if it is no mapping."""
    if not isinstance(data, dict):
        return None
    return {
        _KEYS[key]: value if isinstance(value, str) else _HIDDEN
        for key, value in data.items()
        if key in _KEYS and value is not None
    }


def _start(kind: str, values: dict[str, str], unclear: bool) -> Start | None:
    if kind == "restore":
        kind = "switch" if values.get("model") or values.get("effort") else ""
    elif kind == "task":
        kind = "worker" if "worker" in values else ""
    elif values.get("kind") in ("orchestrator", "subagent"):
        kind = kind and values["kind"]
    if not kind:
        return None
    values = {field: value for field, value in values.items() if value != _CURRENT.get(field)}
    hidden = tuple(field for field in ("kind", *_FIELDS) if "\0" in values.get(field, ""))
    return Start(
        kind,
        **{field: values[field].split("\0")[0] for field in _FIELDS if field in values},
        unreadable=("command",) if unclear else hidden,
    )


class _Unclear(Exception):
    """The text ends inside a quote or a group, or closes a group it did not open."""


@dataclass
class _Command:
    words: list[str]
    stdin: str | None = None  # what a heredoc or a redirection gives it
    source: "_Command | None" = None  # what is piped into it


class _Shell:
    """Split shell text into its commands, with those nested in its words before them."""

    def __init__(self, text: str, found: list[_Command]) -> None:
        self.text, self.at, self.found = text, 0, found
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

    def commands(self, end: str = "", array: bool = False) -> None:
        """Read commands up to `end`, or to the end of the text."""
        command, cases = _Command([]), 0
        while True:
            self.take(_GAP)
            if redirection := self.take(_REDIRECTION):
                self.redirect(command, redirection[1])
                continue
            char = self.char
            if char and char not in "\n;&|()":
                words = command.words
                words.append(self.span(_WORD_END))
                if words[-3::2] == ["case", "in"] and _KEYWORDS.issuperset(words[-4:-3]):
                    command, cases = _Command([]), cases + 1
                elif cases and words == ["esac"]:
                    command, cases = _Command([]), cases - 1
                continue
            self.at += 1
            if char == "\n" and array:
                continue
            if command.words:
                self.found.append(command)
            if char == "|":
                command = _Command([], source=command)
            elif command.words:
                command = _Command([])
            if char == "\n":
                self.read_heredocs(end)
            elif char == "(":
                if not self.arithmetic():
                    self.commands(")")
            elif char == end and not cases:
                return
            elif not char or char == ")" and not cases:
                raise _Unclear

    def redirect(self, command: _Command, operator: str) -> None:
        self.take(_GAP)
        start = self.at
        target = self.span(_WORD_END)
        if operator in ("<<", "<<-"):
            self.heredocs.append((command, self.text[start : self.at], operator == "<<-"))
        elif operator in ("<", "<<<"):
            command.stdin = target if operator == "<<<" else _HIDDEN

    def read_heredocs(self, end: str) -> None:
        """Read the bodies that follow the line of their commands."""
        for command, word, indented in self.heredocs:
            delimiter = re.sub(r"[\\'\"]", "", word)
            tabs = r"\t*" if indented else ""
            # In a group, the line that ends the body may also close the group.
            rest = r"(?=.*\)|$)" if end else "$"
            last = re.compile(f"^{tabs}{re.escape(delimiter)}{rest}", re.M)
            match = last.search(self.text, self.at)
            body = self.text[self.at : match.start() if match else None]
            self.at = match.end() if match else len(self.text)
            if indented:
                body = re.sub(r"^\t+", "", body, flags=re.M)
            if word == delimiter:  # without quotes, the shell expands the body
                body = _Shell(body, self.found).span("", quoted=True)
            command.stdin = body
        self.heredocs.clear()

    def arithmetic(self) -> bool:
        """Read the rest of `((...))`. Two groups, as in `((a) | b)`, are not arithmetic."""
        start, end = self.at, self.pairs.get(self.at)
        if not end or not self.text.startswith(")", end):
            return False
        self.at = end + 1
        _Shell(self.text[start:end], self.found).span("", quoted=True)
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
                    self.commands(")")
                elif char == "(" and _ASSIGNMENT.fullmatch("".join(parts)):
                    self.at += 1
                    self.commands(")", array=True)
                else:
                    break
                parts.append(_HIDDEN)
            elif char == "\\":
                escaped = self.text[self.at + 1 : self.at + 2]
                self.at += 2
                if quoted and escaped not in '$`"\\\n':
                    parts.append(char)
                if escaped != "\n":
                    parts.append(escaped)
            elif char == "$":
                parts.append(self.expansion(quoted))
            elif char == "`":
                script = re.sub(r"\\([$`\\])", r"\1", self.need(_BACKTICKS))
                _Shell(script, self.found).commands()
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

    def expansion(self, quoted: bool) -> str:
        """Read what starts with `$`. Its value is hidden, the commands in it are not."""
        if name := self.take(_VARIABLE):
            return _HIDDEN_WORDS if name[1] in "@*" else f"\0{name[1]}\0"
        following = self.text[self.at + 1 : self.at + 2]
        if following == "'" and not quoted:
            known = {"n": "\n", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
            text = self.need(_ESCAPED)
            return re.sub(r"\\(.)", lambda c: known.get(c[1], c[0]), text, flags=re.S)
        self.at += 1
        if following == "(":
            self.at += 1
            if not self.arithmetic():
                self.commands(")")
            return _HIDDEN
        if following == "{":
            self.at += 1
            start = self.at
            self.span("}")
            name = self.text[start : self.at]
            self.close("}")
            if _LIST.match(name):
                return _HIDDEN_WORDS
            return f"\0{name}\0" if name.isidentifier() else _HIDDEN
        return "" if following == '"' and not quoted else "$"
