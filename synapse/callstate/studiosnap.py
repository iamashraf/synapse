"""The studio's published bundle, verified, in call-state's memory.

STUDIO_PUBLISHED is the bundle volume (mounted read-only here) and STUDIO_BUNDLE_KEY_DIR its MAC key ring (its own ring:
never call-state's or the studio's audit key). Every read goes through bundle.read_bundle, which checks the pointer, the
MAC, every file hash, the image hashes and every body before anything is used. A bundle that fails keeps the last good one
serving and is audited once per change; a failure whose verified manifest or KILL record says kill drops the studio lines
at once. With no studio configured, no bundle yet or no verified bundle, every studio query answers "not a studio line" and
call-state serves flows/ alone: a studio fault can never take a flows/ line down."""
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

from synapse.audit.keys import KeyRing
from synapse.callstate.studiopin import PinError, pin_agents, pin_one
from synapse.flow import lines, loader
from synapse.flow.lines import Resolved
from synapse.flow.model import FlowDoc
from synapse.flow.validate import validate
from synapse.guard.floor import FLOOR_SHA256
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.studio import bundle
from synapse.studio.activeset import ActiveSet
from synapse.studio.catalogue import CATALOGUE_SHA
from synapse.studio.packs import PACKS_SHA256

CHECK_EVERY = 1.0  # seconds between two stats of the pointer on the call path
Audit = Callable[[str, str, str], None]  # (action, outcome, reason)
EXPECT = bundle.Expected(CATALOGUE_SHA, FLOOR_SHA256, PACKS_SHA256)


def flow_check(prompts_root: Path) -> bundle.FlowCheck:
    """The 4b loader and validator on a bundled flow, against the bundle's own catalogue. Never compiles a graph."""
    def run(doc: dict, aset: ActiveSet) -> list:
        try:
            d = loader.load_text(json.dumps(doc), fmt="json")
        except (ValueError, TypeError):  # FlowFormatError, or a document json cannot write
            return ["flow_format"]
        return list(validate(d, aset.to_flow_catalogue()).issues)
    return run


@dataclass(frozen=True)
class Index:
    """One verified bundle as call-state uses it: line -> (exposure, Resolved), number -> line."""
    seq: int
    lines: dict[str, tuple[str, Resolved]]
    numbers: dict[str, str]
    bundle: bundle.VerifiedBundle
    dropped: dict[str, str]  # the bundle's drops, plus each line whose locked agent the bundle does not hold

log = logging.getLogger(__name__)


def _as_locked(vb: bundle.VerifiedBundle, locks: dict) -> ActiveSet:
    """The active set with each superseded agent a flow locks put back, so promoting an agent never takes a line down. A
    retired agent with no successor is not put back, and a disabled version still stops its line."""
    a = vb.activeset
    agents, unevaluated = dict(a.agents), set(a.unevaluated)
    for key, lock in locks.items():
        kind, _, name = key.partition(":")
        old = vb.held.get((name, lock.get("version"))) if kind == "agent" and name in agents else None
        if old:
            agents[name] = old
            (unevaluated.discard if f"{name}@{lock['version']}" in vb.manifest.evaluated else unevaluated.add)(name)
    return replace(a, agents=agents, unevaluated=frozenset(unevaluated))


def index(vb: bundle.VerifiedBundle) -> Index:
    out, numbers, dropped = {}, {}, dict(vb.dropped)
    for line_id, rec in vb.bindings.items():
        b = rec["line"]
        if {f"binding/{line_id}/{rec['version']}", f"flow/{b.flow}/{b.version}"} & vb.disabled:
            continue  # a disabled binding or flow version: the line is unavailable
        entry = vb.flows[(b.flow, b.version)]
        try:
            doc = loader.load_text(json.dumps(entry.document), fmt="json")
        except (ValueError, TypeError):  # a document the loader refuses: this line is unavailable, the others stay
            dropped[f"binding/{line_id}"] = "flow_format"
            continue
        try:
            agents = pin_agents(entry.locks, _as_locked(vb, entry.locks))
        except (PinError, KeyError, ValueError):  # a locked agent the bundle does not hold as active: the line is unavailable
            dropped[f"binding/{line_id}"] = "agent_unpinned"
            continue
        if any(f"agent/{n}/{a['version']}" in vb.disabled for n, a in agents.items()):
            continue
        out[line_id] = (b.exposure, Resolved(line_id, b.flow, b.version, loader.sha256(doc), doc, source="studio",
                                             seq=vb.manifest.seq, version_sha=entry.sha256, binding_version=rec["version"],
                                             agents=agents or None))
        if b.number and b.exposure == "public":
            numbers[lines.norm(b.number)] = line_id
    return Index(vb.manifest.seq, out, numbers, vb, dropped)


