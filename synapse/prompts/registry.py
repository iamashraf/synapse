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


class SeedRecord(_Strict):
    """What a seed version (v001, no parent, no gate) looked like when a person last accepted it."""

    version_sha256: str  # raw bytes of the version file
    shared_sha256: str  # raw bytes of shared.md
    system_sha256: str  # the composed text the model gets


class VersionEntry(_Strict):
    parent: str | None
    run: str
    scores: dict[str, float]
    token_count: int | None
    state: str
    state_changed_at: str
    replaced: str | None
    gate: dict | None
    seed: SeedRecord | None = None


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


SHARED = "shared.md"


def read_shared(root: Path = PROMPTS_ROOT) -> bytes:
    path = root / SHARED
    try:
        return path.read_bytes()
    except OSError as e:
        raise ValueError(f"{path}: {e}") from e


def compose(agent: str, version: str, version_bytes: bytes, shared_bytes: bytes, root: Path = PROMPTS_ROOT) -> Prompt:
    """The text the model gets: the shared spoken rules, a blank line, then the version."""
    own = prompt_from_bytes(agent, version, version_bytes, root)
    try:
        shared = render(shared_bytes.decode("utf-8"))  # UnicodeDecodeError is a ValueError
    except ValueError as e:
        raise ValueError(f"{root / SHARED}: {e}") from e
    return Prompt(agent, version, shared + "\n\n" + own.text)


def system_sha256(prompt: Prompt) -> str:
    return sha256_hex(prompt.text.encode())


def _composed(agent: str, version: str, root: Path) -> tuple[bytes, bytes, Prompt]:
    version_bytes, shared_bytes = read_bytes(agent, version, root), read_shared(root)  # one read of each
    return version_bytes, shared_bytes, compose(agent, version, version_bytes, shared_bytes, root)


def seed_record(agent: str, version: str, root: Path = PROMPTS_ROOT) -> SeedRecord:
    version_bytes, shared_bytes, prompt = _composed(agent, version, root)
    return SeedRecord(version_sha256=sha256_hex(version_bytes), shared_sha256=sha256_hex(shared_bytes),
                      system_sha256=system_sha256(prompt))


def _check_seed(agent: str, version: str, v: "VersionEntry", root: Path) -> None:
    if v.seed is None:
        raise ValueError(f"{agent}/{version}: seed has no recorded system hash; run record-seed")
    now = seed_record(agent, version, root)
    changed = [name for name, same in ((f"{agent}/{version}.md", now.version_sha256 == v.seed.version_sha256),
                                       (SHARED, now.shared_sha256 == v.seed.shared_sha256)) if not same]
    if changed or now.system_sha256 != v.seed.system_sha256:
        raise ValueError(f"{agent}/{version}: seed changed since its system hash was recorded "
                         f"({', '.join(changed) or 'rendered text'}); review, then run record-seed")


def _check_active_gate(agent: str, entry: AgentEntry, root: Path) -> None:
    """The seed (v001, no parent) needs its recorded system hash to match; any other active version needs a stored
    promote gate matching its file and its composed system text.

    The parent's hash is checked at promotion only, so editing a retired file never stops loads."""
    version = next(k for k, v in entry.versions.items() if v.state == "active")
    v = entry.versions[version]
    if version == SEED and v.parent is None:
        _check_seed(agent, version, v, root)
        return
    gate = v.gate or {}
    if gate.get("decision") != "promote" or gate.get("candidate_sha256") != raw_sha256(agent, version, root):
        raise ValueError(f"{agent}/{version}: active without a promote gate matching its file on disk")
    # built from the bytes, not through system_prompt: that loads the registry and would call this again
    if gate.get("system_sha256") != seed_record(agent, version, root).system_sha256:
        raise ValueError(f"{agent}/{version}: active without a promote gate matching its system prompt "
                         f"(the version file or {SHARED} changed since the gate)")


def validate(reg: Registry, root: Path, check_active: bool = True) -> None:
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
        if check_active:  # False only while a seed is being re-recorded: files that moved are what is being accepted
            _check_active_gate(agent, entry, root)


def _no_duplicate_keys(pairs: list) -> dict:
    keys = [k for k, _ in pairs]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise ValueError(f"duplicate key {dupes}")
    return dict(pairs)


def load_registry(root: Path = PROMPTS_ROOT, check_active: bool = True) -> Registry:
    path = root / "registry.json"
    try:
        reg = Registry.model_validate(json.loads(path.read_bytes(), object_pairs_hook=_no_duplicate_keys))
    except (OSError, ValueError) as e:  # ValueError covers bad JSON, duplicate keys and ValidationError
        raise ValueError(f"{path}: {e}") from e
    validate(reg, root, check_active)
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


def system_prompt(agent: str, version: str | None = None, root: Path = PROMPTS_ROOT) -> Prompt:
    """The one function that returns the exact instructions sent to the model: shared rules plus the version.

    The version defaults to the active one. It goes through load_registry, so every registry check runs."""
    check_names(agent, version)
    entry = load_registry(root).agents.get(agent)
    if entry is None:
        raise ValueError(f"{agent}: not in the registry")
    if version is None:
        version = next(k for k, v in entry.versions.items() if v.state == "active")
    elif version not in entry.versions:
        raise ValueError(f"{agent}/{version}: not in the registry")
    return _composed(agent, version, root)[2]
