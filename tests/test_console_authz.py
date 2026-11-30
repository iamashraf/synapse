"""The authorisation seam: one function, default deny."""
import itertools

import pytest

from synapse.console.authz import ACTIONS, authorize, nav, permissions
from synapse.console.users import User

TABLE = {
    "agent": {"calls.read", "desk.handle", "desk.transfer", "approvals.decide"},
    "supervisor": {"calls.read", "calls.watch", "calls.monitor", "calls.take_over", "calls.coach", "approvals.decide", "desk.handle", "flows.read", "lines.read", "users.read", "users.create", "users.disable", "teams.assign",
                   "routing.mode", "reviews.read", "reviews.score", "answer.read", "answer.review", "cost.read", "audit.read",
                   "customers.unlock", "studio.read", "studio.disable", "studio.stepup", "prompts.read", "prompts.feedback", "prompts.release"},  # answer.* and customers.unlock: supervisor ONLY (customers.unlock lifts a customer's PIN or date-of-birth lock)
    "admin": {"flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage",
              "users.read", "users.create", "users.disable", "teams.manage", "teams.assign", "studio.chat", "routing.mode",
              "tools.read", "tools.draft", "tools.transition", "retrieval.read", "retrieval.write",
              "document.read", "document.approve", "document.withdraw", "sim.run",
              "studio.read", "studio.build", "studio.promote", "studio.disable", "studio.stepup", "prompts.read", "prompts.feedback", "prompts.release"},   # admin ONLY: no other role holds any
    "superuser": {"flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage",
                  "users.read", "users.create", "users.disable", "audit.read", "erasure.run", "sim.run"},
}
for _role in ("supervisor", "admin", "superuser"):   # insights.read: read-only counts, attached by role name (routes_table.INSIGHTS_ROLES)
    TABLE[_role] = TABLE[_role] | {"insights.read"}


@pytest.mark.parametrize("role,action", list(itertools.product(TABLE, sorted(ACTIONS))))
def test_every_cell(role, action):
    u = User(7, "x", role)
    d = authorize(u, action, {"owner_id": 7})
    assert d.allowed == (action in TABLE[role]), (role, action)
    assert d.reason


def test_permissions_come_from_the_same_table():
    for role, perms in TABLE.items():
        assert set(permissions(role)) == perms
    assert permissions("root") == []


def test_unknown_role_action_and_no_subject_deny():
    assert not authorize(User(1, "x", "root"), "calls.read").allowed
    assert not authorize(User(1, "x", "admin"), "nuke.all").allowed
    assert not authorize(None, "calls.read").allowed


def test_agent_reads_only_own_calls():
    a = User(1, "x", "agent")
    assert authorize(a, "calls.read", {"owner_id": 1}).allowed
    assert not authorize(a, "calls.read", {"owner_id": 2}).allowed
    assert not authorize(a, "calls.read").allowed  # no resource: deny
    assert authorize(User(2, "s", "supervisor"), "calls.read", {"owner_id": 1}).allowed


# the one route table ------------------------------------------------
def test_every_action_has_exactly_one_dot():
    from synapse.console.routes_table import ALL_ACTIONS, ROUTES
    assert all(a.count(".") == 1 for a in ALL_ACTIONS)
    assert all(a.count(".") == 1 for _, _, a in ROUTES)


def test_every_registered_api_route_is_in_the_table_with_its_action(tmp_path):
    from synapse.console.app import create_app
    from synapse.console.routes_table import ROUTES
    from synapse.console.flows_api import FlowsConfig
    app = create_app(data_dir=tmp_path, flows=FlowsConfig(root=tmp_path / "flows"))
    table = {(m, p): a for m, p, a in ROUTES}
    seen = set()
    def flat(routes):  # FastAPI keeps included routers as nested objects
        for r in routes:
            yield from flat(r.original_router.routes) if hasattr(r, "original_router") else [r]

    for r in flat(app.routes):
        path = getattr(r, "path", "")
        if not path.startswith("/api/"):
            continue
        for m in r.methods - {"HEAD", "OPTIONS"}:
            assert (m, path) in table, f"{m} {path} is missing from routes_table.ROUTES"
            seen.add((m, path))
            guards = [d.call.action for d in r.dependant.dependencies if hasattr(d.call, "action")]
            if guards:
                assert guards == [table[(m, path)]], (m, path)
    assert seen == set(table)  # no stale table rows either


def test_require_refuses_an_action_not_in_the_table():
    from synapse.console.auth import require
    with pytest.raises(ValueError):
        require("nuke.all")


def test_me_permissions_come_from_the_table():
    from synapse.console.routes_table import ROLE_PERMISSIONS
    assert set(permissions("admin")) == set(ROLE_PERMISSIONS["admin"])


# Owner decision: the Monitor nav group is supervisor-only (superuser keeps audit.read); admin builds, it does not monitor.
def test_admin_has_nothing_in_the_monitor_group_and_supervisor_has_cost_and_audit():
    from synapse.console.routes_table import NAV, ROUTES
    admin, sup = User(7, "a", "admin"), User(8, "s", "supervisor")
    monitor = {a for _, _, g, _, a, _, _ in NAV if g == "Monitor"}
    assert {"calls.watch", "cost.read", "audit.read", "reviews.read", "answer.read"} <= monitor
    assert not [(m, p) for m, p, a in ROUTES if a in monitor | {"reviews.score", "calls.monitor"} and authorize(admin, a).allowed]
    assert not [n for n in nav("admin") if n["group"] == "Monitor"]
    assert all(authorize(sup, a).allowed for a in ("cost.read", "audit.read"))


def test_only_roles_that_may_draft_flows_may_place_a_test_call():
    # owner ruling 2026-11-23: a test call is a real call through the flow's real tools
    assert {r for r, p in TABLE.items() if "sim.run" in p} == {r for r, p in TABLE.items() if "flows.draft" in p} == {"admin", "superuser"}


def test_the_simulator_page_is_shown_only_to_who_may_place_a_test_call():
    shown = {r for r in TABLE if "simulator" in [n["id"] for n in nav(r)]}
    assert shown == {"admin", "superuser"}


def test_settings_is_in_the_nav_of_every_role_that_may_change_something_there():
    # Settings holds Call routing (routing.mode: supervisor, admin) and user settings (users.manage: admin, superuser); an agent has neither
    for role in ("supervisor", "admin", "superuser", "admin+supervisor"):
        assert [n["path"] for n in nav(role.split("+")) if n["id"] == "settings"] == ["/settings"], role
    assert not [n for n in nav(["agent"]) if n["id"] == "settings"]
