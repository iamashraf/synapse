"""The engine: rules are data, conditions are named pure functions, the answer always names the rule that decided it."""
import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Callable, Mapping, Sequence

from .model import ActionSpec, Context, Decision, Resource, Rule, Subject

log = logging.getLogger("synapse.policy")

Condition = Callable[[Subject, Resource, Context], str | None]  # a refusal reason, or None
CONDITIONS: dict[str, Condition] = {}
DEFAULT_DENY, ERROR = "P29", "P-ERR"
# the dimensions a subject is matched on, in the order a refusal is explained
DIMENSIONS = ("wrong listener", "identity not allowed", "wrong audience", "role not allowed")


def condition(name: str):
    def register(fn: Condition) -> Condition:
        if name in CONDITIONS:
            raise ValueError(f"duplicate condition {name}")
        CONDITIONS[name] = fn
        return fn
    return register


@dataclass(frozen=True)
class Step:
    rule_id: str
    subject_match: bool
    failed: str | None


def _mismatch(rule: Rule, s: Subject) -> int | None:
    """Index into DIMENSIONS of the first dimension the subject fails, or None if the subject matches."""
    if s.listener not in rule.listeners:
        return 0
    if rule.identities and not (
            s.identity in rule.identities
            or ("*" in rule.identities and s.identity is not None and s.identity != "browser")):
        return 1
    if rule.audiences and s.audience not in rule.audiences:
        return 2
    if rule.roles and s.role not in rule.roles and not s.roles & rule.roles:
        return 3
    return None


def _failed_condition(rule: Rule, s: Subject, r: Resource, c: Context) -> str | None:
    for name in rule.conditions:
        if reason := CONDITIONS[name](s, r, c):
            return reason
    return None


def _defaults(rules, actions):
    if rules is None or actions is None:
        from . import rules as production
        rules = production.RULES if rules is None else rules
        actions = production.ACTIONS if actions is None else actions
    return rules, actions


def authorize(subject: Subject, action: str, resource: Resource, ctx: Context, *,
              rules: Sequence[Rule] | None = None, actions: Mapping[str, ActionSpec] | None = None,
              sha: str = "-") -> Decision:
    """`sha`: the audit hash of the table that decides, computed once by the caller; "-" computes it here."""
    try:
        if sha == "-" and rules is None and actions is None:
            from . import rules as production
            sha = production.policy_sha256()
        rules, actions = _defaults(rules, actions)
        if sha == "-":
            sha = policy_sha256(rules, actions)
        named = [r for r in rules if action in r.actions]
        for r in named:
            if r.effect == "deny" and _mismatch(r, subject) is None:
                return Decision(False, action, r.id, "denied by rule", sha)
        for r in named:
            if r.effect == "allow" and _mismatch(r, subject) is None:
                reason = _failed_condition(r, subject, resource, ctx)
                return Decision(reason is None, action, r.id, reason or "allowed", sha)
        # no rule matches this subject: name how the closest one differs (the one that got furthest down DIMENSIONS)
        allows = [r for r in named if r.effect == "allow"]
        if not named:
            reason = "unknown action"
        elif allows:
            reason = DIMENSIONS[max(_mismatch(r, subject) for r in allows)]
        else:
            reason = "denied by rule"
        return Decision(False, action, DEFAULT_DENY, reason, sha)
    except Exception as e:  # never raises, never logs a message: it could carry a request value
        log.error("policy error: %s", type(e).__name__)
        return Decision(False, action, ERROR, "policy error", sha)


def explain(subject: Subject, action: str, resource: Resource, ctx: Context, *,
            rules: Sequence[Rule] | None = None, actions: Mapping[str, ActionSpec] | None = None) -> list[Step]:
    rules, _ = _defaults(rules, actions)
    steps = []
    for r in rules:
        if action not in r.actions:
            continue
        miss = _mismatch(r, subject)
        if miss is not None:
            steps.append(Step(r.id, False, DIMENSIONS[miss]))
            continue
        try:
            failed = None if r.effect == "deny" else _failed_condition(r, subject, resource, ctx)
        except Exception as e:
            log.error("policy error: %s", type(e).__name__)
            failed = "policy error"
        steps.append(Step(r.id, True, failed))
    return steps


def _canonical(rules: Sequence[Rule], actions: Mapping[str, ActionSpec]) -> bytes:
    def rule(r: Rule) -> dict:
        d = asdict(r)
        return {k: sorted(v) if isinstance(v, (set, frozenset)) else v for k, v in d.items()}
    doc = {"rules": [rule(r) for r in rules], "actions": {k: asdict(v) for k, v in sorted(actions.items())}}
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


@lru_cache(maxsize=32)
def _sha(rules: tuple[Rule, ...], actions: tuple[tuple[str, ActionSpec], ...], extra: bytes) -> str:
    return hashlib.sha256(_canonical(rules, dict(actions)) + extra).hexdigest()


def policy_sha256(rules: Sequence[Rule], actions: Mapping[str, ActionSpec], extra: bytes = b"") -> str:
    """Hash of the rule table and the action table (and `extra`, which the production table fills with its condition code)."""
    return _sha(tuple(rules), tuple(sorted(actions.items())), extra)


def check_rules(rules: Sequence[Rule], actions: Mapping[str, ActionSpec]) -> None:
    seen: set[str] = set()
    for r in rules:
        if r.id in seen:
            raise ValueError(f"duplicate rule id {r.id}")
        seen.add(r.id)
        if not r.actions:
            raise ValueError(f"rule {r.id} has no action")
        if r.effect == "deny" and r.conditions:
            raise ValueError(f"deny rule {r.id} has conditions")
        for name in r.conditions:
            if name not in CONDITIONS:
                raise ValueError(f"rule {r.id} names unknown condition {name}")
        for a in r.actions:
            if a not in actions:
                raise ValueError(f"rule {r.id} names action {a} with no ActionSpec")
