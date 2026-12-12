"""The flow registry: flows/registry.json, flows/<flow>/vNNN.yaml (or .json), flows/audit.jsonl.

A version file is immutable once added. A state change is written to registry.json first and to the audit log second;
if the audit write fails the registry is put back, so no change exists without its row. Every action names an actor
and a channel (`shell` until the studio exists)."""
import contextlib
import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, Field

from synapse.flow import loader
from synapse.flow.catalogue import Catalogue
from synapse.flow.loader import FlowFormatError
from synapse.flow.lock import flow_lock, locked
from synapse.flow.model import FLOW_ID
from synapse.flow.connectors import ConnectorExportError, publish_catalogue
from synapse.flow.validate import Issue, validate, validate_structure
from synapse.versioned import STATES, Transition, _Strict, no_duplicate_keys, stamp, utcnow, write_atomic
from synapse.versioned import VERSION as _VERSION

FLOWS_ROOT = Path(__file__).resolve().parents[2] / "flows"
ENTRYPOINTS = "entrypoints.json"
ZERO = "0" * 64
_ACTOR = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
_CHANNEL = re.compile(r"[a-z][a-z_]{0,15}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ROW_KEYS = frozenset({"seq", "at", "actor", "channel", "action", "flow", "version", "sha256", "reason", "prev"})


class FlowRegistryError(ValueError):
    """The registry or a version file is not what was recorded. Never served around."""


class CallTargetDamaged(FlowRegistryError):
    """The active version of a flow that a call step hands to is not what was recorded: that flow is damaged, not the
    version that calls it."""


class AuditChainError(ValueError):
    pass


class PublishRefused(ValueError):
    """A change the gate refused. `reasons` are stable names (see gate.reasons_for); `issues` carry the detail."""

    def __init__(self, reasons: tuple[str, ...], message: str, issues: tuple[Issue, ...] = ()):
        super().__init__(f"{', '.join(reasons)}: {message}")
        self.reasons, self.issues = reasons, issues

    @property
    def reason(self) -> str:
        return self.reasons[0]


class VersionEntry(_Strict):
    state: str
    sha256: str  # of the canonical document (loader.sha256), so a reformat is harmless
    file_sha256: str  # of the file's bytes, so any edit on disk is seen
    parent: str | None
    state_changed_at: str
    replaced: str | None
    gate: dict | None
    by: str  # actor of the latest action on this version
    channel: str
    approval: str | None = None  # None from the shell; the studio fills it


class FlowEntry(_Strict):
    versions: dict[str, VersionEntry]
    transitions: list[Transition]


class FlowRegistry(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)
    schema_: Literal[1] = Field(alias="schema", default=1)
    flows: dict[str, FlowEntry] = {}


@dataclass(frozen=True)
class Change:
    """`message` carries free text (the reason): pass it to git as one argument, never through a shell."""

    flow: str
    version: str
    from_state: str | None
    to_state: str | None
    files: tuple[Path, ...]
    message: str


Clock = Callable[[], datetime]


def check_names(flow: str, version: str | None = None) -> None:
    """Names are checked before any path is built from them."""
    if not FLOW_ID.fullmatch(flow):
        raise ValueError(f"bad flow name {flow[:40]!r}")
    if version is not None and not _VERSION.fullmatch(version):
        raise ValueError(f"{flow}: bad version name {version[:40]!r}")


def _who(actor: str, channel: str) -> None:
    if not _ACTOR.fullmatch(actor) or not _CHANNEL.fullmatch(channel):
        raise ValueError("bad actor or channel")


def one_line(reason: str) -> str:
    reason = reason.strip()
    if not 1 <= len(reason) <= 200 or _CONTROL.search(reason):
        raise ValueError("a reason is one line of 1 to 200 characters with no control characters")
    return reason


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- audit -----------------------------------------------------------------------------------------------------

def _audit_path(root: Path) -> Path:
    return root / "audit.jsonl"


def _audit_lines(root: Path) -> list[bytes]:
    try:
        data = _audit_path(root).read_bytes()
    except FileNotFoundError:
        return []
    return data.split(b"\n")[:-1] if data.endswith(b"\n") else data.split(b"\n")  # a torn last line fails verify


def audit_head(root: Path = FLOWS_ROOT) -> str:
    lines = _audit_lines(root)
    return _sha(lines[-1]) if lines else ZERO


def audit_rows(root: Path = FLOWS_ROOT) -> list[dict]:
    """The rows, for display. Call verify_audit first: this does not check the chain."""
    return [json.loads(line) for line in _audit_lines(root)]


def audit_count(root: Path = FLOWS_ROOT) -> int:
    return len(_audit_lines(root))


def verify_audit(root: Path = FLOWS_ROOT) -> str:
    """Raises on a broken chain; returns the head. The chain has no key: it detects damage, not tampering by the
    shell user. Git history is the anchor, and call-state logs the head each time it loads a snapshot."""
    prev = ZERO
    for n, line in enumerate(_audit_lines(root), 1):
        try:
            row = json.loads(line, object_pairs_hook=no_duplicate_keys)
        except ValueError as e:
            raise AuditChainError(f"audit line {n}: not JSON") from e
        if not isinstance(row, dict) or set(row) != _ROW_KEYS or row["seq"] != n or row["prev"] != prev:
            raise AuditChainError(f"audit line {n}: chain broken")
        prev = _sha(line)
    return prev


def append_audit_rows(root: Path, rows: list[dict], *, now: Clock, actor: str, channel: str) -> str:
    """Append rows in one write, the chain computed in one pass. Each row carries action, flow, version, sha256 and reason.
    Append-only: the file is never rewritten. Returns the new head."""
    _who(actor, channel)
    lines = _audit_lines(root)
    prev, seq = (_sha(lines[-1]) if lines else ZERO), len(lines)
    out = []
    for r in rows:
        seq += 1
        row = {"seq": seq, "at": stamp(now), "actor": actor, "channel": channel, **r, "prev": prev}
        line = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        out.append(line)
        prev = _sha(line)
    root.mkdir(parents=True, exist_ok=True)
    with open(_audit_path(root), "ab") as f:
        f.write(b"".join(line + b"\n" for line in out))
        f.flush()
        os.fsync(f.fileno())
    return prev


def append_audit(root: Path, *, now: Clock, actor: str, channel: str, action: str, flow: str, version: str,
                 sha256: str, reason: str) -> str:
    """Append one row. Returns the new head."""
    return append_audit_rows(root, [{"action": action, "flow": flow, "version": version, "sha256": sha256, "reason": reason}],
                             now=now, actor=actor, channel=channel)


# ---- registry --------------------------------------------------------------------------------------------------

def _registry_path(root: Path) -> Path:
    return root / "registry.json"


def _find_file(root: Path, flow: str, version: str) -> Path:
    check_names(flow, version)
    found = [p for p in (root / flow / f"{version}.yaml", root / flow / f"{version}.json") if p.is_file()]
    if len(found) != 1:
        raise FlowRegistryError(f"{flow}/{version}: expected one version file, found {len(found)}")
    return found[0]


def _check_structure(reg: FlowRegistry) -> None:
    for flow, entry in reg.flows.items():
        check_names(flow)
        for version, v in entry.versions.items():
            check_names(flow, version)
            if v.state not in STATES:
                raise FlowRegistryError(f"{flow}/{version}: unknown state {v.state!r}")
            for ref in (v.parent, v.replaced):
                if ref is not None and ref not in entry.versions:
                    raise FlowRegistryError(f"{flow}/{version}: {ref!r} is not a version")
        for t in entry.transitions:
            if t.version not in entry.versions or t.to_state not in STATES or t.from_state not in (None, *STATES):
                raise FlowRegistryError(f"{flow}/{t.version}: bad transition {t.from_state!r} -> {t.to_state!r}")
        active = [k for k, v in entry.versions.items() if v.state == "active"]
        if len(active) > 1:
            raise FlowRegistryError(f"{flow}: more than one active version: {active}")


def _read_registry(root: Path, *, missing_ok: bool = False) -> FlowRegistry:
    path = _registry_path(root)
    try:
        raw = json.loads(path.read_bytes(), object_pairs_hook=no_duplicate_keys)
        reg = FlowRegistry.model_validate(raw)
    except FileNotFoundError:
        if missing_ok:
            return FlowRegistry()
        raise FlowRegistryError(f"{path.name}: missing") from None
    except (OSError, ValueError) as e:  # ValueError covers bad JSON, duplicate keys and ValidationError
        raise FlowRegistryError(f"{path.name}: {str(e)[:200]}") from e
    _check_structure(reg)
    return reg


def _dump(reg: FlowRegistry) -> bytes:
    return (json.dumps(reg.model_dump(mode="json"), indent=2) + "\n").encode()


def _entry(reg: FlowRegistry, flow: str) -> FlowEntry:
    check_names(flow)
    if flow not in reg.flows:
        raise FlowRegistryError(f"{flow}: not in the registry")
    return reg.flows[flow]


def _version(entry: FlowEntry, flow: str, version: str) -> VersionEntry:
    check_names(flow, version)
    if version not in entry.versions:
        raise FlowRegistryError(f"{flow}/{version}: not in the registry")
    return entry.versions[version]


def _active(entry: FlowEntry) -> str | None:
    return next((k for k, v in entry.versions.items() if v.state == "active"), None)


def read(flow: str, version: str, root: Path = FLOWS_ROOT):
    """The version's document, read once and checked against what the registry recorded for it."""
    entry = _version(_entry(_read_registry(root), flow), flow, version)
    return _read_checked(root, flow, version, entry)[0]


def active_docs(root: Path = FLOWS_ROOT):
    """flow id -> its active document, or None: what a call step would hand the call to today."""
    reg = _read_registry(root, missing_ok=True)

    def find(flow: str):
        entry = reg.flows.get(flow)
        active = _active(entry) if entry else None
        if not active:
            return None
        try:
            return _read_checked(root, flow, active, entry.versions[active])[0]
        except FlowRegistryError as e:
            raise CallTargetDamaged(f"call target {e}") from e
    return find


def call_targets(bodies, root: Path = FLOWS_ROOT):
    """active_docs with the studio's active flows first, as call-state resolves a line (studio bundle, then flows/).
    `bodies(flow)` is the studio's active body of that flow, or None. A studio body that no longer loads is damaged."""
    registry = active_docs(root)

    def find(flow: str):
        body = bodies(flow)
        if body is None:
            return registry(flow)
        try:
            return loader.load_text(json.dumps(body), fmt="json")
        except (ValueError, RecursionError):  # FlowFormatError is a ValueError
            raise CallTargetDamaged(f"call target {flow}: the studio's active version does not load") from None
    return find


def _read_checked(root: Path, flow: str, version: str, v: VersionEntry):
    path = _find_file(root, flow, version)
    try:
        doc, raw = loader.load_file(path)
    except FlowFormatError as e:
        raise FlowRegistryError(f"{flow}/{version}: {e}") from e
    if _sha(raw) != v.file_sha256 or loader.sha256(doc) != v.sha256 or doc.flow != flow:
        raise FlowRegistryError(f"{flow}/{version}: the file changed since it was recorded")
    return doc, raw


def load_registry(root: Path = FLOWS_ROOT) -> FlowRegistry:
    """Every version file is checked against its recorded hashes, and every active version's structure is validated again.
    What its agents may do is checked against the studio's agents where they are known: at publish, and at call start."""
    reg = _read_registry(root)
    for flow, entry in reg.flows.items():
        for version, v in entry.versions.items():
            doc, _ = _read_checked(root, flow, version, v)
            if v.state == "active":
                if issues := validate_structure(doc):
                    raise FlowRegistryError(f"{flow}/{version}: active but invalid: "
                                            f"{', '.join(sorted({i.code for i in issues}))}")
    return reg


def list_flows(root: Path = FLOWS_ROOT) -> list[dict]:
    reg = _read_registry(root)
    return [{"flow": flow, "active": _active(e),
             "versions": [{"version": k, "state": v.state, "sha256": v.sha256, "actor": v.by, "channel": v.channel,
                           "at": v.state_changed_at} for k, v in sorted(e.versions.items())]}
            for flow, e in sorted(reg.flows.items())]


# ---- changes ---------------------------------------------------------------------------------------------------

def _move(entry: FlowEntry, version: str, to: str, reason: str, at: str) -> None:
    v = entry.versions[version]
    entry.transitions.append(Transition(version=version, from_state=v.state, to_state=to, at=at, reason=reason))
    v.state, v.state_changed_at = to, at


def _restore(path: Path, old: bytes | None) -> None:
    if old is None:
        path.unlink(missing_ok=True)
    else:
        write_atomic(path, old)


def _snapshot(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _commit(reg: FlowRegistry, root: Path, audit: Callable[[], None]) -> None:
    """Write the registry, then run `audit`; if either fails the registry on disk is put back."""
    _check_structure(FlowRegistry.model_validate(reg.model_dump(mode="json")))  # an invalid registry is never written
    path = _registry_path(root)
    with flow_lock(root):
        old = _snapshot(path)
        root.mkdir(parents=True, exist_ok=True)
        write_atomic(path, _dump(reg))
        try:
            audit()
        except BaseException:
            _restore(path, old)
            raise


@locked
def add_candidate(flow: str, text: str, *, fmt: Literal["yaml", "json"], actor: str, channel: str,
                  cat: Catalogue, now: Clock = utcnow, root: Path = FLOWS_ROOT, version: str | None = None) -> Change:
    """Validate `text` against `cat` and store it as the next version (or `version`, which must be new). A version that exists
    is immutable: the same content again is a no-op, different content is refused. `cat` is the studio's flow catalogue; one
    in load mode (connectors None) is put in publish mode, so a new document's connector tools must be registered."""
    check_names(flow)
    _who(actor, channel)
    try:
        doc = loader.load_text(text, fmt=fmt)
    except FlowFormatError as e:
        raise PublishRefused(("invalid_flow",), str(e)) from e
    if doc.flow != flow:
        raise PublishRefused(("flow_name_mismatch",), f"the document is for {doc.flow}, not {flow}")
    try:
        cat = publish_catalogue(cat) if cat.connectors is None else cat
    except ConnectorExportError as e:
        raise PublishRefused(("tools_export_unreadable",), str(e)) from e
    report = validate(doc, cat, flows=active_docs(root))
    if not report.ok:
        raise PublishRefused(("invalid_flow",), ", ".join(sorted({i.code for i in report.issues})), report.issues)
    digest = loader.sha256(doc)
    reg = _read_registry(root, missing_ok=True)
    entry = reg.flows.setdefault(flow, FlowEntry(versions={}, transitions=[]))
    if version is None:
        active = _active(entry)
        if active is not None and entry.versions[active].sha256 == digest:  # the body already published: no new vNNN
            return Change(flow, active, None, None, (), f"flows: {flow} {active} already added")
        version = f"v{max((int(k[1:]) for k in entry.versions), default=0) + 1:03d}"
    check_names(flow, version)
    if version in entry.versions:
        if entry.versions[version].sha256 == digest:
            return Change(flow, version, None, None, (), f"flows: {flow} {version} already added")
        raise PublishRefused(("version_immutable",), f"{flow}/{version} exists with different content")
    data, at = text.encode("utf-8"), stamp(now)
    entry.versions[version] = VersionEntry(state="candidate", sha256=digest, file_sha256=_sha(data), parent=_active(entry),
                                           state_changed_at=at, replaced=None, gate=None, by=actor, channel=channel)
    entry.transitions.append(Transition(version=version, from_state=None, to_state="candidate", at=at,
                                        reason="candidate added"))
    path = root / flow / f"{version}.{'yaml' if fmt == 'yaml' else 'json'}"
    if any(p.exists() for p in (root / flow / f"{version}.yaml", root / flow / f"{version}.json")):  # a twin in the other format would leave two files for one version
        raise PublishRefused(("version_immutable",), f"{flow}/{version} already has a file on disk")
    made_dir = not path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8", newline="") as f:  # "x": never overwrite a file that is not ours
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        raise PublishRefused(("version_immutable",), f"{flow}/{version} already has a file on disk") from None
    try:
        _commit(reg, root, lambda: append_audit(root, now=now, actor=actor, channel=channel, action="add_candidate",
                                                flow=flow, version=version, sha256=digest, reason="candidate added"))
    except BaseException:
        path.unlink(missing_ok=True)
        if made_dir:
            with contextlib.suppress(OSError):  # a folder another writer filled stays; the real error is what is raised
                path.parent.rmdir()
        raise
    return Change(flow, version, None, "candidate", (path, _registry_path(root)),
                  f"flows: {flow} {version} added as candidate")


def _gate(flow: str, version: str, cat: Catalogue, root: Path):
    """The gate result, or the PublishRefused it raises."""
    from synapse.flow import gate  # gate reads through this module

    try:
        cat = publish_catalogue(cat) if cat.connectors is None else cat  # a connector removed since add_candidate is refused
        result = gate.run(flow, version, cat, root=root)
    except ConnectorExportError as e:
        raise PublishRefused(("tools_export_unreadable",), str(e)) from e
    except CallTargetDamaged as e:
        raise PublishRefused(("call_target_damaged",), str(e)) from e
    except FlowRegistryError as e:
        raise PublishRefused(("file_changed",), str(e)) from e
    if not result.ok:
        raise PublishRefused(gate.reasons_for(result.issues), ", ".join(sorted({i.code for i in result.issues})),
                             tuple(result.issues))
    return result


def _gate_inputs(root: Path, flow: str, version: str) -> tuple[str, str]:
    """What the gate result depends on: the registry bytes (states, active call targets) and the version file's bytes."""
    return _sha(_registry_path(root).read_bytes()), _sha(_find_file(root, flow, version).read_bytes())


def publish(flow: str, version: str, *, actor: str, channel: str, approval: str | None, reason: str, cat: Catalogue,
            now: Clock = utcnow, root: Path = FLOWS_ROOT) -> Change:
    """The gate compiles outside the lock, so a slow compile never stalls call-state's shared read. Under the lock the
    inputs are compared again; when anything moved the gate runs again there, as it did before."""
    pre = None
    try:
        before = _gate_inputs(root, flow, version)
        try:
            pre = (before, _gate(flow, version, cat, root), None)
        except PublishRefused as e:
            pre = (before, None, e)
    except Exception:  # noqa: BLE001 a missing registry or name error: the locked run raises the real refusal
        pre = None
    return _publish_locked(flow, version, actor=actor, channel=channel, approval=approval, reason=reason, cat=cat,
                           now=now, root=root, pre=pre)


@locked
def _publish_locked(flow: str, version: str, *, actor: str, channel: str, approval: str | None, reason: str,
                    cat: Catalogue, now: Clock, root: Path, pre) -> Change:
    _who(actor, channel)
    reason = one_line(reason)
    try:
        verify_audit(root)
    except AuditChainError as e:
        raise PublishRefused(("audit_chain_broken",), str(e)) from e
    reg = _read_registry(root)
    entry = _entry(reg, flow)
    v = _version(entry, flow, version)
    if v.state != "candidate":
        raise PublishRefused(("not_a_candidate",), f"{flow}/{version} is {v.state}")
    if pre is not None and pre[0] == _gate_inputs(root, flow, version):  # nothing the gate read has moved
        if pre[2] is not None:
            raise pre[2]
        result = pre[1]
    else:
        result = _gate(flow, version, cat, root)
    at, old = stamp(now), _active(entry)
    _move(entry, version, "active", reason, at)
    if old is not None:
        _move(entry, old, "retired", f"replaced by {version}", at)
        entry.versions[old].by, entry.versions[old].channel = actor, channel
    v.replaced, v.by, v.channel, v.approval = old, actor, channel, approval
    v.gate = {"ok": True, "agents": result.agents, "walk": {"edges": result.walk.edges,
                                                             "edges_covered": result.walk.edges_covered}}
    _commit(reg, root, lambda: append_audit(root, now=now, actor=actor, channel=channel, action="publish", flow=flow,
                                            version=version, sha256=v.sha256, reason=reason))
    return Change(flow, version, "candidate", "active", (_registry_path(root),),
                  f"flows: {flow} {version} candidate -> active ({reason})")


@locked
def reject(flow: str, version: str, reason: str, *, actor: str, channel: str, now: Clock = utcnow,
           root: Path = FLOWS_ROOT) -> Change:
    _who(actor, channel)
    reason = one_line(reason)
    reg = _read_registry(root)
    v = _version(_entry(reg, flow), flow, version)
    if v.state != "candidate":
        raise PublishRefused(("not_a_candidate",), f"{flow}/{version} is {v.state}")
    _move(reg.flows[flow], version, "rejected", reason, stamp(now))
    v.by, v.channel = actor, channel
    _commit(reg, root, lambda: append_audit(root, now=now, actor=actor, channel=channel, action="reject", flow=flow,
                                            version=version, sha256=v.sha256, reason=reason))
    return Change(flow, version, "candidate", "rejected", (_registry_path(root),),
                  f"flows: {flow} {version} candidate -> rejected ({reason})")


@locked
def rollback(flow: str, reason: str, *, actor: str, channel: str, cat: Catalogue, now: Clock = utcnow, root: Path = FLOWS_ROOT,
             rebind: Callable[..., list[str]] | None = None) -> Change:
    """The active version becomes rejected and the previous one active again, and every line pinned to the
    rolled-back version is rebound to it (`rebind` defaults to lines.rebind; tests pass a fake). The previous version must still verify.
    Registry, entry points and audit rows change together or not at all."""
    _who(actor, channel)
    reason = one_line(reason)
    reg = _read_registry(root)
    entry = _entry(reg, flow)
    bad = _active(entry)
    prev = entry.versions[bad].replaced if bad else None
    if bad is None or prev is None or entry.versions[prev].state != "retired":
        raise PublishRefused(("no_previous_version",), f"{flow} has no previous version to return to")
    try:
        doc, _ = _read_checked(root, flow, prev, entry.versions[prev])
    except FlowRegistryError as e:
        raise PublishRefused(("rollback_target_unverified",), str(e)) from e
    from synapse.flow import gate  # gate reads through this module

    issues = gate.check_runnable(doc, cat, root)  # the emergency path never activates what call-state would refuse
    if issues:
        raise PublishRefused(("rollback_target_unverified",), ", ".join(sorted({i.code for i in issues})), tuple(issues))
    at = stamp(now)
    _move(entry, bad, "rejected", reason, at)
    _move(entry, prev, "active", f"rollback from {bad}", at)
    for ver in (bad, prev):
        entry.versions[ver].by, entry.versions[ver].channel = actor, channel
    entries_path = root / ENTRYPOINTS
    old_entries, rows_before = _snapshot(entries_path), audit_count(root)

    def audit() -> None:
        from synapse.flow import lines  # lines reads through this module
        moved = (rebind or lines.rebind)(flow, bad, prev, actor=actor, channel=channel, reason=f"rollback: {reason}",
                                         now=now, root=root)
        if audit_count(root) - rows_before < len(moved):  # a rebind with no row for each line is refused
            raise PublishRefused(("rebind_unaudited",), f"{len(moved)} line(s) moved, fewer audit rows written")
        append_audit(root, now=now, actor=actor, channel=channel, action="rollback", flow=flow, version=prev,
                     sha256=entry.versions[prev].sha256, reason=reason)

    try:
        _commit(reg, root, audit)
    except BaseException:
        _restore(entries_path, old_entries)  # the registry is put back by _commit
        raise
    return Change(flow, bad, "active", "rejected", (_registry_path(root), entries_path),
                  f"flows: {flow} rollback {bad} -> {prev} ({reason})")
