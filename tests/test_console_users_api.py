"""User management routes (contract v1.6a/b): hierarchy, invites, activation, roles, secrecy of codes."""
import itertools
import json
import logging

import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, Clock, Rows
from synapse.console import authz
from synapse.console.authz import permissions
from synapse.console.app import create_app
from synapse.console.flows_api import FlowsConfig
from synapse.console.store import PREFIX
from synapse.console.routes_table import PUBLIC, ROUTES, SIGNED_IN

R = ("superuser", "admin", "supervisor", "agent")
NEWPW = "a brand new passphrase"


class W:
    """An app with one signed-in actor per role (`w.c[role]`) and one target user per role (`w.t[role]`)."""

    def __init__(self, tmp_path, teams=True):
        self.clock, self.audit = Clock(), Rows()
        self.app = create_app(data_dir=tmp_path / "c", clock=self.clock, audit=self.audit, flows=FlowsConfig(root=tmp_path / "flows"))
        self.users = self.app.state.ctx.users
        self.c, self.t, self.id = {}, {}, {}
        for r in R:
            self.id[r] = self.users.add_user("act" + r, PW, r).id
            self.t[r] = self.users.add_user("tgt" + r, PW, r).id
            self.c[r] = self.session("act" + r)
        if teams:  # the supervisor and the target agent share one team, as the scope rule needs
            tid = self.users.create_team("Team Alpha")
            self.users.assign_team(self.id["supervisor"], tid)
            self.users.assign_team(self.t["agent"], tid)

    def client(self):
        return TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)

    def session(self, name, pw=PW):
        c = self.client()
        assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 204
        c.h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
        return c

    def post(self, role, path, body=None):
        return self.c[role].post(path, json=body or {}, headers=self.c[role].h)


@pytest.fixture
def w(tmp_path):
    return W(tmp_path)


def code_of(r):
    return r.json()["invite"]["code"]


def err(r):
    return r.json()["error"]["code"]


# ---- guards on every users route -----------------------------------------------------------------------------
USER_ROUTES = [(m, p) for m, p, a in ROUTES if a.startswith("users.")]


@pytest.mark.parametrize("m,p", USER_ROUTES)
def test_guards(w, m, p):
    p = p.replace("{id}", str(w.t["agent"]))
    anon = w.client()
    assert anon.request(m, p, json={}).status_code == 401
    c = w.c["agent"]  # an agent holds no users.* action
    assert c.request(m, p, json={}, headers=c.h).status_code == 403
    s = w.c["supervisor"]
    if m == "POST":
        assert s.request(m, p, json={}).status_code == 403  # no CSRF token
        assert err(s.request(m, p, json={}, headers={**s.h, "Origin": "https://evil.example"})) == "csrf_invalid"


@pytest.mark.parametrize("m,p,a", [r for r in ROUTES if r[2] not in PUBLIC | SIGNED_IN])
def test_a_flagged_session_is_refused_everywhere_but_three_routes(w, m, p, a):
    w.users.add_user("both", PW, "admin", roles=("admin", "supervisor", "agent"))
    c = w.client()
    w.users.set_password("both", PW, must_change=True)
    assert c.post("/api/login", json={"username": "both", "password": PW}).status_code == 204
    h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
    r = c.request(m, p.replace("{id}", "1").replace("{name}", "x").replace("{version}", "v1").replace("{line_id}", "x")
                  .replace("{call_id}", "x"), json={}, headers=h)
    assert r.status_code == 403 and err(r) == "password_change_required"


# ---- create -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("actor,role", list(itertools.product(R, R)))
def test_create_matrix(w, actor, role):
    r = w.post(actor, "/api/users", {"name": "newbie", "role": role})
    if authz.can_create(actor, role):
        assert r.status_code == 201, r.text
        item = r.json()["user"]
        assert item["status"] == "invited" and item["role"] == role and item["roles"] == [role]
        assert item["staff_id"].startswith(PREFIX[role] + "-")
    else:
        assert r.status_code == 403 and err(r) == "forbidden" and w.users.find("newbie") is None


def test_unknown_role_and_empty_roles_are_400(w):
    assert err(w.post("admin", "/api/users", {"name": "newbie", "role": "root"})) == "invalid_role"
    assert w.post("admin", "/api/users", {"name": "newbie", "roles": []}).status_code == 400
    assert w.post("admin", "/api/users", {"name": "newbie", "roles": ["supervisor", "root"]}).status_code == 400


