"""Registry state changes. Each returns a Change; the caller commits Change.files with Change.message. No git here."""
import contextlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from synapse.evals.cases import load_cases  # case files only: no Claude code
from synapse.prompts.registry import (PROMPTS_ROOT, SEED, AgentEntry, Registry, Transition, VersionEntry, check_names,
                                      compose, decode_raw, load_registry, read_bytes, read_raw, read_shared,
                                      seed_record, sha256_hex, system_sha256, validate)
from synapse.prompts.render import frozen_intact

MAX_RAW_BYTES = 32_768
# what the registry keeps of a gate report; replies stay in the run report under results/
GATE_FIELDS = ("agent", "candidate", "parent", "frozen_intact", "checks", "tokens_ok", "held_out", "red_team",
               "decision", "reasons", "candidate_sha256", "parent_sha256", "system_sha256")
TOKEN_LIMIT_RATIO = 1.10  # starting value: a candidate's prompt may be at most 10% more tokens than its parent's


def tokens_within_limit(candidate: int | None, parent: int | None) -> bool | None:
    """None when either count is unknown."""
    return None if candidate is None or parent is None else candidate <= parent * TOKEN_LIMIT_RATIO


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Change:
    """`message` carries free text (the reason): pass it to git as one argument, never through a shell."""

    agent: str
    version: str
    from_state: str | None
    to_state: str | None
    files: tuple[Path, ...]
    message: str


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


# shortcut: one writer at a time is assumed (no file lock); add a lock if the loop and a person can write at once
def _save(reg: Registry, root: Path, check_active: bool = True) -> None:
    data = reg.model_dump(mode="json")
    validate(Registry.model_validate(data), root, check_active)  # an invalid registry is never written
    _write_atomic(root / "registry.json", (json.dumps(data, indent=2) + "\n").encode())


def _entry(reg: Registry, agent: str) -> AgentEntry:
    check_names(agent)
    if agent not in reg.agents:
        raise ValueError(f"{agent}: not in the registry")
    return reg.agents[agent]


def _version(entry: AgentEntry, agent: str, version: str) -> VersionEntry:
    check_names(agent, version)
    if version not in entry.versions:
        raise ValueError(f"{agent}/{version}: not in the registry")
    return entry.versions[version]


def _active(entry: AgentEntry) -> str:
    return next(k for k, v in entry.versions.items() if v.state == "active")


def _move(entry: AgentEntry, version: str, to: str, reason: str, at: str) -> None:
    v = entry.versions[version]
    entry.transitions.append(Transition(version=version, from_state=v.state, to_state=to, at=at, reason=reason))
    v.state, v.state_changed_at = to, at


def _stamp(now: Callable[[], datetime]) -> str:
    return now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stored_gate(gate: dict) -> dict:
    kept = {k: gate[k] for k in GATE_FIELDS if k in gate}
    kept["cases"] = [{k: c.get(k) for k in ("id", "outcome", "tokens")} for c in gate.get("cases") or []]
    return kept


def _check_promote(gate: dict | None, agent: str, version: str, entry: AgentEntry, root: Path) -> None:
    """A gate dict that only claims "promote" is not enough: every condition is re-checked here."""
    if not gate:
        raise ValueError(f"{agent}/{version}: promotion needs a gate report")
    active = _active(entry)
    cases = gate.get("cases")
    ids = [c.get("id") for c in cases if isinstance(c, dict)] if isinstance(cases, list) else []
    expected_ids = {c.id for c in load_cases(agent, root)}
    cand_bytes, parent_bytes = read_bytes(agent, version, root), read_bytes(agent, active, root)  # one read each
    problems = [name for name, ok in (
        ("agent", gate.get("agent") == agent),
        ("candidate", gate.get("candidate") == version),
        ("parent", gate.get("parent") == active and entry.versions[version].parent == active),
        ("decision", gate.get("decision") == "promote"),
        ("checks", gate.get("checks") == "pass"),
        *((k, gate.get(k) is True) for k in ("frozen_intact", "held_out", "red_team")),
        # recomputed from the registry's counts, not taken from the claim
        ("tokens_ok", gate.get("tokens_ok") is True and tokens_within_limit(
            entry.versions[version].token_count, entry.versions[active].token_count) is True),
        # at least one case, and every case passed: a flaky soft fail is not a pass for promotion
        ("cases", isinstance(cases, list) and bool(cases)
         and all(isinstance(c, dict) and c.get("outcome") == "pass" for c in cases)),
        # exactly the checks folder's cases: no unknown, missing, duplicate or id-less entry
        ("case ids", len(ids) == len(cases or []) and all(isinstance(i, str) and i for i in ids)
         and len(ids) == len(set(ids)) and set(ids) == expected_ids),
        # the graded text is the text on disk
        ("candidate_sha256", gate.get("candidate_sha256") == sha256_hex(cand_bytes)),
        ("parent_sha256", gate.get("parent_sha256") == sha256_hex(parent_bytes)),
        # the graded text includes the shared rules: a shared.md edit after the gate voids it
        ("system_sha256", gate.get("system_sha256") == system_sha256(compose(agent, version, cand_bytes,
                                                                             read_shared(root), root))),
    ) if not ok]
    if not problems and not frozen_intact(decode_raw(agent, version, cand_bytes, root),
                                          decode_raw(agent, active, parent_bytes, root)):
        problems.append("frozen sections changed on disk")
    if problems:
        raise ValueError(f"{agent}/{version}: gate does not allow promotion: {', '.join(problems)}")