class StudioSnapshot:
    def __init__(self, root: Path | None, key_dir: Path | None, *, prompts_root: Path, audit: Audit,
                 clock: Callable[[], float] = time.monotonic):
        self.root, self.key_dir, self._audit, self._clock = root, key_dir, audit, clock
        self._vfb = flow_check(prompts_root)
        self._mutex = threading.Lock()
        self._watermark, self._generation = bundle.Watermark(), 0  # anti-replay, kept across reads
        self._stamp: tuple | None = None
        self._next = 0.0
        self._last_refusal: str | None = None
        self._loaded_at: float | None = None
        self.index: Index | None = None
        self.kill = False
        self._shell: tuple[frozenset[str], dict[str, str]] = (frozenset(), {})  # flows/'s line ids, number -> line
        self._shadows: dict[str, str] = {}  # the shadowed set last said
        self._shadow_mutex = threading.Lock()
        if root is not None:
            self.check_reload(force=True)

    @classmethod
    def of(cls, aset: ActiveSet) -> "StudioSnapshot":
        """An active set held in memory, with no lines: for the tools that run call-state in process (sim, red team,
        preflight), where no studio publishes."""
        snap = cls(None, None, prompts_root=PROMPTS_ROOT, audit=lambda *row: None)
        held = SimpleNamespace(activeset=aset, disabled=frozenset(), staged={}, manifest=SimpleNamespace(seq=0, active=()))
        snap.index = Index(0, {}, {}, held, {})
        return snap

    @classmethod
    def from_env(cls, env=os.environ, **kw) -> "StudioSnapshot":
        root, keys = env.get("STUDIO_PUBLISHED"), env.get("STUDIO_BUNDLE_KEY_DIR")
        if bool(root) != bool(keys):
            raise ValueError("STUDIO_PUBLISHED and STUDIO_BUNDLE_KEY_DIR go together")
        if keys and env.get("AUDIT_KEY_DIR") and Path(keys).resolve() == Path(env["AUDIT_KEY_DIR"]).resolve():
            raise ValueError("the studio bundle key ring must not be the audit key ring")
        log.info("studio bundle: STUDIO_PUBLISHED %s, STUDIO_BUNDLE_KEY_DIR %s", "set" if root else "unset", "set" if keys else "unset")
        return cls(Path(root) if root else None, Path(keys) if keys else None, **kw)

    def _stamp_now(self) -> tuple:
        out = []
        for name in ("CURRENT", "KILL"):
            try:
                st = os.stat(self.root / name)
                out.append((st.st_size, st.st_mtime_ns, st.st_ino))
            except OSError:
                out.append(None)
        return tuple(out)

    def check_reload(self, *, force: bool = False) -> None:
        """At most one stat of the pointer per CHECK_EVERY on the call path; a read only when CURRENT or KILL changed."""
        if self.root is None:
            return
        now = self._clock()
        if not force and now < self._next:
            return
        if not (self._mutex.acquire(timeout=5) if force else self._mutex.acquire(blocking=False)):
            return  # a reload is running: serve what is adopted
        try:
            self._next = now + CHECK_EVERY
            stamp = self._stamp_now()
            if not force and stamp == self._stamp:
                return
            self._stamp = stamp
            self._load()
            self._note_shadows()
        finally:
            self._mutex.release()

    def set_shell(self, line_ids, numbers: dict[str, str]) -> None:
        """flows/'s line ids and public numbers (normalised number -> line), at start and after every flows/ load."""
        self._shell = (frozenset(line_ids), dict(numbers))
        self._note_shadows()

    def shadowed(self) -> dict[str, str]:
        """Studio lines flows/ shadows, as start_call resolves: line -> "line_id" (flows/ binds the same id and keeps it) or
        "number (<flows line>)" (flows/ answers the number first; the studio line still serves by its id)."""
        ids, numbers = self._shell
        idx = self.index
        if idx is None or self.kill:
            return {}
        out = {line: "line_id" for line in idx.lines if line in ids}
        return out | {line: f"number ({numbers[n]})" for n, line in idx.numbers.items() if n in numbers and line not in out}

    def _note_shadows(self) -> None:
        """A shadow is never silent: one audit row and one log line per change, and one more when it ends."""
        with self._shadow_mutex:
            now = self.shadowed()
            if now == self._shadows:
                return
            self._shadows = now
        why = "; ".join(f"line/{k} {r}" for k, r in sorted(now.items())) or "none"
        log.warning("studio lines shadowed by flows/: %s", why)
        self._audit("studio_store", "shadowed", why)

    def _refuse(self, reason: str) -> None:
        if reason != self._last_refusal:  # once per change, not once per call
            self._last_refusal = reason
            self._audit("studio_store", "refused", reason)

    def _load(self) -> None:
        try:
            keys = KeyRing(self.key_dir)  # read again each time: a new key (rotation) verifies from the next bundle
        except (ValueError, OSError):
            return self._refuse("key_ring")
        try:
            vb = bundle.read_bundle(self.root, keys, expect=EXPECT, validate_flow_body=self._vfb, verify_locks=bundle.locks_check,
                                    min_generation=self._generation, watermark=self._watermark)
            new = index(vb)
        except bundle.BundleError as e:
            if e.kill:  # a verified manifest or KILL record says kill: no studio line, whatever was good before
                self.index, self.kill = None, True
            if e.code == "current_missing" and self.index is None and not e.kill:
                return  # nothing published yet: not a fault
            return self._refuse(e.code)
        except Exception as e:  # anything past the reader (an index fault) is a refusal, never a raw error on the call path
            log.warning("studio bundle index fault: %s", type(e).__name__)
            return self._refuse("body_invalid")
        self._generation, self._last_refusal = vb.generation, None
        self.kill = vb.kill
        self.index = None if vb.kill else new
        self._loaded_at = self._clock()
        log.info("studio bundle loaded: seq %s, %d lines%s", vb.manifest.seq, len(new.lines), " (kill)" if vb.kill else "")
        self._audit("studio_store", "loaded", f"seq {vb.manifest.seq}" + (" kill" if vb.kill else ""))
        if new.dropped:  # a block, flow or line that failed its own checks: only it (and what needs it) is unavailable, and it says why
            why = "; ".join(f"{k} {r}" for k, r in sorted(new.dropped.items()))
            log.warning("studio bundle seq %s dropped: %s", vb.manifest.seq, why)
            self._audit("studio_store", "dropped", why)

    def _lines(self) -> dict:
        idx = self.index
        return idx.lines if idx is not None and not self.kill else {}

    def resolve(self, line_id: str | None, test: bool, shell_lines=frozenset()) -> Resolved | None:
        """The studio line's pinned flow, or None when it is not a studio line (the caller then asks flows/). A line id
        that flows/ also binds is never a studio line: the shell keeps it. Raises LineUnavailable for test-only without
        `test`, with the one message."""
        if line_id is None or line_id in shell_lines:
            return None
        found = self._lines().get(line_id)
        if found is None:
            return None
        if found[0] == "test_only" and not test:
            raise lines.LineUnavailable(lines.UNAVAILABLE)
        return found[1]

    def docs(self) -> list[tuple[FlowDoc, str]]:
        """(document, sha256) of each line the studio serves: what the graph cache must hold before the first call."""
        return [(r.doc, r.sha256) for _, r in self._lines().values()]

    def flow_catalogue(self):
        """The current bundle's flow catalogue, for checking a flows/ line at call start; None with no bundle or under the
        kill switch (as pin_named pins nothing then)."""
        idx = self.index
        return None if idx is None or self.kill else idx.bundle.activeset.to_flow_catalogue()

    def pin_named(self, names) -> dict[str, dict]:
        """For a flows/ line: each named agent the current bundle holds active, pinned as a studio flow's lock pins it. A name
        the bundle lacks, or whose active version it disables, is left out; with no bundle or under the kill switch, none."""
        idx = self.index
        if idx is None or self.kill:
            return {}
        a, off = idx.bundle.activeset, idx.bundle.disabled
        locks = {f"agent:{n}": {"version": a.agents[n][0].version, "sha256": a.agents[n][0].sha256} for n in names if n in a.agents}
        return {n: r for n, r in pin_agents(locks, a).items() if f"agent/{n}/{r['version']}" not in off}

    def stage(self, pins: dict[str, dict] | None, call_id: str, test: bool) -> dict[str, dict] | None:
        """The pins of one call with each staged agent swapped in: the test version on a test call, else the canary
        version for its share of calls and for the call ids it lists. The same call and agent always answer the same.
        A staged version that cannot be pinned leaves the live one."""
        idx = self.index
        if idx is None or self.kill or not pins:
            return pins
        vb, out = idx.bundle, dict(pins)
        for name in pins:
            found = vb.staged.get(("test" if test else "canary", name))
            if found is None:
                continue
            lock, defn, e = found
            if not test and call_id not in e["calls"]:
                if int(hashlib.sha256(f"{call_id}/{name}".encode()).hexdigest()[:8], 16) % 100 >= e["share"]:
                    continue
            if f"agent/{name}/{lock.version}" in vb.disabled:
                continue
            try:
                out[name] = pin_one(name, lock.version, defn, vb.activeset) | {"model_eval": "passed" if e["evaluated"] else "not_passed"}
            except (PinError, KeyError, ValueError):
                log.warning("staged agent %s %s cannot be pinned: the live version serves", name, lock.version)
        return out

    def disabled_agents(self, pinned: dict) -> frozenset[str]:
        """The pinned studio agents that must not act now: all of them under the kill switch, else those whose pinned
        version the current bundle disables. No verified bundle (and no kill seen) disables nothing: the pin stands."""
        if self.kill:
            return frozenset(pinned)
        idx = self.index
        off = idx.bundle.disabled if idx is not None else frozenset()
        return frozenset(n for n, a in pinned.items() if f"agent/{n}/{a.get('version')}" in off)

    def sensitivity_live(self) -> dict:
        """What a call in progress needs to apply a disable or tightening of the caller-data policy: the kill switch, the
        disabled versions and the active policy. A kill is explicit; {} with no verified bundle (the worker passes nothing)."""
        idx = self.index
        if self.kill:
            return {"kill": True, "disabled": [], "active": None}
        if idx is None:
            return {}
        vb, act = idx.bundle, idx.bundle.activeset.sensitivity
        return {"kill": self.kill, "disabled": sorted(r.split("/")[2] for r in vb.disabled if r.startswith("sensitivity/") and r.count("/") == 2),
                "active": {"version": act[0].version, "sha256": act[0].sha256, "policy": act[1].model_dump(mode="json")} if act else None}

    def call_target(self, flow: str):
        """A call step's target as flow.store.call_targets resolves it, studio first: None when the studio has no active
        version of `flow` (the caller then asks flows/); ("studio", None) when it has one that cannot serve (dropped,
        disabled, an agent it locks is not active), so the step takes its error edge and never falls back to flows/;
        else ("studio", (version, sha256, doc, pin)) with the part's studio pin."""
        idx = self.index
        if idx is None or self.kill:
            return None
        vb = idx.bundle
        version = next((r.split("/")[2] for r in vb.manifest.active if r.startswith(f"flow/{flow}/") and r.count("/") == 2), None)
        if version is None:
            return None
        entry = vb.flows.get((flow, version))
        if entry is None or f"flow/{flow}/{version}" in vb.disabled:
            return ("studio", None)
        try:
            agents = pin_agents(entry.locks, _as_locked(vb, entry.locks))
            doc = loader.load_text(json.dumps(entry.document), fmt="json")
        except (PinError, KeyError, ValueError):
            return ("studio", None)
        if any(f"agent/{n}/{a['version']}" in vb.disabled for n, a in agents.items()):
            return ("studio", None)
        pin = {"seq": vb.manifest.seq, "version_sha": entry.sha256, "binding_version": None, **({"agents": agents} if agents else {})}
        return ("studio", (version, loader.sha256(doc), doc, pin))

    def line_for_number(self, number: str) -> str | None:
        idx = self.index
        return idx.numbers.get(lines.norm(number)) if idx is not None and not self.kill else None

    def _targets(self) -> dict:
        """Each live agent that has a blocking target: its version and targets, for the console's missed-target alert."""
        agents = self.index.bundle.activeset.agents if self.index else {}
        return {n: {"version": lk.version, "targets": [t.model_dump() for t in a.performance.measures]}
                for n, (lk, a) in agents.items() if a.performance and any(t.blocks for t in a.performance.measures)}

    def adopted(self) -> dict:
        idx = self.index
        return {"configured": self.root is not None, "kill": self.kill, "seq": idx.seq if idx else None,
                "age_s": None if self._loaded_at is None else round(self._clock() - self._loaded_at, 1),
                "refused": self._last_refusal, "dropped": dict(idx.dropped) if idx else {},
                "shadowed": self.shadowed(),
                "agents": self._targets(),
                "lines": {k: {"flow": r.flow, "version": r.version, "exposure": exp, "binding_version": r.binding_version}
                          for k, (exp, r) in (idx.lines.items() if idx else ())}}
