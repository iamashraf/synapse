"""The ONE route table: the role->action table, each /api route's required action, and the /api/me permission list.

Action ids have exactly one dot. `require(action)` and `/api/me` read from here, and a test fails when a
registered /api route is missing from ROUTES. A later policy adapter can turn each entry into a RouteSpec.
Later tasks add their routes here, and add their actions to ROLE_PERMISSIONS.
"""
ROLE_PERMISSIONS = {
    "agent": ("calls.read", "desk.handle"),
    "supervisor": ("calls.read", "calls.watch", "flows.read", "lines.read", "users.read", "users.create", "users.disable", "users.reset",
                   "routing.mode", "reviews.read", "reviews.score"),
    "admin": ("flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage",
              "users.read", "users.create", "users.disable", "users.reset", "teams.manage", "studio.chat", "routing.mode",
              "tools.read", "tools.draft", "tools.transition", "reviews.read", "reviews.score", "retrieval.read", "retrieval.write", "cost.read", "audit.read"),
    "superuser": ("flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage",
                  "users.read", "users.create", "users.disable", "users.reset", "audit.read"),
}
PUBLIC = frozenset({"health.read", "session.login", "session.activate", "demo.read"})                 # no session needed
SIGNED_IN = frozenset({"session.logout", "session.read", "session.password"})            # any signed-in user, no role check
ROLE_ACTIONS = frozenset(a for perms in ROLE_PERMISSIONS.values() for a in perms)
ALL_ACTIONS = ROLE_ACTIONS | PUBLIC | SIGNED_IN

ROUTES = (  # (method, path, action)
    ("GET", "/api/health", "health.read"),
    ("GET", "/api/demo/simulator", "demo.read"),
    ("POST", "/api/login", "session.login"),
    ("POST", "/api/logout", "session.logout"),
    ("GET", "/api/me", "session.read"),
    ("POST", "/api/me/password", "session.password"),
    ("POST", "/api/activate", "session.activate"),
    ("GET", "/api/users", "users.read"),
    ("POST", "/api/users", "users.create"),
    ("POST", "/api/users/{id}/disable", "users.disable"),
    ("POST", "/api/users/{id}/enable", "users.disable"),
    ("POST", "/api/users/{id}/reset-password", "users.reset"),
    ("POST", "/api/users/{id}/roles", "users.create"),
    ("GET", "/api/teams", "teams.manage"),
    ("POST", "/api/teams", "teams.manage"),
    ("POST", "/api/users/{id}/team", "teams.manage"),
    ("GET", "/api/catalogue", "flows.read"),
    ("GET", "/api/flows", "flows.read"),
    ("GET", "/api/flows/{name}/versions/{version}", "flows.read"),
    ("POST", "/api/flows/validate", "flows.draft"),
    ("POST", "/api/flows/{name}/drafts", "flows.draft"),
    ("POST", "/api/flows/{name}/versions/{version}/publish", "flows.publish"),
    ("POST", "/api/flows/{name}/versions/{version}/reject", "flows.publish"),
    ("GET", "/api/connectors", "tools.read"),
    ("POST", "/api/connectors", "tools.draft"),
    ("GET", "/api/tools", "tools.read"),
    ("POST", "/api/tools", "tools.draft"),
    ("POST", "/api/tools/{name}/approve", "tools.transition"),
    ("POST", "/api/tools/{name}/canary", "tools.transition"),
    ("POST", "/api/tools/{name}/activate", "tools.transition"),
    ("GET", "/api/tools/{name}/canary", "tools.read"),
    ("PUT", "/api/tools/{name}/canary", "tools.transition"),
    ("GET", "/api/tools/{name}/audit", "tools.read"),
    ("POST", "/api/ground-check", "tools.draft"),
    ("GET", "/api/lines", "lines.read"),
    ("POST", "/api/lines/{line_id}/bind", "lines.bind"),
    ("GET", "/api/calls", "calls.read"),
    ("GET", "/api/calls/{call_id}", "calls.read"),
    ("GET", "/api/events", "calls.read"),
    ("GET", "/api/team/presence", "calls.watch"),
    ("GET", "/api/queue/overview", "calls.watch"),
    ("GET", "/api/alerts", "calls.watch"),
    ("GET", "/api/calls/{call_id}/cost", "calls.watch"),
    ("GET", "/api/cost", "cost.read"),
    ("GET", "/api/audit", "audit.read"),
    ("GET", "/api/audit/verify", "audit.read"),
    ("PUT", "/api/agent/presence", "desk.handle"),
    ("POST", "/api/agent/heartbeat", "desk.handle"),
    ("GET", "/api/agent/escalations/offers", "desk.handle"),
    ("GET", "/api/agent/escalations/mine", "desk.handle"),
    ("POST", "/api/agent/escalations/{eid}/accept", "desk.handle"),
    ("POST", "/api/agent/escalations/{eid}/decline", "desk.handle"),
    ("POST", "/api/agent/escalations/{eid}/say", "desk.handle"),
    ("POST", "/api/agent/escalations/{eid}/end", "desk.handle"),
    ("POST", "/api/agent/wrapup", "desk.handle"),
    ("POST", "/api/studio/chat/sessions", "studio.chat"),
    ("POST", "/api/studio/chat/sessions/{s}/messages", "studio.chat"),
    ("GET", "/api/studio/chat/sessions/{s}/messages", "studio.chat"),
    ("GET", "/api/studio/chat/sessions/{s}/proposals", "studio.chat"),
    ("POST", "/api/studio/chat/sessions/{s}/proposals/{p}/accept", "studio.chat"),
    ("GET", "/api/routing/mode", "routing.mode"),
    ("PUT", "/api/routing/mode", "routing.mode"),
    ("GET", "/api/retrieval/settings", "retrieval.read"),
    ("PUT", "/api/retrieval/settings/{scope}", "retrieval.write"),
    ("GET", "/api/reviews", "reviews.read"),
    ("GET", "/api/reviews/{cid}", "reviews.read"),
    ("PUT", "/api/reviews/{cid}/score", "reviews.score"),
)

