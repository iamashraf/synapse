"""Stand-ins for the policy library (Parts 1 and 2) and the audit chain (Parts 3 and 4), built by other tasks.

`ensure()` installs them in sys.modules only when the real modules cannot be imported, so once those Parts are
merged this file does nothing and `tests/test_policy_service.py` runs against the real library and the real Chain.
The stubs implement only the interface the plan states and only what `synapse/policy/service.py` calls.
"""
import hashlib
import json
import sys
import types
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

REAL_POLICY_DIR = Path(__file__).resolve().parent.parent / "synapse" / "policy"
STUBBED = False


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


def ensure() -> bool:
    """Install the stubs if the real modules are absent. Returns True when stubs are in use."""
    global STUBBED
    try:
        import synapse.audit.chain  # noqa: F401
        import synapse.audit.row  # noqa: F401
        import synapse.policy.engine  # noqa: F401
        import synapse.policy.model  # noqa: F401
        import synapse.policy.rules  # noqa: F401
        return STUBBED
    except ImportError:
        pass
    for name in [n for n in sys.modules if n.startswith(("synapse.policy.", "synapse.audit.")) or n in ("synapse.policy", "synapse.audit")]:
        if name not in ("synapse.policy.routes", "synapse.policy.service"):
            del sys.modules[name]
    import synapse

    @dataclass(frozen=True)
    class Subject:
        identity: str | None
        listener: str
        audience: str | None = None
        bound_call: str | None = None
        user: str | None = None
        role: str | None = None
        team: str | None = None
        stepup_at: float | None = None

    @dataclass(frozen=True)
    class Resource:
        kind: str
        call_id: str | None = None
        owner: str | None = None
        team: str | None = None
        attrs: Mapping[str, Any] = field(default_factory=dict)

    @dataclass(frozen=True)
    class Context:
        now: float
        wall: datetime
        call: Any = None
        limits: Mapping[str, float] = field(default_factory=dict)

    @dataclass(frozen=True)
    class Decision:
        allow: bool
        action: str
        rule_id: str
        reason: str
        policy_sha256: str

    @dataclass(frozen=True)
    class Rule:
        id: str
        actions: frozenset
        effect: str = "allow"
        listeners: frozenset = frozenset({"public", "internal"})
        identities: frozenset = frozenset()
        audiences: frozenset = frozenset()
        roles: frozenset = frozenset()
        conditions: tuple = ()
        legacy: bool = False

    @dataclass(frozen=True)
    class ActionSpec:
        state_changing: bool
        audit_allow: bool = True

    def authorize(subject, action, resource, ctx, *, rules=None, actions=None):
        rules = rules if rules is not None else sys.modules["synapse.policy.rules"].RULES
        sha = hashlib.sha256(repr((rules, sorted(actions or {}))).encode()).hexdigest()
        named = [r for r in rules if action in r.actions]
        if not named:
            return Decision(False, action, "P29", "unknown action", sha)
        for r in named:
            if (subject.listener in r.listeners and (not r.identities or subject.identity in r.identities)
                    and (not r.audiences or subject.audience in r.audiences)):
                return Decision(True, action, r.id, "", sha)
        return Decision(False, action, "P29", "identity not allowed", sha)

    @dataclass(frozen=True)
    class SubjectRef:
        identity: str | None = None
        listener: str | None = None
        audience: str | None = None
        user: str | None = None
        role: str | None = None

    @dataclass(frozen=True)
    class AuditEvent:
        kind: str
        action: str
        decision: str
        rule_id: str
        reason: str
        subject: SubjectRef
        call_id: str | None = None
        customer: str | None = None
        resource: str | None = None
        suppressed: int = 0
        policy: str = "-"

    class AuditUnavailable(Exception):
        pass

    class Chain:
        """In-memory chain: keeps each written event as a dict in `rows`."""

        def __init__(self):
            self.rows: list[dict] = []
            self.degraded = False

        def write(self, event):
            self.rows.append(asdict(event))

    synapse_policy = _module("synapse.policy", __path__=[str(REAL_POLICY_DIR)])
    _module("synapse.policy.model", Subject=Subject, Resource=Resource, Context=Context, Decision=Decision,
            Rule=Rule, ActionSpec=ActionSpec)
    _module("synapse.policy.engine", authorize=authorize)
    _module("synapse.policy.rules", RULES=(), ACTIONS={})
    synapse_audit = _module("synapse.audit", __path__=[])
    _module("synapse.audit.row", AuditEvent=AuditEvent, SubjectRef=SubjectRef)
    _module("synapse.audit.chain", Chain=Chain, AuditUnavailable=AuditUnavailable)
    synapse.policy, synapse.audit = synapse_policy, synapse_audit
    STUBBED = True
    return True


def make_chain(tmp_path: Path):
    """A chain that records rows: the stub, or (once Part 4 is merged) a real Chain with a fresh key."""
    if STUBBED:
        from synapse.audit.chain import Chain
        return Chain()
    from synapse.audit.chain import Chain  # not exercised until Part 4 merges
    from synapse.audit.keys import KeyRing, keygen
    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    keygen(keys)
    chain = Chain("toy", tmp_path / "log", KeyRing(keys))
    chain.open()
    return chain


def rows(chain) -> list[dict]:
    """The rows written so far as dicts, whichever chain is in use."""
    if STUBBED:
        return list(chain.rows)
    every = [json.loads(line) for f in sorted(chain.log_dir.glob("audit-*.jsonl")) for line in f.read_text().splitlines()]
    return [r for r in every if r["kind"] != "system"]
