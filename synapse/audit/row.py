"""Typed audit rows. Every field is an enum or an anchored pattern: there is no free-text field, so a PIN, a token or a
card number has nowhere to go. scan() is a second net under the types."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_serializer

from synapse.audit import reasons
from synapse.audit.reasons import AuditRefused

__all__ = ["AuditEvent", "AuditRefused", "AuditRow", "SubjectRef", "scan"]

Name = Annotated[str, StringConstraints(pattern=r"^[a-z0-9._-]{1,64}$")]
Hex64 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_REF = r"^(?:block|flow|binding|bundle|policy):[a-z][a-z0-9_/-]{0,63}(?:@v[0-9]{3})?$"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SubjectRef(_Frozen):
    identity: Name | None = None
    listener: Literal["public", "internal"] | None = None
    audience: Literal["caller", "capability", "memory", "knowledge", "control"] | None = None
    user: Name | None = None
    role: Name | None = None


class AuditEvent(_Frozen):
    """What a caller builds. The writer adds the rest (AuditRow)."""
    kind: Literal["decision", "attempt", "outcome", "system"]
    action: Annotated[str, StringConstraints(pattern=r"^[a-z_]+\.[a-z_]+$")]
    decision: Literal["allow", "deny", "ok", "error"]
    rule_id: Annotated[str, StringConstraints(pattern=r"^P[0-9A-Za-z-]{1,8}$")]
    reason: str
    subject: SubjectRef
    call_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None
    customer: Annotated[str, StringConstraints(pattern=r"^(?:C[0-9]{4,7}|cus_[a-z]{30})$")] | None = None
    resource: Annotated[str, StringConstraints(pattern=(
        r"^(?:card-[0-9]{1,2}|CARD-[0-9]{4}-[A-Z]|unknown card|agent:[a-z_]{1,40}|key:k[0-9]{4}|page|tool:(?:[a-z][a-z0-9_-]{0,63}|\*)|esc:[0-9a-f]{8,32}|svc:[a-z][a-z-]{0,39})$"))] | None = None
    suppressed: int = 0
    policy: Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{64}|-)$")] = "-"
    ref: Annotated[str, StringConstraints(pattern=_REF)] | None = None
    sha: Hex64 | None = None
    count: int | None = Field(None, ge=0)   # rows or facts an erasure or sweep removed; a number, so it carries no secret

    @model_serializer(mode="wrap")
    def _omit_unset_ref_and_sha(self, handler):
        """Left out when None, so every row written before these fields existed keeps its exact bytes and MAC."""
        d = handler(self)
        for k in ("ref", "sha", "count"):
            if d.get(k) is None:
                d.pop(k, None)
        return d

    @field_validator("reason")
    @classmethod
    def _registered(cls, v: str) -> str:
        return reasons.check(v)

    @field_validator("suppressed")
    @classmethod
    def _non_negative(cls, v: int) -> int:
        if v < 0:
            raise ValueError("suppressed must be >= 0")
        return v


class AuditRow(AuditEvent):
    """What the chain writes. Only chain.py builds it."""
    v: Literal[1]
    seq: int
    ts: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?Z$")]
    service: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
    kid: Annotated[str, StringConstraints(pattern=r"^k[0-9]{4}$")]
    prev: Hex64
    mac: Hex64

    @field_validator("seq")
    @classmethod
    def _seq(cls, v: int) -> int:
        if v < 0:
            raise ValueError("seq must be >= 0")
        return v


_DIGITS = re.compile(r"[0-9](?:[ -]?[0-9]){7,}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{24,}")
_CUSTOMER_REF = re.compile(r"cus_[a-z]{30}")
_REF_TOKEN = re.compile(r"[a-z0-9_/-]{24,}")  # a ref is a name: only a long run that holds a digit looks like a secret


class RegisteredRef(str):
    """A `tool:`/`agent:` ref its caller built only after checking the name against the registry. Policy passes it to scan() as known."""


def scan(event: AuditEvent, known: frozenset[str] = frozenset()) -> None:
    """Reject a digit run, 'Bearer ' or a token-shaped run in the caller-supplied fields. Never scans the writer's own
    fields (ts, hashes), which are long hex by design. A field that is exactly an entry of `known` (a full `tool:<id>` or
    `agent:<id>` ref, or a bare tool id under the `tool:` prefix) is skipped: the caller got it from its registry, never from input."""
    s = event.subject
    customer = None if event.customer and _CUSTOMER_REF.fullmatch(event.customer) else event.customer
    for value in (event.action, event.reason, event.resource, customer,
                  s.identity, s.listener, s.audience, s.user, s.role):
        if value is None or value in known or (value.startswith("tool:") and value[5:] in known):
            continue
        if _DIGITS.search(value) or "Bearer " in value or _TOKEN.search(value):
            raise AuditRefused("audit field looks like a secret")  # the value is never repeated
    if event.ref is not None:
        name = event.ref.split("@")[0]
        if _DIGITS.search(name) or any(re.search(r"[0-9]", run) for run in _REF_TOKEN.findall(name)):
            raise AuditRefused("audit field looks like a secret")