def test_create_with_several_roles_follows_the_creators_highest_role(w):
    r = w.post("superuser", "/api/users", {"name": "newbie", "roles": ["supervisor", "admin"]})
    assert r.status_code == 201 and r.json()["user"]["roles"] == ["admin", "supervisor"] and r.json()["user"]["role"] == "admin"
    assert w.post("admin", "/api/users", {"name": "two", "roles": ["supervisor", "agent"]}).status_code == 201
    assert w.post("admin", "/api/users", {"name": "three", "roles": ["admin", "supervisor"]}).status_code == 403
    assert w.post("admin", "/api/users", {"name": "four", "roles": ["agent"]}).status_code == 403  # directly below only
    assert w.post("superuser", "/api/users", {"name": "five", "roles": ["superuser", "admin"]}).status_code == 403


def test_an_admin_who_is_also_supervisor_creates_supervisors_and_agents_but_not_admins(w):
    w.users.add_user("duo", PW, "admin", roles=("admin", "supervisor"))
    c = w.session("duo")
    assert c.post("/api/users", json={"name": "newsup", "role": "supervisor"}, headers=c.h).status_code == 201
    assert c.post("/api/users", json={"name": "newagt", "role": "agent"}, headers=c.h).status_code == 201  # the supervisor half counts
    assert c.post("/api/users", json={"name": "newadm", "role": "admin"}, headers=c.h).status_code == 403


def test_an_admin_grants_flow_designer_but_never_admin_or_superuser_in_any_combination(w):
    assert w.post("admin", "/api/users", {"name": "designer", "roles": ["flow_designer"]}).status_code == 201
    assert w.post("admin", "/api/users", {"name": "designer2", "roles": ["flow_designer", "supervisor"]}).status_code == 201
    for roles in (["superuser"], ["admin"], ["flow_designer", "admin"], ["supervisor", "superuser"]):
        assert w.post("admin", "/api/users", {"name": "escalate", "roles": roles}).status_code == 403, roles


@pytest.mark.parametrize("name", ["ab", "x" * 33, "Upper", "sp ace", "né", "a/b", ""])
def test_invalid_names(w, name):
    r = w.post("admin", "/api/users", {"name": name, "role": "supervisor"})
    assert r.status_code == 400 and err(r) == "invalid_name"


def test_duplicate_names_conflict_case_folded(w):
    assert w.post("admin", "/api/users", {"name": "tgtagent", "role": "supervisor"}).status_code == 409
    assert err(w.post("admin", "/api/users", {"name": "tgtagent", "role": "supervisor"})) == "name_taken"
    assert w.post("admin", "/api/users", {"name": "dot.dash-under_9", "role": "supervisor"}).status_code == 201


@pytest.mark.parametrize("body", [{}, {"name": 5, "role": "agent"}, {"name": "okname", "role": ["agent"]},
                                  {"name": "okname", "role": "supervisor", "extra": 1}, [], "x", None,
                                  {"name": "okname", "roles": "admin"}])
def test_hostile_bodies_are_never_500(w, body):
    r = w.c["admin"].post("/api/users", json=body, headers=w.c["admin"].h)
    assert r.status_code in (400, 422)
    r = w.c["admin"].post("/api/users", content=b"{" * 10, headers={**w.c["admin"].h, "Content-Type": "application/json"})
    assert r.status_code in (400, 422)
    r = w.c["admin"].post("/api/users", content=b"x" * 2_000_000, headers={**w.c["admin"].h, "Content-Type": "application/json"})
    assert r.status_code == 413


def test_create_response_shape_and_no_store(w):
    r = w.post("admin", "/api/users", {"name": "newbie", "role": "supervisor"})
    assert r.status_code == 201 and "no-store" in r.headers["cache-control"]
    code = code_of(r)
    assert len(code) == 19 and code.count("-") == 3 and not set(code.replace("-", "")) & set("01OIL")
    u = r.json()["user"]
    assert u["status"] == "invited" and u["disabled"] is False and u["must_change_password"] is False
    assert u["invite_expires_at"] and r.json()["invite"]["expires_at"]
    assert u["can"] == ["disable"] and u["id"].isdigit()
    assert "pwhash" not in r.text and "new_password" not in r.text