# What /api/me offers each role as navigation, in the groups below (the server orders it, groups first, then this table):
# (id, label, group, icon, action the person must hold, path = the UI route, roles that may see it or None = any holder).
# Contract v1.4 keeps the wall's id `calls` (path /wall). The desk entries are the agent's: calls.read is held by supervisors too, so they are role-gated.
NAV_GROUPS = ("My work", "Monitor", "Set up", "People")
NAV = (
    ("desk", "Desk", "My work", "desk", "calls.read", "/desk", ("agent",)),
    ("mycalls", "My calls", "My work", "calls", "calls.read", "/desk/calls", ("agent",)),
    ("calls", "Live wall", "Monitor", "calls", "calls.watch", "/wall", None),
    ("overview", "Overview", "Set up", "overview", "flows.draft", "/overview", None),
    ("agents", "Specialist agents", "Set up", "layers", "flows.draft", "/agents", None),
    ("flows", "Flows", "Set up", "flows", "flows.read", "/flows", None),
    ("lines", "Lines", "Set up", "lines", "lines.read", "/lines", None),
    ("policies", "Policies", "Set up", "policies", "retrieval.read", "/policies", None),
    ("tools", "Tools", "Set up", "sliders", "tools.read", "/tools", None),
    ("audit", "Audit log", "Monitor", "list", "audit.read", "/audit", None),
    ("cost", "LLM cost", "Monitor", "overview", "cost.read", "/cost", None),
    ("settings", "Settings", "Set up", "settings", "users.manage", "/settings", None),
    ("users", "Users", "People", "users", "users.read", "/users", None),
    ("team", "Team", "Monitor", "users", "calls.watch", "/team", None),
    ("queue", "Queue and agents", "Monitor", "list", "calls.watch", "/queue", None),
    ("alerts", "Alerts", "Monitor", "flag", "calls.watch", "/alerts", None),
    ("quality", "Quality", "Monitor", "quote", "reviews.read", "/quality", None),
    ("simulator", "Caller simulator", "Set up", "speaker", "lines.read", "/simulator", None),
    ("builder", "Builder chat", "Set up", "sparkle", "studio.chat", "/builder", None),
)
HOME = {"superuser": "/overview", "admin": "/overview", "supervisor": "/wall", "agent": "/desk"}
