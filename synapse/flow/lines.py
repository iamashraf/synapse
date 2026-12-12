"""Entry points: flows/entrypoints.json binds a line to `flow@version`. A line keeps its pinned version until it is
rebound, whatever is active. Every change is one atomic write plus one audit row per line; if the audit write fails
the file is put back."""
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, Field

from synapse.flow import loader, store
from synapse.flow.lock import flow_lock, locked
from synapse.flow.model import FlowDoc
from synapse.flow.store import FLOWS_ROOT
from synapse.flow.validate import validate_structure
from synapse.versioned import _Strict, no_duplicate_keys, utcnow, write_atomic

LINE_ID = re.compile(r"[a-z][a-z0-9_]{0,23}")
NUMBER = re.compile(r"\+?[0-9]{3,15}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
BINDABLE = ("active", "retired")  # never candidate or rejected
UNAVAILABLE = "that line is not available"  # one message for unknown, unbound and test-only


def norm(number: str) -> str:
    """One spelling of a number: "+1555..." and "1555..." are the same number."""
    return number.lstrip("+")


class LineUnavailable(Exception):
    pass


class Line(_Strict):
    label: str
    number: str | None
    flow: str
    version: str
    exposure: Literal["public", "test_only"]


class Entrypoints(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)
    schema_: Literal[1] = Field(alias="schema", default=1)
    default: str = "main"
    lines: dict[str, Line] = {}


@dataclass(frozen=True)
class Resolved:
    line: str
    flow: str
    version: str
    sha256: str  # loader.sha256(doc): what flowstate.verified checks on the pin
    doc: FlowDoc
    source: str = "shell"  # "shell" (flows/) or "studio" (the published bundle)
    seq: int | None = None  # studio: the bundle's seq the line was resolved from
    version_sha: str | None = None  # studio: the flow version's sha (body and locks)
    binding_version: str | None = None  # studio: the binding version that named this flow
    agents: dict | None = None  # studio: the pinned studio agents (callstate.studiopin), copied onto the call


def _path(root: Path) -> Path:
    return root / store.ENTRYPOINTS


def _check(ep: Entrypoints) -> None:
    """The shape of the whole file: ids, numbers, labels, one line per number. States are checked per change."""
    numbers: list[str] = []
    if not LINE_ID.fullmatch(ep.default):
        raise ValueError("bad default line id")
    for line_id, line in ep.lines.items():
        if not LINE_ID.fullmatch(line_id):
            raise ValueError(f"bad line id {line_id[:30]!r}")
        if not 1 <= len(line.label) <= 60 or _CONTROL.search(line.label):
            raise ValueError(f"{line_id}: a label is one line of 1 to 60 characters")
        if line.number is not None:
            if not NUMBER.fullmatch(line.number):
                raise ValueError(f"{line_id}: bad number")
            numbers.append(norm(line.number))
        store.check_names(line.flow, line.version)
    if len(numbers) != len(set(numbers)):
        raise ValueError("a number belongs to one line only")


def _read_entrypoints(root: Path) -> Entrypoints:
    try:
        raw = json.loads(_path(root).read_bytes(), object_pairs_hook=no_duplicate_keys)
    except FileNotFoundError:
        return Entrypoints()
    except (OSError, ValueError) as e:
        raise store.FlowRegistryError(f"{store.ENTRYPOINTS}: {str(e)[:200]}") from e
    try:
        ep = Entrypoints.model_validate(raw)
        _check(ep)
    except ValueError as e:
        raise store.FlowRegistryError(f"{store.ENTRYPOINTS}: {str(e)[:200]}") from e
    return ep


def _require_bindable(root: Path, flow: str, version: str) -> str:
    """The recorded sha256 of a version a line may be bound to."""
    reg = store._read_registry(root)
    if flow not in reg.flows or version not in reg.flows[flow].versions:
        raise ValueError(f"{flow}@{version} is not in the registry")
    v = reg.flows[flow].versions[version]
    if v.state not in BINDABLE:
        raise ValueError(f"{flow}@{version} is {v.state}; only active or retired versions can be bound")
    return v.sha256


def _write(ep: Entrypoints, root: Path, audit: Callable[[], None]) -> None:
    _check(Entrypoints.model_validate(ep.model_dump(mode="json")))
    path = _path(root)
    with flow_lock(root):
        old = store._snapshot(path)
        root.mkdir(parents=True, exist_ok=True)
        write_atomic(path, (json.dumps(ep.model_dump(mode="json"), indent=2) + "\n").encode())
        try:
            audit()
        except BaseException:
            store._restore(path, old)
            raise


@locked
def bind(line: str, flow: str, version: str, *, number: str | None, label: str, exposure: str, actor: str,
         channel: str, approval: str | None, now: Callable[[], datetime] = utcnow, root: Path = FLOWS_ROOT) -> None:
    sha = _require_bindable(root, flow, version)
    ep = _read_entrypoints(root)
    ep.lines[line] = Line(label=label, number=number, flow=flow, version=version, exposure=exposure)
    note = f"bind {line} to {flow}@{version}" + (f" (approval {approval})" if approval else "")
    _write(ep, root, lambda: store.append_audit(root, now=now, actor=actor, channel=channel, action="bind", flow=flow,
                                                version=version, sha256=sha, reason=note))


@locked
def unbind(line: str, *, actor: str, channel: str, approval: str | None = None,
           now: Callable[[], datetime] = utcnow, root: Path = FLOWS_ROOT) -> None:
    ep = _read_entrypoints(root)
    gone = ep.lines.pop(line, None)
    if gone is None:
        raise ValueError(f"line {line[:30]!r} is not bound")
    note = f"unbind {line} from {gone.flow}@{gone.version}" + (f" (approval {approval})" if approval else "")
    entry = store._read_registry(root).flows.get(gone.flow)
    version = entry and entry.versions.get(gone.version)
    sha = version.sha256 if version else store.ZERO  # the registry may have lost the entry the line still names
    _write(ep, root, lambda: store.append_audit(root, now=now, actor=actor, channel=channel, action="unbind",
                                                flow=gone.flow, version=gone.version, sha256=sha, reason=note))


@locked
def rebind(flow: str, from_version: str, to_version: str, *, actor: str, channel: str, reason: str,
           now: Callable[[], datetime] = utcnow, root: Path = FLOWS_ROOT) -> list[str]:
    """Move every line of `flow` pinned to `from_version` to `to_version`: one write, one audit row per line.
    Returns the lines moved."""
    sha = _require_bindable(root, flow, to_version)
    ep = _read_entrypoints(root)
    moved = sorted(k for k, v in ep.lines.items() if (v.flow, v.version) == (flow, from_version))
    if not moved:
        return []
    for k in moved:
        ep.lines[k].version = to_version

    def audit() -> None:
        store.append_audit_rows(root, [{"action": "rebind", "flow": flow, "version": to_version, "sha256": sha,
                                        "reason": f"{k}: {from_version} to {to_version}: {reason}"} for k in moved],
                                now=now, actor=actor, channel=channel)

    _write(ep, root, audit)
    return moved


def list_lines(root: Path = FLOWS_ROOT) -> list[dict]:
    return [{"id": k, "label": v.label, "number": v.number, "flow": v.flow, "version": v.version,
             "exposure": v.exposure} for k, v in sorted(_read_entrypoints(root).lines.items())]


def resolve_line(line_id: str | None, *, test: bool = False, root: Path = FLOWS_ROOT) -> Resolved:
    """The pinned version of a line, read and its structure validated again. `None` is the default line. Unknown, unbound
    and test-only-without-`test` all raise LineUnavailable with the same message. Its agents and tools are checked against
    the studio's active agents when the call pins them (callstate pin_file_flow)."""
    ep = _read_entrypoints(root)
    name = ep.default if line_id is None else line_id
    line = ep.lines.get(name)
    if line is None or (line.exposure == "test_only" and not test):
        raise LineUnavailable(UNAVAILABLE)
    reg = store._read_registry(root)
    entry = reg.flows.get(line.flow)
    v = entry.versions.get(line.version) if entry else None
    if v is None or v.state not in BINDABLE:
        raise store.FlowRegistryError(f"line {name} is pinned to {line.flow}@{line.version}, which cannot be served")
    doc = store._read_checked(root, line.flow, line.version, v)[0]
    if issues := validate_structure(doc):
        raise store.FlowRegistryError(f"{line.flow}@{line.version} no longer validates: "
                                      f"{', '.join(sorted({i.code for i in issues}))}")
    return Resolved(name, line.flow, line.version, loader.sha256(doc), doc)


def line_for_number(number: str, root: Path = FLOWS_ROOT) -> str | None:
    """The SIP seam: no route calls this yet. A test-only line is never reached by number."""
    return next((k for k, v in _read_entrypoints(root).lines.items() if v.number and norm(v.number) == norm(number) and v.exposure == "public"), None)
