"""Authorisation: ONE function, default deny. The role table lives in routes_table.py."""
from dataclasses import dataclass

from .routes_table import NAV, ROLE_ACTIONS as ACTIONS, ROLE_PERMISSIONS
from .users import User

OWN_ONLY = {("agent", "calls.read")}  # allowed only on a resource the subject owns


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


def permissions(role: str) -> list[str]:
    return list(ROLE_PERMISSIONS.get(role, ()))


def nav(role: str) -> list[dict]:
    return [{"id": i, "label": label, "group": group, "path": path, "icon": icon}
            for i, label, group, icon, action, path in NAV if action in ROLE_PERMISSIONS.get(role, ())]


def authorize(subject: User | None, action: str, resource: dict | None = None) -> Decision:
    if subject is None:
        return Decision(False, "no_subject")
    if action not in ROLE_PERMISSIONS.get(subject.role, ()):
        return Decision(False, "role_lacks_action")
    if (subject.role, action) in OWN_ONLY and (resource or {}).get("owner_id") != subject.id:
        return Decision(False, "not_owner")  # a missing resource is a deny too
    return Decision(True, "role_allows")


CREATES = {"superuser": "admin", "admin": "supervisor", "supervisor": "agent"}  # who creates which role (one each)
CONTROLS = {"superuser": ("admin",), "admin": ("supervisor", "agent"), "supervisor": ("agent",)}  # disable / enable / reset


def can_create(actor_role: str, role: str) -> bool:
    return CREATES.get(actor_role) == role


def controls(actor_role: str, target_role: str) -> bool:
    return target_role in CONTROLS.get(actor_role, ())
