"""Read-only prompt registry: prompts/registry.json plus prompts/<agent>/vNNN.md. Any fault raises ValueError."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field

from synapse.providers.legacy import LEGACY_MODEL  # noqa: F401  (re-exported)
from synapse.prompts.render import frozen_sections, render
from synapse.versioned import STATES, Transition, _Strict
from synapse.versioned import VERSION as _VERSION
from synapse.versioned import no_duplicate_keys as _no_duplicate_keys

PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "prompts"
_AGENT = re.compile(r"[a-z][a-z_]{0,31}")


@dataclass(frozen=True)
class Prompt:
    agent: str
    version: str
    text: str

    @property
    def version_id(self) -> str:
        return f"{self.agent}/{self.version}"


class SeedRecord(_Strict):
    """What a seed version (v001, no parent, no gate) looked like when a person last accepted it."""

    version_sha256: str  # raw bytes of the version file
    shared_sha256: str  # raw bytes of shared.md
    system_sha256: str  # the composed text the model gets
    # the frozen sections of each file: a re-record that changes them needs an explicit frozen-change reason.
    version_frozen_sha256: str | None = None
    shared_frozen_sha256: str | None = None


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
    token_system_sha256: str | None = None  # legacy: the system text alone. A count with only this is unknown
    token_input_sha256: str | None = None  # what token_count counted: system text, tool schemas and model (states.py)
    # set only by a person, through add_candidate: why this candidate's frozen sections differ from its parent's, and
    # which frozen blocks (0-based) may. The gate checks both; every other frozen block must still equal the parent's
    frozen_change: str | None = None
    frozen_blocks: list[int] = []
    token_model: str | None = None  # the model token_count was measured on; None means LEGACY_MODEL
    # per model, the verdict of a gate run on that model (decision, checks, token count, hashes, when): see regate
    model_gates: dict[str, dict] = {}
    # lineage of an optimizer-written candidate (the loop); all None on a version a person wrote
    optimizer: str | None = None
    optimizer_version: str | None = None
    dataset_sha256: str | None = None  # the scenario files the run used (loop.run.dataset_sha256)
    cost_usd: float | None = None  # model spend of the run that wrote it; None when a model had no price row


class AgentEntry(_Strict):
    versions: dict[str, VersionEntry]
    transitions: list[Transition]
    token_ceiling: int | None = Field(default=None, gt=0)  # a candidate may grow to this many tokens even past the parent's +10%


class Registry(_Strict):
    agents: dict[str, AgentEntry]


def check_names(agent: str, version: str | None = None) -> None:
    """Names are checked before any path is built from them."""
    if not _AGENT.fullmatch(agent):
        raise ValueError(f"bad agent name {agent!r}")
    if version is not None and not _VERSION.fullmatch(version):
        raise ValueError(f"{agent}: bad version name {version!r}")


SEED = "v001"


def is_seed(version: str, v: "VersionEntry") -> bool:
    """A seed is v001 with no parent and no gate; a first version that passed the gate is not one."""
    return version == SEED and v.parent is None and v.gate is None


def active_version(agent: str, entry: "AgentEntry") -> str:
    for k, v in entry.versions.items():
        if v.state == "active":
            return k
    raise ValueError(f"agent_prompt_inactive: {agent} has no active version")


def gated_models(v: VersionEntry) -> set[str]:
    """The model ids this version has been gated for: every promote verdict in model_gates, the model of its own
    promote gate (a gate written before reports carried the model counts for LEGACY_MODEL), and LEGACY_MODEL for a
    recorded seed, because a person accepted that text on that model."""
    out = {m for m, g in v.model_gates.items() if g.get("decision") == "promote"}
    if v.gate and v.gate.get("decision") == "promote":
        out.add(v.gate.get("model") or LEGACY_MODEL)
    elif v.seed is not None and v.parent is None:
        out.add(LEGACY_MODEL)
    return out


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
    except ValueError as e:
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
        shared = render(shared_bytes.decode("utf-8"))
    except ValueError as e:
        raise ValueError(f"{root / SHARED}: {e}") from e
    return Prompt(agent, version, shared + "\n\n" + own.text)


def system_sha256(prompt: Prompt) -> str:
    return sha256_hex(prompt.text.encode())


def _composed(agent: str, version: str, root: Path) -> tuple[bytes, bytes, Prompt]:
    version_bytes, shared_bytes = read_bytes(agent, version, root), read_shared(root)
    return version_bytes, shared_bytes, compose(agent, version, version_bytes, shared_bytes, root)


def frozen_sha256(raw: bytes) -> str:
    """Hash of a file's frozen sections only, in order."""
    return sha256_hex(json.dumps(frozen_sections(raw.decode("utf-8"))).encode())


def seed_record(agent: str, version: str, root: Path = PROMPTS_ROOT) -> SeedRecord:
    version_bytes, shared_bytes, prompt = _composed(agent, version, root)
    return SeedRecord(version_sha256=sha256_hex(version_bytes), shared_sha256=sha256_hex(shared_bytes),
                      system_sha256=system_sha256(prompt), version_frozen_sha256=frozen_sha256(version_bytes),
                      shared_frozen_sha256=frozen_sha256(shared_bytes))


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
    version = active_version(agent, entry)
    v = entry.versions[version]
    if is_seed(version, v):
        _check_seed(agent, version, v, root)
        return
    gate = v.gate or {}
    if gate.get("decision") != "promote" or gate.get("candidate_sha256") != raw_sha256(agent, version, root):
        raise ValueError(f"{agent}/{version}: active without a promote gate matching its file on disk")
    # built from the bytes, not through system_prompt: that loads the registry and would call this again
    if gate.get("system_sha256") != seed_record(agent, version, root).system_sha256:
        raise ValueError(f"{agent}/{version}: active without a promote gate matching its system prompt "
                         f"(the version file or {SHARED} changed since the gate)")


