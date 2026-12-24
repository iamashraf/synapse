"""The published bundle: a signed, read-only copy of every active block (and what active flows lock) that call-state reads
instead of the database. write_bundle builds a directory and swings the CURRENT pointer atomically; read_bundle verifies
everything and raises BundleError(code) on the first bundle-wide failure, while a block, flow or line that fails alone is
dropped with its reason (VerifiedBundle.dropped), and so is everything that depends on it. Call-state imports this module: no langgraph here, and a flow
is checked only through the injected validate_flow_body and verify_locks, never compiled."""
import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from synapse.audit.keys import KeyRing
from synapse.flow import lines
from synapse.guard.floor import FLOOR_SHA256
from synapse.knowledge import domain_pack
from synapse.studio.activeset import ActiveSet, Locked, builtin_activeset
from synapse.studio.blocks.agent import AgentDef, Directory, validate_agent
from synapse.studio.blocks.common import VERSION, canonical_json, version_sha
from synapse.studio.blocks.guardrail import GuardrailDef, validate_guardrail
from synapse.studio.blocks.policy import PolicyDef, validate_policy_def
from synapse.studio.blocks.sensitivity import SensitivityDef, validate_sensitivity
from synapse.studio.blocks.template import TemplateDef, validate_template
from synapse.studio.blocks.tool import ToolDef, validate_tool
from synapse.studio.catalogue import CATALOGUE_SHA
from synapse.studio.packs import PACKS_SHA256
from synapse.studio.store import Store, StoreError

SCHEMA = 1
KEEP = 5
_POINTER = re.compile(r"bundle-[0-9]{6,}")
_CURRENT = re.compile(r"(bundle-[0-9]{6,}) ([0-9]+)")  # the pointer file: bundle name, then a generation that only grows
_BLOCK_PATH = re.compile(r"blocks/(tool|guardrail|policy|template|agent|sensitivity)/([a-z][a-z0-9_]{0,39})/(v[0-9]{3})\.json")
_FLOW_PATH = re.compile(r"flows/([a-z][a-z0-9_]{0,39})/(v[0-9]{3})\.json")
_LOCKS_PATH = re.compile(r"flows/([a-z][a-z0-9_]{0,39})/(v[0-9]{3})\.locks\.json")
_MODELS = {"tool": ToolDef, "guardrail": GuardrailDef, "policy": PolicyDef, "template": TemplateDef, "agent": AgentDef, "sensitivity": SensitivityDef}
_LEFTOVER = re.compile(r"\.(tmp-kill-|tmp-current-|old-bundle-|tmp-bundle-)")
_KILL_PREFIX = b"synapse.studio.kill.v1\0"
_RETRIES = 4  # a reader that loses the race with retention re-reads CURRENT
log = logging.getLogger(__name__)