# ---- control matrix ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("actor,target,action", list(itertools.product(R, R, ("disable", "enable"))))
def test_control_matrix(w, actor, target, action):
    if action == "enable":
        w.users.disable(w.t[target]) if target != "superuser" else w.users.add_user("su2", PW, "superuser") and w.users.disable(w.t[target])
    r = w.post(actor, f"/api/users/{w.t[target]}/{action}")
    if {"supervisor": "agent", "admin": "supervisor"}.get(actor, target) != target:  # not visible
        assert r.status_code == 404 and err(r) == "not_found"  # not visible
    elif authz.controls(actor, target):
        assert r.status_code == 200, (actor, target, action, r.text)
    else:
        assert r.status_code == 403 and err(r) == "forbidden"


@pytest.mark.parametrize("actor", R)
def test_nobody_disables_or_resets_themselves(w, actor):
    r = w.post(actor, f"/api/users/{w.id[actor]}/disable")
    assert (r.status_code, err(r)) == ((403, "forbidden") if actor == "agent" else (409, "cannot_disable_self"))
    assert w.post(actor, f"/api/users/{w.id[actor]}/enable").status_code == 403
    assert w.post(actor, f"/api/users/{w.id[actor]}/roles", {"roles": [actor]}).status_code == 403


def test_unknown_and_malformed_ids_are_the_same_404(w):
    bodies = []
    for i in ("99999", "abc", "0", "-1", "1" * 40, "%00"):
        r = w.post("admin", f"/api/users/{i}/disable")
        assert r.status_code == 404
        b = r.json(); b["error"].pop("ref"); bodies.append(b)
    r = w.c["admin"].get("/api/nothing")
    b = r.json(); b["error"].pop("ref")
    assert all(x == b for x in bodies)


def test_the_last_active_superuser_cannot_be_disabled_by_the_users_layer(w):
    from synapse.console.users import LastSuperuser
    assert w.users.disable("tgtsuperuser")
    with pytest.raises(LastSuperuser):
        w.users.disable("actsuperuser")
    assert w.users.count_active("superuser") == 1


def test_a_person_with_several_roles_is_controlled_by_the_highest(w):
    both = w.users.add_user("both", PW, "supervisor", roles=("supervisor", "agent")).id
    assert w.post("admin", f"/api/users/{both}/disable").status_code == 200
    assert w.post("supervisor", f"/api/users/{both}/enable").status_code == 404  # highest is supervisor: not an agent


def test_disable_ends_sessions_and_enable_restores(w):
    victim = w.session("tgtagent")
    assert victim.get("/api/me").status_code == 200
    assert w.post("supervisor", f"/api/users/{w.t['agent']}/disable").json()["user"]["status"] == "disabled"
    assert victim.get("/api/me").status_code == 401
    assert w.client().post("/api/login", json={"username": "tgtagent", "password": PW}).status_code == 401
    assert w.post("supervisor", f"/api/users/{w.t['agent']}/enable").json()["user"]["status"] == "active"
    assert victim.get("/api/me").status_code == 401  # the session is gone for good, not just hidden while disabled
    assert w.users.raw("SELECT COUNT(*) FROM sessions WHERE user_id=?", (w.t["agent"],))[0][0] == 0
    w.session("tgtagent")


@pytest.mark.parametrize("actor", R)
def test_no_role_can_reset_anyones_password(w, actor):
    """Owner rule: only the user changes their own password. The route and users.reset are gone for every role."""
    before = w.users.raw("SELECT id, pwhash FROM users ORDER BY id")
    victim = w.session("tgtagent")
    for who in list(R) + ["newbie"]:
        uid = w.t[who] if who in R else w.id[actor]
        r = w.post(actor, f"/api/users/{uid}/reset-password")
        assert r.status_code == 404 and "invite" not in r.text, (actor, who)
    assert w.users.raw("SELECT id, pwhash FROM users ORDER BY id") == before
    assert victim.get("/api/me").status_code == 200  # nobody's session was ended
    assert "users.reset" not in permissions(actor)


# ---- list ----------------------------------------------------------------------------------------------------
def test_supervisor_sees_only_agents_admin_sees_only_supervisors(w):
    items = w.c["supervisor"].get("/api/users").json()["items"]
    assert {i["role"] for i in items} == {"agent"} and w.c["supervisor"].get("/api/users").json()["next"] is None
    assert all(i["can"] == ["disable"] for i in items if i["id"] != str(w.id["agent"]))
    items = w.c["admin"].get("/api/users").json()["items"]
    assert {i["role"] for i in items} == {"supervisor"} and {i["name"] for i in items} == {"actsupervisor", "tgtsupervisor"}
    assert all(i["can"] == ["disable"] for i in items)
    assert {i["role"] for i in w.c["superuser"].get("/api/users").json()["items"]} == set(R)  # unchanged: the superuser sees everyone


