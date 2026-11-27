"""/api/calls/{id}/take-over (CC-05, ADR 0098): calls.take_over only, the vouched role, the taker's name and team sent by
the console (never the browser), one attempt and one outcome row, call-state's refusals passed with their own code."""
import json

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

CID = "c" * 32
OK = {"eid": "a" * 12, "state": "live", "token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln", "room": f"call-{CID}",
      "identity": "agent-human-sam", "kind": "voice", "ws_url": "ws://lk:7880"}


class Stream:
    def __init__(self):
        self.seen, self.answer = [], None

    def handler(self, req):
        self.seen.append((req.method, req.url.path, dict(req.headers), req.content))
        return self.answer(req) if self.answer else httpx.Response(200, json=OK)


@pytest.fixture
def s(tmp_path):
    d = Stream()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(d.handler))
    d.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return d


def post(c, cid=CID, **kw):
    return c.post(f"/api/calls/{cid}/take-over", headers={**c.h, **kw.pop("headers", {})}, **kw)


def rows(env):
    return [(x["action"], x["outcome"], x["call_id"]) for x in env.audit.rows if x["action"] == "calls.take_over"]


def test_a_supervisor_takes_over_with_the_vouched_role_name_and_team(s):
    users = s.env.app.state.ctx.users
    users.assign_team(s.env.sup.id, users.create_team("Cards"))
    r = post(s.env.sup, json={"display_name": "Mallory", "team": "Root"})  # the browser's body is ignored
    assert r.status_code == 200 and r.json() == OK
    (m, p, h, body), = s.seen
    assert (m, p, json.loads(body)) == ("POST", f"/staff/calls/{CID}/take_over", {"display_name": "sam", "team": "Cards"})
    assert h["x-staff-role"] == "supervisor" and h["x-staff-user"] == "sam" and h["x-staff-token"] == SECRET
    assert rows(s.env) == [("calls.take_over", "attempt", CID), ("calls.take_over", "success", CID)]


def test_a_supervisor_with_no_team_sends_none(s):
    assert post(s.env.sup).status_code == 200
    assert json.loads(s.seen[0][3]) == {"display_name": "sam", "team": None}


@pytest.mark.parametrize("who", ["admin", "agent"])
def test_other_roles_are_forbidden_and_call_state_is_never_asked(s, who):
    r = post(getattr(s.env, who))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden" and s.seen == []


@pytest.mark.parametrize("cid", ["x", "C" * 32, "c" * 31])
def test_a_bad_call_id_never_reaches_call_state_and_gets_the_unknown_call_answer(s, cid):
    """ADR 0098: malformed and unknown ids get one answer, call-state's own 409 for an unknown call."""
    from synapse.callstate.staff_escalation import ERRORS
    r = post(s.env.sup, cid=cid)
    assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]) == (*ERRORS["take_over_refused"][:1], "take_over_refused",
                                                                                      ERRORS["take_over_refused"][1])
    assert s.seen == [] and rows(s.env) == []


@pytest.mark.parametrize("code,status", [("take_over_refused", 409), ("take_over_busy", 409), ("take_over_rate_limited", 429),
                                         ("take_over_forbidden", 403), ("media_unavailable", 503)])
def test_call_state_refusals_pass_with_their_own_code_and_close_the_row(s, code, status):
    s.answer = lambda req: httpx.Response(status, json={"error": {"code": code, "message": "Fixed text.", "ref": "ab12"}})
    r = post(s.env.sup)
    assert r.status_code == status and r.json()["error"]["code"] == code and r.json()["error"]["message"] == "Fixed text."
    assert rows(s.env) == [("calls.take_over", "attempt", CID), ("calls.take_over", "refused", CID)]


def test_the_token_is_never_in_an_audit_row(s):
    post(s.env.sup)
    assert OK["token"] not in json.dumps(s.env.audit.rows)


def test_a_supervisor_can_work_the_desk_after_a_take_over(s):
    s.answer = lambda req: httpx.Response(200, json={"open": None, "presence": "on_call", "reason": None})
    assert s.env.sup.get("/api/agent/escalations/mine").status_code == 200  # desk.handle: the desk restores the taken call
