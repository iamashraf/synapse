"""Policy blocks that can only narrow: they run after synapse.policy and can turn an allow into a deny, never the reverse."""
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Mapping, Sequence
from zoneinfo import ZoneInfo

from pydantic import Field, model_serializer

from synapse.escalation.hours import _zone, check_tz
from synapse.flow.model import Name
from synapse.policy.model import Decision
from synapse.policy.rules import ACTIONS
from synapse.studio.blocks.common import BlockIssue, Strict, Text, Tier, canonical_json, dump, tier_at_least

LONDON = ZoneInfo("Europe/London")
_HHMM = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
# memory.* and knowledge.* are decided by their own services, which never run narrow: a constraint on them would fail open
_NARROWABLE = ("bank.",)
_FIELDS = {"min_tier": {"tier"}, "max_calls": {"n"}, "deny": set(), "window": {"start", "end", "zone"}}


class Constraint(Strict):
    kind: Literal["min_tier", "max_calls", "deny", "window"]
    action: str
    tier: Tier | None = None
    n: int | None = Field(None, ge=0, le=20)
    start: str | None = None
    end: str | None = None
    zone: str | None = None  # a window's time zone; unset is Europe/London, and an unset one stays out of the dump so old shas hold

    @model_serializer(mode="wrap")
    def _dump(self, handler):
        d = handler(self)
        if d.get("zone") is None:
            d.pop("zone", None)
        return d


class PolicyScope(Strict):
    agents: list[Name] = Field(default=[], max_length=8)
    flows: list[Name] = Field(default=[], max_length=8)


class PolicyDef(Strict):
    name: Name
    title: Text(60)
    scope: PolicyScope
    constraints: list[Constraint] = Field(min_length=1, max_length=16)


@dataclass(frozen=True)
class NarrowFacts:
    tier: str
    calls_by_action: Mapping[str, int]
    wall: datetime
    agent: str
    flow: str


_MSG = {
    "action_unknown": "action is not in the policy library",
    "action_not_narrowable": "only bank actions can be narrowed",
    "field_missing_for_kind": "constraint is missing a field its kind needs",
    "field_not_for_kind": "constraint has a field its kind does not use",
    "window_bad": "window needs HH:MM start and end that differ (start after end runs overnight)",
    "zone_unknown": "zone is not a known time zone",
    "duplicate_constraint": "the same kind and action appear twice",
}


def _zone_known(tz: str) -> bool:
    try:
        check_tz(tz)
    except ValueError:
        return False
    return True


def validate_policy_def(p: PolicyDef) -> list[BlockIssue]:
    found, seen = [], set()
    for k, c in enumerate(p.constraints):
        at = f"constraints[{k}]"
        if c.action not in ACTIONS:
            found.append(("action_unknown", at))
        elif not c.action.startswith(_NARROWABLE):
            found.append(("action_not_narrowable", at))
        need = _FIELDS[c.kind]
        given = {f for f in ("tier", "n", "start", "end", "zone") if getattr(c, f) is not None}
        if need - given - {"zone"}:
            found.append(("field_missing_for_kind", at))
        if given - need:
            found.append(("field_not_for_kind", at))
        if c.kind == "window" and {"start", "end"} <= given and not (
                _HHMM.fullmatch(c.start) and _HHMM.fullmatch(c.end) and c.start != c.end):
            found.append(("window_bad", at))
        if c.zone is not None and not _zone_known(c.zone):
            found.append(("zone_unknown", at))
        if (c.kind, c.action) in seen:
            found.append(("duplicate_constraint", at))
        seen.add((c.kind, c.action))
    return [BlockIssue(code, path, _MSG[code]) for code, path in found]


def _fails(c: Constraint, f: NarrowFacts) -> tuple[str, str] | None:
    if c.kind == "min_tier" and not tier_at_least(f.tier, c.tier):
        return "PN01", "narrowed: tier too low"
    if c.kind == "max_calls" and f.calls_by_action.get(c.action, 0) >= c.n:
        return "PN02", "narrowed: call limit"
    if c.kind == "deny":
        return "PN03", "narrowed: not permitted"
    if c.kind == "window":
        wall = f.wall if f.wall.tzinfo else f.wall.replace(tzinfo=timezone.utc)
        now = wall.astimezone(_zone(c.zone) if c.zone else LONDON).strftime("%H:%M")
        inside = c.start <= now < c.end if c.start < c.end else now >= c.start or now < c.end  # start after end: start to midnight and midnight to end
        if not inside:
            return "PN04", "narrowed: outside hours"
    return None


def narrow(base: Decision, policies: Sequence[PolicyDef], facts: NarrowFacts) -> Decision:
    if not base.allow:
        return base
    for p in sorted(policies, key=lambda p: p.name):
        if (p.scope.agents and facts.agent not in p.scope.agents) or (p.scope.flows and facts.flow not in p.scope.flows):
            continue
        for c in p.constraints:
            if c.action == base.action and (hit := _fails(c, facts)):
                return Decision(False, base.action, hit[0], hit[1], base.policy_sha256)
    return base


def narrowing_sha(policies: Sequence[PolicyDef]) -> str:
    return hashlib.sha256(canonical_json({"policies": [dump(p) for p in sorted(policies, key=lambda p: p.name)]})).hexdigest()