def validate(reg: Registry, root: Path) -> None:
    """Structure of every entry and the active-file checks of every agent."""
    _validate(reg, root, None)


def _validate(reg: Registry, root: Path, check: frozenset[str] | None) -> None:
    """`check` names the agents whose active file is hash-checked; None is all of them. The structure of the whole
    file is always checked. Only the explicit commands in states.py (record_seed, recover, status) pass less than
    what they need: tests/test_system_prompt.py shows nothing else reaches this."""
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
        # none is fine only for an agent that was never active (a studio-added candidate)
        never_active = not active and not any(t.to_state == "active" for t in entry.transitions)
        if len(active) != 1 and not never_active:
            raise ValueError(f"{agent}: needs exactly one active version, found {active}")
        if active and (check is None or agent in check):
            _check_active_gate(agent, entry, root)


def promoted_how(entry: AgentEntry, version: str) -> tuple[str, str] | None:
    """("gate" or "seed", when) for a version whose last move to active was a gate promote or a seed record: no person
    is recorded for those. None for any other move (a console release has its own record)."""
    t = next((t for t in reversed(entry.transitions) if t.version == version and t.to_state == "active"), None)
    how = None if t is None else "gate" if t.reason.startswith("gate promote") else "seed" if t.reason.startswith("seed") else None
    return (how, t.at) if how else None


def load_registry(root: Path = PROMPTS_ROOT, agent: str | None = None) -> Registry:
    """The whole file's structure is validated. The active-hash check runs for `agent`, or for every agent when none
    is named, so one stale agent does not stop another from loading."""
    return _load(root, None if agent is None else frozenset({agent}))


def _load(root: Path, check: frozenset[str] | None) -> Registry:
    path = root / "registry.json"
    try:
        reg = Registry.model_validate(json.loads(path.read_bytes(), object_pairs_hook=_no_duplicate_keys))
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: {e}") from e
    _validate(reg, root, check)
    return reg


def read_raw(agent: str, version: str, root: Path = PROMPTS_ROOT) -> str:
    check_names(agent, version)
    return (root / agent / f"{version}.md").read_text(encoding="utf-8")


def load_version(agent: str, version: str, root: Path = PROMPTS_ROOT) -> Prompt:
    check_names(agent, version)
    entry = load_registry(root, agent).agents.get(agent)
    if entry is None or version not in entry.versions:
        raise ValueError(f"{agent}/{version}: not in the registry")
    return _prompt(agent, version, root)


def load_active(agent: str, root: Path = PROMPTS_ROOT) -> Prompt:
    check_names(agent)
    entry = load_registry(root, agent).agents.get(agent)
    if entry is None:
        raise ValueError(f"{agent}: not in the registry")
    return _prompt(agent, active_version(agent, entry), root)


def _prompt(agent: str, version: str, root: Path) -> Prompt:
    return prompt_from_bytes(agent, version, read_bytes(agent, version, root), root)


def system_prompt(agent: str, version: str | None = None, root: Path = PROMPTS_ROOT) -> Prompt:
    """The one function that returns the exact instructions sent to the model: shared rules plus the version.

    The version defaults to the active one. It goes through load_registry, so every registry check runs for the agent.
    A version that is not the active one has no integrity check: the gate needs to read candidates. Workers never
    pass a version."""
    check_names(agent, version)
    entry = load_registry(root, agent).agents.get(agent)
    if entry is None:
        raise ValueError(f"{agent}: not in the registry")
    if version is None:
        version = active_version(agent, entry)
    elif version not in entry.versions:
        raise ValueError(f"{agent}/{version}: not in the registry")
    prompt = _composed(agent, version, root)[2]
    v = entry.versions[version]
    if v.state == "active":  # the check above read the files too; what is served must match what was recorded
        recorded = v.seed.system_sha256 if v.seed and is_seed(version, v) else (v.gate or {}).get(
            "system_sha256")
        if system_sha256(prompt) != recorded:
            raise ValueError(f"{agent}/{version}: files changed while loading")
    return prompt


_pins: dict = {}


def prompt_pin(agent: str, root: Path = PROMPTS_ROOT) -> dict | None:
    """The audit/trace pin of the prompt an agent runs on now: prompt_id and prompt_version, `prompt` (id/version), the hash of
    that version file (the join to the registry, since masking rewrites prompt text in traces) and the hash of the composed system
    text. None for an agent with no active registry entry (a studio-pinned agent) or any fault: a pin never stops a call.
    Cached until registry.json or shared.md changes."""
    try:
        check_names(agent)
        stamp = ((root / "registry.json").stat().st_mtime_ns, (root / SHARED).stat().st_mtime_ns)
        if (hit := _pins.get((root, agent))) and hit[0] == stamp:
            return hit[1]
        entry = _load(root, frozenset()).agents.get(agent)
        pin = None
        if entry is not None:
            version = active_version(agent, entry)
            vb, _, prompt = _composed(agent, version, root)
            pin = {"prompt_id": agent, "prompt_version": version, "prompt": f"{agent}/{version}", "prompt_sha256": sha256_hex(vb), "system_sha256": system_sha256(prompt)}
        _pins[(root, agent)] = (stamp, pin)
        return pin
    except (ValueError, OSError):
        return None