def test_admin_cannot_see_or_touch_an_agent_server_side(w):
    for path in ("disable", "enable"):
        r = w.post("admin", f"/api/users/{w.t['agent']}/{path}")
        assert r.status_code == 404 and err(r) == "not_found"
    assert w.post("admin", f"/api/users/{w.t['agent']}/roles", {"roles": ["agent"]}).status_code == 404
    assert w.post("admin", f"/api/users/{w.t['agent']}/team", {"team_id": None}).status_code == 404
    assert w.users.status(w.t["agent"]) == "active"
    assert not [r for r in w.audit.rows if r["action"] in ("users.disable", "users.reset")]  # no attempt row, no oracle
    same = w.post("admin", "/api/users/99999/disable").json()["error"]; same.pop("ref")
    got = w.post("admin", f"/api/users/{w.t['agent']}/disable").json()["error"]; got.pop("ref")
    assert got == same


def test_admin_who_is_also_agent_is_an_admin_and_a_supervisor_agent_is_a_supervisor(w):
    both = w.users.add_user("sa", PW, "supervisor", roles=("supervisor", "agent")).id
    adm = w.users.add_user("aa", PW, "admin", roles=("admin", "agent")).id
    assert str(both) in {i["id"] for i in w.c["admin"].get("/api/users").json()["items"]}
    assert w.post("admin", f"/api/users/{adm}/disable").status_code == 404  # an admin, whatever else they hold
    assert w.post("supervisor", f"/api/users/{both}/disable").status_code == 404  # a supervisor, not an agent


def test_role_escalation_is_refused(w):
    sup = w.t["supervisor"]
    assert w.post("admin", f"/api/users/{sup}/roles", {"roles": ["supervisor", "admin"]}).status_code == 403
    assert w.post("admin", "/api/users", {"name": "newadm", "role": "admin"}).status_code == 403
    assert w.post("admin", "/api/users", {"name": "newagt", "role": "agent"}).status_code == 403
    assert w.post("supervisor", "/api/users", {"name": "newsup", "role": "supervisor"}).status_code == 403
    assert w.post("supervisor", f"/api/users/{w.t['agent']}/roles", {"roles": ["agent", "supervisor"]}).status_code == 403


# ---- roles ---------------------------------------------------------------------------------------------------
def test_change_roles_rules(w):
    both = w.users.add_user("both", PW, "supervisor", roles=("supervisor", "agent")).id
    sess = w.session("both")
    assert sess.get("/api/me").status_code == 200
    r = w.post("admin", f"/api/users/{both}/roles", {"roles": ["supervisor"]})
    assert r.status_code == 200 and r.json()["roles"] == ["supervisor"] if "roles" in r.json() else r.json()["user"]["roles"] == ["supervisor"]
    assert sess.get("/api/me").status_code == 401  # sessions ended
    assert w.users.get(both).staff_id == "sup-0002"[:4] + w.users.get(both).staff_id[4:]
    r = w.post("admin", f"/api/users/{both}/roles", {"roles": ["supervisor", "agent"]})
    assert r.status_code == 200  # agent is strictly below admin
    assert w.post("admin", f"/api/users/{both}/roles", {"roles": ["admin", "supervisor"]}).status_code == 403  # promotion
    assert w.post("admin", f"/api/users/{both}/roles", {"roles": ["agent"]}).status_code == 403  # highest would change
    assert w.post("admin", f"/api/users/{both}/roles", {"roles": []}).status_code == 400
    assert w.post("admin", f"/api/users/{both}/roles", {"roles": ["root"]}).status_code == 400
    assert w.post("supervisor", f"/api/users/{both}/roles", {"roles": ["supervisor"]}).status_code == 404
    assert w.post("admin", f"/api/users/{w.t['admin']}/roles", {"roles": ["admin", "agent"]}).status_code == 404


def test_a_roles_change_may_add_roles_strictly_below_the_caller(w):
    sup = w.t["supervisor"]
    assert w.post("admin", f"/api/users/{sup}/roles", {"roles": ["supervisor", "agent"]}).status_code == 200
    assert w.users.get(sup).roles == ("supervisor", "agent")


