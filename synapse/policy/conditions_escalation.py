"""The escalation conditions. The route handler reads the facts from the engine under its lock and passes them in `Resource.attrs`."""
from .engine import condition
from .model import Context, Resource, Subject


@condition("offered_to_user")
def offered_to_user(s: Subject, r: Resource, ctx: Context) -> str | None:
    return None if s.user is not None and r.attrs["offered_to"] == s.user else "not offered to you"


@condition("same_team")
def same_team(s: Subject, r: Resource, ctx: Context) -> str | None:
    return None if s.team is not None and r.attrs["call_team"] == s.team else "not your team"


@condition("assigned_or_team")
def assigned_or_team(s: Subject, r: Resource, ctx: Context) -> str | None:
    if s.user is not None and r.attrs["owner"] == s.user:
        return None
    return None if s.role == "supervisor" and s.team is not None and r.attrs["call_team"] == s.team else "not assigned"


@condition("presence_move_valid")
def presence_move_valid(s: Subject, r: Resource, ctx: Context) -> str | None:
    return None if r.attrs["move_ok"] else "move not allowed"


@condition("escalation_waiting")
def escalation_waiting(s: Subject, r: Resource, ctx: Context) -> str | None:
    return None if r.attrs["waiting"] else "no escalation to cancel"