class BundleError(Exception):
    """code: current_missing, manifest_mac, file_hash, extra_file, stale_image, body_invalid (a file that is not JSON, an unknown
    path, a listed block with no file, or a bindings file that is not an object; a block, flow or line alone is dropped, not raised), flow_unchecked (flows are present and no flow validator was injected), pointer_stale (the pointer is older than one
    the reader already saw), pointer_inconsistent (the pointer names a bundle whose manifest has another seq),
    publish_locked (another publisher held the lock past the timeout).
    `manifest` is set once the MAC verified. Its kill switch is then trustworthy even though a body failed to load, so
    a reader that fails toward kill uses `kill` and does not wait for a good bundle."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code, self.manifest, self.kill_record = code, None, False

    @property
    def kill(self) -> bool:
        return self.kill_record or (self.manifest is not None and self.manifest.kill_switch)


@dataclass
class Watermark:
    """What the reader has already verified; the caller keeps it between reads (nothing is persisted here). Anti-replay
    uses the MAC'd seq only, never the generation. `seq` is the highest verified seq of the KILL record or manifest,
    `manifest_seq` of the manifest alone (a KILL is written before its bundle, so it may lead the manifest)."""
    seq: int = 0
    kill_seen: bool = False
    manifest_seq: int = 0
    kill_last: bool | None = None


@dataclass(frozen=True)
class Manifest:
    schema: int
    seq: int
    created_at: str
    kid: str
    catalogue_sha256: str
    floor_sha256: str
    packs_sha256: str
    kill_switch: bool
    disabled: tuple[str, ...]  # "kind/name/version"
    files: Mapping[str, str]
    mac: str
    # The active versions ("kind/name/version") are named so the reader can tell them from a retired version
    # that an active flow still locks. Both lists are under the MAC.
    active: tuple[str, ...] = ()
    evaluated: tuple[str, ...] = ()  # agents with a passed model eval: active by name, superseded but flow-locked as name@version; absent means none
    # env (test, canary) -> agent name -> {version, share, calls, evaluated}; absent when nothing is staged
    staged: Mapping[str, dict] = field(default_factory=dict)


@dataclass(frozen=True)
class Expected:
    catalogue_sha256: str
    floor_sha256: str
    packs_sha256: str


@dataclass(frozen=True)
class FlowEntry:
    document: dict
    locks: dict
    sha256: str


@dataclass(frozen=True)
class VerifiedBundle:
    manifest: Manifest
    activeset: ActiveSet
    flows: Mapping[tuple[str, str], FlowEntry]
    bindings: Mapping[str, dict]
    disabled: frozenset[str]
    generation: int = 0
    kill: bool = False
    dropped: Mapping[str, str] = field(default_factory=dict)  # "<kind>/<name>/<version>" or "binding/<line>" -> why it cannot serve
    staged: Mapping[tuple[str, str], tuple[Locked, AgentDef, dict]] = field(default_factory=dict)  # (env, agent name)
    # (agent, version) -> (lock, definition): the valid agent files that are not active, for flows that still lock them
    held: Mapping[tuple[str, str], tuple] = field(default_factory=dict)


FlowCheck = Callable[[dict, ActiveSet], list]


def locks_check(locks: dict, aset: ActiveSet) -> list:
    """Every lock is of a block kind. The reader has already matched each lock's sha to a MAC'd file. Whether a locked
    agent can still serve is decided per line (studiosnap), never for the whole bundle (one stale flow must not wedge every
    later publish)."""
    return [key for key in locks if key.partition(":")[0] not in ("tool", "guardrail", "policy", "agent", "template", "sensitivity")]


def _mac(key: bytes, m: dict) -> str:
    return hmac.new(key, canonical_json({k: v for k, v in m.items() if k != "mac"}), hashlib.sha256).hexdigest()


def _kill_mac(key: bytes, rec: dict) -> str:
    body = {k: rec[k] for k in ("kill", "seq", "kid")}
    return hmac.new(key, _KILL_PREFIX + canonical_json(body), hashlib.sha256).hexdigest()


def _kill_record(root: Path, keys: KeyRing) -> dict | None:
    """The KILL record when it parses and its MAC verifies under ANY key of the ring (its kid is not trusted); else None."""
    try:
        rec = json.loads((root / "KILL").read_bytes())
        if not (isinstance(rec["kill"], bool) and isinstance(rec["seq"], int) and isinstance(rec["kid"], str)
                and isinstance(rec["mac"], str)):
            return None
        return rec if any(hmac.compare_digest(_kill_mac(keys.key(k), rec), rec["mac"]) for k in keys.kids()) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_kill(root: Path, keys: KeyRing, watermark: Watermark | None = None) -> bool | None:
    """Independent of CURRENT, manifests and bodies: the record's kill bool, or None when it is absent or unverified.
    With a watermark, a record below its seq is a replay and a missing, unverified or replayed record reads as kill
    once a verified KILL=on was seen; a good record moves the watermark."""
    rec = _kill_record(Path(root), keys)
    if watermark is None:
        return rec["kill"] if rec else None
    if rec is None or rec["seq"] < watermark.seq:
        return True if watermark.kill_seen else None
    if rec["seq"] == watermark.seq and watermark.kill_last not in (None, rec["kill"]):
        return True if watermark.kill_seen else None
    watermark.seq, watermark.kill_seen, watermark.kill_last = rec["seq"], watermark.kill_seen or rec["kill"], rec["kill"]
    return rec["kill"]


def _write_kill(root: Path, keys: KeyRing, kill: bool, seq: int) -> None:
    rec = {"kill": kill, "seq": seq, "kid": keys.current_kid, "mac": ""}
    rec["mac"] = _kill_mac(keys.key(rec["kid"]), rec)
    tmp = root / f".tmp-kill-{uuid.uuid4().hex}"
    _write_file(tmp, canonical_json(rec))
    os.replace(tmp, root / "KILL")
    _fsync_dir(root)


def _fsync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_file(p: Path, data: bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _evaluated(store: Store, v) -> bool:
    g = store.get_gate(v.kind, v.name, v.version)
    return g is not None and g.version_sha == v.sha256 and g.report.get("model_eval") == "passed"


class _Snapshot(NamedTuple):
    seq: int
    active: list
    blocks: dict
    disabled: tuple
    kill: bool
    bindings: dict
    staged: dict
    evaluated: frozenset  # (agent name, version) whose gate passed the model eval


def _snapshot(store: Store) -> _Snapshot:
    """One transaction, so the sequence number, the content and the gate reads agree."""
    def go():
        seq = int(store.meta_get("desired_seq") or 0)
        active = [v for v in store.all_active() if not v.regate]  # a flagged item is inactive until a new version of it is activated
        blocks = {(v.kind, v.name, v.version): v for v in active if v.kind != "binding"}
        bindings = {}
        for v in active:
            if v.kind == "binding" and isinstance(v.body, dict):
                bindings[v.name] = {"version": v.version, "sha256": v.sha256, "body": v.body}
                try:
                    bound = store.get_version("flow", str(v.body.get("flow")), str(v.body.get("version")))
                except StoreError:
                    bound = None
                if bound is not None and bound.state in ("active", "retired"):  # a line may stay on a retired version
                    blocks.setdefault(("flow", bound.name, bound.version), bound)
        # what every bundled flow locks, a retired one a line still names too: releasing a new flow version that
        # supersedes a block the old one locks must not take that line down
        for v in [x for x in blocks.values() if x.kind == "flow"]:
            for key, lock in (v.locks or {}).items():
                kind, _, name = key.partition(":")
                ver = lock.get("version") if isinstance(lock, dict) else None
                if kind == "tool" and ver == "v000":
                    continue
                locked = store.get_version(kind, name, ver) if ver and kind in _MODELS else None
                if locked is None or locked.sha256 != lock.get("sha256"):
                    continue  # a row from before the check: the reader drops that flow (lock_unresolved)
                blocks[(kind, name, ver)] = locked
        disabled = tuple(f"{k}/{n}/{v}" for k, n, v in store.disabled_versions())
        staged: dict[str, dict] = {}
        for env, kind, name, ver, share, calls in store.staged():
            if kind != "agent":
                continue
            v = blocks[(kind, name, ver)] = store.get_version(kind, name, ver)
            staged.setdefault(env, {})[name] = {"version": ver, "share": share, "calls": calls, "evaluated": _evaluated(store, v)}
        evaluated = frozenset((n, ver) for (k, n, ver), v in blocks.items() if k == "agent" and _evaluated(store, v))
        return _Snapshot(seq, active, blocks, disabled, store.meta_get("kill_switch") == "1", bindings, staged, evaluated)

    return store.transaction(go)


def _pointer(root: Path) -> tuple[str, int] | None:
    """(bundle name, generation) from CURRENT; None when it is missing, unreadable or in an old format."""
    try:
        mt = _CURRENT.fullmatch((root / "CURRENT").read_text().strip())
    except OSError:
        return None
    return (mt.group(1), int(mt.group(2))) if mt else None


def _generation(root: Path) -> int:
    ptr = _pointer(root)
    return ptr[1] if ptr else 0


def _names_intact(root: Path, name: str) -> bool:
    ptr = _pointer(root)
    return ptr is not None and ptr[0] == name and (root / name / "manifest.json").is_file()


@contextlib.contextmanager
def _publisher_lock(root: Path, timeout: float):
    """One publisher at a time, across processes: snapshot, write, pointer swap and meta all happen under it."""
    with open(root / ".lock", "a") as f:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise BundleError("publish_locked") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def write_bundle(store: Store, out_root: Path, keys: KeyRing, *, now: datetime, lock_timeout: float = 10.0,
                 check: tuple[FlowCheck, FlowCheck] | None = None) -> Manifest:
    """check: (validate_flow_body, verify_locks). With it the publisher reads its own output as the reader will, and a
    bundle the reader would refuse raises here and never replaces CURRENT."""
    out_root.mkdir(parents=True, exist_ok=True)
    with _publisher_lock(out_root, lock_timeout):
        return _publish(store, out_root, keys, now, check)


def _publish(store: Store, out_root: Path, keys: KeyRing, now: datetime,
             check: tuple[FlowCheck, FlowCheck] | None = None) -> Manifest:
    seq, active, versions, disabled, kill, bindings, staged, evaluated = _snapshot(store)
    _write_kill(out_root, keys, kill, seq)  # first: a failed bundle build must not lose a kill
    files: dict[str, bytes] = {"bindings.json": canonical_json(bindings)}
    for (kind, name, ver), v in versions.items():
        if kind == "flow":
            files[f"flows/{name}/{ver}.json"] = canonical_json(v.body)
            files[f"flows/{name}/{ver}.locks.json"] = canonical_json(v.locks or {})
        else:
            files[f"blocks/{kind}/{name}/{ver}.json"] = canonical_json(v.body)
    kid = keys.current_kid
    m = {"schema": SCHEMA, "seq": seq, "created_at": now.isoformat(), "kid": kid, "catalogue_sha256": CATALOGUE_SHA,
         "floor_sha256": FLOOR_SHA256, "packs_sha256": PACKS_SHA256, "kill_switch": kill, "disabled": list(disabled),
         "files": {p: hashlib.sha256(b).hexdigest() for p, b in files.items()}, "mac": "",
         "active": sorted(f"{v.kind}/{v.name}/{v.version}" for v in active if v.kind != "binding"),
         "evaluated": sorted([v.name for v in active if v.kind == "agent" and (v.name, v.version) in evaluated]
                             # a superseded agent a flow still locks, as name@version
                             + [f"{n}@{ver}" for (k, n, ver), v in versions.items()
                                if k == "agent" and v.state == "retired" and (n, ver) in evaluated]),
         **({"staged": staged} if staged else {})}
    m["mac"] = _mac(keys.key(kid), m)

    final, tmp = out_root / f"bundle-{seq:06d}", out_root / f".tmp-bundle-{uuid.uuid4().hex}"
    if int(store.meta_get("published_seq") or 0) >= seq and _names_intact(out_root, final.name):
        return _manifest(json.loads((final / "manifest.json").read_bytes()))
    if check is not None and (dropped := _build(_manifest(m), files, *check).dropped):
        log.warning("studio bundle seq %s drops: %s", seq, "; ".join(f"{k} {r}" for k, r in sorted(dropped.items())))
    aside = None
    try:
        for p, data in files.items():
            _write_file(tmp / p, data)
        _write_file(tmp / "manifest.json", canonical_json(m))
        for d in {tmp, *(q.parent for q in tmp.rglob("*") if q.is_file())}:
            _fsync_dir(d)
        if final.exists():
            if _names_intact(out_root, final.name):  # CURRENT names it: never remove what a reader may be using
                shutil.rmtree(tmp)
            else:
                aside = out_root / f".old-bundle-{uuid.uuid4().hex}"
                os.rename(final, aside)
        if tmp.exists():
            os.rename(tmp, final)
        _fsync_dir(out_root)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    ptr = out_root / f".tmp-current-{uuid.uuid4().hex}"  # never a shared name: two writers must not truncate each other's
    _write_file(ptr, f"{final.name} {_generation(out_root) + 1}\n".encode())
    os.replace(ptr, out_root / "CURRENT")
    _fsync_dir(out_root)
    if aside:
        shutil.rmtree(aside, ignore_errors=True)
    store.meta_set("published_seq", str(seq))
    _retain(out_root, final.name)
    return _manifest(m)


def _retain(root: Path, current: str) -> None:
    ours = sorted((p for p in root.iterdir() if _POINTER.fullmatch(p.name) and (p / "manifest.json").is_file()),
                  key=lambda p: p.name)
    for p in ours[:-KEEP]:
        if p.name != current:
            shutil.rmtree(p, ignore_errors=True)
    stamp = (root / "CURRENT").stat().st_mtime  # the caller holds the publisher lock: a leftover older than this publish is dead
    for p in root.iterdir():
        if _LEFTOVER.match(p.name) and p.stat().st_mtime <= stamp:
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)


def _manifest(m: dict) -> Manifest:
    return Manifest(**{**m, "disabled": tuple(m["disabled"]), "active": tuple(m["active"]), "evaluated": tuple(m.get("evaluated", ())), "files": dict(m["files"])})


def reconcile(store: Store, out_root: Path, keys: KeyRing, *, now: datetime, lock_timeout: float = 10.0,
              check: tuple[FlowCheck, FlowCheck] | None = None) -> Manifest | None:
    desired = int(store.meta_get("desired_seq") or 0)
    if desired == int(store.meta_get("published_seq") or 0) and _names_intact(out_root, f"bundle-{desired:06d}"):
        rec = _kill_record(out_root, keys)
        if rec is None or rec["seq"] != desired:
            with _publisher_lock(out_root, lock_timeout):  # seq and value from one snapshot: a seq names one kill value
                seq, kill = store.transaction(lambda: (int(store.meta_get("desired_seq") or 0), store.meta_get("kill_switch") == "1"))
                _write_kill(out_root, keys, kill, seq)
        return None
    return write_bundle(store, out_root, keys, now=now, lock_timeout=lock_timeout, check=check)


def store_activeset(store: Store) -> ActiveSet:
    """The studio's own view of what is active, built by the same models and checks the reader uses (so a flow the studio
    validates against its agents is checked the same way in call-state). A block that fails its own check is left out, as
    the reader leaves it out; built-ins only on a bundle-wide fault."""
    snap = _snapshot(store)
    active, versions = snap.active, snap.blocks
    names = {(v.kind, v.name, v.version) for v in active if v.kind not in ("flow", "binding")}
    data = {f"blocks/{k}/{n}/{v}.json": canonical_json(x.body) for (k, n, v), x in versions.items() if (k, n, v) in names}
    data["bindings.json"] = b"{}"
    m = Manifest(SCHEMA, 0, "", "", CATALOGUE_SHA, FLOOR_SHA256, PACKS_SHA256, False, (), {}, "",
                 tuple(sorted("/".join(k) for k in names)),
                 tuple(sorted(n for k, n, _ in names if k == "agent")))  # the studio's own view pins nothing for a call
    try:
        return _build(m, data, None, None).activeset
    except BundleError as e:
        log.warning("studio activeset: built-ins only after a bundle fault (%s); drafts are checked against them", e.code)
        return builtin_activeset()


def read_bundle(root: Path, keys: KeyRing, *, expect: Expected, validate_flow_body: FlowCheck | None = None,
                verify_locks: FlowCheck | None = None, min_generation: int = 0,
                watermark: Watermark | None = None) -> VerifiedBundle:
    """min_generation: the newest pointer generation this reader has already seen; an older pointer is refused.
    watermark: the caller's anti-replay state, updated here (see Watermark); a manifest below it is pointer_stale.
    The KILL record is read first: if it says kill, a good read reports kill and every error carries kill."""
    killed = read_kill(root, keys, watermark) is True
    for attempt in range(_RETRIES):
        try:
            vb = _read(Path(root), keys, expect, validate_flow_body, verify_locks, min_generation, watermark)
            return replace(vb, kill=killed or vb.manifest.kill_switch)
        except BundleError as e:
            e.kill_record = killed
            raise
        except FileNotFoundError as e:
            if attempt == _RETRIES - 1:
                err = BundleError("current_missing")
                err.manifest = getattr(e, "manifest", None)
                err.kill_record = killed
                raise err from None
        except OSError:  # unreadable, not gone (a PermissionError): never escapes raw
            err = BundleError("current_missing")
            err.kill_record = killed
            raise err from None
    raise AssertionError("unreachable")


def _read(root: Path, keys: KeyRing, expect: Expected, vfb: FlowCheck | None, vl: FlowCheck | None,
          min_generation: int, wm: Watermark | None) -> VerifiedBundle:
    try:
        text = (root / "CURRENT").read_text().strip()
    except OSError:
        raise BundleError("current_missing") from None
    if not (mt := _CURRENT.fullmatch(text)):
        raise BundleError("current_missing")
    name, gen = mt.group(1), int(mt.group(2))
    if gen < min_generation:
        raise BundleError("pointer_stale")
    d = root / name
    if not (d / "manifest.json").is_file():
        if (root / "CURRENT").read_text().strip() != text:
            raise FileNotFoundError(name)
        raise BundleError("current_missing")
    try:
        raw = json.loads((d / "manifest.json").read_bytes())
        key = keys.key(raw["kid"])
        ok = hmac.compare_digest(_mac(key, raw), raw["mac"]) and raw["schema"] == SCHEMA
        m = _manifest(raw) if ok else None
    except (ValueError, KeyError, TypeError):
        m = None
    if m is None:
        raise BundleError("manifest_mac")
    try:
        if wm is not None:
            if m.seq < wm.manifest_seq:
                raise BundleError("pointer_stale")
            if m.seq > wm.seq:
                wm.kill_last = None
            wm.manifest_seq, wm.seq, wm.kill_seen = m.seq, max(wm.seq, m.seq), wm.kill_seen or m.kill_switch
        if name != f"bundle-{m.seq:06d}":
            raise BundleError("pointer_inconsistent")
        return replace(_verify(d, m, expect, vfb, vl), generation=gen)
    except BundleError as e:
        e.manifest = m
        raise
    except FileNotFoundError as e:
        e.manifest = m
        raise
    except Exception as e:  # past the MAC any failure must still surface the kill switch
        err = BundleError("current_missing" if isinstance(e, OSError) else "body_invalid")
        err.manifest = m
        raise err from None


def _verify(d: Path, m: Manifest, expect: Expected, vfb: FlowCheck | None, vl: FlowCheck | None) -> VerifiedBundle:
    on_disk = {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()} - {"manifest.json"}
    if on_disk - set(m.files):
        raise BundleError("extra_file")
    data = {}
    for p, sha in m.files.items():
        data[p] = (d / p).read_bytes()
        if hashlib.sha256(data[p]).hexdigest() != sha:
            raise BundleError("file_hash")
    if (m.catalogue_sha256, m.floor_sha256, m.packs_sha256) != (expect.catalogue_sha256, expect.floor_sha256, expect.packs_sha256):
        raise BundleError("stale_image")
    return _build(m, data, vfb, vl)


def _why(issues) -> str:
    return f"body_invalid ({', '.join(sorted({str(getattr(i, 'code', i)) for i in issues}))})"


_Key = tuple[str, str, str]


def _parse(data: dict[str, bytes]) -> tuple[dict, dict[_Key, object], dict[_Key, str], dict[_Key, str]]:
    """The decoded files, the block models, each block's sha, and the blocks whose body does not fit its model."""
    try:
        bodies = {p: json.loads(b) for p, b in data.items()}
    except ValueError:
        raise BundleError("body_invalid") from None
    models: dict[_Key, object] = {}
    shas: dict[_Key, str] = {}
    bad: dict[_Key, str] = {}
    for p, body in bodies.items():
        if (mt := _BLOCK_PATH.fullmatch(p)):
            key = mt.groups()
            shas[key] = version_sha(body, None)
            try:
                models[key] = _MODELS[key[0]].model_validate(body)
            except ValidationError:
                bad[key] = "body_invalid"
        elif p != "bindings.json" and not _FLOW_PATH.fullmatch(p) and not _LOCKS_PATH.fullmatch(p):
            raise BundleError("body_invalid")
    return bodies, models, shas, bad


