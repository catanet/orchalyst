"""What each role should run: the built-in defaults, the owner's changes and how they resolve.

`config.json` in the state folder holds only what the owner changed, as one layer for all
projects and one per project: `{"version": 1, "defaults": LAYER, "projects": {ID: LAYER}}`.
A layer maps a role to the fields it overrides, plus `mode` and `prefer`. The first match wins:
the project's layer, the layer for all projects, the built-in default.

`applied-HASH.json`, named after a hash of the project ID, holds what setup last applied there.
"""

import copy
import hashlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .files import Issue, check_path, hold_lock, read_private, remove_private, replace_private

FAMILIES = {
    "complex": ("astra", "opus"),
    "standard": ("sol", "sonnet"),
    "mechanical": ("terra", "haiku"),
}
AGENTS = {
    "astra": "codex",
    "sol": "codex",
    "terra": "codex",
    "opus": "claude-code",
    "sonnet": "claude-code",
    "haiku": "claude-code",
}
LEVELS = {
    "complex": ("high", "xhigh", "max"),
    "standard": ("low", "medium", "high"),
    "mechanical": ("low", "minimal", "none"),
}
PROFILES = ("adaptive", "inherit", "relay")
ALL_ROLES = ("orchestrator", "worker", "reviewer")
FIELDS = ("agent", "model", "effort", "approval")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
APPROVALS = ("default", "accept-edits", "auto", "bypass-permissions", "keep")
MAIN_FAMILY = {"claude-code": "opus", "codex": "astra"}
LINES = {"opus": ("opus", "sonnet", "haiku"), "astra": ("astra", "sol", "terra")}
# A model ends up in commands and in the managed instructions, so it is one word that no
# command can read as an option.
MODEL = r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]*"
CONFIG = "config.json"


@dataclass(frozen=True)
class Role:
    agent: str
    model: str  # a family such as "opus", or an exact ID when pinned
    effort: str
    approval: str  # one of APPROVALS


@dataclass(frozen=True)
class Settings:
    orchestrator: Role
    worker: Role
    reviewer: Role
    mode: str  # "by-task" or "only"
    prefer: str  # "", "opus" or "astra"
    sources: dict[str, str]  # "worker.model" or "mode" -> "built-in", "defaults" or "project"


@dataclass(frozen=True)
class Edit:
    roles: dict[str, dict[str, str]] = field(default_factory=dict)  # only the fields given
    only: str = ""  # a model
    prefer: str = ""  # "opus" or "astra"
    by_task: bool = False
    reset: tuple[str, ...] = ()  # role names, or ("all",)


BUILT_IN = Settings(
    orchestrator=Role("claude-code", "opus", "xhigh", "bypass-permissions"),
    worker=Role("codex", "astra", "max", "bypass-permissions"),
    reviewer=Role("claude-code", "opus", "max", "keep"),
    mode="by-task",
    prefer="",
    sources={},
)


def parse_model(mid):
    if not isinstance(mid, str):
        return None, ()
    a = re.fullmatch(r"claude-(opus|sonnet|haiku)-(\d+(?:-\d+)*)", mid)
    b = re.fullmatch(r"gpt-(\d+(?:\.\d+)*?)-(astra|sol|terra)", mid)
    if a:
        return a[1], tuple(map(int, a[2].split("-")))
    if b:
        return b[2], tuple(map(int, b[1].split(".")))
    return None, ()


def family(model: str) -> str | None:
    """The family a model belongs to, by its name or an exact versioned ID. None if unknown."""
    return model if model in AGENTS else parse_model(model)[0]


def pinned(model: str) -> bool:
    """Whether the model is one exact ID, not a family that follows its newest version."""
    return model not in AGENTS


def normalized(model: str) -> str:
    """Write a family name in lowercase, so Opus is not taken for an exact ID. Keep an ID as it is."""
    return model.lower() if model.lower() in AGENTS else model


def only_keys(value, keys, where):
    if not isinstance(value, dict):
        raise Issue(f"{where} must be an object.")
    for key in value:
        if key not in keys:
            raise Issue(f'{where} has an unknown key "{key}".')


def one_of(value, choices, where):
    if not isinstance(value, str) or value not in choices:
        raise Issue(f"{where} must be one of: " + ", ".join(x or '""' for x in choices) + ".")


def check_layer(layer, where):
    """Refuse a key, a value or half of a pair that resolve() would have to guess about.

    It also puts family names in lowercase, so that every layer has one spelling.
    """
    only_keys(layer, (*ALL_ROLES, "mode", "prefer"), where)
    for role in ALL_ROLES:
        fields, name = layer.get(role, {}), f"{where}.{role}"
        only_keys(fields, FIELDS, name)
        if ("agent" in fields) != ("model" in fields):
            raise Issue(f"{name} must set agent and model together.")
        if "agent" in fields:
            agent, model = fields["agent"], fields["model"]
            one_of(agent, tuple(MAIN_FAMILY), name + ".agent")
            if not isinstance(model, str) or not re.fullmatch(MODEL, model):
                raise Issue(f"{name}.model must be a family or an exact model ID.")
            model = fields["model"] = normalized(model)
            if AGENTS.get(family(model) or "", agent) != agent:
                raise Issue(f"{name}: {agent} does not run {model}.")
        for key, choices in (("effort", EFFORTS), ("approval", APPROVALS)):
            if key in fields:
                one_of(fields[key], choices, f"{name}.{key}")
    if ("mode" in layer) != ("prefer" in layer):
        raise Issue(f"{where} must set mode and prefer together.")
    if "mode" in layer:
        one_of(layer["mode"], ("by-task", "only"), where + ".mode")
        one_of(layer["prefer"], ("", *LINES), where + ".prefer")
        if layer["mode"] == "only" and layer["prefer"]:
            raise Issue(f"{where}.prefer must be empty in only mode.")


