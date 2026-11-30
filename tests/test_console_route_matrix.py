"""Owner SSO requirements: every /api route x every role combination, logout, and the nav fixture for the UI."""
import json

import pytest

from console_fixtures import PW
from synapse.console import __main__ as cli
from synapse.console import authz
from synapse.console.routes_table import PUBLIC, ROLE_PERMISSIONS, ROUTES, SIGNED_IN
from test_console_users_api import W

COMBOS = [("superuser",), ("admin",), ("supervisor",), ("agent",), ("admin", "supervisor"), ("agent", "supervisor"), ("admin", "agent"),
          ("flow_designer",), ("flow_designer", "supervisor")]
PATH_FILL = {"{id}": "1", "{name}": "x", "{version}": "v001", "{line_id}": "x", "{call_id}": "x", "{eid}": "x", "{answer_id}": "x"}


def fill(p, uid="1"):
    for k, v in {**PATH_FILL, "{id}": uid}.items():
        p = p.replace(k, v)
    return p


def allowed(roles, action):
    return action in SIGNED_IN or action in authz.permissions(roles)


@pytest.fixture(scope="module")
def mw(tmp_path_factory):
    w = W(tmp_path_factory.mktemp("matrix"))
    w.s = {}
    w.app.state.ctx.limiter.limit = 100  # the clock is frozen, so the per-session 30-write cap would otherwise fill up as routes are added
    for combo in COMBOS:
        name = "m-" + "-".join(combo)
        w.users.add_user(name, PW, combo[0], roles=combo)
        w.s[combo] = w.session(name)
    return w


def test_every_registered_route_is_in_the_matrix(mw):
    seen = set()

    def flat(routes):
        for r in routes:
            yield from flat(r.original_router.routes) if hasattr(r, "original_router") else [r]
    for r in flat(mw.app.routes):
        if getattr(r, "path", "").startswith("/api/"):
            seen |= {(m, r.path) for m in r.methods - {"HEAD", "OPTIONS"}}
    assert seen == {(m, p) for m, p, _ in ROUTES}  # a route added without a table row (or the reverse) fails here


@pytest.mark.parametrize("combo", COMBOS, ids="+".join)
@pytest.mark.parametrize("m,p,a", [r for r in ROUTES if r[2] not in PUBLIC])
def test_route_by_role_combination(mw, combo, m, p, a):
    c = mw.s[combo]
    if a == "session.logout":
        return  # ends the session: covered by the logout test
    path = fill(p, str(mw.t["admin" if combo == ("superuser",) else "agent"]))  # a target the actor controls (superuser reaches admins only)
    if allowed(combo, a):
        if p == "/api/events":
            return  # an open stream never returns: the 403/401 sides below and the SSE tests cover it
        r = c.request(m, path, json={} if m == "POST" else None, headers=c.h)
        assert r.status_code not in (401, 403), (combo, m, p, r.status_code)
    else:
        r = c.request(m, path, json={} if m == "POST" else None, headers=c.h)
        assert r.status_code == 403, (combo, m, p, r.status_code)
    anon = mw.client()
    assert anon.request(m, path, json={} if m == "POST" else None).status_code == 401


def test_nav_and_permissions_come_from_the_roles_only(mw):
    for combo in COMBOS:
        me = mw.s[combo].get("/api/me").json()
        assert me["permissions"] == authz.permissions(combo) and me["nav"] == authz.nav(combo)
        ids = [n["id"] for n in me["nav"]]
        has_calls = any(r in ("supervisor", "agent") for r in combo)
        assert ("calls.read" in me["permissions"]) == has_calls
        assert ("calls" in ids) == ("supervisor" in combo)  # the wall: supervisors only
        assert (["desk", "mycalls"] == [i for i in ids if i in ("desk", "mycalls")]) == has_calls  # a supervisor's own calls too (ADR 0141)
        assert ("overview" in ids) == any(r in ("admin", "superuser", "flow_designer") for r in combo)
        assert ids.count("users") == (1 if set(combo) - {"agent", "flow_designer"} else 0)
        order = ["My work", "Monitor", "Set up", "People"]
        groups = [n["group"] for n in me["nav"]]
        assert groups == sorted(groups, key=order.index)
        top = authz.highest(combo)
        assert me["home"] == ("/wall" if "supervisor" in combo else {"superuser": "/overview", "admin": "/overview", "flow_designer": "/workflows", "agent": "/desk"}[top])  # calls.watch lands on the Floor


@pytest.mark.parametrize("m,p,a", [r for r in ROUTES if r[2] not in PUBLIC | {"session.logout"}])
def test_logout_kills_the_session_for_every_route_class(tmp_path, m, p, a):
    w = W(tmp_path)
    w.users.add_user("everyone", PW, "admin", roles=("admin", "supervisor"))
    c = w.session("everyone")
    old = dict(c.cookies)
    assert c.post("/api/logout", headers=c.h).status_code == 204
    c2 = w.client()
    c2.cookies.update(old)
    r = c2.request(m, fill(p), json={} if m == "POST" else None, headers=c.h)
    assert r.status_code == 401, (m, p)


# ---- the nav fixture -----------------------------------------------------------------------------------------
def test_fixture_matches_the_server_and_is_not_stale(mw):
    assert cli.nav_fixture_check()
    fx = json.loads(cli.NAV_FIXTURE_PATH.read_text())
    assert set(fx) == {"+".join(sorted(c)) for c in COMBOS}
    for combo in COMBOS:
        me = mw.s[combo].get("/api/me").json()
        assert fx["+".join(sorted(combo))] == {"home": me["home"], "nav": me["nav"], "permissions": me["permissions"]}