def _sensitivity_issues(s) -> list:
    """validate_sensitivity, except that a check which raises refuses the policy like one that returns issues: it is never live then."""
    try:
        return validate_sensitivity(s, load=True)
    except Exception as e:
        return [f"check_failed_{type(e).__name__}"]


def _active_set(m: Manifest, models: dict, shas: dict, bad: dict) -> tuple[ActiveSet, ActiveSet, Directory, set]:
    """The active blocks that pass their own checks (the rest go into `bad`): the built set, the built-in base, the directory
    the agents were checked against, and the active keys."""
    active = {tuple(r.split("/")) for r in m.active}
    if not active <= set(shas) | {k for k in active if k[0] == "flow"}:
        raise BundleError("body_invalid")
    base = builtin_activeset()
    pick = {kind: {n: (Locked(n, v, shas[(k, n, v)]), models[(k, n, v)]) for (k, n, v) in sorted(active)
                   if k == kind and (k, n, v) in models} for kind in _MODELS}

    def keep(kind: str, check: Callable) -> None:
        for n, (lk, body) in list(pick[kind].items()):
            if (issues := check(body)):
                bad[(kind, n, lk.version)] = _why(issues)
                del pick[kind][n]
                if kind == "sensitivity":  # no policy means the code default, which is the stricter one: never a looser policy
                    log.error("studio bundle: sensitivity policy %s %s refused (%s): the default policy applies", n, lk.version, bad[(kind, n, lk.version)])
    keep("tool", validate_tool)
    keep("guardrail", validate_guardrail)
    keep("policy", validate_policy_def)
    keep("sensitivity", _sensitivity_issues)
    # a dropped tool takes its name with it: a tightened override of a built-in never falls back to the looser built-in,
    # so every agent that grants it, and every flow that locks it or that agent, drops too
    gone = {k[1] for k in bad if k[0] == "tool" and k in active}
    tools = {**{n: t for n, t in base.tools.items() if n not in gone}, **pick["tool"]}
    agents = pick["agent"]
    # Tags are the domain pack's closed set. Queues live in call-state, which escalates to the default queue for an unknown one.
    d = Directory(tools={n: td for n, (_, td) in tools.items()}, guardrails=set(pick["guardrail"]), policies=set(pick["policy"]),  # no policy_scopes: a scope that excludes an agent is checked at publish; here it would drop a live agent
                  agents={n: a for n, (_, a) in agents.items()}, tags=domain_pack.tags(), queues=None)
    keep("agent", lambda a: validate_agent(a, d))  # one pass: an agent names other agents only for intent overlap
    aset = ActiveSet(tools=tools, guardrails=pick["guardrail"], policies=pick["policy"], agents=pick["agent"],
                     templates=pick["template"], sensitivity=next(iter(pick["sensitivity"].values()), None), unevaluated=frozenset(pick["agent"]) - frozenset(m.evaluated), catalogue_sha256=m.catalogue_sha256, floor_sha256=m.floor_sha256,
                     packs_sha256=m.packs_sha256)
    return aset, base, d, active


