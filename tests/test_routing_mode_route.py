"""The routing_mode setting (0 today's, 1 rules, 2 scored): call-state's /staff/routing/mode and the console's /api/routing/mode."""
import json

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState
from test_staff_escalation import World  # noqa: F401  (fixture helpers)

PATH = "/staff/routing/mode"


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def mode(w):
    return w.app.state.escalation.store.setting("routing_mode")


def test_default_is_zero_and_save_then_read(w):
    assert w.c.get(PATH, headers=w.h()).json() == {"mode": 0}
    assert mode(w) is None  # a read stores nothing
    assert w.c.put(PATH, json={"mode": 2}, headers=w.h("sam")).json() == {"mode": 2}
    assert w.c.get(PATH, headers=w.h()).json() == {"mode": 2} and mode(w) == 2


@pytest.mark.parametrize("bad", [3, -1, 99, "1", True, 1.0, 1.5, None, [1], {}])
def test_values_outside_zero_to_two_are_refused_and_change_nothing(w, bad):
    w.c.put(PATH, json={"mode": 1}, headers=w.h())
    r = w.c.put(PATH, json={"mode": bad}, headers=w.h())
    assert r.status_code == 422 and mode(w) == 1


@pytest.mark.parametrize("body", [{}, {"mode": 1, "x": 1}])
def test_wrong_fields_are_refused(w, body):
    assert w.c.put(PATH, json=body, headers=w.h()).status_code == 422 and mode(w) is None


def test_token_and_caller_identities_are_refused(w):
    assert w.c.put(PATH, json={"mode": 1}, headers={"X-Staff-User": "ann"}).status_code == 403
    assert w.c.put(PATH, json={"mode": 1}, headers=w.h("caller-x1")).status_code == 400
    assert w.c.get(PATH, headers=w.h("caller-x1")).status_code == 400
    assert mode(w) is None


def test_a_change_is_audited_with_the_actor_old_and_new(w):
    w.c.put(PATH, json={"mode": 1}, headers=w.h("sam"))
    w.c.put(PATH, json={"mode": 2}, headers=w.h("sam"))
    rows = [r for r in w.rows() if r["action"] == "staff.routing_mode_set"]
    assert [(r["outcome"], r["reason"]) for r in rows] == [("ok", "routing mode changed")] * 2
    ch = w.app.state.escalation.store.changes()
    assert [(a, f, o, n) for _, a, f, o, n, _r in ch] == [("sam", "routing_mode", 0, 1), ("sam", "routing_mode", 1, 2)]


def test_a_refused_change_is_audited_as_refused(w):
    w.c.put(PATH, json={"mode": 7}, headers=w.h("sam"))
    assert [r["outcome"] for r in w.rows() if r["action"] == "staff.routing_mode_set"] == ["refused"]
    assert w.app.state.escalation.store.changes() == []


# ---- the console side: who may ask --------------------------------------------------------------------------------

class Up:
    def __init__(self):
        self.seen = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.seen.append((req.method, req.url.path, req.headers["x-staff-user"], req.content))
        return httpx.Response(200, json={"mode": json.loads(req.content)["mode"] if req.content else 0})


@pytest.fixture
def con(tmp_path):
    up = Up()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(up.handler))
    up.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return up


def put(c, mode):
    return c.put("/api/routing/mode", json={"mode": mode}, headers=c.h)


@pytest.mark.parametrize("who", ["admin", "sup"])
def test_admin_and_supervisor_read_and_save(con, who):
    c = getattr(con.env, who)
    assert c.get("/api/routing/mode").json() == {"mode": 0}
    assert put(c, 1).json() == {"mode": 1}
    assert con.seen[-1][:2] == ("PUT", PATH) and con.seen[-1][2] in ("alice", "sam")


def test_an_agent_is_refused_and_call_state_is_never_asked(con):
    assert con.env.agent.get("/api/routing/mode").status_code == 403
    assert put(con.env.agent, 1).status_code == 403
    assert con.seen == []


def test_no_session_is_refused(con):
    from fastapi.testclient import TestClient
    from console_fixtures import ORIGIN
    c = TestClient(con.env.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.put("/api/routing/mode", json={"mode": 1}).status_code == 401
    assert con.seen == []


@pytest.mark.parametrize("bad", [3, -1, "1", True, 1.5, None])
def test_the_console_refuses_out_of_range_before_asking_call_state(con, bad):
    assert put(con.env.sup, bad).status_code == 422
    assert con.seen == []


def test_a_save_is_audited_attempt_then_success_and_a_read_is_not(con):
    con.env.sup.get("/api/routing/mode")
    put(con.env.sup, 2)
    rows = [(x["action"], x["outcome"]) for x in con.env.audit.rows if x["action"] == "routing.mode"]
    assert rows == [("routing.mode", "attempt"), ("routing.mode", "success")]
