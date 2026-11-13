"""Read-only prompt registry: prompts/registry.json plus prompts/<agent>/vNNN.md. Any fault raises ValueError."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from synapse.prompts.render import render

PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "prompts"
STATES = ("candidate", "active", "retired", "rejected")
_AGENT = re.compile(r"[a-z][a-z_]{0,31}")
_VERSION = re.compile(r"v[0-9]{3}")  # not \d: that also matches non-ASCII digits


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


SEED = "v001"


def read_bytes(agent: str, version: str, root: Path = PROMPTS_ROOT) -> bytes:
    """One read of a version file. Callers that hash and use the text take both from this one buffer."""
    check_names(agent, version)
    path = root / agent / f"{version}.md"
    try:
        return path.read_bytes()
    except OSError as e:
        raise ValueError(f"{path}: {e}") from e


def decode_raw(agent: str, version: str, data: bytes, root: Path = PROMPTS_ROOT) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{root / agent / f'{version}.md'}: {e}") from e


def prompt_from_bytes(agent: str, version: str, data: bytes, root: Path = PROMPTS_ROOT) -> Prompt:
    raw = decode_raw(agent, version, data, root)
    try:
        return Prompt(agent, version, render(raw))
    except ValueError as e:  # bad markers
        raise ValueError(f"{root / agent / f'{version}.md'}: {e}") from e


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def raw_sha256(agent: str, version: str, root: Path = PROMPTS_ROOT) -> str:
    """Hash of the version file's bytes; a gate report is tied to the exact text it graded."""
    return sha256_hex(read_bytes(agent, version, root))


def _check_active_gate(agent: str, entry: AgentEntry, root: Path) -> None:
    """Only v001 with no parent may be active without a stored promote gate matching the active file.

    The parent's hash is checked at promotion only, so editing a retired file never stops loads."""
    version = next(k for k, v in entry.versions.items() if v.state == "active")
    v = entry.versions[version]
    if version == SEED and v.parent is None:
        return
    gate = v.gate or {}
    if gate.get("decision") != "promote" or gate.get("candidate_sha256") != raw_sha256(agent, version, root):
        raise ValueError(f"{agent}/{version}: active without a promote gate matching its file on disk")


def validate(reg: Registry, root: Path) -> None:
    for agent, entry in reg.agents.items():
        check_names(agent)
        if SEED not in entry.versions:
            raise ValueError(f"{agent}: no {SEED} seed version")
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
        _check_active_gate(agent, entry, root)


def _no_duplicate_keys(pairs: list) -> dict:
    keys = [k for k, _ in pairs]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise ValueError(f"duplicate key {dupes}")
    return dict(pairs)


def load_registry(root: Path = PROMPTS_ROOT) -> Registry:
    path = root / "registry.json"
    try:
        reg = Registry.model_validate(json.loads(path.read_bytes(), object_pairs_hook=_no_duplicate_keys))
    except (OSError, ValueError) as e:  # ValueError covers bad JSON, duplicate keys and ValidationError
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
    return _prompt(agent, version, root)


def load_active(agent: str, root: Path = PROMPTS_ROOT) -> Prompt:
    check_names(agent)
    entry = load_registry(root).agents.get(agent)
    if entry is None:
        raise ValueError(f"{agent}: not in the registry")
    version = next(k for k, v in entry.versions.items() if v.state == "active")
    return _prompt(agent, version, root)


def _prompt(agent: str, version: str, root: Path) -> Prompt:
    return prompt_from_bytes(agent, version, read_bytes(agent, version, root), root)
