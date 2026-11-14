"""The ONE route table: the role->action table, each /api route's required action, and the /api/me permission list.

Action ids have exactly one dot. `require(action)` and `/api/me` read from here, and a test fails when a
registered /api route is missing from ROUTES. A later policy adapter can turn each entry into a RouteSpec.
Later tasks add their routes here, and add their actions to ROLE_PERMISSIONS.
"""
ROLE_PERMISSIONS = {
    "agent": ("calls.read",),
    "supervisor": ("calls.read", "calls.watch", "flows.read", "lines.read"),
    "admin": ("calls.read", "calls.watch", "flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage"),
}
PUBLIC = frozenset({"health.read", "session.login"})                 # no session needed
SIGNED_IN = frozenset({"session.logout", "session.read"})            # any signed-in user, no role check
ROLE_ACTIONS = frozenset(a for perms in ROLE_PERMISSIONS.values() for a in perms)
ALL_ACTIONS = ROLE_ACTIONS | PUBLIC | SIGNED_IN

ROUTES = (  # (method, path, action)
    ("GET", "/api/health", "health.read"),
    ("POST", "/api/login", "session.login"),
    ("POST", "/api/logout", "session.logout"),
    ("GET", "/api/me", "session.read"),
    ("GET", "/api/catalogue", "flows.read"),
    ("GET", "/api/flows", "flows.read"),
    ("GET", "/api/flows/{name}/versions/{version}", "flows.read"),
    ("POST", "/api/flows/validate", "flows.draft"),
    ("POST", "/api/flows/{name}/drafts", "flows.draft"),
    ("POST", "/api/flows/{name}/versions/{version}/publish", "flows.publish"),
    ("POST", "/api/flows/{name}/versions/{version}/reject", "flows.publish"),
    ("GET", "/api/lines", "lines.read"),
    ("POST", "/api/lines/{line_id}/bind", "lines.bind"),
    ("GET", "/api/calls", "calls.read"),
    ("GET", "/api/calls/{call_id}", "calls.read"),
    ("GET", "/api/events", "calls.read"),
)

# What /api/me offers each role as navigation: (id, label, group, icon, action the role must hold, path = the UI route; contract v1.4: the calls entry keeps id `calls`, path /wall).
NAV = (
    ("flows", "Flows", "Build", "flows", "flows.read", "/flows"),
    ("lines", "Lines", "Build", "lines", "lines.read", "/lines"),
    ("calls", "Live wall", "Operate", "calls", "calls.read", "/wall"),
)