# ---- invites and activation ----------------------------------------------------------------------------------
def invite(w, name="newbie", role="agent", actor="supervisor"):
    r = w.post(actor, "/api/users", {"name": name, "role": role})
    assert r.status_code == 201
    return code_of(r)


def act(c, name="newbie", code="", pw=NEWPW, **kw):
    return c.post("/api/activate", json={"username": name, "invite_code": code, "new_password": pw}, **kw)


def test_activation_sets_the_password_without_a_session_and_the_code_is_single_use(w):
    code = invite(w)
    anon = w.client()
    assert anon.post("/api/login", json={"username": "newbie", "password": NEWPW}).status_code == 401  # invited: cannot sign in
    r = act(anon, code=code.lower())  # the code is normalised
    assert r.status_code == 204 and "set-cookie" not in r.headers and anon.get("/api/me").status_code == 401
    assert act(anon, code=code).status_code == 401
    assert anon.post("/api/login", json={"username": "newbie", "password": NEWPW}).status_code == 204
    assert w.users.status(w.users.find("newbie")) == "active"
    assert any(x["action"] == "invite.use" and x["reason"] == "invite_used" for x in w.audit.rows)


def test_every_failure_is_the_same_401(w):
    code = invite(w)
    invite(w, "second")
    w.users.disable("second")
    outs = []
    anon = w.client()
    other = invite(w, "other")
    cases = [("ghost", code), ("newbie", "AAAA-BBBB-CCCC-DDDD"), ("newbie", other), ("newbie", ""), ("second", "x"),
             ("tgtagent", code), ("newbie", "!!!")]
    for n, c in cases:
        r = act(anon, n, c)
        assert r.status_code == 401, (n, c)
        b = r.json(); b["error"].pop("ref"); outs.append(json.dumps(b, sort_keys=True))
    assert len(set(outs)) == 1 and json.loads(outs[0])["error"]["code"] == "invalid_invite"


def test_expiry_and_replacement(w):
    old = invite(w)
    anon = w.client()
    new, _ = w.users.invite(w.users.find("newbie"), w.clock())  # a fresh code, as the operator CLI would issue
    assert act(anon, code=old).status_code == 401  # replaced
    w.clock.t += 24 * 3600 + 1
    assert act(anon, code=new).status_code == 401  # expired
    w.c["supervisor"] = w.session("actsupervisor")  # the idle timeout ended the old session
    new, _ = w.users.invite(w.users.find("newbie"), w.clock())
    w.clock.t += 24 * 3600 - 5
    assert act(anon, code=new).status_code == 204


def test_weak_password_keeps_the_code_alive(w):
    code = invite(w)
    r = act(w.client(), code=code, pw="short")
    assert r.status_code == 400 and err(r) == "weak_password" and r.json()["error"]["details"]["reasons"] == ["length", "too_few_distinct"]
    assert act(w.client(), code=code, pw="newbie plus other stuff").json()["error"]["details"]["reasons"] == ["contains_username"]
    assert act(w.client(), code=code).status_code == 204


def test_activation_attempts_lock_like_login(w):
    invite(w)
    anon = w.client()
    for _ in range(5):
        assert act(anon, code="AAAA-BBBB-CCCC-DDDD").status_code == 401
    r = act(anon, code="AAAA-BBBB-CCCC-DDDD")
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0 and err(r) == "rate_limited"


def test_activation_hardening(w):
    anon = w.client()
    assert act(anon, headers={"Origin": "https://evil.example"}).status_code == 403
    assert anon.post("/api/activate", content=b'{"username":"a","invite_code":"b","new_password":"c"}',
                     headers={"Content-Type": "text/plain"}).status_code == 400
    assert anon.post("/api/activate", json={"username": "a", "invite_code": "b", "new_password": "c", "x": 1}).status_code == 422
    assert anon.post("/api/activate", content=b"x" * 2000, headers={"Content-Type": "application/json"}).status_code == 413
    assert anon.post("/api/activate", json={"username": 1, "invite_code": None, "new_password": []}).status_code == 422
    assert anon.post("/api/activate", content=b"{", headers={"Content-Type": "application/json"}).status_code == 422