def add_candidate(agent: str, raw: str, parent: str, run: str, token_count: int | None, *, root: Path = PROMPTS_ROOT,
                  now: Callable[[], datetime] = utcnow) -> Change:
    reg = load_registry(root)
    entry = _entry(reg, agent)
    _version(entry, agent, parent)
    if len(raw.encode()) > MAX_RAW_BYTES:
        raise ValueError(f"{agent}: candidate is over {MAX_RAW_BYTES} bytes")
    if not frozen_intact(raw, read_raw(agent, parent, root)):
        raise ValueError(f"{agent}: candidate changes the frozen sections of {parent}")
    n = max(int(k[1:]) for k in entry.versions) + 1
    version = f"v{n:03d}"
    check_names(agent, version)  # refuses v1000
    at = _stamp(now)
    entry.versions[version] = VersionEntry(parent=parent, run=run, scores={}, token_count=token_count,
                                           state="candidate", state_changed_at=at, replaced=None, gate=None)
    entry.transitions.append(Transition(version=version, from_state=None, to_state="candidate", at=at,
                                        reason=f"candidate from run {run}"))
    path = root / agent / f"{version}.md"
    f = open(path, "x", encoding="utf-8", newline="")  # "x": never overwrite; if it exists, nothing here is ours
    try:
        with f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())  # on disk before the registry points at it
        _save(reg, root)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return Change(agent, version, None, "candidate", (path, root / "registry.json"),
                  f"prompts: {agent} {version} added as candidate (run {run})")


def change_state(agent: str, version: str, to: str, reason: str, *, gate: dict | None = None,
                 root: Path = PROMPTS_ROOT, now: Callable[[], datetime] = utcnow) -> Change:
    reg = load_registry(root)
    entry = _entry(reg, agent)
    v = _version(entry, agent, version)
    frm, at = v.state, _stamp(now)
    if (frm, to) == ("candidate", "active"):
        _check_promote(gate, agent, version, entry, root)
        old = _active(entry)
        _move(entry, version, "active", reason, at)
        _move(entry, old, "retired", f"replaced by {version}", at)
        v.replaced, v.gate = old, _stored_gate(gate)
    elif (frm, to) == ("candidate", "rejected"):
        _move(entry, version, "rejected", reason, at)
        if gate:
            v.gate = _stored_gate(gate)
    else:
        raise ValueError(f"{agent}/{version}: cannot move {frm} -> {to}")
    _save(reg, root)
    return Change(agent, version, frm, to, (root / "registry.json",), f"prompts: {agent} {version} {frm} -> {to} ({reason})")


def rollback(agent: str, reason: str, *, root: Path = PROMPTS_ROOT, now: Callable[[], datetime] = utcnow) -> Change:
    reg = load_registry(root)
    entry = _entry(reg, agent)
    active = _active(entry)
    prev = entry.versions[active].replaced
    if prev is None or entry.versions[prev].state != "retired":
        raise ValueError("no previous active version")
    at = _stamp(now)
    _move(entry, active, "rejected", reason, at)
    _move(entry, prev, "active", f"rollback from {active}", at)
    _save(reg, root)
    return Change(agent, active, "active", "rejected", (root / "registry.json",),
                  f"prompts: {agent} rollback {active} -> {prev} ({reason})")


def record_measurement(agent: str, version: str, *, token_count: int | None = None,
                       scores: dict[str, float] | None = None, root: Path = PROMPTS_ROOT) -> Change:
    reg = load_registry(root)
    entry = _entry(reg, agent)
    v = _version(entry, agent, version)
    if token_count is not None:
        v.token_count = token_count
    v.scores.update(scores or {})
    _save(reg, root)
    return Change(agent, version, v.state, v.state, (root / "registry.json",),
                  f"prompts: {agent} {version} measurement recorded")


def record_seed(agent: str, *, root: Path = PROMPTS_ROOT) -> Change:
    """Record the active seed's system hash: for a new seed, or after a deliberate edit to shared.md or the seed file.

    Run it as `python -m synapse.prompts.states record-seed <agent>`: that import path loads no worker, so it works
    while a seed is refused. Never automatic at load. The registry is read without the active-file checks so a changed seed can be re-recorded."""
    reg = load_registry(root, check_active=False)
    entry = _entry(reg, agent)
    version = _active(entry)
    v = entry.versions[version]
    if version != SEED or v.parent is not None:
        raise ValueError(f"{agent}/{version}: only the active seed is recorded this way; other versions use the gate")
    v.seed = seed_record(agent, version, root)
    _save(reg, root, check_active=False)  # other agents may be waiting too; each still refuses at load
    return Change(agent, version, v.state, v.state, (root / "registry.json",),
                  f"prompts: {agent} {version} seed system hash recorded")


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] != ["record-seed"] or len(sys.argv) != 3:
        sys.exit("usage: python -m synapse.prompts.states record-seed <agent>")
    print(record_seed(sys.argv[2]).message)