def known_version(record: dict) -> bool:
    """Whether a file has version 1. Python takes true and 1.0 for 1, so the type counts too."""
    version = record.get("version")
    return type(version) is int and version == 1


def load(root: Path) -> dict:
    """Read config.json. A missing file gives the empty config, a damaged one raises Issue."""
    file = root / CONFIG
    record = read_private(file)
    if record is None:
        record = {"version": 1}
    try:
        if not known_version(record):
            raise Issue("version must be 1.")
        only_keys(record, ("version", "defaults", "projects"), "The file")
        config = {"version": 1, "defaults": {}, "projects": {}, **record}
        check_layer(config["defaults"], "defaults")
        if not isinstance(config["projects"], dict):
            raise Issue("projects must be an object.")
        for pid, layer in config["projects"].items():
            check_layer(layer, f"projects.{pid}")
    except Issue as exc:
        raise Issue(
            f"{exc} Correct {file}, or move it aside to use the built-in defaults, which turn on "
            "Bypass permissions."
        ) from None
    return config


def save(root: Path, config: dict, previous: dict) -> None:
    """Replace config.json, only while it still holds what load() returned as previous."""
    file = root / CONFIG
    remedy = "Nothing was saved. Run the command again."

    def busy(fd):
        return f"Another orchalyst command is saving settings. {remedy}"

    def unchanged():
        if load(root) != previous:
            raise Issue(f"The settings changed since they were read. {remedy}")

    # Without the lock, another save could land between the comparison and the replacement.
    with hold_lock(file.with_suffix(".lock"), "settings", busy):
        replace_private(file, config, unchanged)


def resolve(config: dict, pid: str | None = None) -> Settings:
    """Settle every value for one project, or for all projects without an ID."""
    layers = {
        "project": config["projects"].get(pid, {}),
        "defaults": config["defaults"],
        "built-in": as_dict(BUILT_IN),
    }
    sources = {}

    def settle(key, role=None):
        for source, layer in layers.items():
            fields = layer.get(role, {}) if role else layer
            if key in fields:
                sources[f"{role}.{key}" if role else key] = source
                return fields[key]
        raise KeyError(key)

    roles = {role: Role(**{key: settle(key, role) for key in FIELDS}) for role in ALL_ROLES}
    return Settings(**roles, mode=settle("mode"), prefer=settle("prefer"), sources=sources)


def complete(fields, current):
    """Add the missing half of an agent and model, since one alone could name an odd pair."""
    agent, model = fields.get("agent"), fields.get("model")
    if model is None:
        # The agent the role already has keeps its model. A new one starts on its main family.
        fields["model"] = current.model if agent == current.agent else MAIN_FAMILY.get(agent, "")
    elif agent is None:
        known = family(model)
        if known is None:
            raise Issue(f"Cannot tell which agent runs {model}. Name it with --agent.")
        fields["agent"] = AGENTS[known]


def edit(config: dict, pid: str | None, change: Edit) -> dict:
    """Return a new config with the change made for one project, or for all without an ID.

    A reset comes first, then the mode, then the fields given for each role. A field left out is
    not stored, so it keeps following the layers below.
    """
    new = copy.deepcopy(config)
    layer = new["defaults"] if pid is None else new["projects"].setdefault(pid, {})
    if "all" in change.reset:
        layer.clear()
    for role in change.reset:
        layer.pop(role, None)
    if "worker" in change.reset:
        # Only and prefer choose the worker, so without this only Opus would become only Astra.
        layer.pop("mode", None)
        layer.pop("prefer", None)

    roles = {role: dict(fields) for role, fields in change.roles.items()}
    for fields in roles.values():
        if "model" in fields:
            fields["model"] = normalized(fields["model"])
    if change.only:
        only = normalized(change.only)
        worker = roles.setdefault("worker", {})
        if worker.setdefault("model", only) != only:
            raise Issue(f"--only {only} and the worker model {worker['model']} differ.")
        layer.update(mode="only", prefer="")
    elif change.prefer:
        worker = roles.setdefault("worker", {})
        if "model" not in worker and worker.get("agent") in (None, AGENTS.get(change.prefer)):
            worker["model"] = change.prefer
        layer.update(mode="by-task", prefer=change.prefer)
    elif change.by_task:
        if layer.get("mode") == "only" or layer.get("prefer"):
            # That mode chose this worker. One the owner set on its own stays.
            for key in ("agent", "model"):
                layer.get("worker", {}).pop(key, None)
        layer.update(mode="by-task", prefer="")

    for role, fields in roles.items():
        if "agent" in fields or "model" in fields:
            complete(fields, getattr(resolve(new, pid), role))
        layer.setdefault(role, {}).update(fields)
    for role in ALL_ROLES:
        if not layer.get(role, True):
            del layer[role]
    if pid is not None and not layer:
        del new["projects"][pid]
    check_layer(layer, "defaults" if pid is None else f"projects.{pid}")
    return new