def _staged_and_held(m: Manifest, models: dict, shas: dict, bad: dict, active: set, d: Directory) -> tuple[dict, dict]:
    staged = {}
    for env, entries in m.staged.items():
        for n, e in entries.items():
            key = ("agent", n, e["version"])
            if key not in models:
                bad.setdefault(key, "body_invalid")
            elif (issues := validate_agent(models[key], d)):
                bad[key] = _why(issues)
            else:
                staged[(env, n)] = (Locked(n, e["version"], shas[key]), models[key], e)
    held = {(n, v): (Locked(n, v, shas[(k, n, v)]), a) for (k, n, v), a in models.items()
            if k == "agent" and (k, n, v) not in active and not validate_agent(a, d)}
    return staged, held


def _flows_and_bindings(bodies: dict, shas: dict, bad: dict, active: set, base: ActiveSet, aset: ActiveSet,
                        vfb: FlowCheck | None, vl: FlowCheck | None) -> tuple[ActiveSet, dict, dict, dict]:
    """Templates checked against the built catalogue, then every flow file and the bindings; the set comes back with its templates."""
    cat, templates = aset.to_flow_catalogue(), dict(aset.templates)
    for n, (lk, body) in list(templates.items()):
        if (issues := validate_template(body, cat)):
            bad[("template", n, lk.version)] = _why(issues)
            del templates[n]
    aset = replace(aset, templates=templates)
    for key in bad:
        shas.pop(key, None)
    flows, dropped = {}, {"/".join(k): r for k, r in bad.items()}
    # every flow file is under the MAC: the active versions and the retired ones a binding still names.
    # A flow that fails its own checks is dropped with its reason, so it takes only its own lines down.
    for (n, v) in sorted({mt.groups() for p in bodies if (mt := _FLOW_PATH.fullmatch(p))} | {(n, v) for (k, n, v) in active if k == "flow"}):
        if vfb is None or vl is None:
            raise BundleError("flow_unchecked")
        doc, locks = bodies.get(f"flows/{n}/{v}.json"), bodies.get(f"flows/{n}/{v}.locks.json")
        if (reason := _flow_fault(doc, locks, shas, base, aset, vfb, vl)):
            dropped[f"flow/{n}/{v}"] = reason
            continue
        flows[(n, v)] = FlowEntry(doc, locks, version_sha(doc, locks))
    return aset, flows, _bindings(bodies.get("bindings.json"), flows, dropped), dropped


