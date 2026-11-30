"""Personas stack: one person may hold admin + supervisor + agent, and every check takes the union of the roles."""
import httpx

from console_fixtures import PW, SECRET, URL, Env, calls_env
from synapse.console import authz
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState


def test_home_is_the_floor_for_anyone_who_can_watch_it():
    assert authz.home(["admin", "supervisor"]) == "/wall"
    assert authz.home(["supervisor", "agent"]) == "/wall"
    assert authz.home(["superuser", "supervisor"]) == "/wall"
    assert authz.home(["admin"]) == "/overview" and authz.home(["agent"]) == "/desk" and authz.home("supervisor") == "/wall"


def test_can_create_and_controls_take_every_held_role():
    assert authz.can_create(["admin", "supervisor"], ["supervisor"])  # the admin half
    assert authz.can_create(["admin", "supervisor"], ["agent"])  # the supervisor half, which the highest role alone lost
    assert not authz.can_create(["admin", "supervisor"], ["admin"])
    assert not authz.can_create(["supervisor", "agent"], ["supervisor"])
    assert authz.controls(["admin", "supervisor"], ["agent"]) and authz.controls(["admin", "supervisor"], ["supervisor"])
    assert not authz.controls(["admin", "supervisor"], ["admin"]) and not authz.controls(["agent"], ["agent"])


def test_team_scope_holds_unless_a_role_that_sees_every_team_is_also_held():
    assert authz.team_scoped(["supervisor"]) and authz.team_scoped(["supervisor", "agent"])
    assert not authz.team_scoped(["admin", "supervisor"]) and not authz.team_scoped(["superuser", "supervisor"])
    assert not authz.team_scoped(["admin"]) and not authz.team_scoped(["agent"])


class Seen:
    def __init__(self):
        self.roles = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.roles.append(req.headers.get("x-staff-role"))
        return httpx.Response(200, json={"approvals": [], "server_time": 1.0})


def stacked(tmp_path, roles, seen=None):
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport((seen or Seen()).handler))
    env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    env.app.state.ctx.users.add_user("pat", PW, roles[0], roles=roles)
    return env, env.session("pat")


def test_me_lands_a_stacked_admin_supervisor_on_the_floor(tmp_path):
    _env, pat = stacked(tmp_path, ["admin", "supervisor"])
    assert pat.get("/api/me").json()["home"] == "/wall"


def test_an_agent_who_is_also_a_supervisor_is_vouched_with_both_approver_roles(tmp_path):
    seen = Seen()
    _env, pat = stacked(tmp_path, ["supervisor", "agent"], seen)
    assert pat.get("/api/approvals").status_code == 200
    assert seen.roles == ["agent,supervisor"]  # a rule naming only `agent` still shows them


def test_admin_plus_supervisor_creates_an_agent_without_a_team_and_a_plain_supervisor_cannot(tmp_path):
    env, pat = stacked(tmp_path, ["admin", "supervisor"])
    r = pat.post("/api/users", json={"name": "newagent", "role": "agent"}, headers=pat.h)
    assert r.status_code == 201, r.text
    assert env.sup.post("/api/users", json={"name": "other", "role": "agent"}, headers=env.sup.h).status_code == 409  # no team yet


def test_admin_plus_supervisor_sees_every_team_but_a_supervisor_only_their_own(tmp_path):
    env = calls_env(tmp_path)
    u = env.app.state.ctx.users
    u.add_user("bob", PW, "agent")
    u.add_user("pat", PW, "admin", roles=["admin", "supervisor"])
    u.assign_team(next(x.id for x, _s, _a in u.all() if x.name == "ann"), u.create_team("Cards", None))
    env.cs.monitor_data = {**env.cs.monitor_data, "members": [
        {"id": n, "name": n, "presence": "ready", "since": "2026-11-14T09:25:48Z", "call_id": None} for n in ("ann", "bob")]}
    assert [m["id"] for m in env.sup.get("/api/team/presence").json()["members"]] == []  # sam has no team
    pat = env.session("pat")
    assert sorted(m["id"] for m in pat.get("/api/team/presence").json()["members"]) == ["ann", "bob"]
