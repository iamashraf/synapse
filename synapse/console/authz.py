"""Authorisation: ONE function, default deny. The role table lives in routes_table.py."""
from dataclasses import dataclass

from .routes_table import HOME, NAV, NAV_GROUPS, ROLE_ACTIONS as ACTIONS, ROLE_PERMISSIONS
from .users import RANK, User

OWN_ONLY = {("agent", "calls.read")}  # allowed only on a resource the subject owns


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


def _roles(roles) -> tuple:
    return (roles,) if isinstance(roles, str) else tuple(roles)


def permissions(roles) -> list[str]:
    """The union over the roles (a single role name is accepted too), in a stable order."""
    held = {p for r in _roles(roles) for p in ROLE_PERMISSIONS.get(r, ())}
    return [p for p in dict.fromkeys(p for perms in ROLE_PERMISSIONS.values() for p in perms) if p in held]


def nav(roles) -> list[dict]:
    """The union of what each role is shown, once per entry, grouped in NAV_GROUPS order then table order."""
    held, rs = set(permissions(roles)), set(_roles(roles))
    rows = [e for e in NAV if held & set(e[4] if isinstance(e[4], tuple) else (e[4],)) and (e[6] is None or rs & set(e[6]))]
    rows.sort(key=lambda e: NAV_GROUPS.index(e[2]))
    return [{"id": i, "label": label, "group": group, "path": path, "icon": icon} for i, label, group, icon, _, path, _r in rows]


def home(roles) -> str:
    """Anyone who can watch the floor lands on it; otherwise the highest role's home."""
    return "/wall" if "calls.watch" in permissions(roles) else HOME[highest(roles)]


def authorize(subject: User | None, action: str, resource: dict | None = None) -> Decision:
    if subject is None:
        return Decision(False, "no_subject")
    granting = [r for r in subject.all_roles if action in ROLE_PERMISSIONS.get(r, ())]
    if not granting:
        return Decision(False, "role_lacks_action")
    if all((r, action) in OWN_ONLY for r in granting) and (resource or {}).get("owner_id") != subject.id:
        return Decision(False, "not_owner")  # a missing resource is a deny too
    return Decision(True, "role_allows")


CREATES = {"superuser": "admin", "admin": "supervisor", "supervisor": "agent"}  # who creates which role (one each)
CONTROLS = {"superuser": ("admin",), "admin": ("supervisor",), "supervisor": ("agent",)}  # disable / enable (no role resets another user's password)


def highest(roles) -> str:
    return max(_roles(roles), key=RANK.index)


def team_scoped(roles) -> bool:
    """A supervisor is limited to their own team unless the person also holds a role that sees every team."""
    held = set(_roles(roles))
    return "supervisor" in held and not held & {"admin", "superuser"}


def can_create(actor_roles, roles) -> bool:
    """Any role the creator holds may create the person's highest role when it is the one directly below it."""
    return any(CREATES.get(r) == highest(roles) for r in _roles(actor_roles))


def controls(actor_roles, target_roles) -> bool:
    """Whoever holds a role that controls the target's highest role controls the person."""
    return any(highest(target_roles) in CONTROLS.get(r, ()) for r in _roles(actor_roles))