def test_codes_and_passwords_appear_nowhere_but_the_one_response(w, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    code = invite(w)
    plain = code.replace("-", "")
    anon = w.client()
    bad = act(anon, code="ZZZZ-YYYY-XXXX-WWWW", pw="a secret passphrase 1")
    act(anon, code=code, pw="short")
    act(anon, code=code)
    listing = w.c["supervisor"].get("/api/users").text + w.c["admin"].get("/api/users").text
    out = capsys.readouterr()
    blob = "\n".join([out.out, out.err, caplog.text, json.dumps(w.audit.rows), listing, bad.text, w.c["supervisor"].get("/api/me").text])
    for secret in (code, plain, code[:8], plain[:8], NEWPW, NEWPW[:8], "a secret passphrase 1", "ZZZZ-YYYY", "ZZZZYYYY"):
        assert secret not in blob, secret[:4]
    assert all("newbie" not in json.dumps(r) for r in w.audit.rows)


def test_invite_is_stored_hashed(w):
    code = invite(w)
    row = w.users.raw("SELECT code_hash FROM invites")[0][0]
    assert code not in row and code.replace("-", "") not in row and len(row) == 64


# ---- staff ids and audit -----------------------------------------------------------------------------------
def test_staff_ids_in_me_items_and_audit_and_never_reused(w):
    me = w.c["admin"].get("/api/me").json()["user"]
    assert me["staff_id"] == "adm-0001" and me["roles"] == ["admin"] and me["role"] == "admin"
    first = w.post("admin", "/api/users", {"name": "newone", "role": "supervisor"}).json()["user"]
    assert w.post("admin", f"/api/users/{first['id']}/disable").status_code == 200
    second = w.post("admin", "/api/users", {"name": "newtwo", "role": "supervisor"}).json()["user"]
    assert first["staff_id"] != second["staff_id"] and int(second["staff_id"][4:]) == int(first["staff_id"][4:]) + 1
    rows = [r for r in w.audit.rows if r["action"].startswith(("users.", "invites."))]
    assert rows and all(r["actor"] == "adm-0001" for r in rows)
    assert any(r["resource"] == f"user:{first['staff_id']}" and r["reason"] == "user_disabled" for r in rows)
    assert {"user_created", "invite_created", "user_disabled"} <= {r["reason"] for r in rows}


def test_refusals_are_audited_with_role_denied(w):
    w.post("admin", "/api/users", {"name": "newone", "role": "admin"})
    w.post("admin", f"/api/users/{w.t['supervisor']}/roles", {"roles": ["supervisor", "admin"]})
    assert [r["reason"] for r in w.audit.rows if r["outcome"] == "refused"] == ["role_denied", "role_denied"]


def test_audit_failure_is_503_and_nothing_changes(w):
    w.audit.fail = True
    r = w.post("admin", "/api/users", {"name": "newone", "role": "supervisor"})
    assert r.status_code == 503 and err(r) == "audit_unavailable" and w.users.find("newone") is None
    assert w.post("admin", f"/api/users/{w.t['supervisor']}/disable").status_code == 503
    assert w.users.status(w.t["supervisor"]) == "active"
    assert w.users.status(w.t["agent"]) == "active"


def test_write_rate_limit_applies(w):
    codes = {w.post("admin", "/api/users", {"name": "x"}).status_code for _ in range(35)}
    assert 429 in codes


def test_responses_pass_the_model_check():
    from synapse.console import masking, users_api
    masking.check_models(users_api.MODELS)


# ---- G7c: activation audit atomicity, own lockout bucket, per-source limit --------------------------------------
def test_an_audit_failure_leaves_the_account_unactivated(w):
    code = invite(w)
    w.audit.fail = True
    assert act(w.client(), code=code).status_code == 503
    w.audit.fail = False
    assert w.users.status(w.users.find("newbie")) == "invited"
    assert act(w.client(), code=code).status_code == 204  # the code is still alive


def test_bad_activations_do_not_lock_the_user_out_of_login_and_are_still_limited(w):
    code = invite(w)
    anon = w.client()
    assert act(anon, code=code).status_code == 204
    w.users.reset_to_invited(w.users.find("newbie"))  # active again so login works, via a fresh password
    w.users.set_password("newbie", NEWPW)
    for _ in range(5):
        assert act(anon, code="AAAA-BBBB-CCCC-DDDD").status_code == 401
    assert act(anon, code="AAAA-BBBB-CCCC-DDDD").status_code == 429  # activation is limited
    assert anon.post("/api/login", json={"username": "newbie", "password": NEWPW}).status_code == 204  # login is not


def test_activation_is_limited_per_source(w):
    anon = w.client()
    codes = [act(anon, name=f"ghost{i}", code="x").status_code for i in range(31)]
    assert codes[:30] == [401] * 30 and codes[30] == 429
