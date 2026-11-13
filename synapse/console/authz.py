"""Authorisation: ONE function, default deny. The role table is from the API contract."""
from dataclasses import dataclass

from .users import User

ROLE_PERMISSIONS = {
    "agent": ("calls.read",),
    "supervisor": ("calls.read", "calls.watch", "flows.read", "lines.read"),
    "admin": ("calls.read", "calls.watch", "flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage"),
}
ACTIONS = frozenset(a for perms in ROLE_PERMISSIONS.values() for a in perms)
OWN_ONLY = {("agent", "calls.read")}  # allowed only on a resource the subject owns


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


def permissions(role: str) -> list[str]:
    return list(ROLE_PERMISSIONS.get(role, ()))


def authorize(subject: User | None, action: str, resource: dict | None = None) -> Decision:
    if subject is None:
        return Decision(False, "no_subject")
    if action not in ROLE_PERMISSIONS.get(subject.role, ()):
        return Decision(False, "role_lacks_action")
    if (subject.role, action) in OWN_ONLY and (resource or {}).get("owner_id") != subject.id:
        return Decision(False, "not_owner")  # a missing resource is a deny too
    return Decision(True, "role_allows")
