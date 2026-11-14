"""The studio permission conditions. Each is (Subject, Resource, Context) -> a registered refusal reason, or None.

Handlers read the facts first and pass them in `Resource.attrs`. A missing fact raises, and the engine denies (P-ERR),
except where a missing fact is itself the answer (no step-up time, no creator).
Not synapse/policy/conditions.py: that file holds the call-state conditions and is hashed on its own."""
from synapse.policy.engine import condition
from synapse.policy.model import Context, Resource, Subject
from synapse.studio.approval import required_signers

STEPUP_MAX_AGE = 300.0
_NEVER_AUTHOR = ("guardrail", "tool", "policy")  # as in ops: the approver is never an editor, at any risk class
REASON_CODES = frozenset({"manual", "watch_breach", "canary_fail", "superseded", "retired", "incident", "wording", "other_safe"})


@condition("not_builtin")
def not_builtin(s: Subject, r: Resource, c: Context) -> str | None:
    return "not a built-in edit" if r.attrs.get("origin") == "builtin" else None


@condition("draft_owner_or_admin")
def draft_owner_or_admin(s: Subject, r: Resource, c: Context) -> str | None:
    if s.role == "admin":
        return None
    owner = r.attrs.get("created_by")
    return None if owner is not None and owner == s.user else "not your draft"


@condition("stepup_fresh")
def stepup_fresh(s: Subject, r: Resource, c: Context) -> str | None:
    age = None if s.stepup_at is None else c.wall.timestamp() - s.stepup_at
    return None if age is not None and 0 <= age <= STEPUP_MAX_AGE else "step-up required"


@condition("approver_eligible")
def approver_eligible(s: Subject, r: Resource, c: Context) -> str | None:
    rule = required_signers(r.attrs["risk"], r.attrs["author"], frozenset(r.attrs["pool"]), r.attrs["mode"])
    if rule.blocked:
        return "second approver required"
    authors = {r.attrs["author"], *r.attrs.get("editors", ())}
    if r.attrs.get("kind") in _NEVER_AUTHOR and s.user in authors or s.user in authors and any(who == "other" for _, who in rule.needs):
        return "self approval refused"  # the author never fills an "other" seat
    return None


@condition("impact_seen")
def impact_seen(s: Subject, r: Resource, c: Context) -> str | None:
    if r.attrs.get("kind") != "agent":
        return None
    return None if r.attrs.get("impact_seen") is True else "impact not seen"


@condition("reason_code_valid")
def reason_code_valid(s: Subject, r: Resource, c: Context) -> str | None:
    return None if r.attrs.get("reason_code") in REASON_CODES else "reason code not allowed"


@condition("kill_on_only")
def kill_on_only(s: Subject, r: Resource, c: Context) -> str | None:
    return None if r.attrs.get("on") is True else "kill on only"


@condition("session_owner")
def session_owner(s: Subject, r: Resource, c: Context) -> str | None:
    user = r.attrs.get("session_user")
    return None if user is not None and user == s.user else "not your session"
