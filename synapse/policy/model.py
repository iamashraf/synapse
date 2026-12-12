"""The policy vocabulary: who asks (Subject), what they touch (Resource), the facts around it (Context), the answer (Decision)."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Mapping

from synapse.callmemory import CallMemory
from synapse.policy.agent_view import AgentView

BOTH = frozenset({"public", "internal"})


@dataclass(frozen=True)
class Subject:
    identity: str | None = None  # mTLS name; None means no identity
    listener: str = "internal"  # "public" or "internal"
    audience: str | None = None  # the credential audience verified for this request; None means no valid credential
    bound_call: str | None = None  # the call id the verified credential belongs to
    user: str | None = None  # staff only from here
    role: str | None = None  # the primary role
    team: str | None = None
    stepup_at: float | None = None  # unix time of the last step-up
    roles: frozenset[str] = frozenset()  # every role a stacked person holds; a rule's roles match any of these or `role`


@dataclass(frozen=True)
class Resource:
    kind: str
    call_id: str | None = None
    owner: str | None = None  # customer id
    team: str | None = None
    attrs: Mapping[str, Any] = field(default_factory=dict)  # facts the handler read, such as origin_ok, card_real, to


@dataclass(frozen=True)
class CallFacts:
    state: str
    customer_id: str | None
    pending_handoff: str | None
    pending: Mapping[str, Any] | None  # the freeze dict, or None
    handles: Mapping[str, str]
    record: CallMemory
    guard_locked: bool  # required: a constructor that forgets it is a TypeError, which the engine denies (P-ERR)
    agents: AgentView | None = None  # the the built-ins plus this call's pinned studio agents (None = built-ins only)
    flow: str | None = None  # the pinned flow's name, for a policy block scoped to flows
    calls_by_action: Mapping[str, int] = field(default_factory=dict)  # runs that went through, for a max_calls policy


@dataclass(frozen=True)
class Context:
    now: float  # the service's monotonic clock
    wall: datetime  # UTC wall time, for staff session and step-up freshness
    call: CallFacts | None = None
    limits: Mapping[str, float] = field(default_factory=dict)  # hop_limit, confirm_ttl, ...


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
    actions: frozenset[str]
    effect: Literal["allow", "deny"] = "allow"
    listeners: frozenset[str] = BOTH
    identities: frozenset[str] = frozenset()  # empty: any; "*": any named identity except browser
    audiences: frozenset[str] = frozenset()  # empty: any
    roles: frozenset[str] = frozenset()  # empty: any
    conditions: tuple[str, ...] = ()
    legacy: bool = False


@dataclass(frozen=True)
class ActionSpec:
    state_changing: bool
    audit_allow: bool = True