def _build(m: Manifest, data: dict[str, bytes], vfb: FlowCheck | None, vl: FlowCheck | None) -> VerifiedBundle:
    bodies, models, shas, bad = _parse(data)
    aset, base, d, active = _active_set(m, models, shas, bad)
    staged, held = _staged_and_held(m, models, shas, bad, active, d)
    aset, flows, bindings, dropped = _flows_and_bindings(bodies, shas, bad, active, base, aset, vfb, vl)
    return VerifiedBundle(m, aset, flows, bindings, frozenset(m.disabled), dropped=dropped, staged=staged, held=held)


def _flow_fault(doc, locks, shas, base: ActiveSet, aset: ActiveSet, vfb: FlowCheck, vl: FlowCheck) -> str | None:
    """Why one bundled flow cannot serve, or None."""
    if not isinstance(doc, dict) or not isinstance(locks, dict):
        return "body_invalid"
    for key, lock in locks.items():
        kind, _, name = key.partition(":")
        try:
            ver, sha = lock["version"], lock["sha256"]
        except (KeyError, TypeError):
            return "lock_unresolved"
        builtin = kind == "tool" and ver == "v000" and name in base.tools and base.tools[name][0].sha256 == sha
        if not builtin and shas.get((kind, name, ver)) != sha:
            return "lock_unresolved"
    if (issues := vfb(doc, aset)):
        return _why(issues)
    if vl(locks, aset):
        return "lock_unresolved"
    return None


