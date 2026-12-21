"""What each role should run: the built-in defaults, the owner's changes and how they resolve.

`config.json` in the state folder holds only what the owner changed, as one layer for all
projects and one per project: `{"version": 1, "defaults": LAYER, "projects": {ID: LAYER}}`.
A layer maps a role to the fields it overrides, plus `mode` and `prefer`. The first match wins:
the project's layer, the layer for all projects, the built-in default.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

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
ALL_ROLES = ("orchestrator", "worker", "reviewer")
FIELDS = ("agent", "model", "effort", "approval")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
APPROVALS = ("default", "accept-edits", "auto", "bypass-permissions", "keep")
MAIN_FAMILY = {"claude-code": "opus", "codex": "astra"}
LINES = {"opus": ("opus", "sonnet", "haiku"), "astra": ("astra", "sol", "terra")}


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
    raise NotImplementedError


def pinned(model: str) -> bool:
    """Whether the model is one exact ID, not a family that follows its newest version."""
    raise NotImplementedError


def load(root: Path) -> dict:
    """Read config.json. A missing file gives the empty config, a damaged one raises Issue."""
    raise NotImplementedError


def save(root: Path, config: dict, previous: dict) -> None:
    """Replace config.json, only while it still holds what load() returned as previous."""
    raise NotImplementedError


def resolve(config: dict, pid: str | None = None) -> Settings:
    """Settle every value for one project, or for all projects without an ID."""
    raise NotImplementedError


def edit(config: dict, pid: str | None, change: Edit) -> dict:
    """Return a new config with the change made for one project, or for all without an ID."""
    raise NotImplementedError


def as_dict(s: Settings) -> dict:
    """The settings as plain mappings, ready for JSON."""
    raise NotImplementedError


def load_applied(root: Path, pid: str) -> dict | None:
    """Read the settings last applied to a project. None if there is no record."""
    raise NotImplementedError


def save_applied(root: Path, pid: str, record: dict | None) -> None:
    """Keep the settings just applied to a project. None removes the record."""
    raise NotImplementedError