def as_dict(s: Settings) -> dict:
    """The settings as plain mappings, ready for JSON."""
    return asdict(s)


def overview(plain: dict) -> list[tuple[str, str, str]]:
    """Rows for people from as_dict(): a label, its values, and what was changed and where."""
    places = {"defaults": "your defaults", "project": "this project"}
    sources = plain["sources"]
    rows = []
    for role in ALL_ROLES:
        changed = {}
        for key in FIELDS:
            place = places.get(sources[f"{role}.{key}"])
            if place:
                changed.setdefault(place, []).append(key)
        origin = "; ".join(f"{', '.join(keys)}: {place}" for place, keys in changed.items())
        rows.append((role, " / ".join(plain[role][key] for key in FIELDS), origin))
    chosen = "by task" + (f", prefer {plain['prefer']}" if plain["prefer"] else "")
    if plain["mode"] == "only":
        chosen = "only the configured worker"
    return [*rows, ("workers", chosen, places.get(sources["mode"], ""))]


def changed_values(old: dict, new: dict) -> list[str]:
    """What differs between two as_dict() results, one `value before -> after` line each."""
    pairs = [
        (f"{role} {key}", old[role][key], new[role][key])
        for role in ALL_ROLES
        for key in FIELDS
    ]
    # The last overview row says how workers are chosen, from the mode and the preference.
    pairs.append(("workers", overview(old)[-1][1], overview(new)[-1][1]))
    return [f"{label} {before} -> {after}" for label, before, after in pairs if before != after]


def applied_file(root, pid):
    return root / ("applied-" + hashlib.sha256(pid.encode("utf-8")).hexdigest() + ".json")


def valid_applied(record: Any, pid: str) -> bool:
    """Whether setup could have written this record for this project, in a known version.

    A backup holds a record too, and anyone can edit that, so its values are checked like
    those in config.json.
    """
    try:
        held, targets, choices = record["settings"], record["targets"], record["choices"]
        routes = [route for tier in FAMILIES for route in choices[tier]]
        # The settings, the targets and each route fit in a layer, which has the checks.
        layers = [{key: held[key] for key in held if key != "sources"}, targets]
        layers += [
            {"worker": {"agent": agent, "model": model, "effort": effort}}
            for agent, model, efforts in routes
            for effort in efforts
        ]
        for layer in layers:
            check_layer(copy.deepcopy(layer), "The record")
        roles = [*(held[name] for name in ALL_ROLES), *targets.values()]
        exact = [role["model"] for role in targets.values()] + [model for _, model, _ in routes]
        sources = resolve({"defaults": {}, "projects": {}}).sources  # One for each value.
        return (
            known_version(record)
            and record["project"] == pid
            and re.fullmatch("[a-f0-9]{64}", record["rootHash"]) is not None
            and re.fullmatch(r"\d+(\.\d+)*", record["policy"]) is not None
            and record.get("profile", PROFILES[0]) in PROFILES
            and "mode" in held
            and held["sources"].keys() == sources.keys()
            and all(value in ("project", "defaults", "built-in") for value in held["sources"].values())
            # Setup stops when one is missing, but needs none for a list of several reviewers.
            and targets.keys() | {"reviewer"} == set(ALL_ROLES)
            and all(len(role) == len(FIELDS) for role in roles)
            and all(map(pinned, exact))
            and choices.keys() == FAMILIES.keys()
            and all(isinstance(choices[tier], list) for tier in FAMILIES)
            and all(isinstance(efforts, list) and efforts for _, _, efforts in routes)
        )
    except (Issue, AttributeError, KeyError, RecursionError, TypeError, ValueError):
        return False  # It does not even have the shape of a record.


def load_applied(root: Path, pid: str) -> dict | None:
    """Read the settings last applied to a project. None if there is no record."""
    file = applied_file(root, pid)
    check_path(file)  # Outside the try: removing the file does not fix a refused path.
    try:
        record = read_private(file)
        if record is not None and not valid_applied(record, pid):
            raise Issue(f"{file} does not record settings applied to {pid}.")
    except Issue as exc:
        raise Issue(f"{exc} Remove it, then try again.") from None
    return record


def save_applied(root: Path, pid: str, record: dict | None) -> None:
    """Keep the settings just applied to a project. None removes the record."""
    file = applied_file(root, pid)
    if record is None:
        remove_private(file)
    elif valid_applied(record, pid):
        replace_private(file, record)
    else:
        raise Issue(f"Refusing to record settings that were not applied to {pid}.")