def _bindings(raw, flows: Mapping[tuple[str, str], FlowEntry], dropped: dict[str, str]) -> dict[str, dict]:
    """bindings.json, strictly: line -> {version, sha256, body}, each body one entrypoints line naming a flow in this bundle.
    A line that fails is dropped with its reason, never the bundle. A number on two lines stays with the first line id."""
    if not isinstance(raw, dict):
        raise BundleError("body_invalid")
    out, owner = {}, {}
    for line, rec in sorted(raw.items()):
        try:
            if set(rec) != {"version", "sha256", "body"} or not VERSION.fullmatch(rec["version"]) \
                    or not isinstance(rec["sha256"], str) or not isinstance(rec["body"], dict) or rec["body"].get("line") != line:
                raise ValueError(line)
            body = lines.Line.model_validate({k: x for k, x in rec["body"].items() if k != "line"})
            lines._check(lines.Entrypoints(lines={line: body}))  # id, label, number
        except (ValueError, TypeError, AttributeError):
            dropped[f"binding/{line}"] = "body_invalid"
            continue
        if (body.flow, body.version) not in flows:
            dropped[f"binding/{line}"] = "flow_dropped" if f"flow/{body.flow}/{body.version}" in dropped else "lock_unresolved"
            continue
        if body.number is not None and (first := owner.setdefault(lines.norm(body.number), line)) != line:
            dropped[f"binding/{line}"] = f"number_clash ({first})"
            continue
        out[line] = {"version": rec["version"], "sha256": rec["sha256"], "line": body}
    return out
