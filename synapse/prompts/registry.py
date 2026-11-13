"""Read-only prompt registry: prompts/registry.json plus prompts/<agent>/vNNN.md. Any fault raises ValueError."""
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from synapse.prompts.render import render

PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "prompts"
STATES = ("candidate", "active", "retired", "rejected")
_AGENT = re.compile(r"[a-z][a-z_]{0,31}")
_VERSION = re.compile(r"v\d{3}")


@dataclass(frozen=True)
class Prompt:
    agent: str
    version: str
    text: str

    @property
    def version_id(self) -> str:
        return f"{self.agent}/{self.version}"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VersionEntry(_Strict):
    parent: str | None
    run: str
    scores: dict[str, float]
    token_count: int | None
    state: str
    state_changed_at: str
    replaced: str | None
    gate: dict | None


class Transition(_Strict):
    version: str
    from_state: str | None
    to_state: str
    at: str
    reason: str


class AgentEntry(_Strict):
    versions: dict[str, VersionEntry]
    transitions: list[Transition]


class Registry(_Strict):
    agents: dict[str, AgentEntry]


def check_names(agent: str, version: str | None = None) -> None:
    """Names are checked before any path is built from them."""
    if not _AGENT.fullmatch(agent):
        raise ValueError(f"bad agent name {agent!r}")
    if version is not None and not _VERSION.fullmatch(version):
        raise ValueError(f"{agent}: bad version name {version!r}")


def validate(reg: Registry, root: Path) -> None:
    for agent, entry in reg.agents.items():
        check_names(agent)
        for version, v in entry.versions.items():
            check_names(agent, version)
            if v.state not in STATES:
                raise ValueError(f"{agent}/{version}: unknown state {v.state!r}")
            for field in ("parent", "replaced"):
                ref = getattr(v, field)
                if ref is not None and ref not in entry.versions:
                    raise ValueError(f"{agent}/{version}: {field} {ref!r} is not a version")
            if not (root / agent / f"{version}.md").is_file():
                raise ValueError(f"{agent}/{version}: missing file {root / agent / f'{version}.md'}")
        for t in entry.transitions:
            if t.version not in entry.versions or t.to_state not in STATES or t.from_state not in (None, *STATES):
                raise ValueError(f"{agent}/{t.version}: bad transition {t.from_state!r} -> {t.to_state!r}")
        active = [k for k, v in entry.versions.items() if v.state == "active"]
        if len(active) != 1:
            raise ValueError(f"{agent}: needs exactly one active version, found {active}")


def load_registry(root: Path = PROMPTS_ROOT) -> Registry:
    path = root / "registry.json"
    try:
        reg = Registry.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as e:
        raise ValueError(f"{path}: {e}") from e
    validate(reg, root)
    return reg


def read_raw(agent: str, version: str, root: Path = PROMPTS_ROOT) -> str:
    check_names(agent, version)
    return (root / agent / f"{version}.md").read_text(encoding="utf-8")


def load_version(agent: str, version: str, root: Path = PROMPTS_ROOT) -> Prompt:
    check_names(agent, version)
    entry = load_registry(root).agents.get(agent)
    if entry is None or version not in entry.versions:
        raise ValueError(f"{agent}/{version}: not in the registry")
    return Prompt(agent, version, render(read_raw(agent, version, root)))


def load_active(agent: str, root: Path = PROMPTS_ROOT) -> Prompt:
    check_names(agent)
    entry = load_registry(root).agents.get(agent)
    if entry is None:
        raise ValueError(f"{agent}: not in the registry")
    version = next(k for k, v in entry.versions.items() if v.state == "active")
    return Prompt(agent, version, render(read_raw(agent, version, root)))
