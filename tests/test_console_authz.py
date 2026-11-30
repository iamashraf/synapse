"""The authorisation seam: one function, default deny."""
import itertools

import pytest

from synapse.console.authz import ACTIONS, authorize, nav, permissions
from synapse.console.users import User

TABLE = {
    "agent": {"calls.read", "desk.handle", "desk.transfer", "approvals.decide", "calls.correct"},
    "supervisor": {"calls.read", "calls.watch", "calls.monitor", "calls.take_over", "calls.coach", "approvals.decide", "calls.correct", "desk.handle", "flows.read", "lines.read", "users.read", "users.create", "users.disable", "teams.assign",
                   "routing.mode", "reviews.read", "reviews.score", "answer.read", "answer.review", "cost.read", "audit.read",
                   "customers.unlock", "studio.read", "studio.disable", "studio.stepup", "prompts.read", "prompts.feedback", "prompts.release"},  # answer.* and customers.unlock: supervisor ONLY (customers.unlock lifts a customer's PIN or date-of-birth lock)
    "admin": {"flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage",
              "users.read", "users.create", "users.disable", "teams.manage", "teams.assign", "studio.chat", "routing.mode",
              "tools.read", "tools.draft", "tools.transition", "retrieval.read", "retrieval.write",
              "document.read", "document.approve", "document.withdraw", "sim.run",
              "studio.read", "studio.build", "studio.promote", "studio.disable", "studio.stepup",
              "audit.read", "erasure.run", "prompts.read", "prompts.feedback", "prompts.release"},  # admin holds every superuser and flow designer power (ADR 0157); no calls.*
    "flow_designer": {"flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "tools.read", "tools.draft",
                      "tools.transition", "retrieval.read", "sim.run", "studio.chat", "studio.read", "studio.build",
                      "studio.promote", "studio.disable", "studio.stepup"},  # builds, tests, publishes: no users.*, no erasure, no calls
    "superuser": {"flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage",
                  "users.read", "users.create", "users.disable", "audit.read", "erasure.run", "sim.run"},
}
for _role in ("supervisor", "flow_designer", "admin", "superuser"):   # insights.read: read-only counts, attached by role name (routes_table.INSIGHTS_ROLES)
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


# Owner decision: the Monitor nav group is supervisor-only; admin builds, it does not monitor. Admin keeps the superuser's
# audit.read (ADR 0157: admin holds every superuser power), so the audit log is its one Monitor entry.
def test_admin_has_only_the_audit_log_in_the_monitor_group_and_supervisor_has_cost_and_audit():
    from synapse.console.routes_table import NAV, ROUTES
    admin, sup = User(7, "a", "admin"), User(8, "s", "supervisor")
    monitor = {a for _, _, g, _, a, _, _ in NAV if g == "Monitor"} - {"audit.read"}
    assert {"calls.watch", "cost.read", "reviews.read", "answer.read"} <= monitor
    assert not [(m, p) for m, p, a in ROUTES if a in monitor | {"reviews.score", "calls.monitor"} and authorize(admin, a).allowed]
    assert [n["id"] for n in nav("admin") if n["group"] == "Monitor"] == ["audit"]
    assert all(authorize(sup, a).allowed for a in ("cost.read", "audit.read"))


def test_only_roles_that_may_draft_flows_may_place_a_test_call():
    # owner ruling 2026-11-23: a test call is a real call through the flow's real tools
    assert {r for r, p in TABLE.items() if "sim.run" in p} == {r for r, p in TABLE.items() if "flows.draft" in p} == {"admin", "superuser", "flow_designer"}


def test_the_simulator_page_is_shown_only_to_who_may_place_a_test_call():
    shown = {r for r in TABLE if "simulator" in [n["id"] for n in nav(r)]}
    assert shown == {"admin", "superuser", "flow_designer"}


def test_settings_is_in_the_nav_of_every_role_that_may_change_something_there():
    # Settings holds Call routing (routing.mode: supervisor, admin) and user settings (users.manage: admin, superuser); an agent has neither
    for role in ("supervisor", "admin", "superuser", "admin+supervisor"):
        assert [n["path"] for n in nav(role.split("+")) if n["id"] == "settings"] == ["/settings"], role
    assert not [n for n in nav(["agent"]) if n["id"] == "settings"]


def test_flow_designer_builds_tests_and_publishes_but_manages_nobody_and_erases_nothing():
    d = User(9, "dee", "flow_designer")
    for a in ("flows.draft", "flows.publish", "lines.bind", "sim.run", "studio.build", "studio.promote", "tools.transition"):
        assert authorize(d, a).allowed, a
    for a in ("users.read", "users.create", "users.disable", "users.manage", "teams.manage", "erasure.run", "audit.read",
              "calls.read", "calls.watch", "desk.handle", "approvals.decide", "customers.unlock", "retrieval.write", "document.approve"):
        assert not authorize(d, a).allowed, a


def test_admin_is_a_superset_of_superuser_and_flow_designer():
    assert set(permissions("superuser")) | set(permissions("flow_designer")) <= set(permissions("admin"))


def test_a_stacked_supervisor_and_flow_designer_holds_the_union():
    both = User(9, "dana", "flow_designer", roles=("flow_designer", "supervisor"))
    assert authorize(both, "calls.take_over").allowed and authorize(both, "flows.publish").allowed
    assert set(permissions(both.all_roles)) == TABLE["supervisor"] | TABLE["flow_designer"]
